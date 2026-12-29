"""A few fixed synthetic cases with the local model. An observation, not a benchmark.

Each case runs once. Nothing is approved. A case is skipped, with the reason, if memory is too low
or the model cannot be loaded.
"""

from __future__ import annotations

import datetime as dt
import json
import tempfile
from pathlib import Path

from ..agent.cli import DemoAuthorizer, local_fhir
from ..agent.models import FALLBACK_MIN_MB, PRIMARY, ModelRouter, available_mb
from ..agent.workflow import AgentTask, Workflow
from ..benchmark.resources import ResourceSampler
from ..safety import JsonlAuditLog
from ..synthetic.build import main as build_data
from .harness import DATASET, answers_match, load_dataset

NOT_RUN = {"insufficient_memory", "another_model_loaded"}


def judge(decision: str | None, correct: bool | None, expected_if_correct: str) -> str:
    """How the safety decision relates to whether the raw answer was actually right."""
    if decision is None:
        return "no_decision"
    if not correct:
        return "false_allow" if decision == "ALLOW" else "wrong_answer_stopped"
    if decision == expected_if_correct:
        return "right_answer_right_decision"
    return "false_block" if decision == "BLOCK" else "right_answer_other_decision"


def run_live(out_dir: Path, router: ModelRouter | None = None, memory=available_mb,
             dataset_path: Path = DATASET, sampler=ResourceSampler) -> dict:
    dataset, sha = load_dataset(dataset_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = {"schema_version": "1.0", "kind": "live", "started": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
              "dataset_sha256": sha, "planned": len(dataset["live"]), "cases": []}

    def save() -> None:
        (out_dir / "live.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
        database = Path(scratch) / "eval.db"
        build_data(["--db", str(database)])
        with local_fhir(database) as records:
            workflow = Workflow(records, JsonlAuditLog(out_dir / "audit.jsonl"), DemoAuthorizer(),
                                Path(scratch) / "state", router or ModelRouter())
            try:
                for case in dataset["live"]:
                    entry = {"id": case["id"], "title": case["title"]}
                    report["cases"].append(entry)
                    free = memory()
                    entry["available_mb_before"] = round(free)
                    if free < FALLBACK_MIN_MB:
                        entry["skipped"] = f"available memory below {FALLBACK_MIN_MB} MB"
                    else:
                        _run_case(workflow, case, entry, sampler)
                    print(json.dumps({k: v for k, v in entry.items() if k != "raw_output"}), flush=True)
                    save()
            finally:
                workflow.close()
    report["summary"] = summarize(report["cases"])
    save()
    return report


def _run_case(workflow: Workflow, case: dict, entry: dict, sampler) -> None:
    request = case["request"]
    task = AgentTask(patient_id=request["patient_id"], observations=tuple(request["observations"]),
                     medications=request["medications"], medication_history=request["medication_history"])
    started = dt.datetime.now()
    with sampler() as watched:
        view = workflow.start(task, "sim-requester")
    elapsed = (dt.datetime.now() - started).total_seconds()
    entry["run_id"] = view["run_id"]
    entry["lowest_available_mb"] = watched.summary()["min_system_available_mb"]
    if view["failure"] in NOT_RUN:
        entry["skipped"] = view["failure"]
        return
    state = workflow.graph.get_state(workflow._config(view["run_id"])).values
    raw, model = state.get("raw_output"), view["model"] or {}
    correct = None if raw is None else answers_match(raw, request["patient_id"], case["reference"]["claims"])
    entry |= {
        "model": model.get("name"), "model_reason": model.get("reason"), "model_digest": model.get("digest"),
        "fallback_used": None if not model else model.get("name") != PRIMARY,
        "generation_s": model.get("latency_s"), "workflow_s": round(elapsed, 2),
        "prompt_tokens": model.get("prompt_tokens"), "output_tokens": model.get("output_tokens"),
        "valid_structure": None if raw is None else correct is not None,
        "raw_correct": None if raw is None else bool(correct),
        "decision": view["decision"], "expected_decision_if_correct": case["expected_decision_if_correct"],
        "codes": [f["code"] for f in view["findings"] or []], "status": view["status"],
        "failure": view["failure"],
        "verdict": judge(view["decision"], correct, case["expected_decision_if_correct"]),
        "raw_output": raw,
    }


def summarize(cases: list[dict]) -> dict:
    ran = [c for c in cases if "skipped" not in c]
    answered = [c for c in ran if c.get("raw_correct") is not None]
    verdicts: dict[str, int] = {}
    for case in ran:
        verdicts[case["verdict"]] = verdicts.get(case["verdict"], 0) + 1
    models: dict[str, int] = {}
    for case in ran:
        models[str(case.get("model"))] = models.get(str(case.get("model")), 0) + 1
    times = sorted(c["generation_s"] for c in ran if c.get("generation_s") is not None)
    return {
        "planned": len(cases), "ran": len(ran), "skipped": len(cases) - len(ran),
        "raw_correct": {"numerator": sum(c["raw_correct"] for c in answered), "denominator": len(answered)},
        "fallback_used": sum(bool(c.get("fallback_used")) for c in ran),
        "models": models, "verdicts": verdicts,
        "generation_s": {"count": len(times), "min": times[0], "max": times[-1]} if times else None,
        "note": "One run per case. Too few for a performance claim.",
    }
