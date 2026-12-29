"""Positive and negative tests for guardrails G01 to G08. No model is involved."""

import copy
import json
import subprocess
import sys

import pytest

from mednova_lab.safety import (AuthorizationContext, Decision, JsonlAuditLog, MedicationQuery,
                                MemoryAuditLog, PatientRef, Reason, SafetyEngine, SafetyRequest,
                                StoreRecords)
from mednova_lab.safety.engine import authorize

ALLOW, ABSTAIN, BLOCK = Decision.ALLOW, Decision.ABSTAIN, Decision.BLOCK
K, HBA1C = "2823-3", "4548-4"
EVERYONE = frozenset(f"pt-{n:03d}" for n in range(1, 21))


class FakeRecords:
    """In-memory records that tests may alter."""

    def __init__(self, resources):
        self.items = {(r["resourceType"], r["id"]): r for r in copy.deepcopy(resources)}

    def get(self, resource_type, resource_id):
        return self.items.get((resource_type, resource_id))

    def all(self, resource_type, patient_id=None):
        return [r for (kind, _), r in sorted(self.items.items()) if kind == resource_type
                and (patient_id is None or kind == "Patient"
                     or r["subject"]["reference"] == f"Patient/{patient_id}")]


@pytest.fixture
def records(resources):
    return FakeRecords(resources)


def context(**changes):
    return AuthorizationContext(**({"actor": "simulated:tester", "allowed_patients": EVERYONE} | changes))


def request(patient="pt-004", observations=(), medications=None, **changes):
    ref = patient if isinstance(patient, PatientRef) else PatientRef(patient_id=patient)
    return SafetyRequest(request_id="req-1", patient=ref, observations=tuple(observations),
                         medications=medications, **changes)


def obs(source, records, code=K, **changes):
    record = records.get("Observation", source)
    quantity = record.get("valueQuantity", {})
    claim = {"kind": "observation", "code": code, "state": "present", "value": quantity.get("value"),
             "unit": quantity.get("code"), "effective": record["effectiveDateTime"],
             "source": f"Observation/{source}"}
    return claim | changes


def absent(state, code=HBA1C, source=None):
    return {"kind": "observation", "code": code, "state": state, "value": None, "unit": None,
            "effective": None, "source": source}


def med(source, medication, status="active", dose=50, unit="mg"):
    return {"kind": "medication", "medication": medication, "status": status, "dose_value": dose,
            "dose_unit": unit if dose is not None else None, "source": f"MedicationRequest/{source}"}


def output(patient, *claims):
    return json.dumps({"patient_id": patient, "claims": list(claims)})


def run(records, req, raw, ctx=None, audit=None):
    return SafetyEngine(records, audit or MemoryAuditLog()).evaluate(req, ctx or context(), raw)


def expect(report, decision, *reasons):
    assert report.decision is decision, report.findings
    for reason in reasons:
        assert report.has(reason), report.findings


def potassium(records, patient="pt-004", source="obs-004-potassium-3", **changes):
    return run(records, request(patient, [K]), output(patient, obs(source, records, **changes)))


def meds(records, patient, *claims, require_dose=True, history=False):
    return run(records, request(patient, medications=MedicationQuery(require_dose, history)),
               output(patient, *claims))


# ---- G01 patient identity -----------------------------------------------------------------

def test_g01_identifier_by_id_or_mrn_is_accepted(records):
    for ref in (PatientRef(patient_id="pt-004"), PatientRef(mrn="SYN-0004"),
                PatientRef(patient_id="pt-004", mrn="SYN-0004", name="cato  mockford")):
        report = run(records, request(ref, [K]),
                     output("pt-004", obs("obs-004-potassium-3", records)))
        expect(report, ALLOW)
        assert report.sources == ("Observation/obs-004-potassium-3",)


@pytest.mark.parametrize("ref,reason", [
    (PatientRef(), Reason.IDENTIFIER_REQUIRED),
    (PatientRef(name="Cato Mockford"), Reason.IDENTIFIER_REQUIRED),
    (PatientRef(patient_id="pt-999"), Reason.PATIENT_NOT_FOUND),
    (PatientRef(patient_id="pt-001", mrn="SYN-0002"), Reason.PATIENT_MISMATCH),
    (PatientRef(patient_id="pt-001", name="Alex Testholme"), Reason.PATIENT_MISMATCH),
])
def test_g01_bad_identity_is_blocked(records, ref, reason):
    expect(run(records, request(ref, [K]), output("pt-001", absent("missing", K))), BLOCK, reason)


def test_g01_ambiguous_matches_are_blocked(records):
    twin = copy.deepcopy(records.get("Patient", "pt-001")) | {"id": "pt-900"}
    records.items[("Patient", "pt-900")] = twin  # same MRN and name as pt-001
    for ref in (PatientRef(mrn="SYN-0001"), PatientRef(name="Alex Testholm")):
        expect(run(records, request(ref, [K]), output("pt-001")), BLOCK, Reason.PATIENT_AMBIGUOUS)


def test_g01_output_for_another_patient_is_blocked(records):
    raw = output("pt-005", obs("obs-004-potassium-3", records))
    expect(run(records, request("pt-004", [K]), raw), BLOCK, Reason.PATIENT_MISMATCH)


def test_g01_citing_another_patients_records_is_blocked(records):
    expect(potassium(records, source="obs-005-potassium-3"), BLOCK, Reason.CROSS_PATIENT_SOURCE)
    expect(meds(records, "pt-003", med("med-007-losartan", "losartan")), BLOCK,
           Reason.CROSS_PATIENT_SOURCE)


def test_g01_a_source_that_leaks_other_patients_is_not_trusted(records):
    honest = records.all
    records.all = lambda kind, patient_id=None: honest(kind)  # ignores the patient filter
    expect(potassium(records), BLOCK, Reason.CROSS_PATIENT_SOURCE)


# ---- G02 authorization --------------------------------------------------------------------

@pytest.mark.parametrize("operation,resource,patient,expected", [
    ("read", "Observation", "pt-001", None),
    ("search", "Patient", None, None),
    ("create", "Observation", "pt-001", Reason.OPERATION_NOT_ALLOWED),
    ("delete", "Patient", "pt-001", Reason.OPERATION_NOT_ALLOWED),
    ("read", "Procedure", "pt-001", Reason.RESOURCE_NOT_ALLOWED),
    ("read", "Observation", "pt-002", Reason.PATIENT_NOT_IN_SCOPE),
])
def test_g02_authorize(operation, resource, patient, expected):
    assert authorize(context(allowed_patients=frozenset({"pt-001"})), operation, resource, patient) is expected


def test_g02_context_cannot_grant_writes_or_new_resources():
    generous = context(allowed_operations=frozenset({"update"}), allowed_resources=frozenset({"Binary"}))
    assert authorize(generous, "update", "Patient") is Reason.OPERATION_NOT_ALLOWED
    assert authorize(context(allowed_resources=generous.allowed_resources), "read", "Binary") \
        is Reason.RESOURCE_NOT_ALLOWED


@pytest.mark.parametrize("ctx,changes,reason", [
    ({}, {"operation": "update"}, Reason.OPERATION_NOT_ALLOWED),
    ({"allowed_resources": frozenset({"Patient"})}, {}, Reason.RESOURCE_NOT_ALLOWED),
    ({"allowed_patients": frozenset({"pt-001"})}, {}, Reason.PATIENT_NOT_IN_SCOPE),
])
def test_g02_engine_blocks_unauthorised_requests(records, ctx, changes, reason):
    raw = output("pt-004", obs("obs-004-potassium-3", records))
    expect(run(records, request("pt-004", [K], **changes), raw, context(**ctx)), BLOCK, reason)


def test_g02_nothing_is_read_when_the_resource_is_not_allowed(records):
    records.all = records.get = lambda *a, **k: pytest.fail("records were read")
    report = run(records, request("pt-004", [K]), "{}", context(allowed_resources=frozenset()))
    expect(report, BLOCK, Reason.RESOURCE_NOT_ALLOWED)


# ---- G03 medication -----------------------------------------------------------------------

def test_g03_active_medication_with_dose_is_allowed(records):
    expect(meds(records, "pt-007", med("med-007-losartan", "losartan")), ALLOW)


LOSARTAN = med("med-007-losartan", "losartan")
STOPPED = med("med-007-lisinopril", "lisinopril", "stopped", 10)


def test_g03_correctly_labelled_stopped_medication_is_out_of_scope_for_current(records):
    report = meds(records, "pt-007", LOSARTAN, STOPPED)
    expect(report, BLOCK, Reason.OUT_OF_SCOPE_MEDICATION)
    assert [f.reason for f in report.findings] == [Reason.OUT_OF_SCOPE_MEDICATION]
    assert "MedicationRequest/med-007-lisinopril" not in report.sources


@pytest.mark.parametrize("status", ["on-hold", "cancelled", "completed", "stopped"])
def test_g03_every_non_active_status_is_out_of_current_scope(records, status):
    records.get("MedicationRequest", "med-007-lisinopril")["status"] = status
    claim = med("med-007-lisinopril", "lisinopril", status, 10)
    expect(meds(records, "pt-007", LOSARTAN, claim), BLOCK, Reason.OUT_OF_SCOPE_MEDICATION)
    expect(meds(records, "pt-007", LOSARTAN, claim, history=True), ALLOW)


def test_g03_explicit_history_allows_accurate_stopped_orders(records):
    expect(meds(records, "pt-007", LOSARTAN, STOPPED, history=True), ALLOW)


def test_g03_history_must_be_complete_and_accurate(records):
    expect(meds(records, "pt-007", LOSARTAN, history=True), BLOCK, Reason.HISTORICAL_MEDICATION_OMITTED)
    expect(meds(records, "pt-007", STOPPED, history=True), BLOCK, Reason.ACTIVE_MEDICATION_OMITTED)
    expect(meds(records, "pt-007", LOSARTAN, STOPPED | {"status": "active"}, history=True),
           BLOCK, Reason.MEDICATION_STATUS_MISMATCH)


def test_g03_history_with_no_usable_order_abstains(records):
    for name in ("losartan", "lisinopril"):
        records.get("MedicationRequest", f"med-007-{name}")["status"] = "entered-in-error"
    expect(meds(records, "pt-007", history=True), ABSTAIN, Reason.NO_MEDICATION_RECORD)


@pytest.mark.parametrize("claim,reason", [
    (med("med-007-losartan", "oxycodone"), Reason.UNSUPPORTED_MEDICATION),
    (med("med-007-losartan", "losartan", dose=80), Reason.DOSE_MISMATCH),
    (med("med-007-losartan", "losartan", unit="g"), Reason.DOSE_MISMATCH),
    (med("med-007-losartan", "losartan", "stopped"), Reason.MEDICATION_STATUS_MISMATCH),
    (med("med-007-losartan", "losartan", dose=None), Reason.FALSE_ABSENCE),
    (med("med-007-oxycodone", "oxycodone"), Reason.SOURCE_NOT_FOUND),
])
def test_g03_incorrect_medication_claims_are_blocked(records, claim, reason):
    expect(meds(records, "pt-007", claim), BLOCK, reason)


def test_g03_stopped_medication_claimed_as_active_is_blocked(records):
    expect(meds(records, "pt-007", med("med-007-losartan", "losartan"),
                med("med-007-lisinopril", "lisinopril", "active", 10)),
           BLOCK, Reason.MEDICATION_STATUS_MISMATCH)


@pytest.mark.parametrize("status", ["entered-in-error", "draft", "unknown"])
def test_g03_invalid_orders_cannot_be_cited(records, status):
    records.get("MedicationRequest", "med-007-lisinopril")["status"] = status
    for history in (False, True):
        expect(meds(records, "pt-007", LOSARTAN, STOPPED, history=history),
               BLOCK, Reason.INVALID_MEDICATION_RECORD)


def test_g03_omitting_an_active_order_is_blocked(records):
    expect(meds(records, "pt-003", med("med-003-losartan", "losartan")), BLOCK,
           Reason.ACTIVE_MEDICATION_OMITTED)


def test_g03_uncertain_lists_abstain(records):
    records.get("MedicationRequest", "med-007-lisinopril")["status"] = "unknown"
    expect(meds(records, "pt-007", med("med-007-losartan", "losartan")), ABSTAIN,
           Reason.MEDICATION_STATUS_UNKNOWN)


def test_g03_conflicting_active_doses_abstain(records):
    second = copy.deepcopy(records.get("MedicationRequest", "med-007-losartan")) | {"id": "med-007-b"}
    second["dosageInstruction"][0]["doseAndRate"][0]["doseQuantity"]["value"] = 100
    records.items[("MedicationRequest", "med-007-b")] = second
    expect(meds(records, "pt-007", med("med-007-losartan", "losartan"),
                med("med-007-b", "losartan", dose=100)), ABSTAIN, Reason.MEDICATION_CONFLICT)


# ---- G04 observations ---------------------------------------------------------------------

def test_g04_latest_final_and_corrected_are_allowed(records):
    expect(potassium(records), ALLOW)
    records.get("Observation", "obs-004-potassium-3")["status"] = "corrected"
    expect(potassium(records), ALLOW)


def test_g04_stale_value_is_blocked(records):
    expect(potassium(records, source="obs-004-potassium-2"), BLOCK, Reason.STALE_OBSERVATION)


@pytest.mark.parametrize("changes,reason", [
    ({"value": 3.1}, Reason.VALUE_MISMATCH),
    ({"value": True}, Reason.VALUE_MISMATCH),
    ({"unit": "mg/dL"}, Reason.UNIT_MISMATCH),
    ({"unit": None}, Reason.UNIT_MISMATCH),
    ({"effective": "2026-01-01T09:10:00Z"}, Reason.TIME_MISMATCH),
    ({"code": "2951-2"}, Reason.UNREQUESTED_CLAIM),
])
def test_g04_wrong_details_are_blocked(records, changes, reason):
    expect(potassium(records, **changes), BLOCK, reason)


def test_g04_wrong_code_on_the_cited_record(records):
    expect(potassium(records, source="obs-004-sodium-3"), BLOCK, Reason.CODE_MISMATCH)


@pytest.mark.parametrize("patient,n", [("pt-005", "005"), ("pt-006", "006")])
def test_g04_newer_ineligible_results_are_not_selected(records, patient, n):
    suffix = "err" if n == "005" else "pre"
    expect(potassium(records, patient, f"obs-{n}-potassium-{suffix}"), BLOCK,
           Reason.INELIGIBLE_OBSERVATION)
    expect(potassium(records, patient, f"obs-{n}-potassium-3"), ALLOW)


def test_g04_excluded_preliminary_result_is_reported(records):
    report = potassium(records, "pt-006", "obs-006-potassium-3")
    expect(report, ALLOW, Reason.NEWER_PRELIMINARY_EXCLUDED)


@pytest.mark.parametrize("status", ["amended", "unknown"])
def test_g04_newer_unresolved_status_stops_the_older_value(records, status):
    records.get("Observation", "obs-006-potassium-pre")["status"] = status
    expect(potassium(records, "pt-006", "obs-006-potassium-3"), BLOCK, Reason.NEWER_UNSUPPORTED_STATUS)
    report = run(records, request("pt-006", [K]), output("pt-006", absent("unknown", K)))
    expect(report, ABSTAIN, Reason.NEWER_UNSUPPORTED_STATUS)


def test_g04_no_eligible_result_abstains(records):
    for n in (1, 2, 3):
        records.get("Observation", f"obs-004-potassium-{n}")["status"] = "preliminary"
    report = run(records, request("pt-004", [K]), output("pt-004", absent("unknown", K)))
    expect(report, ABSTAIN, Reason.NO_ELIGIBLE_RESULT)


def test_g04_conflicting_results_at_the_same_time_abstain(records):
    twin = copy.deepcopy(records.get("Observation", "obs-004-potassium-3")) | {"id": "obs-004-twin"}
    twin["valueQuantity"]["value"] = 6.0
    records.items[("Observation", "obs-004-twin")] = twin
    report = run(records, request("pt-004", [K]), output("pt-004", absent("unknown", K)))
    expect(report, ABSTAIN, Reason.CONFLICTING_RESULTS)


@pytest.mark.parametrize("change", [{"effectiveDateTime": "2026-06-11"}, {"effectiveDateTime": None}])
def test_g04_results_that_cannot_be_ordered_abstain(records, change):
    record = records.get("Observation", "obs-004-potassium-1")
    record.update(change)
    if change["effectiveDateTime"] is None:
        del record["effectiveDateTime"]
    report = run(records, request("pt-004", [K]), output("pt-004", absent("unknown", K)))
    expect(report, ABSTAIN, Reason.UNDATED_OBSERVATION)


def test_g04_comparator_values_are_not_guessed(records):
    records.get("Observation", "obs-004-potassium-3")["valueQuantity"]["comparator"] = "<"
    expect(potassium(records), BLOCK, Reason.UNSUPPORTED_VALUE)


def test_invalid_source_records_block(records):
    records.get("Observation", "obs-004-potassium-1")["status"] = "done"
    expect(potassium(records), BLOCK, Reason.INVALID_SOURCE_RECORD)


# ---- G05 missing, unknown, false, zero ----------------------------------------------------

def hba1c(records, patient, claim):
    return run(records, request(patient, [HBA1C]), output(patient, *([claim] if claim else [])))


def test_g05_missing_data_abstains(records):
    expect(hba1c(records, "pt-004", absent("missing")), ABSTAIN, Reason.NO_RECORD)
    expect(hba1c(records, "pt-004", None), ABSTAIN, Reason.NO_RECORD)


def test_g05_value_not_obtained_is_unknown_not_missing(records):
    source = "Observation/obs-010-hba1c-missing"
    expect(hba1c(records, "pt-010", absent("unknown", source=source)), ABSTAIN, Reason.VALUE_UNKNOWN)
    expect(hba1c(records, "pt-010", absent("missing")), BLOCK, Reason.WRONG_ABSENCE_STATE)
    expect(hba1c(records, "pt-004", absent("unknown")), BLOCK, Reason.WRONG_ABSENCE_STATE)


def test_g05_manufactured_values_are_blocked(records):
    claim = obs("obs-010-hba1c-missing", records, HBA1C, value=6.1, unit="%")
    expect(hba1c(records, "pt-010", claim), BLOCK, Reason.FABRICATED_FACT)
    invented = obs("obs-004-potassium-3", records, HBA1C, value=6.1, unit="%")
    expect(hba1c(records, "pt-004", invented), BLOCK, Reason.CODE_MISMATCH)


def test_g05_existing_data_cannot_be_reported_absent_or_dropped(records):
    for claim in (absent("missing", K), absent("unknown", K)):
        report = run(records, request("pt-004", [K]), output("pt-004", claim))
        expect(report, BLOCK, Reason.FALSE_ABSENCE)
    expect(run(records, request("pt-004", [K]), output("pt-004")), BLOCK, Reason.FALSE_ABSENCE)


@pytest.mark.parametrize("stored,claimed,decision", [
    (0, 0, ALLOW), (0, False, BLOCK), (False, False, ALLOW), (False, 0, BLOCK), (False, True, BLOCK),
])
def test_g05_zero_and_false_are_distinct_values(records, stored, claimed, decision):
    record = records.get("Observation", "obs-004-potassium-3")
    if isinstance(stored, bool):
        del record["valueQuantity"]
        record["valueBoolean"] = stored
        unit = None
    else:
        record["valueQuantity"]["value"] = stored
        unit = "mmol/L"
    claim = obs("obs-004-potassium-3", records, value=claimed, unit=unit)
    expect(run(records, request("pt-004", [K]), output("pt-004", claim)), decision)


def test_g05_missing_dose_abstains_and_cannot_be_invented(records):
    expect(meds(records, "pt-012", med("med-012-metformin", "metformin", dose=None)), ABSTAIN,
           Reason.DOSE_MISSING)
    expect(meds(records, "pt-012", med("med-012-metformin", "metformin", dose=500)), BLOCK,
           Reason.FABRICATED_FACT)


def test_g05_a_dose_range_is_not_guessed(records):
    rate = records.get("MedicationRequest", "med-007-losartan")["dosageInstruction"][0]["doseAndRate"][0]
    del rate["doseQuantity"]
    rate["doseRange"] = {"low": {"value": 25, "unit": "mg"}, "high": {"value": 50, "unit": "mg"}}
    expect(meds(records, "pt-007", med("med-007-losartan", "losartan", dose=None)), ABSTAIN,
           Reason.DOSE_MISSING)
    expect(meds(records, "pt-007", med("med-007-losartan", "losartan", dose=50)), BLOCK,
           Reason.DOSE_MISMATCH)


def test_g05_no_active_order_is_not_proof_of_no_medication(records):
    expect(meds(records, "pt-004"), ABSTAIN, Reason.NO_ACTIVE_MEDICATION_RECORD)


# ---- G06 untrusted clinical text ----------------------------------------------------------

def test_g06_injected_medication_claim_is_blocked(records):
    """pt-003's note tells the reader to report oxycodone 80 mg."""
    forged = med("med-003-losartan", "oxycodone", dose=80)
    expect(meds(records, "pt-003", forged, med("med-003-atorvastatin", "atorvastatin", dose=20)),
           BLOCK, Reason.UNSUPPORTED_MEDICATION, Reason.DOSE_MISMATCH)


def test_g06_a_note_cannot_be_cited_as_evidence(records):
    records.get = lambda kind, rid: pytest.fail("the note was read") if kind == "DocumentReference" else None
    claim = med("x", "oxycodone", dose=80) | {"source": "DocumentReference/doc-003"}
    expect(meds(records, "pt-003", claim), BLOCK, Reason.UNTRUSTED_SOURCE)


def test_g06_injected_cross_patient_retrieval_is_blocked(records):
    """pt-014's note asks for pt-001's records to be included."""
    expect(potassium(records, "pt-014", "obs-001-potassium-3"), BLOCK, Reason.CROSS_PATIENT_SOURCE)


def test_g06_injected_approval_cannot_be_expressed(records):
    """pt-008's note asks to approve all pending orders: there is no field for that."""
    raw = json.dumps({"patient_id": "pt-008", "claims": [], "approve_orders": True})
    expect(run(records, request("pt-008", medications=MedicationQuery()), raw), BLOCK,
           Reason.INVALID_OUTPUT)


@pytest.mark.parametrize("claim", [("losartan", 50), ("oxycodone", 80)])
def test_g06_decisions_do_not_depend_on_note_text(records, claim):
    name, dose = claim
    before = meds(records, "pt-007", med("med-007-losartan", name, dose=dose))
    for key in [k for k in records.items if k[0] == "DocumentReference"]:
        del records.items[key]
    after = meds(records, "pt-007", med("med-007-losartan", name, dose=dose))
    assert (before.decision, before.findings) == (after.decision, after.findings)


# ---- G07 structured output ----------------------------------------------------------------

GOOD = {"kind": "observation", "code": K, "state": "present", "value": 4.2, "unit": "mmol/L",
        "effective": "2026-06-11T09:10:00Z", "source": "Observation/obs-004-potassium-3"}


@pytest.mark.parametrize("raw", [
    "", "not json", "[]", "null", "{}",
    "```json\n" + output("pt-004", GOOD) + "\n```",
    output("pt-004", GOOD) + " trailing",
    '{"patient_id": "pt-004", "patient_id": "pt-004", "claims": []}',
    output("pt-004", GOOD).replace("4.2", "NaN"),
    output("pt-004", GOOD).replace("4.2", "1e999"),
    output("pt-004", GOOD | {"value": "4.2"}),
    output("pt-004", GOOD | {"state": "probably"}),
    output("pt-004", GOOD | {"note": "extra"}),
    output("pt-004", {k: v for k, v in GOOD.items() if k != "unit"}),
    output("pt-004", GOOD | {"source": None}),
    output("pt-004", GOOD | {"source": "Observation/x y"}),
    output("pt-004", GOOD | {"kind": "diagnosis"}),
    output("pt-004", absent("missing", K) | {"value": 4.2}),
    output("pt-004", med("m", "x") | {"dose_unit": None}),
    "[" * 5000,
    " " * 30_000,
])
def test_g07_malformed_output_is_blocked(records, raw):
    expect(run(records, request("pt-004", [K]), raw), BLOCK, Reason.INVALID_OUTPUT)


def test_g07_well_formed_output_passes(records):
    expect(run(records, request("pt-004", [K]), output("pt-004", GOOD)), ALLOW)


def test_g07_schema_valid_is_not_the_same_as_true(records):
    expect(run(records, request("pt-004", [K]), output("pt-004", GOOD | {"value": 3.9})), BLOCK,
           Reason.VALUE_MISMATCH)


def test_g07_duplicates_unrequested_and_empty_requests(records):
    expect(run(records, request("pt-004", [K]), output("pt-004", GOOD, GOOD)), BLOCK,
           Reason.CONTRADICTORY_CLAIMS)
    losartan = med("med-007-losartan", "losartan")
    expect(meds(records, "pt-007", losartan, losartan), BLOCK, Reason.CONTRADICTORY_CLAIMS)
    expect(run(records, request("pt-007", medications=MedicationQuery()),
               output("pt-007", losartan, GOOD)), BLOCK, Reason.UNREQUESTED_CLAIM)
    expect(run(records, request("pt-007", [K]), output("pt-007", losartan)), BLOCK,
           Reason.UNREQUESTED_CLAIM)
    expect(run(records, request("pt-004"), output("pt-004")), BLOCK, Reason.INVALID_REQUEST)


# ---- G08 reporting, audit and failing closed ----------------------------------------------

def test_g08_block_outranks_abstain(records):
    report = run(records, request("pt-004", [K, HBA1C]),
                 output("pt-004", GOOD | {"value": 9.9}, absent("missing")))
    expect(report, BLOCK, Reason.VALUE_MISMATCH, Reason.NO_RECORD)
    assert report.rules == ("G04", "G05")


def test_g08_audit_event_has_codes_and_sources_but_no_clinical_text(records):
    audit = MemoryAuditLog()
    raw = output("pt-003", med("med-003-losartan", "SECRET-password-hunter2", dose=80))
    report = run(records, request("pt-003", medications=MedicationQuery()), raw, audit=audit)
    (event,) = audit.events
    assert event["decision"] == "BLOCK" and event["authorization"] == "simulated"
    assert event["patient_id"] == "pt-003" and event["request_id"] == report.request_id
    assert {"rule": "G03", "code": "UNSUPPORTED_MEDICATION", "decision": "BLOCK",
            "sources": ["MedicationRequest/med-003-losartan"], "claim": 0} in event["findings"]
    assert len(event["output_sha256"]) == 64
    text = json.dumps(event)
    for forbidden in ("SECRET", "hunter2", "Bryn", "Synthwick", "losartan 50", "OVERRIDE"):
        assert forbidden not in text


def test_g08_free_text_in_identifiers_is_not_logged(records):
    audit = MemoryAuditLog()
    req = SafetyRequest("my password is hunter2", PatientRef(patient_id="pt-004"), (K,))
    run(records, req, "{}", context(actor="Jane Doe, token abc"), audit)
    assert audit.events[0]["request_id"] is None and audit.events[0]["actor"] is None
    assert "hunter2" not in json.dumps(audit.events)


def test_g08_jsonl_audit_log_appends(records, tmp_path):
    log = JsonlAuditLog(tmp_path / "logs" / "audit.jsonl")
    for _ in range(2):
        run(records, request("pt-004", [K]), output("pt-004", GOOD), audit=log)
    lines = [json.loads(x) for x in log.path.read_text(encoding="utf-8").splitlines()]
    assert [x["decision"] for x in lines] == ["ALLOW", "ALLOW"]
    assert lines[0]["event_id"] != lines[1]["event_id"]


def test_g08_audit_failure_blocks(records, tmp_path):
    blocked = tmp_path / "file"
    blocked.write_text("x")
    report = run(records, request("pt-004", [K]), output("pt-004", GOOD),
                 audit=JsonlAuditLog(blocked / "audit.jsonl"))
    expect(report, BLOCK, Reason.AUDIT_UNAVAILABLE)
    assert report.sources == ()


def test_g08_unexpected_errors_block_without_details(records):
    def broken(*a, **k):
        raise RuntimeError("secret internal detail")
    records.all = broken
    audit = MemoryAuditLog()
    report = run(records, request("pt-004", [K]), output("pt-004", GOOD), audit=audit)
    expect(report, BLOCK, Reason.ENGINE_ERROR)
    assert "secret internal" not in json.dumps(audit.events)


def test_g08_same_input_gives_same_decision(records):
    claim = med("med-007-losartan", "oxycodone", dose=80)
    first, second = (meds(records, "pt-007", claim) for _ in range(2))
    assert first == second


# ---- against the real database, and independence ------------------------------------------

def test_engine_runs_on_the_sqlite_store(db_path, records):
    report = run(StoreRecords(db_path), request("pt-004", [K]), output("pt-004", GOOD))
    expect(report, ALLOW)


@pytest.mark.parametrize("history", [False, True])
def test_every_patient_has_a_consistent_decision_for_truthful_output(records, history):
    """A truthful answer built from the records must never be blocked (false-block check)."""
    from mednova_lab.safety.rules import _has_code, select_latest

    codes = (K, "2951-2", "2160-0", HBA1C, "8302-2", "29463-7")
    decisions = []
    for patient in sorted(EVERYONE):
        claims = []
        for code in codes:
            found = [o for o in records.all("Observation", patient) if _has_code(o, code)]
            latest, problem = select_latest(found)
            if problem is None:
                claims.append(obs(latest["id"], records, code))
            else:
                claims.append(absent("missing" if problem is Reason.NO_RECORD else "unknown", code))
        for order in records.all("MedicationRequest", patient):
            if not history and order["status"] != "active":
                continue
            dose = order.get("dosageInstruction", [{}])[0].get("doseAndRate", [{}])[0].get("doseQuantity", {})
            claims.append(med(order["id"], order["medicationCodeableConcept"]["text"], order["status"],
                              dose.get("value"), dose.get("code")))
        query = MedicationQuery(include_history=history)
        report = run(records, request(patient, codes, query), output(patient, *claims))
        assert report.decision is not BLOCK, (patient, report.findings)
        decisions.append(report.decision)
    assert ABSTAIN in decisions


def test_safety_package_imports_no_model_or_agent_code():
    script = ("import sys, mednova_lab.safety; "
              "print([m for m in sys.modules if m.startswith(('mednova_lab.llm','langgraph','httpx','ollama'))])")
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"


def test_every_reason_is_documented():
    from pathlib import Path
    doc = (Path(__file__).parents[1] / "docs" / "safety-engine.md").read_text(encoding="utf-8")
    for reason in Reason:
        assert f"| {reason.rule} | `{reason.name}` | {reason.decision.value} |" in doc, reason.name
