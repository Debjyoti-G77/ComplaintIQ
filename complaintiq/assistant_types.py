"""Assistant API contracts available without LangGraph or Ollama."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator


class AssistantRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=3, max_length=1_000, strict=True)

    @field_validator("question")
    @classmethod
    def require_text(cls, value: str) -> str:
        if len(value.strip()) < 3:
            raise ValueError("Question is empty")
        return value.strip()


class Source(BaseModel):
    document_id: str
    chunk_id: str
    title: str
    location: str


class MetricEvidence(BaseModel):
    evidence_id: str
    tool: str
    scope: dict[str, JsonValue]
    values: dict[str, JsonValue]


class AssistantAnswer(BaseModel):
    status: Literal["answered", "partial", "clarification", "unsupported", "unavailable", "timeout", "failed"]
    response: str = Field(max_length=5_000)
    metrics: list[MetricEvidence] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    coverage_start: str = "2026-05-01"
    coverage_end_exclusive: str = "2026-08-01"
    tools_used: list[str] = Field(default_factory=list)
    tool_backend: Literal["native", "mcp"] = "native"
    plan_verification: Literal["matched", "repaired"] | None = None
    interpretation: Literal["supported_scope", "partially_supported", "documentation_only"] | None = None
    numerical_evidence: Literal["validated_tool_results", "none"] = "none"
    provider: str
    model: str
