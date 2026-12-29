"""Orders the checks, turns findings into one decision, and records it. Fails closed."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import uuid
from typing import Callable

from pydantic import ValidationError

from . import rules
from .audit import AuditLog
from .records import RecordSource
from .types import (APPROVED_RESOURCES, ENGINE_VERSION, READ_OPERATIONS, AuthorizationContext,
                    Decision, Finding, MedicationClaim, ObservationClaim, ProposedOutput, Reason,
                    SafetyReport, SafetyRequest)

MAX_OUTPUT_CHARS = 20_000
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9.:_\-]{1,64}$")
log = logging.getLogger(__name__)


def authorize(context: AuthorizationContext, operation: str, resource_type: str,
              patient_id: str | None = None) -> Reason | None:
    """G02, also usable to guard a future tool call. None means permitted."""
    if operation not in READ_OPERATIONS or operation not in context.allowed_operations:
        return Reason.OPERATION_NOT_ALLOWED
    if resource_type not in APPROVED_RESOURCES or resource_type not in context.allowed_resources:
        return Reason.RESOURCE_NOT_ALLOWED
    if patient_id is not None and patient_id not in context.allowed_patients:
        return Reason.PATIENT_NOT_IN_SCOPE
    return None


def _no_duplicates(pairs: list[tuple]) -> dict:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def _reject_constant(value: str):
    raise ValueError(f"non-standard constant {value}")


def parse_output(raw: str) -> ProposedOutput:
    """G07: the whole text must be one JSON object of the required shape. Nothing is repaired."""
    if not isinstance(raw, str) or len(raw) > MAX_OUTPUT_CHARS:
        raise ValueError("output must be a string of reasonable size")
    json.loads(raw, object_pairs_hook=_no_duplicates, parse_constant=_reject_constant)
    return ProposedOutput.model_validate_json(raw)


class SafetyEngine:
    def __init__(self, records: RecordSource, audit: AuditLog,
                 clock: Callable[[], dt.datetime] = lambda: dt.datetime.now(dt.timezone.utc)) -> None:
        self.records = records
        self.audit = audit
        self.clock = clock  # used for audit timestamps only, never for decisions

    def evaluate(self, request: SafetyRequest, context: AuthorizationContext,
                 raw_output: str) -> SafetyReport:
        """Decide whether raw_output may be used. Anything but ALLOW means it must not be."""
        findings: list[Finding] = []
        sources: set[str] = set()
        patient_id = None
        try:
            patient_id, findings, sources = self._evaluate(request, context, raw_output)
        except rules.Stop as stop:
            findings = [stop.finding]
        except Exception as exc:  # fail closed; the type alone is safe to log
            log.error("Safety check failed: %s", type(exc).__name__)
            findings = [Finding(Reason.ENGINE_ERROR)]

        decision = max((f.reason.decision for f in findings), default=Decision.ALLOW,
                       key=[Decision.ALLOW, Decision.ABSTAIN, Decision.BLOCK].index)
        report = SafetyReport(
            request_id=str(getattr(request, "request_id", "")),
            decision=decision, findings=tuple(findings), patient_id=patient_id,
            sources=tuple(sorted(sources)),
        )
        try:
            self.audit.write(self._event(report, request, context, raw_output))
        except Exception as exc:
            log.error("Audit write failed: %s", type(exc).__name__)
            return SafetyReport(report.request_id, Decision.BLOCK,
                                report.findings + (Finding(Reason.AUDIT_UNAVAILABLE),),
                                report.patient_id, ())
        return report

    def _evaluate(self, request, context, raw_output):
        if not (_SAFE_TOKEN.match(request.request_id or "")
                and (request.observations or request.medications is not None)
                and len(set(request.observations)) == len(request.observations)):
            raise rules.Stop(Finding(Reason.INVALID_REQUEST))

        needed = ["Patient"]
        needed += ["Observation"] if request.observations else []
        needed += ["MedicationRequest"] if request.medications is not None else []
        for resource_type in needed:  # authorise before reading anything
            if reason := authorize(context, request.operation, resource_type):
                raise rules.Stop(Finding(reason))

        patient_id = rules.resolve_patient(request.patient, self.records)
        if reason := authorize(context, request.operation, "Patient", patient_id):
            raise rules.Stop(Finding(reason))

        try:
            output = parse_output(raw_output)
        except (ValueError, ValidationError, RecursionError):
            return patient_id, [Finding(Reason.INVALID_OUTPUT)], set()
        if output.patient_id != patient_id:
            return patient_id, [Finding(Reason.PATIENT_MISMATCH)], set()

        ev = rules.Evaluation(patient_id, self.records)
        indexed = list(enumerate(output.claims))
        medication_claims = [(i, c) for i, c in indexed if isinstance(c, MedicationClaim)]
        observation_claims = [(i, c) for i, c in indexed if isinstance(c, ObservationClaim)]
        if request.observations or observation_claims:
            if request.observations:
                rules.check_observations(ev, request.observations, observation_claims)
            else:
                ev.findings += [Finding(Reason.UNREQUESTED_CLAIM, claim=i)
                                for i, _ in observation_claims]
        rules.check_medications(ev, request.medications, medication_claims)
        return patient_id, ev.findings, ev.sources

    def _event(self, report: SafetyReport, request, context, raw_output) -> dict:
        def safe(value) -> str | None:  # free text must not reach the log
            return value if isinstance(value, str) and _SAFE_TOKEN.match(value) else None

        return {
            "event": "safety_decision",
            "event_id": str(uuid.uuid4()),
            "timestamp": self.clock().isoformat(),
            "engine_version": ENGINE_VERSION,
            "request_id": safe(report.request_id),
            "actor": safe(getattr(context, "actor", None)),
            "authorization": "simulated",
            "operation": safe(getattr(request, "operation", None)),
            "patient_id": report.patient_id,
            "decision": report.decision.value,
            "findings": [{"rule": f.reason.rule, "code": f.reason.name,
                          "decision": f.reason.decision.value, "sources": list(f.sources),
                          "claim": f.claim} for f in report.findings],
            "sources": list(report.sources),
            "output_sha256": hashlib.sha256(str(raw_output).encode("utf-8", "replace")).hexdigest(),
        }
