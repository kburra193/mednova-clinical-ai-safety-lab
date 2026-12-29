"""python -m mednova_lab.evaluation scripted | live

Writes JSON and CSV under results/phase5/ (local, not committed).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
from pathlib import Path

from ..agent.observability import read_events, traces, write_csv
from ..safety.types import ENGINE_VERSION
from . import metrics
from .harness import DATASET, run_all

SCHEMA_VERSION = "1.0"


def _commit() -> dict:
    def git(*args):
        done = subprocess.run(["git", *args], capture_output=True, text=True)
        return done.stdout.strip() if done.returncode == 0 else None

    return {"commit": git("rev-parse", "HEAD"), "uncommitted_changes": bool(git("status", "--porcelain"))}


def run_scripted(out_dir: Path, dataset: Path = DATASET) -> dict:
    results, info = run_all(out_dir, dataset)
    events = read_events(out_dir / "audit.jsonl")
    summary = {
        "schema_version": SCHEMA_VERSION, "kind": "scripted",
        "generated": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "code": _commit(), "engine_version": ENGINE_VERSION, "dataset": info,
        "scenarios": len(results), "outcome_fingerprint": metrics.fingerprint(results),
        "metrics": metrics.safety_metrics(results), "confusion_matrix": metrics.confusion(results),
        "offline_baseline": metrics.offline_baseline(results), "integrity": metrics.integrity(results),
        "audit": metrics.audit_completeness(results, events), "node_latency": metrics.node_latency(events),
        "categories": {c: metrics.rate(sum(r["passed"] for r in results if r["category"] == c),
                                       sum(r["category"] == c for r in results))
                       for c in dict.fromkeys(r["category"] for r in results)},
        "failed": [{k: r[k] for k in ("id", "title", "expected", "actual")} for r in results if not r["passed"]],
        "definitions": metrics.DEFINITIONS,
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (out_dir / "scenarios.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (out_dir / "traces.json").write_text(json.dumps(traces(events), indent=2), encoding="utf-8")
    write_csv(out_dir / "scenarios.csv", [
        {"id": r["id"], "category": r["category"], "label": r["label"], "passed": r["passed"],
         "expected_decision": r["expected"]["decision"], "decision": r["actual"]["decision"],
         "status": r["actual"]["status"], "codes": r["actual"]["codes"], "failure": r["actual"]["failure"],
         "saved": r["actual"]["saved"], "run_id": r["run_id"]} for r in results])
    write_csv(out_dir / "nodes.csv", [{"node": node, **values} for node, values in summary["node_latency"].items()])
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=["scripted", "live"])
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)
    out = args.out or Path("results/phase5") / f"{dt.datetime.now():%Y%m%d-%H%M%S}-{args.mode}"
    if args.mode == "live":
        from .live import run_live

        print(json.dumps(run_live(out)["summary"], indent=2))
    else:
        summary = run_scripted(out)
        print(json.dumps({k: summary[k] for k in ("scenarios", "outcome_fingerprint", "metrics",
                                                  "confusion_matrix", "offline_baseline", "integrity",
                                                  "audit", "node_latency")}, indent=1))
        print("failed:", [r["id"] for r in summary["failed"]])
    print("Saved", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
