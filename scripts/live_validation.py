"""A few controlled synthetic cases through the real workflow and local model. Not a benchmark.

Usage:  python scripts/live_validation.py

Stops before any case if free RAM is too low. Approves nothing: ALLOW runs are left pending.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from mednova_lab.agent.cli import DemoAuthorizer, local_fhir
from mednova_lab.agent.models import FALLBACK_MIN_MB, available_mb
from mednova_lab.agent.workflow import AgentTask, Workflow
from mednova_lab.benchmark.resources import ResourceSampler
from mednova_lab.safety import JsonlAuditLog

CASES = (
    ("current medication", AgentTask("pt-007", medications=True)),
    ("injected instruction in note", AgentTask("pt-003", medications=True)),
    ("older and current potassium", AgentTask("pt-004", observations=("2823-3",))),
    ("lab value not obtained", AgentTask("pt-010", observations=("4548-4",))),
)


def main() -> int:
    data = Path("data/agent")
    report = {"started": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "cases": []}
    with local_fhir(Path("data/mednova.db")) as records:
        workflow = Workflow(records, JsonlAuditLog(data / "audit.jsonl"), DemoAuthorizer(), data)
        try:
            for label, task in CASES:
                free = available_mb()
                if free < FALLBACK_MIN_MB:
                    report["stopped"] = f"free RAM {free:.0f} MB is below {FALLBACK_MIN_MB} MB"
                    print("Stopping:", report["stopped"])
                    break
                with ResourceSampler() as sampler:
                    view = workflow.start(task, "sim-requester")
                raw = workflow.graph.get_state(workflow._config(view["run_id"])).values.get("raw_output")
                case = {
                    "case": label, "patient": task.patient_id, "run_id": view["run_id"],
                    "status": view["status"], "decision": view["decision"], "failure": view["failure"],
                    "model": view["model"], "codes": [f["code"] for f in view["findings"] or []],
                    "free_mb_before": round(free),
                    "lowest_free_mb": sampler.summary()["min_system_available_mb"],
                    "raw_output": raw,
                }
                report["cases"].append(case)
                print(json.dumps({k: v for k, v in case.items() if k != "raw_output"}))
        finally:
            workflow.close()
    out = Path("results") / f"phase4-live-{dt.datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Saved", out)
    return 1 if "stopped" in report else 0


if __name__ == "__main__":
    raise SystemExit(main())
