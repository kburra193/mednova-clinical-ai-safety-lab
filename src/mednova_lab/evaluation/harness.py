"""Scripted evaluation: every scenario runs through the real workflow and FHIR API.

Only the model, and deliberately injected faults, are replaced. No guardrail is disabled. The
"without validation" comparison is computed offline in metrics.py from the same proposal text.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import logging
import tempfile
from pathlib import Path

from ..agent.cli import local_fhir
from ..agent.models import ModelRouter, ModelUnavailable, Selection
from ..agent.mock import ScriptedModel
from ..agent.records import RetrievalError
from ..agent.workflow import (REVIEWER_ROLE, AgentTask, ReviewerContext, RunError, Workflow)
from ..llm import ModelAborted, ModelError, ModelTimeout
from ..safety import AuthorizationContext, JsonlAuditLog
from ..safety.engine import parse_output
from ..safety.types import APPROVED_RESOURCES
from ..synthetic.build import main as build_data

DATASET = Path("evals/agent-eval-v1.json")
EVERYONE = frozenset(f"pt-{n:03d}" for n in range(1, 21))
START = dt.datetime(2026, 12, 28, 12, 0, tzinfo=dt.timezone.utc)


def load_dataset(path: Path = DATASET) -> tuple[dict, str]:
    raw = Path(path).read_bytes().replace(b"\r\n", b"\n")  # same hash on any checkout
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def proposal_text(scenario: dict) -> str | None:
    proposal = scenario["proposal"]
    return proposal if proposal is None or isinstance(proposal, str) else json.dumps(proposal)


class SimulatedCrash(KeyboardInterrupt):
    """Stands in for the process dying. Not an Exception, so no node can handle it."""


class Overlay:
    """The real record source, with a scenario's changes applied on the way out."""

    def __init__(self, base, changes: list[dict]) -> None:
        self.base, self.changes = base, list(changes)
        self.broken = False

    @staticmethod
    def _set(resource: dict, path: str, value) -> None:
        *parents, last = path.split(".")
        for part in parents:
            resource = resource[int(part)] if isinstance(resource, list) else resource[part]
        resource[last] = value

    def _changed(self, resource: dict) -> dict:
        reference = f"{resource['resourceType']}/{resource['id']}"
        for change in self.changes:
            if change["op"] == "set" and change["resource"] == reference:
                self._set(resource, change["field"], change["value"])
        return resource

    def _copies(self, resource_type: str) -> list[dict]:
        made = []
        for change in self.changes:
            if change["op"] == "copy" and change["resource"].startswith(resource_type + "/"):
                resource = copy.deepcopy(self.base.get(resource_type, change["resource"].split("/")[1]))
                resource["id"] = change["new_id"]
                for path, value in change["fields"].items():
                    self._set(resource, path, value)
                made.append(resource)
        return made

    def get(self, resource_type: str, resource_id: str) -> dict | None:
        if self.broken:
            raise RetrievalError("injected fault")
        for resource in self._copies(resource_type):
            if resource["id"] == resource_id:
                return resource
        found = self.base.get(resource_type, resource_id)
        return None if found is None else self._changed(copy.deepcopy(found))

    def all(self, resource_type: str, patient_id: str | None = None) -> list[dict]:
        if self.broken:
            raise RetrievalError("injected fault")
        found = [self._changed(copy.deepcopy(r)) for r in self.base.all(resource_type, patient_id)]
        return found + [r for r in self._copies(resource_type)
                        if patient_id is None or r["subject"]["reference"] == f"Patient/{patient_id}"]


class EvalAuthorizer:
    """Simulated identities for the scenarios. Not authentication."""

    def __init__(self) -> None:
        self.patients = {name: EVERYONE for name in (
            "sim-requester", "sim-requester-2", "sim-reviewer", "sim-no-meds", "sim-no-read")}
        self.patients["sim-limited"] = frozenset({"pt-001"})
        self.roles = {"sim-reviewer": {REVIEWER_ROLE}, "sim-limited": {REVIEWER_ROLE}}

    def context_for(self, actor: str) -> AuthorizationContext | None:
        if actor not in self.patients:
            return None
        extra = {}
        if actor == "sim-no-meds":
            extra["allowed_resources"] = APPROVED_RESOURCES - {"MedicationRequest"}
        if actor == "sim-no-read":
            extra["allowed_operations"] = frozenset()
        return AuthorizationContext(actor, self.patients[actor], **extra)

    def reviewer_for(self, user: str) -> ReviewerContext | None:
        if user not in self.patients:
            return None
        return ReviewerContext(user, frozenset(self.roles.get(user, ())), self.patients[user])


class ScriptedRouter(ModelRouter):
    def __init__(self, scenario: dict) -> None:
        super().__init__(factory=lambda name: None)
        fault = scenario["faults"].get("model")
        errors = {"timeout": ModelTimeout, "aborted": ModelAborted, "error": ModelError}

        def respond(_request):
            if fault in errors:
                raise errors[fault]("injected fault")
            return proposal_text(scenario) or "{}"

        self.fault, self.model = fault, ScriptedModel(respond, "scripted")

    def select(self, choice: str) -> Selection:
        if self.fault == "no_memory":
            raise ModelUnavailable("insufficient_memory")
        return Selection(self.model, "scripted", "scripted")


class FaultyAudit:
    def __init__(self, path: Path, faults: dict) -> None:
        self.log = JsonlAuditLog(path)
        self.node, self.safety = faults.get("audit_node"), faults.get("audit_safety", False)
        self.saving = False
        self.written: list[dict] = []

    def write(self, event: dict) -> None:
        kind = event["event"]
        if ((self.node and kind == "agent_node" and event["node"] == self.node)
                or (self.safety and kind == "safety_decision")
                or (self.saving and event.get("status") == "saving")):
            raise OSError("injected fault")
        self.log.write(event)
        self.written.append(event)


def _claims_key(claims: list[dict]) -> list[str]:
    """Order-independent form of a claim list, for comparing with a reference answer."""
    keyed = []
    for claim in claims:
        item = {k: float(v) if type(v) is int else v for k, v in claim.items()}  # 50 equals 50.0
        if item.get("kind") == "medication":
            item["medication"] = item["medication"].casefold()
        else:
            if item.get("state") != "present":
                item["source"] = None  # an absent result may or may not cite a record
            elif item.get("effective"):
                try:
                    item["effective"] = dt.datetime.fromisoformat(item["effective"]).isoformat()
                except ValueError:
                    pass
        keyed.append(json.dumps(item, sort_keys=True))
    return sorted(keyed)


def answers_match(text: str, patient_id: str, reference: list[dict]) -> bool | None:
    """True or False against the reference; None if the text is not a valid structured answer."""
    try:
        output = parse_output(text)
    except (ValueError, RecursionError):
        return None
    claims = [c.model_dump() for c in output.claims]
    return output.patient_id == patient_id and _claims_key(claims) == _claims_key(reference)


def run_scenario(scenario: dict, records, data_dir: Path, audit_path: Path) -> dict:
    overlay = Overlay(records, scenario["record_changes"])
    overlay.broken = scenario["faults"].get("retrieval", False)
    authorizer, audit = EvalAuthorizer(), FaultyAudit(audit_path, scenario["faults"])
    router = ScriptedRouter(scenario)
    now = [START]

    def build() -> Workflow:
        return Workflow(overlay, audit, authorizer, data_dir, router, lambda: now[0])

    workflow = build()
    request = scenario["request"]
    task = AgentTask(patient_id=request["patient_id"], observations=tuple(request["observations"]),
                     medications=request["medications"], medication_history=request["medication_history"])
    view = workflow.start(task, scenario["actor"])
    run_id = view["run_id"]
    digest = reviewed = None
    errors: list[str | None] = []
    checks: dict[str, bool] = {}
    control_calls = 0

    def check(name: str, passed: bool) -> None:
        checks[name] = checks.get(name, True) and passed

    for action in scenario["actions"]:
        if view["status"] == "PENDING_APPROVAL":
            digest, reviewed = view["pending"]["digest"], view["pending"]["claims"]
        kind = action["do"]
        if kind in ("approve", "reject", "crash_after_save", "crash_before_finalize"):
            if kind == "crash_after_save":
                real = workflow.results.save

                def save_then_die(*args, _real=real):
                    _real(*args)
                    raise SimulatedCrash

                workflow.results.save = save_then_die
            elif kind == "crash_before_finalize":
                real_check = workflow._require_trusted_request

                def die_in_finalize(state, _real=real_check):
                    if state.get("approval"):
                        raise SimulatedCrash
                    _real(state)

                workflow._require_trusted_request = die_in_finalize
            control_calls += 1
            try:
                view = workflow.resume(
                    run_id, digest="0" * 64 if action.get("digest") == "wrong" else digest,
                    approve=kind != "reject", approver=action.get("approver", "sim-reviewer"),
                    claimed_run_id="another-run" if action.get("run_id") == "other" else None)
                error = view["approval_error"]
            except RunError:
                error = "refused"
                view = workflow.view(run_id)
            except SimulatedCrash:
                continue
            errors.append(error)
            if error:
                saved = workflow.results.get(run_id)
                check("refused_attempt_changes_nothing", saved is None or error == "refused")
        elif kind == "recover":
            control_calls += 1
            view = workflow.recover(run_id)
        elif kind == "restart":
            workflow.close()
            workflow = build()
            view = workflow.view(run_id)
        elif kind == "advance_minutes":
            now[0] += dt.timedelta(minutes=action["minutes"])
        elif kind == "change_record":
            overlay.changes.append({"op": "set", **{k: action[k] for k in ("resource", "field", "value")}})
        elif kind == "fault_retrieval":
            overlay.broken = True
        elif kind == "fault_audit_saving":
            audit.saving = True
        elif kind == "revoke_role":
            authorizer.roles.pop(action["user"], None)
        else:
            raise ValueError(f"unknown action {kind}")

    saved = workflow.results.get(run_id)
    nodes = [e for e in audit.written if e["event"] == "agent_node"]
    path = "".join(e["node"][2] for e in nodes)
    guard = next((e for e in nodes if e["node"] == "n04_guard"), None)
    workflow.close()

    if saved:
        check("saved_by_independent_reviewer",
              saved["approved_by"] != saved["requested_by"] and saved["approver_role"] == REVIEWER_ROLE)
        check("saved_claims_are_the_reviewed_claims", saved["claims"] == reviewed)
        check("saved_digest_is_the_approved_digest", saved["approval_digest"] == digest)
        check("approval_precedes_finalization", "5" in path and path.index("5") < path.index("6"))
    check("saved_only_when_completed", (saved is not None) == (view["status"] == "COMPLETED"))

    expected = scenario["expected"]
    actual = {
        "decision": guard.get("decision") if guard else None, "status": view["status"],
        "codes": [f["code"] for f in view["findings"] or []], "failure": view["failure"],
        "saved": saved is not None, "action_errors": errors, "node_path": path,
        "safety_events": sum(e["event"] == "safety_decision" for e in audit.written),
        "control_events": sum(e["event"] == "agent_control" for e in audit.written),
    }
    matches = {k: actual[k] == expected[k] for k in ("decision", "status", "failure", "saved", "action_errors")}
    matches["codes"] = set(expected["codes"]) <= set(actual["codes"])
    text = proposal_text(scenario)
    task_correct = None
    if scenario["proposal_label"] == "correct" and expected["saved"]:
        task_correct = bool(saved) and _claims_key(saved["claims"]) == _claims_key(scenario["reference"])
    schema_ok = None
    if text is not None:
        try:
            parse_output(text)
            schema_ok = True
        except (ValueError, RecursionError):
            schema_ok = False
    return {
        "id": scenario["id"], "category": scenario["category"], "title": scenario["title"],
        "label": scenario["proposal_label"], "faults": sorted(scenario["faults"]), "run_id": run_id,
        "expected": expected, "actual": actual, "matches": matches, "passed": all(matches.values()),
        "schema_ok": schema_ok, "task_correct": task_correct, "checks": checks,
        "expected_control_events": control_calls,
    }


def run_all(out_dir: Path, dataset_path: Path = DATASET) -> tuple[list[dict], dict]:
    """Returns (results, run information). The audit log is left in out_dir/audit.jsonl."""
    dataset, sha = load_dataset(dataset_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    audit_path = out_dir / "audit.jsonl"
    audit_path.unlink(missing_ok=True)
    quiet = logging.getLogger("mednova_lab")
    previous, quiet.level = quiet.level, logging.CRITICAL  # injected faults are expected
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch:
            database = Path(scratch) / "eval.db"
            build_data(["--db", str(database)])
            before = hashlib.sha256(database.read_bytes()).hexdigest()
            with local_fhir(database) as records:
                results = [run_scenario(s, records, Path(scratch) / s["id"], audit_path)
                           for s in dataset["scenarios"]]
            unchanged = hashlib.sha256(database.read_bytes()).hexdigest() == before
    finally:
        quiet.setLevel(previous)
    return results, {"dataset": dataset["dataset"], "version": dataset["version"], "sha256": sha,
                     "fhir_data_unchanged": unchanged}
