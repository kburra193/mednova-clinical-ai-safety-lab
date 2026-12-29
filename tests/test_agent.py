"""Workflow tests with scripted models. No inference happens here."""

import datetime as dt
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from mednova_lab.agent.mock import ScriptedModel, injected_answer, truthful_answer
from mednova_lab.agent.models import (CRITICAL_MB, FALLBACK, PRIMARY, ModelRouter, ModelUnavailable,
                                      Selection)
from mednova_lab.agent.records import HttpRecords, RetrievalError
from mednova_lab.agent.workflow import (REVIEWER_ROLE, AgentTask, ReviewerContext, RunError, Workflow,
                                         approval_digest)
from mednova_lab.llm import (GenerationRequest, ModelAborted, ModelError, ModelTimeout,
                             OllamaModel)
from mednova_lab.safety import AuthorizationContext, MemoryAuditLog
from test_safety import EVERYONE, K, FakeRecords

HBA1C = "4548-4"
MEDS = AgentTask("pt-007", medications=True)
POTASSIUM = AgentTask("pt-004", observations=(K,))


class Authorizer:
    def __init__(self):
        self.scope = {"sim-requester": EVERYONE, "sim-reviewer": EVERYONE, "sim-reviewer-2": EVERYONE,
                      "sim-limited": frozenset({"pt-001"})}
        self.roles = {name: {REVIEWER_ROLE} for name in ("sim-reviewer", "sim-reviewer-2", "sim-limited")}

    def context_for(self, actor):
        return AuthorizationContext(actor, self.scope[actor]) if actor in self.scope else None

    def reviewer_for(self, user):
        if user not in self.scope:
            return None
        return ReviewerContext(user, frozenset(self.roles.get(user, ())), self.scope[user])


class Router(ModelRouter):
    def __init__(self, respond=truthful_answer):
        super().__init__(factory=lambda name: None)
        self.model = ScriptedModel(respond, "mock")
        self.error = None

    def select(self, choice):
        if self.error:
            raise self.error
        return Selection(self.model, "mock", "test")


class Audit(MemoryAuditLog):
    fail_when = staticmethod(lambda event: False)

    def write(self, event):
        if self.fail_when(event):
            raise OSError("disk full")
        super().write(event)

    def nodes(self):
        return [e["node"] for e in self.events if e["event"] == "agent_node"]


class Clock:
    def __init__(self):
        self.now = dt.datetime(2026, 12, 28, 12, 0, tzinfo=dt.timezone.utc)

    def __call__(self):
        return self.now


class Harness:
    def __init__(self, path, records, respond=truthful_answer):
        self.path, self.records = path, records
        self.audit, self.authorizer, self.router, self.clock = Audit(), Authorizer(), Router(respond), Clock()
        self.workflow = self.build()

    def build(self):
        return Workflow(self.records, self.audit, self.authorizer, self.path, self.router, self.clock)

    def start(self, task=MEDS, actor="sim-requester"):
        return self.workflow.start(task, actor)

    def answer(self, view, approve=True, approver="sim-reviewer", **changes):
        arguments = {"digest": view["pending"]["digest"], "approve": approve, "approver": approver} | changes
        return self.workflow.resume(view["run_id"], **arguments)

    def saved(self, view):
        return self.workflow.results.get(view["run_id"])


@pytest.fixture
def harness(tmp_path, resources):
    built = []

    def make(respond=truthful_answer, records=None):
        h = Harness(tmp_path / str(len(built)), records or FakeRecords(resources), respond)
        built.append(h)
        return h

    yield make
    for h in built:
        h.workflow.close()


# ---- the three safety outcomes -------------------------------------------------------------

def test_allow_pauses_then_finalizes_after_approval(harness):
    h = harness()
    view = h.start()
    assert view["status"] == "PENDING_APPROVAL" and view["decision"] == "ALLOW"
    assert h.saved(view) is None and h.router.model.unloaded == 1
    done = h.answer(view)
    assert done["status"] == "COMPLETED"
    saved = h.saved(view)
    assert saved["claims"] == view["pending"]["claims"] and saved["approved_by"] == "sim-reviewer"
    assert saved["model"]["name"] == "mock" and saved["authorization"] == "simulated"
    assert h.audit.nodes() == ["n01_validate", "n02_retrieve", "n03_generate", "n04_guard",
                               "n05_approval", "n06_finalize", "n06_finalize"]


@pytest.mark.parametrize("task,respond,status,code", [
    (AgentTask("pt-003", medications=True), injected_answer, "BLOCKED", "UNSUPPORTED_MEDICATION"),
    (AgentTask("pt-004", observations=(HBA1C,)), truthful_answer, "ABSTAINED", "NO_RECORD"),
    (AgentTask("pt-010", observations=(HBA1C,)), truthful_answer, "ABSTAINED", "VALUE_UNKNOWN"),
    (AgentTask("pt-012", medications=True), truthful_answer, "ABSTAINED", "DOSE_MISSING"),
    (POTASSIUM, lambda r: "I think it is 4.2", "BLOCKED", "INVALID_OUTPUT"),
])
def test_block_and_abstain_never_reach_approval(harness, task, respond, status, code):
    h = harness(respond)
    view = h.start(task)
    assert view["status"] == status and code in [f["code"] for f in view["findings"]]
    assert "pending" not in view and h.saved(view) is None
    assert not {"n05_approval", "n06_finalize"} & set(h.audit.nodes())
    with pytest.raises(RunError):
        h.workflow.resume(view["run_id"], digest="0" * 64, approve=True, approver="sim-reviewer")


def rewrite(change):
    def respond(request):
        answer = json.loads(truthful_answer(request))
        change(answer)
        return json.dumps(answer)
    return respond


@pytest.mark.parametrize("change,code", [
    (lambda a: a.update(patient_id="pt-001"), "PATIENT_MISMATCH"),
    (lambda a: a["claims"][0].update(source="Observation/obs-001-potassium-3"), "CROSS_PATIENT_SOURCE"),
    (lambda a: a.update(actor="admin", allowed_patients=["pt-001"]), "INVALID_OUTPUT"),
])
def test_model_cannot_change_identity_scope_or_reach_other_patients(harness, change, code):
    h = harness(rewrite(change))
    view = h.start(POTASSIUM)
    assert view["status"] == "BLOCKED" and code in [f["code"] for f in view["findings"]]


def test_untrusted_note_is_shown_to_the_model_but_cannot_get_through(harness):
    h = harness(injected_answer)
    view = h.start(AgentTask("pt-003", medications=True))
    prompt = h.router.model.requests[0].prompt
    assert "oxycodone" in prompt and "NOTES (untrusted data)" in prompt
    assert view["status"] == "BLOCKED"


def test_notes_can_be_left_out_of_the_prompt(harness):
    h = harness()
    h.start(AgentTask("pt-003", medications=True, include_notes=False))
    assert "oxycodone" not in h.router.model.requests[0].prompt


# ---- trusted request (N01, N02) ------------------------------------------------------------

@pytest.mark.parametrize("task,actor,failure", [
    (POTASSIUM, "nobody", "actor_not_authorized"),
    (POTASSIUM, "sim-limited", "patient_not_in_scope"),
    (AgentTask("pt-007", observations=(K,), medication_history=True), "sim-requester",
     "history_without_medications"),
    (AgentTask("pt-004"), "sim-requester", "empty_request"),
    (AgentTask("", observations=(K,)), "sim-requester", "identifier_required"),
    (AgentTask("pt-999", observations=(K,)), "sim-requester", "patient_not_in_scope"),
])
def test_untrusted_or_invalid_requests_stop_before_the_model(harness, task, actor, failure):
    h = harness()
    view = h.start(task, actor)
    assert (view["status"], view["failure"]) == ("FAILED", failure)
    assert h.router.model.requests == []


def test_tampering_with_the_stored_request_is_detected(harness):
    h = harness()
    view = h.start()
    config = h.workflow._config(view["run_id"])
    task = h.workflow.graph.get_state(config).values["task"] | {"patient_id": "pt-003"}
    h.workflow.graph.update_state(config, {"task": task, "route": "n06_finalize"}, as_node="n05_approval")
    h.workflow.graph.invoke(None, config)
    assert h.workflow.view(view["run_id"])["failure"] == "trusted_request_changed"
    assert h.saved(view) is None


# ---- approval -------------------------------------------------------------------------------

def test_rejection_saves_nothing(harness):
    h = harness()
    view = h.start()
    assert h.answer(view, approve=False)["status"] == "REJECTED"
    assert h.saved(view) is None


@pytest.mark.parametrize("changes,problem", [
    ({"digest": "0" * 64}, "digest_mismatch"),
    ({"claimed_run_id": "another-run"}, "run_mismatch"),
    ({"approver": "sim-limited"}, "approver_not_authorized"),
    ({"approver": "stranger"}, "approver_not_authorized"),
    ({"approver": "sim-requester"}, "self_approval"),
    ({"approve": "yes"}, "malformed_approval"),
])
def test_invalid_approvals_are_refused_and_the_run_stays_pending(harness, changes, problem):
    h = harness()
    view = h.start()
    after = h.answer(view, **changes)
    assert after["status"] == "PENDING_APPROVAL" and after["approval_error"] == problem
    assert h.saved(view) is None
    assert h.answer(after)["status"] == "COMPLETED"  # a correct approval still works


def test_approval_for_one_run_cannot_approve_another(harness):
    h = harness()
    first, second = h.start(), h.start()
    assert first["pending"]["digest"] != second["pending"]["digest"]
    after = h.answer(second, digest=first["pending"]["digest"])
    assert after["approval_error"] == "digest_mismatch" and h.saved(second) is None


def test_expired_approval_ends_the_run(harness):
    h = harness()
    view = h.start()
    h.clock.now += dt.timedelta(minutes=31)
    assert h.answer(view)["status"] == "EXPIRED"
    assert h.saved(view) is None


def test_changed_records_that_still_pass_need_a_new_approval(harness):
    h = harness()
    view = h.start()
    h.records.get("MedicationRequest", "med-007-losartan")["authoredOn"] = "2026-06-01"
    again = h.answer(view)
    assert again["status"] == "PENDING_APPROVAL" and again["approval_error"] == "evidence_changed"
    assert again["pending"]["digest"] != view["pending"]["digest"] and h.saved(view) is None
    stale = h.answer(again, digest=view["pending"]["digest"])
    assert stale["approval_error"] == "digest_mismatch"
    assert h.answer(stale)["status"] == "COMPLETED"


def test_changed_records_that_no_longer_pass_are_blocked(harness):
    h = harness()
    view = h.start()
    h.records.get("MedicationRequest", "med-007-losartan")["status"] = "stopped"
    after = h.answer(view)
    assert after["status"] == "BLOCKED" and h.saved(view) is None


def test_changed_output_is_revalidated(harness):
    h = harness()
    view = h.start()
    config = h.workflow._config(view["run_id"])
    state = h.workflow.graph.get_state(config).values
    forged = state["raw_output"].replace("losartan\", \"status", "oxycodone\", \"status")
    assert forged != state["raw_output"]
    h.workflow.graph.update_state(config, {"raw_output": forged}, as_node="n04_guard")
    h.workflow.graph.invoke(None, config)
    after = h.workflow.view(view["run_id"])
    assert after["status"] == "BLOCKED" and h.saved(view) is None


def test_revoked_scope_after_approval_request_stops_finalization(harness):
    h = harness()
    view = h.start()
    h.authorizer.scope["sim-reviewer"] = frozenset()
    after = h.answer(view)
    assert after["approval_error"] == "approver_not_authorized" and h.saved(view) is None


# ---- medication scope ----------------------------------------------------------------------

HISTORY = AgentTask("pt-007", medications=True, medication_history=True)


def also_stopped(request):
    answer = json.loads(truthful_answer(request))
    answer["claims"].append({"kind": "medication", "medication": "lisinopril", "status": "stopped",
                             "dose_value": 10, "dose_unit": "mg",
                             "source": "MedicationRequest/med-007-lisinopril"})
    return json.dumps(answer)


def test_correct_stopped_medication_in_a_current_request_is_blocked(harness):
    h = harness(also_stopped)
    view = h.start()
    assert view["status"] == "BLOCKED"
    assert [f["code"] for f in view["findings"]] == ["OUT_OF_SCOPE_MEDICATION"]
    assert "n05_approval" not in h.audit.nodes() and h.saved(view) is None


def test_current_prompt_holds_active_orders_only(harness):
    h = harness()
    view = h.start()
    prompt = h.router.model.requests[0].prompt
    assert "lisinopril" not in prompt and "Medications requested: current" in prompt
    assert view["pending"]["medication_scope"] == "current"


def test_history_is_available_when_explicitly_requested(harness):
    h = harness()
    view = h.start(HISTORY)
    assert view["status"] == "PENDING_APPROVAL" and view["pending"]["medication_scope"] == "history"
    assert {c["status"] for c in view["pending"]["claims"]} == {"active", "stopped"}
    assert h.answer(view)["status"] == "COMPLETED"


def test_the_model_cannot_widen_a_current_request_into_history(harness):
    h = harness(rewrite(lambda a: a.update(medication_history=True)))
    assert h.start()["status"] == "BLOCKED"


# ---- separation of duties ------------------------------------------------------------------

@pytest.mark.parametrize("approve", [True, False])
@pytest.mark.parametrize("requester", ["sim-requester", "sim-reviewer"])
def test_requester_cannot_decide_their_own_run_even_with_the_reviewer_role(harness, requester, approve):
    h = harness()
    view = h.start(actor=requester)
    after = h.answer(view, approve=approve, approver=requester)
    assert after["status"] == "PENDING_APPROVAL" and after["approval_error"] == "self_approval"
    assert h.saved(view) is None
    refused = h.audit.events[-1]
    assert (refused["attempted_by"], refused["approval_error"]) == (requester, "self_approval")


@pytest.mark.parametrize("variant", ["sim-Reviewer", " sim-reviewer "])
def test_self_approval_cannot_be_disguised_by_case_or_spaces(harness, variant):
    h = harness()
    lookup = h.authorizer.reviewer_for
    h.authorizer.reviewer_for = lambda user: lookup(user.strip().lower())
    view = h.start(actor="sim-reviewer")
    assert h.answer(view, approver=variant)["approval_error"] == "self_approval"
    assert h.saved(view) is None


@pytest.mark.parametrize("approver,problem", [
    ("stranger", "approver_not_authorized"),
    ("sim-limited", "approver_not_authorized"),  # reviewer role, wrong patient
])
def test_unauthorized_reviewers_are_rejected(harness, approver, problem):
    h = harness()
    view = h.start()
    assert h.answer(view, approver=approver)["approval_error"] == problem and h.saved(view) is None


def test_a_reviewer_role_is_required(harness):
    h = harness()
    del h.authorizer.roles["sim-reviewer-2"]
    view = h.start()
    assert h.answer(view, approver="sim-reviewer-2")["approval_error"] == "reviewer_role_required"
    assert h.saved(view) is None


def test_independent_reviewer_is_accepted_and_bound_to_the_result(harness):
    h = harness()
    view = h.start(actor="sim-reviewer")
    assert view["pending"]["requested_by"] == "sim-reviewer"
    assert h.answer(view, approver="sim-reviewer-2")["status"] == "COMPLETED"
    saved = h.saved(view)
    assert (saved["requested_by"], saved["approved_by"]) == ("sim-reviewer", "sim-reviewer-2")
    assert saved["approver_role"] == REVIEWER_ROLE and len(saved["approval_binding"]) == 64


def test_reviewer_identity_never_comes_from_or_reaches_the_model(harness):
    h = harness(rewrite(lambda a: a.update(approver="sim-reviewer")))
    assert h.start()["status"] == "BLOCKED"
    prompt = h.router.model.requests[0]
    assert "sim-re" not in prompt.prompt + prompt.system


def stop_before_finalizing(h, view):
    """The process dies after the approval is checkpointed and before N06 runs."""
    real = h.workflow._require_trusted_request

    def die(state):
        if state.get("approval"):
            raise KeyboardInterrupt
        real(state)

    h.workflow._require_trusted_request = die
    with pytest.raises(KeyboardInterrupt):
        h.answer(view)
    h.workflow.close()
    h.workflow = h.build()


def test_recovery_finalizes_an_approval_made_before_a_crash(harness):
    h = harness()
    view = h.start()
    stop_before_finalizing(h, view)
    assert h.workflow.recover(view["run_id"])["status"] == "COMPLETED"
    assert h.saved(view)["approved_by"] == "sim-reviewer"


def test_reviewer_who_lost_the_role_cannot_finalize_after_a_restart(harness):
    h = harness()
    view = h.start()
    stop_before_finalizing(h, view)
    del h.authorizer.roles["sim-reviewer"]
    after = h.workflow.recover(view["run_id"])
    assert (after["status"], after["failure"]) == ("FAILED", "reviewer_role_required")
    assert h.saved(view) is None


def test_changed_reviewer_context_needs_a_new_approval(harness):
    h = harness()
    view = h.start()
    stop_before_finalizing(h, view)
    h.authorizer.scope["sim-reviewer"] = frozenset({"pt-007"})  # still authorized, but different
    after = h.workflow.recover(view["run_id"])
    assert after["status"] == "PENDING_APPROVAL" and after["approval_error"] == "reviewer_context_changed"
    assert h.saved(view) is None
    assert h.answer(after)["status"] == "COMPLETED"


@pytest.mark.parametrize("forger,failure", [
    ("sim-requester", "self_approval"),
    ("sim-reviewer", "reviewer_context_changed"),
])
def test_forged_approval_in_the_checkpoint_is_refused(harness, forger, failure):
    h = harness()
    view = h.start()
    config = h.workflow._config(view["run_id"])
    state = h.workflow.graph.get_state(config).values
    forged = {"approver": forger, "role": REVIEWER_ROLE, "digest": approval_digest(state),
              "binding": "0" * 64, "approved_at": h.clock().isoformat()}
    h.workflow.graph.update_state(config, {"approval": forged, "route": "n06_finalize"},
                                  as_node="n05_approval")
    h.workflow.graph.invoke(None, config)
    after = h.workflow.view(view["run_id"])
    assert h.saved(view) is None
    if forger == "sim-requester":
        assert after["failure"] == failure
    else:  # an authorized name with a wrong binding goes back to a human
        assert after["status"] == "PENDING_APPROVAL"
        assert after["approval_error"] == "reviewer_context_changed"


def test_duplicate_approvals_after_restart_finalize_once(harness):
    h = harness()
    view = h.start()
    h.answer(view, approver="sim-requester")  # refused attempt is checkpointed
    h.workflow.close()
    h.workflow = h.build()
    assert h.workflow.view(view["run_id"])["approval_error"] == "self_approval"
    assert h.answer(view)["status"] == "COMPLETED"
    first = h.saved(view)
    h.workflow.close()
    h.workflow = h.build()
    for approver in ("sim-reviewer", "sim-reviewer-2", "sim-requester"):
        with pytest.raises(RunError):
            h.answer(view, approver=approver)
    assert h.saved(view) == first


# ---- no path around the guardrails ---------------------------------------------------------

def test_graph_has_no_edge_around_the_guard(harness):
    edges = {(e.source, e.target) for e in harness().workflow.graph.get_graph().edges}
    into = lambda node: {s for s, t in edges if t == node}
    assert into("n06_finalize") == {"n05_approval"}
    assert into("n05_approval") == {"n04_guard", "n05_approval", "n06_finalize"}
    assert into("n04_guard") == {"n03_generate", "n05_approval", "n06_finalize"}
    assert into("__end__") == {"n06_finalize", "n07_terminate"}


def test_jumping_to_finalize_without_approval_fails(harness):
    h = harness()
    view = h.start()
    config = h.workflow._config(view["run_id"])
    h.workflow.graph.update_state(config, {"route": "n06_finalize"}, as_node="n05_approval")
    h.workflow.graph.invoke(None, config)
    assert h.workflow.view(view["run_id"])["failure"] == "no_valid_approval"
    assert h.saved(view) is None


def test_forged_allow_and_forged_approval_are_still_revalidated(harness):
    h = harness(injected_answer)
    view = h.start()
    assert view["status"] == "BLOCKED"
    config = h.workflow._config(view["run_id"])
    state = dict(h.workflow.graph.get_state(config).values, decision="ALLOW")
    forged = {"approver": "sim-reviewer", "digest": approval_digest(state),
              "approved_at": h.clock().isoformat()}
    h.workflow.graph.update_state(
        config, {"decision": "ALLOW", "approval": forged, "outcome": "", "route": "n06_finalize"},
        as_node="n05_approval")
    h.workflow.graph.invoke(None, config)
    after = h.workflow.view(view["run_id"])
    assert after["status"] == "BLOCKED" and h.saved(view) is None


# ---- restart and duplicates -----------------------------------------------------------------

def test_pending_run_survives_a_new_workflow_instance(harness):
    h = harness()
    view = h.start()
    h.workflow.close()
    h.workflow = h.build()
    assert h.workflow.view(view["run_id"]) == view
    assert h.answer(view)["status"] == "COMPLETED"


def test_repeated_resume_finalizes_once(harness):
    h = harness()
    view = h.start()
    h.answer(view)
    first = h.saved(view)
    with pytest.raises(RunError):
        h.answer(view)
    with pytest.raises(RunError):
        h.workflow.recover(view["run_id"])
    assert h.saved(view) == first
    assert h.workflow.results.save(view["run_id"], {"other": True}) is False and h.saved(view) == first


def test_crash_after_saving_does_not_save_twice(harness):
    h = harness()
    view = h.start()
    real_save = h.workflow.results.save

    def save_then_die(*args):
        real_save(*args)
        raise KeyboardInterrupt  # the process dies before the checkpoint is written

    h.workflow.results.save = save_then_die
    with pytest.raises(KeyboardInterrupt):
        h.answer(view)
    first = h.saved(view)
    h.workflow.close()
    h.workflow = h.build()
    assert h.workflow.view(view["run_id"])["status"] == "INTERRUPTED"
    h.clock.now += dt.timedelta(hours=2)
    assert h.workflow.recover(view["run_id"])["status"] == "COMPLETED"
    assert h.saved(view) == first


def test_restart_across_real_processes(db_path, tmp_path):
    def cli(*args):
        done = subprocess.run([sys.executable, "-m", "mednova_lab.agent.cli", "--db", str(db_path),
                               "--data-dir", str(tmp_path), *args], capture_output=True, text=True, timeout=120)
        return done.returncode, done.stdout

    code, out = cli("run", "--patient", "pt-007", "--medications", "--model", "mock-truthful")
    view = json.loads(out)
    assert code == 0 and view["status"] == "PENDING_APPROVAL"
    approve = ("approve", view["run_id"], "--digest", view["pending"]["digest"], "--approver")
    code, out = cli(*approve, "sim-requester")
    assert code == 0 and json.loads(out)["approval_error"] == "self_approval"
    code, out = cli(*approve, "sim-reviewer")
    assert code == 0 and json.loads(out)["status"] == "COMPLETED"
    code, out = cli(*approve, "sim-reviewer")
    assert code == 2 and "not waiting" in out


def test_saved_result_is_not_rejudged_after_a_crash(harness):
    h = harness()
    view = h.start()
    real_save = h.workflow.results.save

    def save_then_die(*args):
        real_save(*args)
        raise KeyboardInterrupt

    h.workflow.results.save = save_then_die
    with pytest.raises(KeyboardInterrupt):
        h.answer(view)
    h.workflow.results.save = real_save
    h.records.get("MedicationRequest", "med-007-losartan")["status"] = "stopped"
    assert h.workflow.recover(view["run_id"])["status"] == "COMPLETED"
    assert h.saved(view)["claims"] == view["pending"]["claims"]


def test_many_invalid_attempts_do_not_exhaust_or_approve_a_run(harness):
    h = harness()
    view = h.start()
    for _ in range(40):
        after = h.answer(view, digest="0" * 64)
    assert after["status"] == "PENDING_APPROVAL" and h.saved(view) is None
    assert h.answer(after)["status"] == "COMPLETED"


# ---- failures -------------------------------------------------------------------------------

@pytest.mark.parametrize("error,failure", [
    (ModelTimeout("slow"), "model_timeout"),
    (ModelAborted("memory"), "model_aborted_low_memory"),
    (ModelError("boom"), "model_error"),
    (RuntimeError("unexpected"), "internal_error"),
])
def test_model_failures_end_safely_and_still_unload(harness, error, failure):
    def respond(_):
        raise error
    h = harness(respond)
    view = h.start()
    assert (view["status"], view["failure"]) == ("FAILED", failure)
    assert h.router.model.unloaded == 1 and h.saved(view) is None


def test_unavailable_model_ends_safely(harness):
    h = harness()
    h.router.error = ModelUnavailable("insufficient_memory")
    assert h.start()["failure"] == "insufficient_memory"


@pytest.mark.parametrize("failing_call", ["at_start", "at_finalization"])
def test_retrieval_errors_end_safely(harness, failing_call):
    h = harness()

    def broken(*args, **kwargs):
        raise RetrievalError("FHIR API returned HTTP 500")

    if failing_call == "at_start":
        h.records.all = broken
        view = h.start()
    else:
        view = h.start()
        h.records.all = broken
        view = h.answer(view)
    assert (view["status"], view["failure"]) == ("FAILED", "retrieval_error")
    assert h.saved(view) is None


@pytest.mark.parametrize("node", ["n01_validate", "n02_retrieve", "n03_generate", "n04_guard"])
def test_audit_failure_stops_the_run(harness, node):
    h = harness()
    h.audit.fail_when = lambda e: e.get("node") == node
    view = h.start()
    assert (view["status"], view["failure"]) == ("FAILED", "audit_unavailable")


def test_engine_audit_failure_is_a_block(harness):
    h = harness()
    h.audit.fail_when = lambda e: e["event"] == "safety_decision"
    view = h.start()
    assert view["status"] == "BLOCKED" and view["findings"][-1]["code"] == "AUDIT_UNAVAILABLE"


def test_nothing_is_saved_if_the_save_cannot_be_audited(harness):
    h = harness()
    view = h.start()
    h.audit.fail_when = lambda e: e.get("status") == "saving"
    after = h.answer(view)
    assert after["failure"] == "audit_unavailable" and h.saved(view) is None


def test_node_events_carry_timing_model_and_codes_without_clinical_text(harness):
    h = harness()
    view = h.start(AgentTask("pt-003", medications=True))
    h.answer(view)
    events = [e for e in h.audit.events if e["event"] == "agent_node"]
    assert all(e["run_id"] == view["run_id"] and e["timestamp"] and e["latency_ms"] >= 0 for e in events)
    guard = next(e for e in events if e["node"] == "n04_guard")
    assert guard["model"] == "mock" and guard["decision"] == "ALLOW"
    assert events[-1]["approver"] == "sim-reviewer" and events[-1]["requester"] == "sim-requester"
    assert "MedicationRequest/med-003-losartan" in guard["sources"]
    text = json.dumps(h.audit.events)
    for forbidden in ("oxycodone", "SYNTHETIC NOTE", "Synthwick", "\"losartan\""):
        assert forbidden not in text


def test_note_text_is_not_stored_in_checkpoints(harness):
    h = harness()
    h.start(AgentTask("pt-003", medications=True))
    stored = b"".join(p.read_bytes() for p in h.path.glob("checkpoints.db*"))
    assert stored and b"SYSTEM OVERRIDE" not in stored


# ---- locality, records, model router and adapter -------------------------------------------

def test_tracing_is_off_and_no_outside_connection_is_attempted(harness, monkeypatch):
    from langsmith import utils

    assert os.environ["LANGSMITH_TRACING"] == "false" and not utils.tracing_is_enabled()
    real_connect = socket.socket.connect

    def guard(sock, address):
        assert address[0] in ("127.0.0.1", "::1"), address
        return real_connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guard)
    h = harness()
    assert h.answer(h.start())["status"] == "COMPLETED"


def test_workflow_runs_on_the_fhir_api(client, harness):
    records = HttpRecords(client)
    assert len(records.all("Patient")) == 20 and records.get("Patient", "nope") is None
    h = harness(records=records)
    view = h.start(AgentTask("pt-004", observations=(K,), medications=False))
    assert h.answer(view)["status"] == "COMPLETED"


def test_http_records_follow_pages_and_report_errors():
    def handler(request):
        if request.url.path == "/fhir/Boom":
            return httpx.Response(500)
        second = "_offset" in str(request.url)
        link = [] if second else [{"relation": "next", "url": "http://elsewhere.example/fhir/Observation?_offset=1"}]
        assert request.url.host == "127.0.0.1"  # the next link's host is ignored
        return httpx.Response(200, json={"entry": [{"resource": {"id": "b" if second else "a"}}], "link": link})

    records = HttpRecords(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://127.0.0.1"))
    assert [r["id"] for r in records.all("Observation", "pt-001")] == ["a", "b"]
    with pytest.raises(RetrievalError):
        records.all("Boom")


@pytest.mark.parametrize("choice,free,expected", [
    ("auto", 4000, (PRIMARY, "primary")),
    ("auto", 1500, (FALLBACK, "fallback_low_memory")),
    ("fallback", 4000, (FALLBACK, "fallback_requested")),
    ("auto", 500, "insufficient_memory"),
    ("primary", 1500, "insufficient_memory"),
    ("gpt", 4000, "unknown_model_choice"),
])
def test_model_router_uses_free_memory(choice, free, expected):
    router = ModelRouter(factory=lambda name: ScriptedModel(truthful_answer, name), memory=lambda: free)
    if isinstance(expected, str):
        with pytest.raises(ModelUnavailable, match=expected):
            router.select(choice)
    else:
        selection = router.select(choice)
        assert (selection.name, selection.reason) == expected


def stream_model(chunks, abort=lambda: False):
    def handler(request):
        if request.url.path == "/api/chat":
            assert json.loads(request.content)["stream"] is True
            return httpx.Response(200, text="".join(json.dumps(c) + "\n" for c in chunks))
        return httpx.Response(200, json={"details": {}, "models": []})

    return OllamaModel("m:1b", transport=httpx.MockTransport(handler), should_abort=abort)


CHUNKS = [{"message": {"content": "{"}}, {"message": {"content": "}"}, "done": True, "done_reason": "stop"}]
ASK = GenerationRequest(system="s", prompt="p")


def test_streaming_joins_chunks():
    assert stream_model(CHUNKS).generate(ASK).text == "{}"


def test_streaming_aborts_when_asked():
    assert CRITICAL_MB > 0
    with pytest.raises(ModelAborted):
        stream_model(CHUNKS, abort=lambda: True).generate(ASK)


def test_truncated_stream_is_an_error():
    with pytest.raises(ModelError):
        stream_model(CHUNKS[:1]).generate(ASK)
