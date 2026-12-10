"""Strict validation helpers for JSON-derived LLM and prompt payloads."""

from __future__ import annotations

import json
from typing import TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


def validate_json_strict(schema: type[T], value: str | bytes | bytearray) -> T:
    """Validate JSON without allowing Pydantic's Python-style type coercions."""
    return schema.model_validate_json(value, strict=True)


def validate_json_value_strict(schema: type[T], value: object) -> T:
    """Validate an already decoded JSON value with JSON strict-mode semantics."""
    if isinstance(value, BaseModel):
        serialized = value.model_dump_json()
    else:
        serialized = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    return validate_json_strict(schema, serialized)
