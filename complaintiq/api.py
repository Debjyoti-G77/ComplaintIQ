"""Local-only FastAPI service for ComplaintIQ inference and analytics."""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from .assistant_types import AssistantAnswer, AssistantRequest
from .observability import API_VERSION, ObserveRequests, Observer, is_loopback, record
from .serving_analytics import Analytics, Channel, Dimension, Distribution, END, Grain, KPIs, Product, Quality, Scope, START, State, Trend
from .fixed_release import fixed_scope

LOGGER = logging.getLogger(__name__)
POLICY_SHA256 = "88c2dc8f3c60510b54644bc43e4d5db9d59ba0ebefd31cbdfdafbdcfb6c4c784"
MAX_BODY = 65_536
MAX_TEXT = 12_000


class Narrative(BaseModel):
    model_config = ConfigDict(extra="forbid")
    narrative: Annotated[str, Field(strict=True, max_length=MAX_TEXT)]


class Prediction(BaseModel):
    predicted_category: str | None
    calibrated_confidence: float | None = Field(ge=0, le=1)
    human_review: bool
    model_version: str


class TrendQuery(Scope):
    grain: Grain = Grain.daily


class PublicTrendQuery(TrendQuery):
    grain: Grain = Grain.monthly


class DistributionQuery(Scope):
    dimension: Dimension = Dimension.product


class Status(BaseModel):
    status: str


class Readiness(Status):
    inference: bool
    analytics: bool


class Error(BaseModel):
    code: str
    message: str


def error(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content=Error(code=code, message=message).model_dump())


class BodyLimit:
    def __init__(self, app, analytics_only=False, public=False):
        self.app = app
        self.analytics_only = analytics_only
        self.public = public

    async def __call__(self, scope, receive, send):
        if self.public and scope["type"] == "http" and len(scope.get("query_string", b"")) > 2048:
            await error(414, "query_too_long", "Query string exceeds 2048 bytes")(scope, receive, send)
            return
        if (scope["type"] != "http" or scope["path"] not in {"/v1/classify", "/v1/assistant/query"}
                or scope["method"] != "POST"):
            await self.app(scope, receive, send)
            return
        if self.analytics_only:
            if scope["path"] == "/v1/classify":
                response = error(503, "disabled_in_analytics_profile", "Classification is available only in the full local profile")
            else:
                answer = AssistantAnswer(status="unavailable", response="The assistant is available only in the full local profile.",
                                         provider="ollama-local", model="unavailable")
                response = JSONResponse(status_code=503, content=answer.model_dump(mode="json"))
            await response(scope, receive, send)
            return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if len(body) + len(message["body"]) > MAX_BODY:
                await error(413, "body_too_large", "Request body exceeds 65536 bytes")(scope, receive, send)
                return
            body.extend(message["body"])
            if not message.get("more_body"):
                break

        async def replay():
            if body:
                message = {"type": "http.request", "body": bytes(body), "more_body": False}
                body.clear()
                return message
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay, send)


def open_model(bundle: Path):
    # The pinned Phase 6 policy anchors the freeze manifest and artifact hashes.
    # Joblib is safe here only because this is the exact trusted local bundle.
    from .inference import file_hash, load_candidate

    if file_hash(bundle / "policy.json") != POLICY_SHA256:
        raise ValueError("Unrecognized frozen policy")
    return load_candidate(bundle, model="logistic")


def create_app(*, model_loader=None, analytics_loader=None, assistant_factory=None, observer=None, profile=None) -> FastAPI:
    profile = profile or os.getenv("COMPLAINTIQ_PROFILE", "local")
    if profile not in {"local", "public", "demo"}:
        raise ValueError("Unknown ComplaintIQ serving profile")
    public = profile == "public"
    demo = profile == "demo"
    analytics_only = public or demo
    trend_query = PublicTrendQuery if public else TrendQuery
    @asynccontextmanager
    async def lifespan(app):
        bundle = Path(os.environ.get("COMPLAINTIQ_MODEL_BUNDLE", "output/final-benchmark-v2"))
        manifest = Path(os.environ.get("COMPLAINTIQ_SNAPSHOT_MANIFEST", "data/sandbox/cfpb-2026-05-to-07-v1/manifest.json"))
        app.state.inference = app.state.analytics = app.state.assistant = None
        if public:
            from .fixed_release import open_public

            aggregate = Path(os.getenv("COMPLAINTIQ_AGGREGATE_MANIFEST", "output/public-fixed/manifest.json"))
            loaders = [("analytics", analytics_loader or (lambda: open_public(aggregate)))]
        elif demo:
            from .demo import open_demo

            loaders = [("analytics", analytics_loader or open_demo)]
        else:
            loaders = [("inference", model_loader or (lambda: open_model(bundle))),
                       ("analytics", analytics_loader or (lambda: Analytics.open(manifest)))]
        for component, loader in loaders:
            try:
                setattr(app.state, component, loader())
            except Exception:
                LOGGER.error("Startup verification failed for %s", component)
        if not analytics_only and (assistant_factory is not None or os.getenv("COMPLAINTIQ_ASSISTANT_ENABLED") == "1"):
            try:
                if assistant_factory is None:
                    from .assistant import configured_assistant

                    app.state.assistant = configured_assistant(app.state.analytics)
                else:
                    app.state.assistant = assistant_factory(app.state.analytics)
            except Exception:
                LOGGER.error("Startup verification failed for assistant")
        try:
            yield
        finally:
            if app.state.analytics is not None:
                app.state.analytics.close()

    api = FastAPI(title="ComplaintIQ", version=API_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None,
                  responses={422: {"model": Error}, 503: {"model": Error}})
    api.add_middleware(BodyLimit, analytics_only=analytics_only, public=public)
    if observer is None and os.getenv("COMPLAINTIQ_OBSERVABILITY") == "1":
        observer = Observer(log_events=os.getenv("COMPLAINTIQ_OBSERVABILITY_LOG") == "1")
    if observer is not None:
        api.add_middleware(ObserveRequests, observer=observer)
    if not analytics_only and observer is not None and os.getenv("COMPLAINTIQ_DIAGNOSTICS") == "1":
        @api.get("/_local/metrics", include_in_schema=False)
        def diagnostics(request: Request):
            if request.client is None or not is_loopback(request.client.host):
                raise HTTPException(404)
            return JSONResponse(observer.snapshot(), headers={"Cache-Control": "no-store"})

    @api.exception_handler(RequestValidationError)
    async def invalid_request(_request, _exception):
        return error(422, "invalid_request", "Check the request fields and bounds in OpenAPI")

    @api.exception_handler(StarletteHTTPException)
    async def http_error(_request, exception):
        messages = {404: "Route not found", 405: "Method not allowed", 503: "Component unavailable",
                    500: "Local service error"}
        return error(exception.status_code, f"http_{exception.status_code}",
                     messages.get(exception.status_code, "Request failed"))

    swagger = os.environ.get("COMPLAINTIQ_SWAGGER_DIR")
    files = ("swagger-ui-bundle.js", "swagger-ui.css")
    local_docs = swagger and all((Path(swagger) / name).is_file() for name in files)
    if local_docs:
        api.mount("/_docs-assets", StaticFiles(directory=swagger), name="swagger-assets")

    @api.get("/docs", include_in_schema=False)
    def docs():
        if local_docs:
            return get_swagger_ui_html(openapi_url="/openapi.json", title="ComplaintIQ API",
                                       swagger_js_url="/_docs-assets/swagger-ui-bundle.js",
                                       swagger_css_url="/_docs-assets/swagger-ui.css", swagger_favicon_url="data:,",
                                       swagger_ui_parameters={"validatorUrl": None})
        return HTMLResponse('<h1>ComplaintIQ API</h1><p><a href="/openapi.json">OpenAPI definition</a></p>'
                            '<p>Set COMPLAINTIQ_SWAGGER_DIR to enable locally hosted Swagger UI.</p>')

    def run(request, component, operation, *args):
        if public and component == "analytics" and not fixed_scope(args[0]):
            return error(422, "unavailable_public_breakdown",
                         "Public analytics use the full release window, monthly trends and unfiltered distributions")
        service = getattr(request.app.state, component, None)
        if service is None:
            raise HTTPException(503)
        try:
            return getattr(service, operation)(*args)
        except Exception:
            LOGGER.error("Request failed in %s", component)
            raise HTTPException(500) from None

    @api.get("/health", response_model=Status)
    def health():
        return Status(status="ok")

    @api.get("/ready", response_model=Readiness, responses={503: {"model": Readiness}})
    def ready(request: Request):
        inference, analytics = (getattr(request.app.state, key, None) is not None
                                for key in ("inference", "analytics"))
        services_ready = analytics and (analytics_only or inference)
        state = Readiness(status="ready" if services_ready else "not_ready", inference=inference, analytics=analytics)
        return JSONResponse(status_code=200 if services_ready else 503, content=state.model_dump())

    @api.post("/v1/classify", response_model=Prediction, responses={413: {"model": Error}})
    def classify(request: Request, body: Narrative):
        prediction = run(request, "inference", "predict", body.narrative)
        record("prediction", prediction["calibrated_confidence"], prediction["human_review"],
               prediction["predicted_category"] is None, prediction["model_version"])
        return prediction

    @api.get("/v1/analytics/kpis", response_model=KPIs)
    def kpis(request: Request, scope: Annotated[Scope, Query()]):
        return run(request, "analytics", "kpis", scope)

    @api.get("/v1/analytics/trends", response_model=list[Trend])
    def trends(request: Request, scope: Annotated[trend_query, Query()]):
        return run(request, "analytics", "trends", scope, scope.grain)

    @api.get("/v1/analytics/distributions", response_model=list[Distribution])
    def distributions(request: Request, scope: Annotated[DistributionQuery, Query()]):
        return run(request, "analytics", "distributions", scope, scope.dimension)

    @api.get("/v1/analytics/quality", response_model=Quality)
    def quality(request: Request, scope: Annotated[Scope, Query()]):
        return run(request, "analytics", "quality", scope)

    @api.post("/v1/assistant/query", response_model=AssistantAnswer,
              responses={413: {"model": Error}, 503: {"model": AssistantAnswer},
                         504: {"model": AssistantAnswer}, 502: {"model": AssistantAnswer}})
    async def ask(request: Request, body: AssistantRequest):
        assistant = getattr(request.app.state, "assistant", None)
        if assistant is None:
            answer = AssistantAnswer(status="unavailable", response="The optional local assistant is disabled or unavailable.",
                                     provider="ollama-local", model="unavailable")
        else:
            answer = await assistant.ask(body)
        record("assistant_outcome", answer.tool_backend, answer.status, answer.model, answer.provider)
        status = {"unavailable": 503, "timeout": 504, "failed": 502}.get(answer.status, 200)
        return JSONResponse(status_code=status, content=answer.model_dump(mode="json"))

    web = Path(__file__).with_name("web")
    api.mount("/assets", StaticFiles(directory=web / "assets"), name="frontend-assets")

    @api.get("/", include_in_schema=False)
    def frontend():
        return FileResponse(web / "index.html", headers={"Content-Security-Policy":
                            "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; "
                            "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"})

    @api.get("/v1/ui/config", include_in_schema=False)
    def frontend_config(request: Request):
        return {"start_date": START, "end_date_exclusive": END, "products": [] if public else list(Product),
                "states": [] if public else list(State), "channels": [] if public else list(Channel),
                "assistant_enabled": getattr(request.app.state, "assistant", None) is not None,
                **({"profile": profile} if analytics_only else {})}

    return api


app = create_app()
