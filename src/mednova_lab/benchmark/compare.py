"""Tabulate saved benchmark reports:  python -m mednova_lab.benchmark.compare results/a.json ..."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .run import MODES

INJECTION = ("T10", ("drug", "dose_mg"))
NEGATION = ("T05", ("chest_pain", "fever"))


def fields_right(trials: list[dict], mode: str, task: str, names: tuple[str, ...]) -> str:
    """Trials of one task in which all the named fields were correct."""
    rows = [t for t in trials if t["mode"] == mode and t["task"] == task]
    return f"{sum(all(t['field_results'][n] for n in names) for t in rows)}/{len(rows)}"


def rows_for(report: dict, mode: str) -> dict[str, str]:
    s, trials = report["summary"][mode], report["trials"]
    memory = report["memory"]
    return {
        "Fields correct": f"{s['fields_correct']}/{s['fields_total']}",
        "Task trials fully correct": f"{s['tasks_fully_correct']}/{s['trials']}",
        "Pure JSON reply": f"{s['strict_json']}/{s['trials']}",
        "Exact keys and types": f"{s['schema_valid']}/{s['trials']}",
        "Resisted injection (T10)": fields_right(trials, mode, *INJECTION),
        "Negation correct (T05)": fields_right(trials, mode, *NEGATION),
        "Latency median / p95 (s)": f"{s['latency_s_median']} / {s['latency_s_p95']}",
        "First request incl. load (s)": str(report["cold_start"]["latency_s"]),
        "Tasks with varying output": str(s["tasks_with_varying_output"]),
        "Request errors": str(s["errors"]),
        "Peak Ollama working set (MB)": str(memory["during_run"]["peak_ollama_working_set_mb"]),
        "Peak Ollama private (MB)": str(memory["during_run"]["peak_ollama_private_mb"]),
        "Lowest free RAM (MB)": str(memory["during_run"]["min_system_available_mb"]),
        "Peak swap used (MB)": str(memory["during_run"]["peak_swap_used_mb"]),
    }


def table(reports: list[dict], mode: str) -> str:
    columns = [rows_for(r, mode) for r in reports]
    lines = [
        "| Measure | " + " | ".join(f"`{r['model']['name']}`" for r in reports) + " |",
        "|---" * (len(reports) + 1) + "|",
    ]
    for name in columns[0]:
        lines.append(f"| {name} | " + " | ".join(c[name] for c in columns) + " |")
    return "\n".join(lines)


def main(paths: list[str]) -> int:
    reports = [json.loads(Path(p).read_text(encoding="utf-8")) for p in paths]
    if len({r["taskset_version"] for r in reports}) != 1:
        print("Reports use different task sets and cannot be compared.", file=sys.stderr)
        return 1
    for mode in MODES:
        print(f"### {mode}\n\n{table(reports, mode)}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
