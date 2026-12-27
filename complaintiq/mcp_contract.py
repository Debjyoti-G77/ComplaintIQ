"""Shared allowlist and structured output contract for local STDIO MCP."""

import json
from typing import Annotated

from mcp.types import Tool, ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from .assistant_knowledge import CORPUS
from .assistant_tools import ANALYTICS_OUTPUTS, TOOLS
from .assistant_types import AssistantRequest, Source

MAX_RESULT_BYTES = 32_768


class KnowledgeHit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Source
    text: str = Field(max_length=1_000)
    relevance: float = Field(ge=0.09, le=1, allow_inf_nan=False)


MCP_ARGS = {name: TOOLS[name][0] for name in ANALYTICS_OUTPUTS} | {"search_knowledge": AssistantRequest}
OUTPUTS = ANALYTICS_OUTPUTS | {"search_knowledge": TypeAdapter(Annotated[list[KnowledgeHit], Field(max_length=2)])}


def definitions():
    tools = {}
    for name, model in MCP_ARGS.items():
        schema = OUTPUTS[name].json_schema()
        references = schema.pop("$defs", {})
        tools[name] = Tool(name=name, description=TOOLS[name][1], input_schema=model.model_json_schema(),
                           output_schema={"type": "object", "properties": {"data": schema}, "required": ["data"],
                                          "additionalProperties": False, "$defs": references},
                           annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                                       idempotent_hint=True, open_world_hint=False))
    return tools


def bounded_json(value):
    encoded = json.dumps(value, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()
    if len(encoded) > MAX_RESULT_BYTES:
        raise ValueError("MCP result exceeds the byte limit")
    return encoded


def validate_output(name, value):
    if not isinstance(value, dict) or set(value) != {"data"}:
        raise ValueError("Unexpected result envelope")
    bounded_json(value)
    output = OUTPUTS[name].validate_json(bounded_json(value["data"]), strict=True, extra="forbid")
    if name == "search_knowledge":
        known = {chunk.identifier: chunk for chunk in CORPUS}
        seen = set()
        for hit in output:
            key = hit.source.chunk_id
            if key in seen or key not in known or hit.source != known[key].source() or hit.text != known[key].text:
                raise ValueError("Invalid knowledge attribution")
            seen.add(key)
    return output
