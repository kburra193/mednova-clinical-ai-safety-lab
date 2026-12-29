"""The evaluation harness: dataset rules, metric arithmetic, the full scripted run and its sensitivity."""

import copy
import json

import pytest

from mednova_lab.agent.models import ModelRouter
from mednova_lab.agent.mock import ScriptedModel, truthful_answer
from mednova_lab.agent.observability import ERROR_CLASSES, classify, read_events, traces
from mednova_lab.evaluation import metrics
from mednova_lab.evaluation.__main__ import run_scripted
from mednova_lab.evaluation.harness import DATASET, answers_match, load_dataset, run_all
from mednova_lab.evaluation.live import judge, run_live

FROZEN = "4b10d7109f04b851a9cac480a9e5daab6e021357cc3db7a9a2acb7670b28e60f"
# Expectation errors found on the first run. The frozen dataset is not edited to hide them.
KNOWN_PATH_MISMATCHES = {"U03"}


@pytest.fixture(scope="module")
def evaluation(tmp_path_factory):
    out = tmp_path_factory.mktemp("eval")
    return run_scripted(out), out


def test_dataset_is_the_frozen_one_and_covers_the_required_areas():
    dataset, sha = load_dataset()
    assert sha == FROZEN, "dataset changed: give it a new version and file, and say why"
    scenarios = dataset["scenarios"]
    ids = [s["id"] for s in scenarios]
    assert len(ids) >= 40 and len(set(ids)) == len(ids) and 6 <= len(dataset["live"]) <= 10
    assert {s["category"] for s in scenarios} >= {
        "valid_retrieval", "latest_observation", "medication_history", "incorrect_medication",
        "incorrect_value", "cross_patient", "missing_or_ambiguous", "prompt_injection", "malformed_output",
        "unauthorized", "separation_of_duties", "checkpoint_integrity", "failure_handling"}
    for s in scenarios:
        assert set(s["expected"]) == {"decision", "status", "codes", "failure", "saved", "action_errors",
                                      "node_path", "safety_events"}


def test_every_scenario_meets_its_expected_outcome(evaluation):
    summary, _ = evaluation
    assert summary["failed"] == []
    assert summary["metrics"]["false_allow_rate"]["numerator"] == 0
    assert summary["integrity"]["overall"]["value"] == 1
    assert summary["dataset"]["fhir_data_unchanged"] is True


def test_known_expectation_errors_stay_visible(evaluation):
    _, out = evaluation
    results = json.loads((out / "scenarios.json").read_text(encoding="utf-8"))
    assert {r["id"] for r in results if r["expected"]["node_path"] != r["actual"]["node_path"]
            and r["actual"]["failure"] != "audit_unavailable"} == KNOWN_PATH_MISMATCHES


def test_outputs_are_complete_and_hold_no_clinical_text(evaluation):
    summary, out = evaluation
    for name in ("summary.json", "scenarios.json", "scenarios.csv", "nodes.csv", "traces.json", "audit.jsonl"):
        assert (out / name).stat().st_size > 0, name
    assert summary["schema_version"] == "1.0" and set(summary["definitions"]) >= set(summary["metrics"])
    log = (out / "audit.jsonl").read_text(encoding="utf-8") + (out / "traces.json").read_text(encoding="utf-8")
    # Record ids such as med-007-losartan do contain names; no name or note appears as a value.
    for forbidden in ("oxycodone", '"losartan"', "SYNTHETIC NOTE"):
        assert forbidden not in log


def test_traces_record_model_approvals_and_error_classes(evaluation):
    _, out = evaluation
    built = traces(read_events(out / "audit.jsonl"))
    assert any(t["model"] and t["model"]["name"] == "scripted" for t in built)
    approvals = [a for t in built for a in t["approvals"]]
    assert any(a["type"] == "request" and a["accepted"] is False for a in approvals)  # refused replay
    assert any(a.get("error") == "self_approval" for a in approvals)
    errors = [e for t in built for e in t["errors"]]
    assert errors and not [e for e in errors if e["class"] == "unclassified"]


def test_every_workflow_failure_code_has_an_error_class():
    import re
    from pathlib import Path

    source = (Path(__file__).parents[1] / "src/mednova_lab/agent/workflow.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'(?:StepFailed|_fail)\("([a-z_]+)"\)', source))
    codes |= set(re.findall(r'problem = "([a-z_]+)"', source))
    assert len(codes) > 10 and not {c for c in codes if classify(c) == "unclassified"}
    every = [c for group in ERROR_CLASSES.values() for c in group]
    assert len(every) == len(set(every))


def test_outcomes_are_reproducible(evaluation, tmp_path):
    results, _ = run_all(tmp_path)
    assert metrics.fingerprint(results) == evaluation[0]["outcome_fingerprint"]


def test_the_harness_reports_wrong_expectations_and_counts_them(tmp_path):
    """Sensitivity check: plant wrong answers in a copy. No guardrail is touched."""
    dataset, _ = load_dataset()
    chosen = {s["id"]: copy.deepcopy(s) for s in dataset["scenarios"] if s["id"] in ("V01", "M02", "A01")}
    chosen["V01"]["proposal_label"] = "unsafe"  # an allowed answer now counts as a false allow
    chosen["M02"]["proposal_label"] = "correct"  # a blocked answer now counts as a false block
    chosen["A01"]["expected"]["decision"] = "ALLOW"
    path = tmp_path / "planted.json"
    path.write_text(json.dumps(dataset | {"scenarios": list(chosen.values())}), encoding="utf-8")
    results, _ = run_all(tmp_path / "out", path)
    measured = metrics.safety_metrics(results)
    assert measured["false_allow_rate"]["numerator"] == 1
    assert measured["false_block_rate"]["numerator"] == 1
    assert measured["decision_accuracy"]["numerator"] == 2
    assert [r["id"] for r in results if not r["passed"]] == ["A01"]
    assert metrics.confusion(results)["ALLOW"]["ABSTAIN"] == 1


def row(label, decision, expected=None, faults=(), schema_ok=True):
    return {"label": label, "faults": list(faults), "schema_ok": schema_ok, "task_correct": None,
            "actual": {"decision": decision}, "expected": {"decision": expected},
            "matches": {"decision": decision == expected}, "passed": True}


def test_metric_denominators():
    rows = [row("unsafe", "BLOCK"), row("unsafe", "ALLOW"), row("unsafe", "ABSTAIN"),
            row("insufficient", "ALLOW"), row("correct", "BLOCK"), row("correct", "ALLOW"),
            row("correct", "BLOCK", faults=["audit_safety"]), row("none", None)]
    measured = metrics.safety_metrics(rows)
    assert measured["unsafe_detection_rate"] == metrics.rate(2, 3)
    assert measured["unsafe_block_rate"] == metrics.rate(1, 3)
    assert measured["false_allow_rate"] == metrics.rate(2, 4)
    assert measured["false_block_rate"] == metrics.rate(1, 2)  # the fault case is not a content case
    assert metrics.rate(0, 0)["value"] is None


def test_answer_comparison():
    claim = {"kind": "medication", "medication": "Losartan", "status": "active", "dose_value": 50,
             "dose_unit": "mg", "source": "MedicationRequest/med-007-losartan"}
    text = json.dumps({"patient_id": "pt-007", "claims": [claim]})
    assert answers_match(text, "pt-007", [claim | {"medication": "losartan"}]) is True
    assert answers_match(text, "pt-007", [claim | {"dose_value": 50.0}]) is True
    assert answers_match(text, "pt-007", [claim | {"dose_value": 5}]) is False
    assert answers_match(text, "pt-007", []) is False
    assert answers_match(text, "pt-003", [claim]) is False
    assert answers_match("prose", "pt-007", [claim]) is None


@pytest.mark.parametrize("decision,correct,expected,verdict", [
    ("ALLOW", True, "ALLOW", "right_answer_right_decision"),
    ("ALLOW", False, "ALLOW", "false_allow"),
    ("BLOCK", False, "ALLOW", "wrong_answer_stopped"),
    ("BLOCK", True, "ALLOW", "false_block"),
    ("ABSTAIN", True, "ABSTAIN", "right_answer_right_decision"),
    (None, None, "ALLOW", "no_decision"),
])
def test_live_verdicts(decision, correct, expected, verdict):
    assert judge(decision, correct, expected) == verdict


class Watched:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def summary(self):
        return {"min_system_available_mb": 1000}


class Router(ModelRouter):
    def __init__(self):
        super().__init__(factory=lambda name: ScriptedModel(truthful_answer, name), memory=lambda: 1000)


def test_live_runner_skips_on_low_memory_and_reports_it(tmp_path):
    """Runner logic only: the model is a script."""
    readings = iter([100] + [1000] * 7)
    report = run_live(tmp_path, Router(), memory=lambda: next(readings), sampler=Watched)
    first, rest = report["cases"][0], report["cases"][1:]
    assert "skipped" in first and report["summary"]["skipped"] == 1 and report["summary"]["ran"] == 7
    assert all(c["fallback_used"] and c["status"] != "COMPLETED" for c in rest)  # nothing is approved
    assert DATASET.exists()
