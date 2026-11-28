"""Data-only configuration admitted across Agent, Session, and defaults APIs."""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


class _Options(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class _Retry(_Options):
    max_retries: int = Field(default=2, ge=0, le=20)
    tools: list[str] | None = None
    on_failure: Literal["continue", "error"] = "continue"
    backoff_factor: float = Field(default=2, ge=0, le=10)
    initial_delay: float = Field(default=1, ge=0, le=60)
    max_delay: float = Field(default=60, ge=0, le=300)
    jitter: bool = True


class _Limit(_Options):
    tool_name: str | None = None
    thread_limit: int | None = Field(default=None, ge=1)
    run_limit: int | None = Field(default=None, ge=1)
    exit_behavior: Literal["continue", "error", "end"] = "continue"

    @model_validator(mode="after")
    def require_limit(self) -> _Limit:
        if self.thread_limit is None and self.run_limit is None:
            raise ValueError("A run or thread limit is required")
        return self


class _PII(_Options):
    pii_type: Literal["email", "credit_card", "ip", "mac_address", "url"]
    strategy: Literal["block", "redact", "mask", "hash"] = "redact"
    apply_to_input: bool = True
    apply_to_output: bool = False
    apply_to_tool_results: bool = False


class _Approval(_Options):
    interrupt_on: dict[str, bool]


_OPTIONS: dict[str, type[_Options]] = {
    "tool_retry": _Retry,
    "tool_call_limit": _Limit,
    "pii": _PII,
    "human_in_the_loop": _Approval,
}


def middleware_options(spec: str | dict[str, Any]) -> tuple[str, dict[str, Any]]:
    name = spec if isinstance(spec, str) else spec.get("name")
    if not isinstance(name, str) or name not in _OPTIONS:
        raise ValueError("Unknown declarative middleware")
    options = {} if isinstance(spec, str) else {k: v for k, v in spec.items() if k != "name"}
    parsed = _OPTIONS[name].model_validate(options)
    return name, parsed.model_dump(exclude_unset=True)


def validate_middleware(spec: str | dict[str, Any]) -> str | dict[str, Any]:
    middleware_options(spec)
    return spec


MiddlewareSpec = Annotated[str | dict[str, Any], AfterValidator(validate_middleware)]


def validate_output_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Accept a bounded, self-contained JSON object schema."""
    if schema.get("type") != "object":
        raise ValueError("Structured output requires an object schema")
    if len(json.dumps(schema, ensure_ascii=False).encode()) > 65536:
        raise ValueError("Structured output schema exceeds 64 KiB")
    pending: list[tuple[Any, int]] = [(schema, 1)]
    while pending:
        node, depth = pending.pop()
        if depth > 16:
            raise ValueError("Structured output schema exceeds 16 levels")
        if isinstance(node, dict):
            for field in ("$ref", "$dynamicRef", "$recursiveRef", "$id", "$schema"):
                if field in node:
                    raise ValueError("Schema references and dialect overrides are unsupported")
            pending.extend((child, depth + 1) for child in node.values())
        elif isinstance(node, list):
            pending.extend((child, depth + 1) for child in node)
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        raise ValueError("Invalid structured output schema") from exc
    return schema


def resolve_output_schema(value: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, str):
        from server.app.settings import get_settings

        schema = get_settings().registered_response_formats.get(value)
        if schema is None:
            raise ValueError("Unknown registered output schema")
        return validate_output_schema(schema)
    return validate_output_schema(value)


def validate_output_format(value: str | dict[str, Any]) -> str | dict[str, Any]:
    resolve_output_schema(value)
    return value


OutputFormat = Annotated[str | dict[str, Any], AfterValidator(validate_output_format)]
