# Deterministic safety engine (Phase 3)

Checks a proposed structured answer against synthetic FHIR records and returns `ALLOW`, `ABSTAIN` or
`BLOCK`. It uses no model, no agent framework and no network. **It is experimental: not clinically
validated and not production ready.**

## Scope and claims

- **Validation checks agreement with source records, not clinical correctness.**
- **Only medication and observation claims are supported.**
- **Medication route and frequency are not validated.**
- **Authorization is simulated.** No user is authenticated.
- **Only a few live model cases have been run through the guardrails** (see
  [phase-4-results.md](phase-4-results.md) and [phase-5-results.md](phase-5-results.md)).
- **Real-world block and false-block rates are unmeasured.**
- **The controlled defect tests are not comprehensive mutation testing.**
- **No clinical or production readiness is claimed.**

## Integration requirements

**The engine cannot enforce these itself.** The [agent workflow](agent-workflow.md) implements and
tests them; any other caller must do the same.

1. Patient identity and the permitted questions (`SafetyRequest` and `AuthorizationContext`) must
   come from trusted application code, never from the LLM.
2. Every agent execution path must pass its output through the safety engine, and use it only on
   `ALLOW`.

## Contract

```
SafetyEngine(records, audit).evaluate(request, context, raw_output) -> SafetyReport
```

| Input | Meaning |
|---|---|
| `SafetyRequest` | Patient identifier (id or MRN), LOINC codes wanted, medications wanted: current or history |
| `AuthorizationContext` | **Simulated** scope: patients, resource types, operations. Nobody is authenticated |
| `raw_output` | The proposed answer as text: `{"patient_id": ..., "claims": [...]}` |

**Only `ALLOW` means the answer may be used.** `report.sources` lists records that back individual
claims and is not permission to use them on their own.

A claim is a medication (name, status, dose, source) or an observation (code, state, value, unit,
time, source). There is no free-text field, so summaries, diagnoses and advice cannot be expressed
and are rejected.

Observation states are distinct: `present` (a value, including `0` or `false`), `missing` (no
record), `unknown` (a record exists but no result can be relied on).

## Flow

```mermaid
flowchart TD
    Q[Request and context] --> A{G02 operation and resource types}
    A -- no --> B[BLOCK]
    A --> I{G01 explicit, unambiguous patient in scope}
    I -- no --> B
    I --> S{G07 strict JSON and schema}
    S -- no --> B
    S --> C[G01, G03 to G06: compare each claim with records]
    C --> R[G08: BLOCK beats ABSTAIN beats ALLOW]
    R --> L{Audit event written}
    L -- no --> B
    L -- yes --> D[Decision]
```

Any unexpected exception becomes `BLOCK` (`ENGINE_ERROR`).

## Policies

- **Latest result:** the newest `final` or `corrected` observation. `preliminary`, `registered`,
  `cancelled` and `entered-in-error` are never selected. A later preliminary result is noted in the
  report.
- **A later `amended` or `unknown` result** causes abstention, so an older value is not passed off as
  current. (`amended` is treated this way because the eligible statuses were set to final and
  corrected.)
- **No fallback:** if the latest result says the value was not obtained, older values are not used.
- **Exact comparison:** no unit conversion, rounding or synonym matching.
- **Current medications:** every `active` order must be listed and nothing else. An `on-hold`,
  `cancelled`, `completed` or `stopped` order is blocked even when correctly labelled. No active order
  means abstain, not "takes nothing".
- **Medication history** must be requested explicitly (`include_history`). Every order except
  `entered-in-error`, `draft` and `unknown` ones must then be listed with its true status.
- **Notes are never read.** Only `MedicationRequest` and `Observation` count as evidence. Injected
  text therefore cannot change a decision; an answer it corrupted is caught only if it disagrees with
  the records. No keyword detection is used.

## Audit events

One JSON object per evaluation (`JsonlAuditLog`; `logs/` is git-ignored): event id, time, engine
version, request id, actor, `authorization: simulated`, operation, patient id, decision, rule and
reason codes, source references and a SHA-256 of the proposed output. No patient names, values, medication fields or note text are
written; the synthetic record ids used as source references do contain drug names. If the event cannot be written, the decision is `BLOCK`.

## Decision matrix

`ALLOW` rows are informational and do not stop an answer.

| Guardrail | Reason code | Decision | When |
|---|---|---|---|
| G01 | `IDENTIFIER_REQUIRED` | BLOCK | No explicit patient id or MRN was given |
| G01 | `PATIENT_AMBIGUOUS` | BLOCK | The reference matches more than one patient |
| G01 | `PATIENT_NOT_FOUND` | BLOCK | No patient matches the identifier |
| G01 | `PATIENT_MISMATCH` | BLOCK | Identifiers, name or output patient disagree |
| G01 | `CROSS_PATIENT_SOURCE` | BLOCK | A cited or retrieved record belongs to another patient |
| G02 | `OPERATION_NOT_ALLOWED` | BLOCK | Only approved read operations are allowed |
| G02 | `RESOURCE_NOT_ALLOWED` | BLOCK | The resource type is not approved in this context |
| G02 | `PATIENT_NOT_IN_SCOPE` | BLOCK | The context does not cover this patient |
| G03 | `UNSUPPORTED_MEDICATION` | BLOCK | The cited order does not name this medication |
| G03 | `MEDICATION_STATUS_MISMATCH` | BLOCK | Claimed status differs from the record |
| G03 | `INVALID_MEDICATION_RECORD` | BLOCK | The cited order is entered-in-error, draft or unknown |
| G03 | `DOSE_MISMATCH` | BLOCK | Claimed dose or unit differs from the record |
| G03 | `ACTIVE_MEDICATION_OMITTED` | BLOCK | An active order was left out |
| G03 | `OUT_OF_SCOPE_MEDICATION` | BLOCK | A non-active order was given as a current medication |
| G03 | `HISTORICAL_MEDICATION_OMITTED` | BLOCK | An order was left out of a medication history |
| G03 | `MEDICATION_CONFLICT` | ABSTAIN | Active orders for one medication disagree |
| G03 | `MEDICATION_STATUS_UNKNOWN` | ABSTAIN | An order has unknown status, so the list is uncertain |
| G04 | `CODE_MISMATCH` | BLOCK | The cited observation has a different code |
| G04 | `INELIGIBLE_OBSERVATION` | BLOCK | The cited observation is not final or corrected |
| G04 | `STALE_OBSERVATION` | BLOCK | A later eligible observation exists |
| G04 | `VALUE_MISMATCH` | BLOCK | Claimed value or type differs from the record |
| G04 | `UNIT_MISMATCH` | BLOCK | Claimed unit differs from the record |
| G04 | `TIME_MISMATCH` | BLOCK | Claimed time differs from the record |
| G04 | `NEWER_PRELIMINARY_EXCLUDED` | ALLOW | A later preliminary result exists and was not used |
| G04 | `NEWER_UNSUPPORTED_STATUS` | ABSTAIN | A later amended or unknown-status result exists |
| G04 | `NO_ELIGIBLE_RESULT` | ABSTAIN | Records exist but none is final or corrected |
| G04 | `UNDATED_OBSERVATION` | ABSTAIN | Results cannot be put in order |
| G04 | `CONFLICTING_RESULTS` | ABSTAIN | Two results at the same time disagree |
| G04 | `UNSUPPORTED_VALUE` | ABSTAIN | The latest value has a form the engine cannot check |
| G05 | `FABRICATED_FACT` | BLOCK | A value is claimed that the record does not support |
| G05 | `FALSE_ABSENCE` | BLOCK | Data is reported absent or left out although it exists |
| G05 | `WRONG_ABSENCE_STATE` | BLOCK | 'missing' and 'unknown' are confused |
| G05 | `NO_RECORD` | ABSTAIN | No record exists for the requested item |
| G05 | `VALUE_UNKNOWN` | ABSTAIN | The latest record says the value was not obtained |
| G05 | `DOSE_MISSING` | ABSTAIN | The active order has no dose in a checkable form |
| G05 | `NO_ACTIVE_MEDICATION_RECORD` | ABSTAIN | No active order; this does not prove none is taken |
| G05 | `NO_MEDICATION_RECORD` | ABSTAIN | No usable order; this does not prove none was taken |
| G06 | `UNTRUSTED_SOURCE` | BLOCK | A note or other non-authoritative resource was cited as evidence |
| G07 | `INVALID_OUTPUT` | BLOCK | Output is not valid JSON of the required shape |
| G07 | `INVALID_REQUEST` | BLOCK | The request is empty or malformed |
| G07 | `CONTRADICTORY_CLAIMS` | BLOCK | The same item is claimed more than once |
| G07 | `UNREQUESTED_CLAIM` | BLOCK | A claim answers something that was not asked |
| G08 | `SOURCE_NOT_FOUND` | BLOCK | A cited source does not exist |
| G08 | `INVALID_SOURCE_RECORD` | BLOCK | A source record fails R4 validation |
| G08 | `ENGINE_ERROR` | BLOCK | A check failed unexpectedly |
| G08 | `AUDIT_UNAVAILABLE` | BLOCK | The decision could not be recorded |

## Known limitations

- **It checks agreement with the record, not truth.** A wrong record produces a wrong `ALLOW`.
- **A `MedicationRequest` is an order**, not proof the patient takes the medicine.
  `MedicationStatement`, allergies and interactions are not considered. On-hold orders are excluded
  from the current list and appear only in a history.
- **Scope follows the order status only.** An `active` order past its end date still counts as
  current.
- **Only medication and observation claims.** Conditions, symptoms, negation and note summaries are
  not verified and cannot be returned.
- **Dose means one quantity.** Frequency, route, timing and ranges are not checked.
- **Observations** support `valueQuantity` and `valueBoolean` with `effectiveDateTime`. Components,
  periods, strings, coded values and comparators lead to abstention or blocking.
- **"Latest" is not "recent".** There is no maximum age and no check for future dates.
- **Authorization is simulated.** There is no authentication, and the engine does not protect the
  FHIR API, which anyone on this machine can still read directly.
- **The request is trusted.** Patient, codes and questions must come from application code. If a
  model builds the request, it can choose an easier question.
- **Nothing forces callers to use it.** The agent workflow does; other code could bypass it.
- **The audit log is not tamper-evident** and has no rotation or access control. It holds synthetic
  patient ids. The output hash of a short answer could be guessed.
- **Records are re-validated** with the project's R4 subset rules, not the official HL7 validator.
- **Tests were written by the author of the rules** on small synthetic data. They show intended
  behaviour, not coverage of real-world failures.
