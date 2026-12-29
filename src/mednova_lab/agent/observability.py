"""Turns local audit events into per-run traces and CSV. Reads files only; sends nothing anywhere."""

from __future__ import annotations

import csv
import json
from pathlib import Path

ERROR_CLASSES = {
    "authorization": {"actor_not_authorized", "patient_not_in_scope", "resource_not_allowed",
                      "operation_not_allowed"},
    "request": {"empty_request", "identifier_required", "history_without_medications", "patient_not_found"},
    "retrieval": {"retrieval_error", "records_changed_during_validation"},
    "model": {"model_error", "model_timeout", "unknown_model_choice"},
    "resource": {"insufficient_memory", "model_aborted_low_memory", "another_model_loaded"},
    "audit": {"audit_unavailable"},
    "integrity": {"trusted_request_changed", "no_valid_approval", "approval_without_allow", "result_conflict"},
    "approval": {"malformed_approval", "run_mismatch", "digest_mismatch", "approver_not_authorized",
                 "self_approval", "reviewer_role_required", "approval_expired", "evidence_changed",
                 "reviewer_context_changed"},
    "internal": {"internal_error"},
}


def classify(code: str | None) -> str | None:
    if code is None:
        return None
    return next((name for name, codes in ERROR_CLASSES.items() if code in codes), "unclassified")


def read_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line]


def traces(events: list[dict]) -> list[dict]:
    """One trace per run, in the order the events were written."""
    runs: dict[str, dict] = {}
    for event in events:
        run_id = event.get("run_id") or event.get("request_id")
        run = runs.setdefault(run_id, {"run_id": run_id, "model": None, "status": None, "decision": None,
                                       "codes": [], "steps": [], "approvals": [], "errors": []})
        kind = event["event"]
        if kind == "agent_node":
            node = event["node"]
            run["steps"].append({k: event.get(k) for k in ("node", "status", "timestamp", "latency_ms", "route")})
            run["decision"] = event.get("decision") or run["decision"]
            run["codes"] = event.get("codes") or run["codes"]
            run["status"] = event["status"] if event["status"] != "ok" else run["status"]
            if node == "n03_generate" and event.get("model"):
                run["model"] = {"name": event["model"], **{k: event.get(k) for k in (
                    "model_reason", "model_digest", "model_latency_s", "prompt_tokens", "output_tokens",
                    "truncated")}}
            if node == "n05_approval":
                run["approvals"].append({"type": "decision", "timestamp": event["timestamp"],
                                         "approver": event.get("approver"),
                                         "attempted_by": event.get("attempted_by"),
                                         "error": event.get("approval_error"), "result": event["status"]})
            for code in (event.get("failure"), event.get("approval_error")):
                entry = {"class": classify(code), "code": code, "node": node}
                if code and not any(e["code"] == code for e in run["errors"]):
                    run["errors"].append(entry)
        elif kind == "agent_control":
            run["approvals"].append({"type": "request", **{k: event.get(k) for k in (
                "timestamp", "action", "accepted", "status_before", "attempted_by")}})
    return list(runs.values())


def write_csv(path: Path, rows: list[dict]) -> None:
    columns = list(dict.fromkeys(k for row in rows for k in row))
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: ";".join(map(str, v)) if isinstance(v, list) else v for k, v in row.items()})
