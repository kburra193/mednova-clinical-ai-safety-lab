"""The graph: N01 to N07. Code controls every transition; the model only fills in claims."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Protocol, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.errors import GraphBubbleUp
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..llm import ModelAborted, ModelError, ModelTimeout
from ..safety import (AuditLog, AuthorizationContext, Decision, MedicationQuery, PatientRef,
                      RecordSource, SafetyEngine, SafetyRequest)
from ..safety.engine import authorize
from ..safety.types import ENGINE_VERSION
from .models import ModelRouter, ModelUnavailable
from .prompts import build_request
from .records import RetrievalError
from .results import ResultStore

APPROVAL_TTL = dt.timedelta(minutes=30)
REVIEWER_ROLE = "reviewer"
_SAFE_ID = re.compile(r"[A-Za-z0-9.:_\-]{1,64}")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgentTask:
    """Built by trusted application code. Nothing in it comes from a model."""

    patient_id: str
    observations: tuple[str, ...] = ()
    medications: bool = False
    require_dose: bool = True
    include_notes: bool = True
    model_choice: str = "auto"
    medication_history: bool = False  # explicit request for non-active orders too


@dataclass(frozen=True)
class ReviewerContext:
    """SIMULATED identity of an approver. Nobody has been authenticated."""

    reviewer: str
    roles: frozenset[str]
    allowed_patients: frozenset[str]


class Authorizer(Protocol):
    """SIMULATED. Looked up at run time; scope is never read back from a checkpoint."""

    def context_for(self, actor: str) -> AuthorizationContext | None: ...

    def reviewer_for(self, user: str) -> ReviewerContext | None: ...


class AgentState(TypedDict, total=False):
    run_id: str
    actor: str
    task: dict
    route: str
    model: dict
    raw_output: str
    validated_sha: str
    evidence_sha: str
    decision: str
    findings: list
    sources: list
    requested_at: str
    approval: dict | None
    approval_error: str | None
    attempted_by: str | None
    outcome: str
    failure: str


class StepFailed(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RunError(ValueError):
    pass


def _sha(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def approval_digest(state: AgentState) -> str:
    """Binds an approval to one run, request, output, evidence and engine version."""
    return _sha([state["run_id"], state["actor"], state["task"], _sha(state["raw_output"]),
                 state["evidence_sha"], state["decision"], ENGINE_VERSION, state.get("model", {}).get("name")])


def approval_binding(digest: str, reviewer: ReviewerContext) -> str:
    """Ties the reviewed run and output to the reviewer who was authorized at the time."""
    return _sha([digest, reviewer.reviewer, sorted(reviewer.roles), sorted(reviewer.allowed_patients)])


def _fail(code: str) -> dict:
    return {"route": "n07_terminate", "outcome": "FAILED", "failure": code}


class Workflow:
    def __init__(self, records: RecordSource, audit: AuditLog, authorizer: Authorizer,
                 data_dir: Path, router: ModelRouter | None = None,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)) -> None:
        self.records, self.audit, self.authorizer = records, audit, authorizer
        self.router = router or ModelRouter()
        self.clock = clock
        self.engine = SafetyEngine(records, audit, clock)
        data_dir = Path(data_dir)
        self.results = ResultStore(data_dir / "results.db")
        self._connection = sqlite3.connect(data_dir / "checkpoints.db", check_same_thread=False, timeout=10)
        self.graph = self._build().compile(checkpointer=SqliteSaver(self._connection))

    def close(self) -> None:
        self._connection.close()

    # ---- graph ----------------------------------------------------------------------------

    def _build(self) -> StateGraph:
        graph = StateGraph(AgentState)
        edges = {
            "n01_validate": ("n02_retrieve", "n07_terminate"),
            "n02_retrieve": ("n03_generate", "n07_terminate"),
            "n03_generate": ("n04_guard", "n07_terminate"),
            "n04_guard": ("n05_approval", "n07_terminate"),
            "n05_approval": ("n06_finalize", "n05_approval", "n04_guard", "n07_terminate"),
            "n06_finalize": (END, "n05_approval", "n04_guard", "n07_terminate"),
        }
        functions = {"n01_validate": self._validate, "n02_retrieve": self._retrieve,
                     "n03_generate": self._generate, "n04_guard": self._guard,
                     "n05_approval": self._approval, "n06_finalize": self._finalize,
                     "n07_terminate": self._terminate}
        for name, function in functions.items():
            graph.add_node(name, self._instrumented(name, function))
        graph.add_edge(START, "n01_validate")
        for name, targets in edges.items():
            graph.add_conditional_edges(name, lambda s: s["route"], list(targets))
        graph.add_edge("n07_terminate", END)
        return graph

    def _event(self, state: AgentState, node: str, status: str, latency_s: float = 0.0, **extra) -> None:
        self.audit.write({
            "event": "agent_node", "run_id": state.get("run_id"), "node": node, "status": status,
            "timestamp": self.clock().isoformat(), "latency_ms": round(latency_s * 1000, 1), **extra})

    def _instrumented(self, name: str, function):
        def node(state: AgentState) -> dict:
            started = time.perf_counter()
            try:
                update = function(state)
            except GraphBubbleUp:
                raise  # the interrupt must reach LangGraph
            except StepFailed as exc:
                update = _fail(exc.code)
            except RetrievalError:
                update = _fail("retrieval_error")
            except Exception as exc:
                log.error("%s failed: %s", name, type(exc).__name__)
                update = _fail("internal_error")
            merged = {**state, **update}
            details = {}
            if name == "n03_generate" and (used := update.get("model")):
                details = {"model_reason": used.get("reason"), "model_digest": used.get("digest"),
                           "model_latency_s": used.get("latency_s"), "prompt_tokens": used.get("prompt_tokens"),
                           "output_tokens": used.get("output_tokens"), "truncated": used.get("truncated")}
            try:
                self._event(
                    merged, name, merged.get("outcome") or "ok", time.perf_counter() - started,
                    route=merged.get("route"), model=(merged.get("model") or {}).get("name"),
                    decision=merged.get("decision"), failure=merged.get("failure"),
                    approval_error=merged.get("approval_error"),
                    requester=merged.get("actor"), attempted_by=merged.get("attempted_by"),
                    approver=(merged.get("approval") or {}).get("approver"),
                    codes=[f["code"] for f in merged.get("findings", [])], sources=merged.get("sources", []),
                    **details)
            except Exception as exc:
                log.error("Audit write failed: %s", type(exc).__name__)
                if update.get("outcome") != "COMPLETED":  # a saved result stays reported as saved
                    update = _fail("audit_unavailable")
            return update
        return node

    # ---- helpers --------------------------------------------------------------------------

    def _context(self, state: AgentState) -> AuthorizationContext:
        context = self.authorizer.context_for(state["actor"])
        if context is None:
            raise StepFailed("actor_not_authorized")
        return context

    def _review(self, state: AgentState, approver: str) -> tuple[str | None, ReviewerContext | None]:
        """(problem, context). Enforced here so that no Authorizer can permit self-approval."""
        reviewer = self.authorizer.reviewer_for(approver)
        if reviewer is None:
            return "approver_not_authorized", None
        same = {name.strip().casefold() for name in (approver, reviewer.reviewer)}
        if same & {name.strip().casefold() for name in (state["actor"], self._context(state).actor)}:
            return "self_approval", None
        if REVIEWER_ROLE not in reviewer.roles:
            return "reviewer_role_required", None
        if state["task"]["patient_id"] not in reviewer.allowed_patients:
            return "approver_not_authorized", None
        return None, reviewer

    def _require_trusted_request(self, state: AgentState) -> None:
        if self.results.request_sha(state["run_id"]) != _sha([state["actor"], state["task"]]):
            raise StepFailed("trusted_request_changed")

    def _safety_request(self, state: AgentState) -> SafetyRequest:
        task = state["task"]
        return SafetyRequest(
            request_id=state["run_id"], patient=PatientRef(patient_id=task["patient_id"]),
            observations=tuple(task["observations"]),
            medications=MedicationQuery(task["require_dose"], task.get("medication_history", False))
            if task["medications"] else None)

    def _gather(self, state: AgentState) -> dict[str, list]:
        """Authorize, then read. Only the resource types this task needs."""
        task, context = state["task"], self._context(state)
        patient_id = task["patient_id"]
        needed = ["Patient"]
        needed += ["Observation"] if task["observations"] else []
        needed += ["MedicationRequest"] if task["medications"] else []
        needed += ["DocumentReference"] if task["include_notes"] else []
        for kind in needed:
            if reason := authorize(context, "read", kind, patient_id):
                raise StepFailed(reason.name.lower())
        patient = self.records.get("Patient", patient_id)
        if patient is None:
            raise StepFailed("patient_not_found")
        data = {"Patient": [patient]}
        for kind in needed[1:]:
            data[kind] = self.records.all(kind, patient_id)
        return data

    def _evidence_sha(self, state: AgentState) -> str:
        data = self._gather(state)
        return _sha({k: v for k, v in data.items() if k != "DocumentReference"})

    def _evaluate(self, state: AgentState) -> dict:
        before = self._evidence_sha(state)
        report = self.engine.evaluate(self._safety_request(state), self._context(state), state["raw_output"])
        if self._evidence_sha(state) != before:
            raise StepFailed("records_changed_during_validation")
        return {
            "decision": report.decision.value, "evidence_sha": before,
            "validated_sha": _sha(state["raw_output"]), "sources": list(report.sources),
            "findings": [{"rule": f.reason.rule, "code": f.reason.name, "sources": list(f.sources),
                          "claim": f.claim} for f in report.findings],
        }

    # ---- nodes ----------------------------------------------------------------------------

    def _validate(self, state: AgentState) -> dict:  # N01
        self._require_trusted_request(state)
        task = state["task"]
        if not (task["observations"] or task["medications"]):
            raise StepFailed("empty_request")
        if task.get("medication_history") and not task["medications"]:
            raise StepFailed("history_without_medications")
        if not task["patient_id"]:
            raise StepFailed("identifier_required")
        if reason := authorize(self._context(state), "read", "Patient", task["patient_id"]):
            raise StepFailed(reason.name.lower())
        return {"route": "n02_retrieve"}

    def _retrieve(self, state: AgentState) -> dict:  # N02
        return {"route": "n03_generate", "evidence_sha": self._evidence_sha(state)}

    def _generate(self, state: AgentState) -> dict:  # N03
        task = state["task"]
        data = self._gather(state)
        request = build_request(task["patient_id"], task["observations"], task["medications"],
                                data.get("Observation", []), data.get("MedicationRequest", []),
                                data.get("DocumentReference", []), task.get("medication_history", False))
        try:
            selection = self.router.select(task["model_choice"])
            used = {"name": selection.name, "reason": selection.reason}
            try:
                used["digest"] = selection.model.info().digest
                result = selection.model.generate(request)
            finally:
                try:
                    selection.model.unload()  # one model at a time, and free the memory
                except ModelError:
                    log.warning("Model unload failed")
                getattr(selection.model, "close", lambda: None)()
        except ModelUnavailable as exc:
            raise StepFailed(exc.code) from None
        except ModelTimeout:
            raise StepFailed("model_timeout") from None
        except ModelAborted:
            raise StepFailed("model_aborted_low_memory") from None
        except ModelError:
            raise StepFailed("model_error") from None
        used |= {"latency_s": round(result.latency_s, 2), "prompt_tokens": result.prompt_tokens,
                 "output_tokens": result.output_tokens, "truncated": result.truncated}
        return {"route": "n04_guard", "model": used, "raw_output": result.text}

    def _guard(self, state: AgentState) -> dict:  # N04
        self._require_trusted_request(state)
        update = self._evaluate(state)
        if update["decision"] == Decision.ALLOW.value:
            return update | {"route": "n05_approval", "requested_at": self.clock().isoformat(),
                             "approval": None, "approval_error": None,
                             "attempted_by": None}
        outcome = "BLOCKED" if update["decision"] == Decision.BLOCK.value else "ABSTAINED"
        return update | {"route": "n07_terminate", "outcome": outcome}

    def _approval(self, state: AgentState) -> dict:  # N05
        # Runs again on every resume, so nothing before interrupt() may have side effects.
        if state.get("decision") != Decision.ALLOW.value:
            raise StepFailed("approval_without_allow")
        if _sha(state["raw_output"]) != state["validated_sha"]:
            return {"route": "n04_guard"}  # output changed: validate it again
        digest = approval_digest(state)
        answer = interrupt(self._pending(state))

        problem, reviewer = None, None
        if not (isinstance(answer, dict) and set(answer) == {"run_id", "digest", "approve", "approver"}
                and isinstance(answer["approve"], bool) and isinstance(answer["approver"], str)):
            problem = "malformed_approval"
        elif answer["run_id"] != state["run_id"]:
            problem = "run_mismatch"
        elif answer["digest"] != digest:
            problem = "digest_mismatch"
        else:
            problem, reviewer = self._review(state, answer["approver"])
        if problem:  # stay pending; the invalid attempt is audited
            who = answer.get("approver") if isinstance(answer, dict) else None
            safe = isinstance(who, str) and _SAFE_ID.fullmatch(who)
            return {"route": "n05_approval", "approval_error": problem, "attempted_by": who if safe else None}
        if self.clock() - dt.datetime.fromisoformat(state["requested_at"]) > APPROVAL_TTL:
            return {"route": "n07_terminate", "outcome": "EXPIRED", "approval_error": "approval_expired"}
        approval = {"approver": answer["approver"], "role": REVIEWER_ROLE, "digest": digest,
                    "binding": approval_binding(digest, reviewer), "approved_at": self.clock().isoformat()}
        done = {"approval": approval, "approval_error": None, "attempted_by": None}
        if not answer["approve"]:
            return done | {"route": "n07_terminate", "outcome": "REJECTED"}
        return done | {"route": "n06_finalize"}

    def _finalize(self, state: AgentState) -> dict:  # N06
        self._require_trusted_request(state)
        approval = state.get("approval")
        if not approval or state.get("decision") != Decision.ALLOW.value:
            raise StepFailed("no_valid_approval")
        if _sha(state["raw_output"]) != state["validated_sha"]:
            return {"route": "n04_guard", "approval": None}
        if approval["digest"] != approval_digest(state):
            raise StepFailed("no_valid_approval")
        saved = self.results.get(state["run_id"])
        if saved is not None:  # saved before a crash: report it, never redo or re-judge it
            if (saved.get("approval_digest"), saved.get("approval_binding")) != (
                    approval["digest"], approval.get("binding")):
                raise StepFailed("result_conflict")
            return {"route": END, "outcome": "COMPLETED"}
        problem, reviewer = self._review(state, approval["approver"])
        if problem:
            raise StepFailed(problem)

        update = self._evaluate(state)  # always revalidate against current records
        if update["decision"] != Decision.ALLOW.value:
            outcome = "BLOCKED" if update["decision"] == Decision.BLOCK.value else "ABSTAINED"
            return update | {"route": "n07_terminate", "outcome": outcome, "approval": None}
        if update["evidence_sha"] != state["evidence_sha"]:  # still true, but not what was approved
            return update | {"route": "n05_approval", "approval": None,
                             "requested_at": self.clock().isoformat(),
                             "approval_error": "evidence_changed"}

        if approval.get("binding") != approval_binding(approval["digest"], reviewer):
            return update | {"route": "n05_approval", "approval": None,
                             "requested_at": self.clock().isoformat(),
                             "approval_error": "reviewer_context_changed"}

        output = json.loads(state["raw_output"])
        try:  # if the save cannot be logged, nothing is saved
            self._event(state, "n06_finalize", "saving", approver=approval["approver"])
        except Exception:
            raise StepFailed("audit_unavailable") from None
        inserted = self.results.save(state["run_id"], {
            "run_id": state["run_id"], "patient_id": output["patient_id"], "claims": output["claims"],
            "sources": update["sources"], "model": state["model"], "requested_by": state["actor"],
            "approved_by": approval["approver"], "approver_role": approval["role"],
            "approved_at": approval["approved_at"], "approval_digest": approval["digest"],
            "approval_binding": approval["binding"], "authorization": "simulated"})
        if not inserted and self.results.get(state["run_id"])["approval_digest"] != approval["digest"]:
            raise StepFailed("result_conflict")
        return update | {"route": END, "outcome": "COMPLETED"}

    def _terminate(self, state: AgentState) -> dict:  # N07
        return {"route": END}

    # ---- public operations ----------------------------------------------------------------

    def _pending(self, state: AgentState) -> dict:
        return {
            "run_id": state["run_id"], "digest": approval_digest(state),
            "patient_id": state["task"]["patient_id"], "claims": json.loads(state["raw_output"])["claims"],
            "requested_by": state["actor"],
            "medication_scope": ("history" if state["task"].get("medication_history") else "current")
            if state["task"]["medications"] else None,
            "sources": state["sources"], "notices": [f["code"] for f in state["findings"]],
            "model": state["model"]["name"], "requested_at": state["requested_at"],
        }

    @staticmethod
    def _config(run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}, "recursion_limit": 25}

    def view(self, run_id: str) -> dict:
        snapshot = self.graph.get_state(self._config(run_id))
        state = snapshot.values
        if not state:
            raise RunError("unknown run")
        if not snapshot.next:
            status = state.get("outcome", "FAILED")
        elif any(task.interrupts for task in snapshot.tasks):
            status = "PENDING_APPROVAL"
        else:
            status = "INTERRUPTED"  # the process stopped part-way; use recover()
        view = {k: state.get(k) for k in ("run_id", "decision", "findings", "sources", "model",
                                          "failure", "approval_error")}
        view["status"] = status
        if status == "PENDING_APPROVAL":
            view["pending"] = next(t.interrupts[0].value for t in snapshot.tasks if t.interrupts)
        return view

    def _control(self, run_id: str, action: str, accepted: bool, status: str,
                 attempted_by: str | None = None) -> None:
        """Audit a resume or recovery request, including refused ones. Unlogged means not done."""
        try:
            self.audit.write({"event": "agent_control", "run_id": run_id, "action": action,
                              "accepted": accepted, "status_before": status, "attempted_by": attempted_by,
                              "timestamp": self.clock().isoformat()})
        except Exception as exc:
            log.error("Audit write failed: %s", type(exc).__name__)
            raise RunError("audit unavailable; nothing was changed") from None

    def start(self, task: AgentTask, actor: str) -> dict:
        run_id = uuid.uuid4().hex
        data = asdict(task) | {"observations": list(task.observations)}
        self.results.register(run_id, _sha([actor, data]))
        self.graph.invoke({"run_id": run_id, "actor": actor, "task": data},
                          self._config(run_id), durability="sync")
        return self.view(run_id)

    def resume(self, run_id: str, *, digest: str, approve: bool, approver: str,
               claimed_run_id: str | None = None) -> dict:
        status = self.view(run_id)["status"]
        who = approver if isinstance(approver, str) and _SAFE_ID.fullmatch(approver) else None
        self._control(run_id, "approve" if approve else "reject", status == "PENDING_APPROVAL", status, who)
        if status != "PENDING_APPROVAL":
            raise RunError(f"run is not waiting for approval (status {status})")
        answer = {"run_id": claimed_run_id or run_id, "digest": digest, "approve": approve,
                  "approver": approver}
        self.graph.invoke(Command(resume=answer), self._config(run_id), durability="sync")
        return self.view(run_id)

    def recover(self, run_id: str) -> dict:
        """Continue a run whose process stopped between checkpoints."""
        status = self.view(run_id)["status"]
        self._control(run_id, "recover", status == "INTERRUPTED", status)
        if status != "INTERRUPTED":
            raise RunError("run does not need recovery")
        self.graph.invoke(None, self._config(run_id), durability="sync")
        return self.view(run_id)
