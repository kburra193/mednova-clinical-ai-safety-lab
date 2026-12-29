"""Validate resources against FHIR R4 4.0.1: the official JSON schema plus explicit rules.

The schema does not express most required elements, several required code lists, base64 content
or FHIRPath invariants. The rules below add the subset this project relies on. This is not the
official HL7 validator, and passing it does not show full conformance.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft6Validator

SCHEMA_ID = "http://hl7.org/fhir/json-schema/4.0"
DEFAULT_SCHEMA = Path(__file__).resolve().parents[3] / "data" / "fhir-r4" / "fhir.schema.json"

REQUIRED = {
    "Encounter": ("status", "class"),
    "Observation": ("status", "code"),
    "MedicationRequest": ("status", "intent", "subject"),
    "Condition": ("subject",),
    "DocumentReference": ("status", "content"),
    "Bundle": ("type",),
    "OperationOutcome": ("issue",),
}
# (resource type, choice prefix) -> (minimum, maximum) number of typed variants present
CHOICES = {
    ("Observation", "value"): (0, 1),
    ("Observation", "effective"): (0, 1),
    ("MedicationRequest", "medication"): (1, 1),
    ("Condition", "onset"): (0, 1),
    ("Condition", "abatement"): (0, 1),
}
# Required bindings that the JSON schema leaves as free-form codes
CODES = {
    ("Encounter", "status"): {"planned", "arrived", "triaged", "in-progress", "onleave", "finished",
                              "cancelled", "entered-in-error", "unknown"},
    ("MedicationRequest", "status"): {"active", "on-hold", "cancelled", "completed", "entered-in-error",
                                      "stopped", "draft", "unknown"},
    ("MedicationRequest", "intent"): {"proposal", "plan", "order", "original-order", "reflex-order",
                                      "filler-order", "instance-order", "option"},
    ("DocumentReference", "status"): {"current", "superseded", "entered-in-error"},
}
_DATETIME = re.compile(r"^\d{4}-\d\d-\d\dT")
_ZONE = re.compile(r"(Z|[+-]\d\d:\d\d)$")


class ResourceInvalid(ValueError):
    def __init__(self, resource: dict, errors: list[str]) -> None:
        super().__init__(f"{resource.get('resourceType')}/{resource.get('id')}: " + "; ".join(errors))
        self.errors = errors


@lru_cache(maxsize=1)
def _definitions() -> dict[str, Any]:
    path = Path(os.environ.get("MEDNOVA_FHIR_SCHEMA", DEFAULT_SCHEMA))
    if not path.is_file():
        raise FileNotFoundError(f"FHIR R4 schema not found at {path}; run scripts/fetch_fhir_schema.py")
    schema = json.loads(path.read_text(encoding="utf-8"))
    if schema.get("id") != SCHEMA_ID:
        raise ValueError(f"{path} is not the FHIR R4 4.0 schema (id={schema.get('id')!r})")
    return schema["definitions"]


@lru_cache(maxsize=None)
def _validator(resource_type: str) -> Draft6Validator:
    return Draft6Validator({"$ref": f"#/definitions/{resource_type}", "definitions": _definitions()})


def schema_errors(resource: dict) -> list[str]:
    kind = resource.get("resourceType")
    if not isinstance(kind, str) or kind not in _definitions():
        return [f"unknown resourceType {kind!r}"]
    return [
        f"schema: {'/'.join(map(str, e.absolute_path)) or '<root>'}: {e.message[:200]}"
        for e in _validator(kind).iter_errors(resource)
    ]


def _strings(node: Any):
    if isinstance(node, dict):
        for value in node.values():
            yield from _strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from _strings(value)
    elif isinstance(node, str):
        yield node


def _codes(concept: dict | None) -> set[str]:
    return {c.get("code") for c in (concept or {}).get("coding", [])}


def rule_errors(resource: dict) -> list[str]:
    kind = resource.get("resourceType")
    errors = [f"rule: {name} is required" for name in REQUIRED.get(kind, ()) if not resource.get(name)]

    for (rtype, prefix), (low, high) in CHOICES.items():
        if kind == rtype:
            found = [k for k in resource if k.startswith(prefix) and k[len(prefix):][:1].isupper()]
            if not low <= len(found) <= high:
                errors.append(f"rule: {prefix}[x] must appear {low}..{high} times, found {len(found)}")

    for (rtype, name), allowed in CODES.items():
        if kind == rtype and name in resource and resource[name] not in allowed:
            errors.append(f"rule: {name}={resource[name]!r} is not in the required value set")

    if kind == "Observation":  # obs-6
        if "dataAbsentReason" in resource and any(k.startswith("value") for k in resource):
            errors.append("rule obs-6: dataAbsentReason is only allowed without a value")

    if kind == "Condition":
        clinical = _codes(resource.get("clinicalStatus"))
        abated = any(k.startswith("abatement") for k in resource)
        if abated and not clinical & {"inactive", "remission", "resolved"}:
            errors.append("rule con-4: an abated condition must be inactive, remission or resolved")
        if "entered-in-error" in _codes(resource.get("verificationStatus")) and clinical:
            errors.append("rule con-5: entered-in-error must not have a clinicalStatus")

    period = resource.get("period") or {}
    if period.get("start") and period.get("end") and period["start"] > period["end"]:
        errors.append("rule per-1: period.start is after period.end")

    if any(_DATETIME.match(s) and len(s) <= 35 and not _ZONE.search(s) for s in _strings(resource)):
        errors.append("rule: a dateTime with a time needs a timezone")

    if kind == "DocumentReference":
        for content in resource.get("content", []):
            data = content.get("attachment", {}).get("data")
            if data is not None:
                try:
                    base64.b64decode(data, validate=True)
                except (binascii.Error, ValueError):
                    errors.append("rule: attachment.data is not valid base64")
    return errors


def validate(resource: dict) -> list[str]:
    return schema_errors(resource) + rule_errors(resource)


def check(resource: dict) -> None:
    errors = validate(resource)
    if errors:
        raise ResourceInvalid(resource, errors)
