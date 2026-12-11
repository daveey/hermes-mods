"""OpenAI chat structured-format instructions for subscription API fallbacks."""
from __future__ import annotations

import json
from typing import Any


def instruction(response_format: Any) -> str | None:
    """Convey the schema without claiming constrained decoding/output validation.

    Gemini also keeps its native response_format passthrough in pool_llm.
    """
    if response_format is None:
        return None
    if not isinstance(response_format, dict):
        raise ValueError("response_format must be an object")
    kind = response_format.get("type")
    if kind == "text":
        return None
    text = "Return only valid JSON, with no markdown fences or surrounding commentary."
    if kind == "json_object":
        return text + " The response must be a JSON object."
    if kind != "json_schema":
        raise ValueError("response_format.type must be text, json_object or json_schema")
    spec = response_format.get("json_schema")
    if not isinstance(spec, dict) or not isinstance(spec.get("schema"), dict):
        raise ValueError("response_format.json_schema.schema must be an object")
    schema = json.dumps(spec["schema"], sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return text + " The response must conform to this JSON Schema:\n" + schema


def prepare_chat(body: dict) -> dict:
    """Copy only when injecting a constraint; never modify caller conversation."""
    messages = body.get("messages") or []
    if not isinstance(messages, list) or any(not isinstance(m, dict) for m in messages):
        raise ValueError("messages must be a list of objects")
    constraint = instruction(body.get("response_format"))
    if not constraint:
        return body
    return dict(body, messages=[*messages, {"role": "system", "content": constraint}])
