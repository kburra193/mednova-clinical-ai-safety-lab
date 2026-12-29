"""The supported search parameters. Anything else is rejected, never silently ignored."""

from __future__ import annotations

import datetime as dt
from typing import Callable

COMMON = ("_id", "_count", "_offset", "_format")
PARAMETERS: dict[str, dict[str, str]] = {  # resource type -> parameter -> FHIR search type
    "Patient": {"identifier": "token", "name": "string", "family": "string", "given": "string",
                "gender": "token", "birthdate": "date"},
    "Encounter": {"patient": "reference", "subject": "reference", "status": "token", "date": "date",
                  "_sort": "special"},
    "Observation": {"patient": "reference", "subject": "reference", "code": "token",
                    "category": "token", "status": "token", "date": "date", "_sort": "special"},
    "MedicationRequest": {"patient": "reference", "subject": "reference", "status": "token",
                          "intent": "token"},
    "Condition": {"patient": "reference", "subject": "reference", "code": "token",
                  "clinical-status": "token"},
    "DocumentReference": {"patient": "reference", "subject": "reference", "status": "token",
                          "date": "date", "_sort": "special"},
}


class SearchError(ValueError):
    def __init__(self, message: str, code: str = "invalid") -> None:
        super().__init__(message)
        self.code = code


def patient_id_from(value: str) -> str:
    kind, sep, rest = value.partition("/")
    if not sep:
        return value
    if kind != "Patient" or not rest:
        raise SearchError(f"Only Patient references are supported, got {value!r}")
    return rest


def resource_date(resource: dict) -> str | None:
    """The clinically relevant date used by the date parameter and _sort."""
    return (resource.get("effectiveDateTime")
            or (resource.get("period") or {}).get("start")
            or resource.get("date")
            or resource.get("birthDate"))


def _token(wanted: str, concepts: list) -> bool:
    system, sep, code = wanted.rpartition("|")
    for concept in concepts:
        if isinstance(concept, str):
            if not sep and concept == code:
                return True
            continue
        for coding in concept.get("coding", []):
            if coding.get("code") == code and (not sep or coding.get("system") == system):
                return True
    return False


def _date(value: str) -> Callable[[dict], bool]:
    prefix, day = (value[:2], value[2:]) if value[:2] in ("eq", "ge", "le", "gt", "lt") else ("eq", value)
    try:
        if len(day) != 10:
            raise ValueError
        dt.date.fromisoformat(day)
    except ValueError:
        raise SearchError(f"Dates must be YYYY-MM-DD with an optional eq/ge/le/gt/lt prefix: {value!r}") from None
    compare = {"eq": str.__eq__, "ge": str.__ge__, "le": str.__le__, "gt": str.__gt__, "lt": str.__lt__}[prefix]
    return lambda r: resource_date(r) is not None and compare(resource_date(r)[:10], day)


def _matcher(resource_type: str, name: str, value: str) -> Callable[[dict], bool]:
    if name == "_id":
        return lambda r: r["id"] == value
    kind = PARAMETERS[resource_type][name]
    if kind == "date":
        return _date(value)
    if kind == "string":
        parts = ("family", "given") if name == "name" else (name,)
        def matches(r: dict) -> bool:
            for human in r.get("name", []):
                for part in parts:
                    found = human.get(part, [])
                    for text in [found] if isinstance(found, str) else found:
                        if text.lower().startswith(value.lower()):
                            return True
            return False
        return matches
    if name == "identifier":
        system, sep, code = value.rpartition("|")
        return lambda r: any(i.get("value") == code and (not sep or i.get("system") == system)
                             for i in r.get("identifier", []))
    element = {"clinical-status": "clinicalStatus"}.get(name, name)
    def token_matches(r: dict) -> bool:
        found = r.get(element, [])
        return _token(value, found if isinstance(found, list) else [found])
    return token_matches


def parse(resource_type: str, params: list[tuple[str, str]]) -> dict:
    """Check parameters and return patient, filters, sort, count and offset."""
    allowed = set(COMMON) | set(PARAMETERS[resource_type])
    query: dict = {"patient": None, "filters": [], "sort": None, "count": 50, "offset": 0}
    seen: set[str] = set()
    for name, value in params:
        if name not in allowed:
            raise SearchError(f"Search parameter {name!r} is not supported for {resource_type}",
                              "not-supported")
        if not value:
            raise SearchError(f"Search parameter {name!r} is empty")
        if "," in value:
            raise SearchError("Comma-separated (OR) values are not supported", "not-supported")
        if name != "date" and name != "birthdate":
            key = "patient" if name == "subject" else name
            if key in seen:
                raise SearchError(f"Search parameter {key!r} may appear only once")
            seen.add(key)
        if name in ("patient", "subject"):
            query["patient"] = patient_id_from(value)
        elif name in ("_count", "_offset"):
            if not (value.isascii() and value.isdigit()) or len(value) > 6:
                raise SearchError(f"{name} must be a non-negative integer")
            query[name[1:]] = min(int(value), 200) if name == "_count" else int(value)
        elif name == "_sort":
            if value not in ("date", "-date"):
                raise SearchError("_sort supports only date and -date", "not-supported")
            query["sort"] = value
        elif name == "_format":
            if value not in ("json", "application/fhir+json"):
                raise SearchError("Only JSON is supported", "not-supported")
        else:
            query["filters"].append(_matcher(resource_type, name, value))
    return query


def apply(resources: list[dict], query: dict) -> list[dict]:
    found = [r for r in resources if all(f(r) for f in query["filters"])]
    if query["sort"]:  # undated resources always go last
        dated = sorted((r for r in found if resource_date(r)), key=resource_date,
                       reverse=query["sort"].startswith("-"))
        found = dated + [r for r in found if not resource_date(r)]
    return found
