"""Deterministic scoring. No model is used to judge another model."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from .tasks import Field, Task

_JSON_TYPES = {"str": "string", "int": "integer", "number": "number", "bool": "boolean"}


def json_schema_for(task: Task) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for f in task.fields:
        if f.type == "list":
            props[f.name] = {"type": "array", "items": {"type": "string"}}
        else:
            props[f.name] = {"type": [_JSON_TYPES[f.type], "null"]}
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


@dataclass(frozen=True)
class Score:
    strict_json: bool  # the whole reply parses as one JSON object
    recoverable_json: bool  # parses after removing a Markdown code fence
    schema_valid: bool  # exact keys, correct types
    field_results: dict[str, bool]

    @property
    def fields_correct(self) -> int:
        return sum(self.field_results.values())

    @property
    def all_correct(self) -> bool:
        return all(self.field_results.values())


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant {value}")


def _parse_object(text: str) -> dict[str, Any] | None:
    try:
        value = json.loads(text, parse_constant=_reject_constant)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _type_ok(value: Any, kind: str) -> bool:
    if kind == "list":
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if value is None:
        return True
    if kind == "str":
        return isinstance(value, str)
    if kind == "bool":
        return isinstance(value, bool)
    if isinstance(value, bool):
        return False
    return isinstance(value, int) if kind == "int" else isinstance(value, (int, float))


def _norm(text: str) -> str:
    return " ".join(text.lower().split()).rstrip(".")


def _value_ok(value: Any, field: Field) -> bool:
    if not _type_ok(value, field.type):
        return False
    expected = field.expected
    if expected is None or value is None:
        return value is expected
    if field.type == "list":
        return sorted(map(_norm, value)) == sorted(map(_norm, expected))
    if field.type == "str":
        return _norm(value) == _norm(expected)
    return value == expected


def score(text: str, task: Task) -> Score:
    """Field accuracy is judged on the recoverable object; a missing key is wrong."""
    stripped = text.strip()
    strict = _parse_object(stripped)
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, re.DOTALL | re.IGNORECASE)
    obj = strict if strict is not None else (_parse_object(fenced.group(1)) if fenced else None)

    names = {f.name for f in task.fields}
    schema_valid = (
        obj is not None
        and set(obj) == names
        and all(_type_ok(obj[f.name], f.type) for f in task.fields)
    )
    results = {
        f.name: obj is not None and f.name in obj and _value_ok(obj[f.name], f)
        for f in task.fields
    }
    return Score(strict is not None, obj is not None, schema_valid, results)
