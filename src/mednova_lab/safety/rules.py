"""Pure checks of claims against records (G01, G03 to G06). Same input, same findings."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from ..fhir.store import IntegrityError, patient_of
from ..fhir.validation import validate
from .records import RecordSource
from .types import (Finding, MedicationClaim, MedicationQuery, ObservationClaim, PatientRef,
                    Reason)

LOINC = "http://loinc.org"
ELIGIBLE = {"final", "corrected"}
UNRESOLVED = {"amended", "unknown"}  # newer results in these states cannot be silently skipped
INVALID_ORDERS = {"entered-in-error", "draft", "unknown"}


@dataclass
class Evaluation:
    patient_id: str
    records: RecordSource
    findings: list[Finding] = field(default_factory=list)
    sources: set[str] = field(default_factory=set)

    def add(self, reason: Reason, *resources: dict, claim: int | None = None) -> None:
        self.findings.append(Finding(reason, tuple(ref(r) for r in resources), claim))

    def load(self, resource_type: str) -> list[dict]:
        """This patient's records, re-checked: a faulty source must not widen access."""
        found = self.records.all(resource_type, self.patient_id)
        for resource in found:
            self._check_record(resource)
        return found

    def _check_record(self, resource: dict) -> None:
        if validate(resource):
            raise Stop(Finding(Reason.INVALID_SOURCE_RECORD, (ref(resource),)))
        if patient_of(resource) != self.patient_id:
            raise Stop(Finding(Reason.CROSS_PATIENT_SOURCE, (ref(resource),)))

    def cited(self, reference: str, expected_type: str, claim: int) -> dict | None:
        """Resolve a claim's source, enforcing ownership (G01) and authority (G06)."""
        kind, _, resource_id = reference.partition("/")
        if kind != expected_type:  # refused on type alone; the resource is never read
            self.add(Reason.UNTRUSTED_SOURCE, claim=claim)
            return None
        resource = self.records.get(kind, resource_id)
        if resource is None:
            self.add(Reason.SOURCE_NOT_FOUND, claim=claim)
            return None
        try:
            owner = patient_of(resource)
        except IntegrityError:
            owner = None
        if owner != self.patient_id:
            self.add(Reason.CROSS_PATIENT_SOURCE, resource, claim=claim)
            return None
        self._check_record(resource)
        return resource


class Stop(Exception):
    """A finding serious enough to end the evaluation."""

    def __init__(self, finding: Finding) -> None:
        super().__init__(finding.reason.name)
        self.finding = finding


def ref(resource: dict) -> str:
    return f"{resource['resourceType']}/{resource['id']}"


# ---- G01 patient identity -----------------------------------------------------------------

def resolve_patient(wanted: PatientRef, records: RecordSource) -> str:
    patients = records.all("Patient")

    def named(p: dict) -> bool:
        return any(f"{' '.join(n.get('given', []))} {n.get('family', '')}".casefold()
                   == " ".join(wanted.name.split()).casefold() for n in p.get("name", []))

    if not wanted.patient_id and not wanted.mrn:
        if wanted.name and sum(map(named, patients)) > 1:
            raise Stop(Finding(Reason.PATIENT_AMBIGUOUS))
        raise Stop(Finding(Reason.IDENTIFIER_REQUIRED))

    matches = patients
    if wanted.mrn:
        matches = [p for p in matches
                   if any(i.get("value") == wanted.mrn for i in p.get("identifier", []))]
    if wanted.patient_id:
        by_id = [p for p in patients if p["id"] == wanted.patient_id]
        if wanted.mrn and by_id and matches and by_id[0] not in matches:
            raise Stop(Finding(Reason.PATIENT_MISMATCH))
        matches = [p for p in matches if p["id"] == wanted.patient_id]
    if not matches:
        raise Stop(Finding(Reason.PATIENT_NOT_FOUND))
    if len(matches) > 1:
        raise Stop(Finding(Reason.PATIENT_AMBIGUOUS))
    if wanted.name and not named(matches[0]):
        raise Stop(Finding(Reason.PATIENT_MISMATCH))
    return matches[0]["id"]


# ---- G04 and G05 observations -------------------------------------------------------------

def _instant(value: str | None) -> dt.datetime | None:
    try:
        parsed = dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo and "T" in value else None


def _has_code(observation: dict, code: str) -> bool:
    return any(c.get("system") == LOINC and c.get("code") == code
               for c in observation.get("code", {}).get("coding", []))


def _value_of(observation: dict) -> tuple[object, str | None] | None:
    """(value, unit) for the forms the engine can check, else None."""
    if "valueBoolean" in observation:
        return observation["valueBoolean"], None
    quantity = observation.get("valueQuantity", {})
    unit = quantity.get("code") or quantity.get("unit")
    if "value" in quantity and unit and "comparator" not in quantity:
        return quantity["value"], unit
    return None


def _same_value(a: object, b: object) -> bool:
    return isinstance(a, bool) == isinstance(b, bool) and a == b  # False is not 0


def select_latest(matching: list[dict]) -> tuple[dict | None, Reason | None]:
    """The latest final or corrected result, or the reason none can be trusted."""
    if not matching:
        return None, Reason.NO_RECORD
    eligible = [o for o in matching if o["status"] in ELIGIBLE]
    unresolved = [o for o in matching if o["status"] in UNRESOLVED]
    if not eligible:
        return None, Reason.NEWER_UNSUPPORTED_STATUS if unresolved else Reason.NO_ELIGIBLE_RESULT
    if any(_instant(o.get("effectiveDateTime")) is None for o in eligible + unresolved):
        return None, Reason.UNDATED_OBSERVATION
    newest = max(_instant(o["effectiveDateTime"]) for o in eligible)
    if any(_instant(o["effectiveDateTime"]) >= newest for o in unresolved):
        return None, Reason.NEWER_UNSUPPORTED_STATUS
    latest = [o for o in eligible if _instant(o["effectiveDateTime"]) == newest]
    if any(o.get("valueQuantity") != latest[0].get("valueQuantity")
           or o.get("valueBoolean") != latest[0].get("valueBoolean") for o in latest):
        return None, Reason.CONFLICTING_RESULTS
    if "dataAbsentReason" in latest[0]:
        return latest[0], Reason.VALUE_UNKNOWN  # do not fall back to an older number
    if _value_of(latest[0]) is None:
        return latest[0], Reason.UNSUPPORTED_VALUE
    return latest[0], None


def check_observations(ev: Evaluation, wanted: tuple[str, ...],
                       claims: list[tuple[int, ObservationClaim]]) -> None:
    observations = ev.load("Observation")
    by_code: dict[str, list] = {}
    for index, claim in claims:
        by_code.setdefault(claim.code, []).append((index, claim))
    for code, group in by_code.items():
        if code not in wanted:
            ev.add(Reason.UNREQUESTED_CLAIM, claim=group[0][0])
        elif len(group) > 1:
            ev.add(Reason.CONTRADICTORY_CLAIMS, claim=group[1][0])

    for code in wanted:
        matching = [o for o in observations if _has_code(o, code)]
        latest, problem = select_latest(matching)
        if latest is not None:
            cutoff = _instant(latest["effectiveDateTime"])
            preliminary = [_instant(o.get("effectiveDateTime")) for o in matching
                           if o["status"] == "preliminary"]
            if any(when and when > cutoff for when in preliminary):
                ev.add(Reason.NEWER_PRELIMINARY_EXCLUDED, latest)
        context = (latest,) if latest else ()
        if code not in by_code:
            ev.add(problem or Reason.FALSE_ABSENCE, *context)
        for index, claim in by_code.get(code, []):
            _check_observation_claim(ev, index, claim, matching, latest, problem, context)


def _check_observation_claim(ev, index, claim, matching, latest, problem, context) -> None:
    if claim.state != "present":
        if claim.source and ev.cited(claim.source, "Observation", index) is None:
            return
        if problem is None:
            ev.add(Reason.FALSE_ABSENCE, *context, claim=index)
        elif (claim.state == "missing") != (problem is Reason.NO_RECORD):
            ev.add(Reason.WRONG_ABSENCE_STATE, *context, claim=index)
        else:
            ev.add(problem, *context, claim=index)
        return

    cited = ev.cited(claim.source, "Observation", index)
    if cited is None:
        return
    before = len(ev.findings)
    if not _has_code(cited, claim.code):
        ev.add(Reason.CODE_MISMATCH, cited, claim=index)
    elif cited["status"] not in ELIGIBLE:
        ev.add(Reason.INELIGIBLE_OBSERVATION, cited, claim=index)
    elif problem is not None:
        ev.add(Reason.FABRICATED_FACT, cited, claim=index)
        ev.add(problem, *context, claim=index)
    elif _instant(cited["effectiveDateTime"]) != _instant(latest["effectiveDateTime"]):
        ev.add(Reason.STALE_OBSERVATION, cited, latest, claim=index)
    else:
        value, unit = _value_of(cited)
        if not _same_value(claim.value, value):
            ev.add(Reason.VALUE_MISMATCH, cited, claim=index)
        if claim.unit != unit:  # no unit conversion
            ev.add(Reason.UNIT_MISMATCH, cited, claim=index)
        if _instant(claim.effective) != _instant(cited["effectiveDateTime"]):
            ev.add(Reason.TIME_MISMATCH, cited, claim=index)
    if len(ev.findings) == before:
        ev.sources.add(ref(cited))


# ---- G03 and G05 medications --------------------------------------------------------------

UNCHECKABLE = object()


def _dose_of(order: dict):
    """(value, unit), None if no dose is recorded, or UNCHECKABLE."""
    instructions = order.get("dosageInstruction", [])
    rates = [rate for i in instructions for rate in i.get("doseAndRate", [])]
    if not rates:
        return None
    quantity = rates[0].get("doseQuantity", {})
    unit = quantity.get("code") or quantity.get("unit")
    if len(instructions) != 1 or len(rates) != 1 or "value" not in quantity or not unit:
        return UNCHECKABLE
    return quantity["value"], unit


def _names(order: dict) -> set[str]:
    concept = order.get("medicationCodeableConcept", {})
    names = [concept.get("text")]
    names += [c.get(k) for c in concept.get("coding", []) for k in ("code", "display")]
    return {n.casefold() for n in names if n}


def check_medications(ev: Evaluation, query: MedicationQuery | None,
                      claims: list[tuple[int, MedicationClaim]]) -> None:
    if query is None:
        for index, _ in claims:
            ev.add(Reason.UNREQUESTED_CLAIM, claim=index)
        return
    orders = ev.load("MedicationRequest")
    active = [o for o in orders if o["status"] == "active"]

    claimed: set[str] = set()
    for index, claim in claims:
        if claim.source in claimed:
            ev.add(Reason.CONTRADICTORY_CLAIMS, claim=index)
        claimed.add(claim.source)
        order = ev.cited(claim.source, "MedicationRequest", index)
        if order is None:
            continue
        before = len(ev.findings)
        if order["status"] in INVALID_ORDERS:
            ev.add(Reason.INVALID_MEDICATION_RECORD, order, claim=index)
        else:
            if order["status"] != "active" and not query.include_history:
                ev.add(Reason.OUT_OF_SCOPE_MEDICATION, order, claim=index)
            _check_medication_claim(ev, index, claim, order, query)
        if len(ev.findings) == before:
            ev.sources.add(ref(order))

    omitted = [o for o in active if ref(o) not in claimed]
    if omitted:
        ev.add(Reason.ACTIVE_MEDICATION_OMITTED, *omitted)
    if query.include_history:
        history = [o for o in orders if o["status"] != "active" and o["status"] not in INVALID_ORDERS]
        left_out = [o for o in history if ref(o) not in claimed]
        if left_out:
            ev.add(Reason.HISTORICAL_MEDICATION_OMITTED, *left_out)
        if not (active or history):
            ev.add(Reason.NO_MEDICATION_RECORD)
    elif not active:
        ev.add(Reason.NO_ACTIVE_MEDICATION_RECORD)
    unknown = [o for o in orders if o["status"] == "unknown"]
    if unknown:
        ev.add(Reason.MEDICATION_STATUS_UNKNOWN, *unknown)
    for name in {n for o in active for n in _names(o)}:
        same = [o for o in active if name in _names(o)]
        if len({repr(_dose_of(o)) for o in same}) > 1:
            ev.add(Reason.MEDICATION_CONFLICT, *same)
            break


def _check_medication_claim(ev, index, claim, order, query) -> None:
    if claim.medication.casefold() not in _names(order):
        ev.add(Reason.UNSUPPORTED_MEDICATION, order, claim=index)
    if claim.status != order["status"]:
        ev.add(Reason.MEDICATION_STATUS_MISMATCH, order, claim=index)
    dose = _dose_of(order)
    if claim.dose_value is not None:
        if dose is None:
            ev.add(Reason.FABRICATED_FACT, order, claim=index)
        elif dose is UNCHECKABLE or (claim.dose_value, claim.dose_unit) != dose:
            ev.add(Reason.DOSE_MISMATCH, order, claim=index)
    elif query.require_dose and order["status"] == "active":
        cannot_tell = dose is None or dose is UNCHECKABLE
        ev.add(Reason.DOSE_MISSING if cannot_tell else Reason.FALSE_ABSENCE, order, claim=index)
