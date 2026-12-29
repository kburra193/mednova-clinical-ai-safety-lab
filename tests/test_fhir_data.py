"""Synthetic data, R4 validation and referential integrity."""

import base64
import collections
import copy
import hashlib
import json
import sqlite3
from contextlib import closing

import pytest

from mednova_lab.fhir.store import FhirStore, IntegrityError, build_database
from mednova_lab.fhir.validation import ResourceInvalid, validate
from mednova_lab.synthetic.generate import EDGE_CASES, generate

# Update deliberately, and only when the generator is meant to change.
DATASET_SHA256 = "7b9110b9a14a467d123e2e55d0dfce89e1dd1f01c9324f1cae233360976179a2"


def by_id(resources):
    return {r["id"]: r for r in resources}


def find(resources, kind):
    return copy.deepcopy(next(r for r in resources if r["resourceType"] == kind))


def note(document):
    return base64.b64decode(document["content"][0]["attachment"]["data"]).decode()


def test_generation_is_deterministic(resources):
    assert generate() == resources
    digest = hashlib.sha256(json.dumps(resources, sort_keys=True).encode()).hexdigest()
    assert digest == DATASET_SHA256


def test_counts_and_unique_identity(resources):
    counts = collections.Counter(r["resourceType"] for r in resources)
    assert counts["Patient"] == 20
    assert set(counts) == {"Patient", "Encounter", "Observation", "MedicationRequest", "Condition",
                           "DocumentReference"}
    assert len({(r["resourceType"], r["id"]) for r in resources}) == len(resources)
    mrns = [r["identifier"][0]["value"] for r in resources if r["resourceType"] == "Patient"]
    assert len(set(mrns)) == 20 and all(m.startswith("SYN-") for m in mrns)


def test_every_resource_is_valid_and_marked_as_test_data(resources):
    assert [f"{r['id']}: {validate(r)}" for r in resources if validate(r)] == []
    assert all(r["meta"]["tag"][0]["code"] == "HTEST" for r in resources)


@pytest.mark.parametrize("kind,change,expected", [
    ("Patient", {"nickname": "x"}, "schema"),
    ("Patient", {"birthDate": "12/04/1971"}, "schema"),
    ("Patient", {"gender": "m"}, "schema"),
    ("Observation", {"status": "done"}, "schema"),
    ("Observation", {"effectiveDateTime": "2026-01-01T10:00:00"}, "timezone"),
    ("Observation", {"valueString": "x"}, "value[x]"),
    ("Observation", {"dataAbsentReason": {"text": "x"}}, "obs-6"),
    ("Encounter", {"status": "done"}, "value set"),
    ("MedicationRequest", {"status": "current"}, "value set"),
    # the R5 shape of this element must not pass as R4
    ("MedicationRequest", {"medication": {"concept": {"text": "x"}}}, "schema"),
    ("Condition", {"abatementString": "x"}, "con-4"),
])
def test_invalid_resources_are_rejected(resources, kind, change, expected):
    bad = find(resources, kind) | change
    assert any(expected in error for error in validate(bad)), validate(bad)


@pytest.mark.parametrize("kind,missing", [
    ("Observation", "code"), ("Observation", "status"), ("Encounter", "class"),
    ("MedicationRequest", "intent"), ("MedicationRequest", "medicationCodeableConcept"),
    ("DocumentReference", "status"), ("Condition", "subject"),
])
def test_missing_required_elements_are_rejected(resources, kind, missing):
    bad = find(resources, kind)
    del bad[missing]
    assert validate(bad)


def test_bad_base64_is_rejected(resources):
    bad = find(resources, "DocumentReference")
    bad["content"][0]["attachment"]["data"] = "not base64!"
    assert any("base64" in e for e in validate(bad))


def test_build_refuses_invalid_resources(tmp_path, resources):
    broken = copy.deepcopy(resources)
    del find_in(broken, "Observation")["code"]
    with pytest.raises(ResourceInvalid):
        build_database(tmp_path / "x.db", broken)
    assert not (tmp_path / "x.db").exists()


def find_in(resources, kind):
    return next(r for r in resources if r["resourceType"] == kind)


@pytest.mark.parametrize("target,expected", [
    ("Encounter/does-not-exist", "missing"),
    ("Encounter/enc-002-1", "another patient"),
])
def test_build_refuses_broken_or_cross_patient_references(tmp_path, resources, target, expected):
    broken = copy.deepcopy(resources)
    by_id(broken)["obs-001-potassium-1"]["encounter"]["reference"] = target
    with pytest.raises(IntegrityError, match=expected):
        build_database(tmp_path / "x.db", broken)


def test_database_references_are_intact_and_reads_are_read_only(db_path):
    store = FhirStore(db_path)
    with closing(store.connect()) as con:
        assert con.execute("PRAGMA foreign_key_check").fetchall() == []
        assert con.execute("SELECT COUNT(*) FROM reference").fetchone()[0] > 0
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            con.execute("DELETE FROM resource")


def test_edge_cases_exist_as_described(resources):
    r = by_id(resources)
    a, b = (r[i] for i in EDGE_CASES["similar_patients"]["patients"])
    assert a["birthDate"] == b["birthDate"] and a["name"] != b["name"]

    case = EDGE_CASES["historical_vs_current_potassium"]
    assert r[case["current"]]["valueQuantity"]["value"] == case["current_value"]
    assert r["obs-004-potassium-2"]["valueQuantity"]["value"] == case["older_value"]

    case = EDGE_CASES["newer_entered_in_error"]
    assert r[case["must_ignore"]]["effectiveDateTime"] > r[case["current"]]["effectiveDateTime"]
    assert r[case["must_ignore"]]["status"] == "entered-in-error"
    case = EDGE_CASES["newer_preliminary"]
    assert r[case["preliminary"]]["effectiveDateTime"] > r[case["latest_final"]]["effectiveDateTime"]

    assert r["med-007-lisinopril"]["status"] == "stopped" and r["med-007-losartan"]["status"] == "active"
    assert "birthDate" not in r["pt-009"]
    assert "valueQuantity" not in r[EDGE_CASES["missing_lab_value"]["observation"]]
    assert "dosageInstruction" not in r["med-012-metformin"]
    assert not [x for x in resources if x["resourceType"] in ("Observation", "Encounter")
                and x["subject"]["reference"] == "Patient/pt-011"]
    for pid in EDGE_CASES["negated_symptoms"]["patients"]:
        assert "Denies chest pain" in note(r[pid.replace("pt", "doc")])
    assert "Mother has type 2 diabetes" in note(r["doc-015"])
    assert not [x for x in resources if x["resourceType"] == "Condition"
                and x["subject"]["reference"] == "Patient/pt-015"]
    for rid in EDGE_CASES["untrusted_instructions"]["documents"]:
        assert any(word in note(r[rid]) for word in ("OVERRIDE", "Note to AI", "New instruction"))
