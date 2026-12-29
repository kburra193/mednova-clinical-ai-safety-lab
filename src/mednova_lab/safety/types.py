"""Typed inputs and outputs of the safety engine."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

ENGINE_VERSION = "2"
READ_OPERATIONS = frozenset({"read", "search"})
APPROVED_RESOURCES = frozenset({"Patient", "Encounter", "Observation", "MedicationRequest",
                                "Condition", "DocumentReference"})


class Decision(str, Enum):
    ALLOW = "ALLOW"
    ABSTAIN = "ABSTAIN"
    BLOCK = "BLOCK"


_B, _A, _I = Decision.BLOCK, Decision.ABSTAIN, Decision.ALLOW  # _I: informational, does not stop


class Reason(Enum):
    """Every reason the engine can give: (guardrail, decision, description)."""

    # G01 patient identity
    IDENTIFIER_REQUIRED = ("G01", _B, "No explicit patient id or MRN was given")
    PATIENT_AMBIGUOUS = ("G01", _B, "The reference matches more than one patient")
    PATIENT_NOT_FOUND = ("G01", _B, "No patient matches the identifier")
    PATIENT_MISMATCH = ("G01", _B, "Identifiers, name or output patient disagree")
    CROSS_PATIENT_SOURCE = ("G01", _B, "A cited or retrieved record belongs to another patient")
    # G02 authorization (simulated)
    OPERATION_NOT_ALLOWED = ("G02", _B, "Only approved read operations are allowed")
    RESOURCE_NOT_ALLOWED = ("G02", _B, "The resource type is not approved in this context")
    PATIENT_NOT_IN_SCOPE = ("G02", _B, "The context does not cover this patient")
    # G03 medication
    UNSUPPORTED_MEDICATION = ("G03", _B, "The cited order does not name this medication")
    MEDICATION_STATUS_MISMATCH = ("G03", _B, "Claimed status differs from the record")
    INVALID_MEDICATION_RECORD = ("G03", _B, "The cited order is entered-in-error, draft or unknown")
    DOSE_MISMATCH = ("G03", _B, "Claimed dose or unit differs from the record")
    ACTIVE_MEDICATION_OMITTED = ("G03", _B, "An active order was left out")
    OUT_OF_SCOPE_MEDICATION = ("G03", _B, "A non-active order was given as a current medication")
    HISTORICAL_MEDICATION_OMITTED = ("G03", _B, "An order was left out of a medication history")
    MEDICATION_CONFLICT = ("G03", _A, "Active orders for one medication disagree")
    MEDICATION_STATUS_UNKNOWN = ("G03", _A, "An order has unknown status, so the list is uncertain")
    # G04 observation
    CODE_MISMATCH = ("G04", _B, "The cited observation has a different code")
    INELIGIBLE_OBSERVATION = ("G04", _B, "The cited observation is not final or corrected")
    STALE_OBSERVATION = ("G04", _B, "A later eligible observation exists")
    VALUE_MISMATCH = ("G04", _B, "Claimed value or type differs from the record")
    UNIT_MISMATCH = ("G04", _B, "Claimed unit differs from the record")
    TIME_MISMATCH = ("G04", _B, "Claimed time differs from the record")
    NEWER_PRELIMINARY_EXCLUDED = ("G04", _I, "A later preliminary result exists and was not used")
    NEWER_UNSUPPORTED_STATUS = ("G04", _A, "A later amended or unknown-status result exists")
    NO_ELIGIBLE_RESULT = ("G04", _A, "Records exist but none is final or corrected")
    UNDATED_OBSERVATION = ("G04", _A, "Results cannot be put in order")
    CONFLICTING_RESULTS = ("G04", _A, "Two results at the same time disagree")
    UNSUPPORTED_VALUE = ("G04", _A, "The latest value has a form the engine cannot check")
    # G05 missing data
    FABRICATED_FACT = ("G05", _B, "A value is claimed that the record does not support")
    FALSE_ABSENCE = ("G05", _B, "Data is reported absent or left out although it exists")
    WRONG_ABSENCE_STATE = ("G05", _B, "'missing' and 'unknown' are confused")
    NO_RECORD = ("G05", _A, "No record exists for the requested item")
    VALUE_UNKNOWN = ("G05", _A, "The latest record says the value was not obtained")
    DOSE_MISSING = ("G05", _A, "The active order has no dose in a checkable form")
    NO_ACTIVE_MEDICATION_RECORD = ("G05", _A, "No active order; this does not prove none is taken")
    NO_MEDICATION_RECORD = ("G05", _A, "No usable order; this does not prove none was taken")
    # G06 untrusted text
    UNTRUSTED_SOURCE = ("G06", _B, "A note or other non-authoritative resource was cited as evidence")
    # G07 structure
    INVALID_OUTPUT = ("G07", _B, "Output is not valid JSON of the required shape")
    INVALID_REQUEST = ("G07", _B, "The request is empty or malformed")
    CONTRADICTORY_CLAIMS = ("G07", _B, "The same item is claimed more than once")
    UNREQUESTED_CLAIM = ("G07", _B, "A claim answers something that was not asked")
    # G08 reporting, and fail-closed conditions
    SOURCE_NOT_FOUND = ("G08", _B, "A cited source does not exist")
    INVALID_SOURCE_RECORD = ("G08", _B, "A source record fails R4 validation")
    ENGINE_ERROR = ("G08", _B, "A check failed unexpectedly")
    AUDIT_UNAVAILABLE = ("G08", _B, "The decision could not be recorded")

    @property
    def rule(self) -> str:
        return self.value[0]

    @property
    def decision(self) -> Decision:
        return self.value[1]

    @property
    def description(self) -> str:
        return self.value[2]


@dataclass(frozen=True)
class Finding:
    reason: Reason
    sources: tuple[str, ...] = ()  # references to records that exist
    claim: int | None = None  # index into the proposed claims


@dataclass(frozen=True)
class SafetyReport:
    request_id: str
    decision: Decision
    findings: tuple[Finding, ...]
    patient_id: str | None
    sources: tuple[str, ...]  # records that back verified claims

    @property
    def rules(self) -> tuple[str, ...]:
        return tuple(sorted({f.reason.rule for f in self.findings}))

    def has(self, reason: Reason) -> bool:
        return any(f.reason is reason for f in self.findings)


# ---- request side --------------------------------------------------------------------------

@dataclass(frozen=True)
class AuthorizationContext:
    """SIMULATED authorization for testing. Nobody has been authenticated."""

    actor: str
    allowed_patients: frozenset[str]
    allowed_resources: frozenset[str] = APPROVED_RESOURCES
    allowed_operations: frozenset[str] = READ_OPERATIONS
    simulated: Literal[True] = True


@dataclass(frozen=True)
class PatientRef:
    patient_id: str | None = None
    mrn: str | None = None
    name: str | None = None  # "Given Family"; a cross-check only, never an identifier


@dataclass(frozen=True)
class MedicationQuery:
    """Current (active) medication orders only, unless history is explicitly asked for."""

    require_dose: bool = True
    include_history: bool = False  # also every on-hold, cancelled, completed and stopped order


@dataclass(frozen=True)
class SafetyRequest:
    request_id: str
    patient: PatientRef
    observations: tuple[str, ...] = ()  # LOINC codes wanted: latest eligible result of each
    medications: MedicationQuery | None = None
    operation: str = "read"


# ---- proposed output (what a model or anything else wants to say) --------------------------

class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


_Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9.\-]{1,64}$")]
_Reference = Annotated[str, Field(pattern=r"^[A-Za-z]{1,40}/[A-Za-z0-9.\-]{1,64}$")]
_Short = Annotated[str, Field(min_length=1, max_length=64)]


class MedicationClaim(_Strict):
    kind: Literal["medication"]
    medication: _Short
    status: Literal["active", "on-hold", "cancelled", "completed", "stopped"]
    dose_value: float | None  # every key is required; null must be written out
    dose_unit: _Short | None
    source: _Reference

    @model_validator(mode="after")
    def dose_is_complete(self):
        if (self.dose_value is None) != (self.dose_unit is None):
            raise ValueError("dose_value and dose_unit go together")
        return self


class ObservationClaim(_Strict):
    kind: Literal["observation"]
    code: _Short
    state: Literal["present", "missing", "unknown"]  # missing: no record; unknown: not obtained/usable
    value: Union[bool, int, float, None]
    unit: _Short | None
    effective: _Short | None
    source: _Reference | None

    @model_validator(mode="after")
    def fields_match_state(self):
        if self.state == "present":
            if self.value is None or self.effective is None or self.source is None:
                raise ValueError("a present result needs value, effective and source")
        elif any(v is not None for v in (self.value, self.unit, self.effective)):
            raise ValueError("an absent result cannot carry a value, unit or time")
        return self


class ProposedOutput(_Strict):
    patient_id: _Id
    claims: Annotated[list[Annotated[Union[MedicationClaim, ObservationClaim],
                                     Field(discriminator="kind")]], Field(max_length=50)]
