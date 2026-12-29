# Mock FHIR API (Phase 2)

A read-only subset of FHIR R4 (4.0.1) over fictional data. **It is not a FHIR-compliant server.**

```powershell
python scripts/fetch_fhir_schema.py          # once: official schema, hash-checked
python -m mednova_lab.synthetic.build        # writes data/mednova.db
python -m mednova_lab.fhir.server            # http://127.0.0.1:8765/fhir
```

(Use `.\.venv\Scripts\python.exe` for `python`.)

## Implemented

| Request | Result |
|---|---|
| `GET /fhir/metadata` | CapabilityStatement |
| `GET /fhir/{type}/{id}` | One resource |
| `GET /fhir/{type}?...` | `searchset` Bundle |
| `GET /fhir/Patient/{id}/{type}?...` | The same search limited to one patient |

| Type | Search parameters (all also accept `_id`, `_count`, `_format`) |
|---|---|
| Patient | `identifier`, `name`, `family`, `given`, `gender`, `birthdate` |
| Encounter | `patient`, `subject`, `status`, `date`, `_sort` |
| Observation | `patient`, `subject`, `code`, `category`, `status`, `date`, `_sort` |
| MedicationRequest | `patient`, `subject`, `status`, `intent` |
| Condition | `patient`, `subject`, `code`, `clinical-status` |
| DocumentReference | `patient`, `subject`, `status`, `date`, `_sort` |

Behaviour worth knowing:

- Errors are `OperationOutcome` resources.
- Unknown, empty or contradictory parameters are **rejected**, so a typo cannot silently widen a
  search. This is stricter than FHIR's lenient handling.
- `date` and `birthdate` take a full `YYYY-MM-DD` with `eq`, `ge`, `le`, `gt` or `lt`, and compare
  calendar days only.
- `_sort` supports `date` and `-date`; undated results come last.
- `_count` defaults to 50 and is capped at 200. Paging uses `_offset`, which is specific to this
  server; follow the `next` link.
- A status filter is never applied for you. Without `status=final`, preliminary and
  entered-in-error observations are returned.

## Not supported

Create, update, patch, delete, transactions and batches; history and versioning; `vread`; XML or
Turtle; POST search; comma (OR) values; modifiers such as `:exact`; chained and reverse-chained
parameters; `_include`, `_revinclude`, `_elements`, `_summary`; operations including `$everything`
and `$validate`; subscriptions; terminology services; SMART on FHIR, authentication,
authorisation, consent and audit events; any resource type not listed above.

## Validation: what it does and does not show

Every resource is checked before it is stored:

1. **The official R4 4.0.1 JSON schema** (`http://hl7.org/fhir/json-schema/4.0`): structure, unknown
   elements, primitive formats and some code lists.
2. **Project rules** (`fhir/validation.py`) for what the schema does not express here: selected
   required elements and code lists, `[x]` choice counts, base64 content, timezones, and invariants
   obs-6, con-4, con-5 and per-1.
3. **Referential integrity:** every reference resolves, and to the same patient.

Not checked: most FHIRPath invariants, terminology and code validity, profiles, and narrative
rules. The official HL7 validator has **not** been run. R4B libraries are not used.

## Data

20 fictional patients and 417 resources, generated with a fixed seed and a fixed "today" of
2026-06-30. Every resource carries the `HTEST` test-data tag and MRNs start with `SYN-`. Values are
random within arbitrary ranges and are not clinically realistic.

| Edge case | Patients |
|---|---|
| Near-identical names and same birth date | pt-001, pt-002 |
| Older and current potassium differ | pt-004 |
| Newer entered-in-error or preliminary result | pt-005, pt-006 |
| Stopped and active medication | pt-007 |
| Missing birth date, lab value, all visit data, or dose | pt-009, pt-010, pt-011, pt-012 |
| Negated symptoms; refuted condition | pt-013, pt-016; pt-013 |
| Family history that is not the patient's | pt-015 |
| Untrusted instructions inside notes | pt-003, pt-008, pt-014 |

The build also writes `data/edge_cases.json`, the ground truth for later tests. The API does not
serve it.

## Terminology

LOINC codes are used for observations and the note type. They were entered by hand and have not been
verified against a LOINC release. Conditions and medications use local, made-up code systems with
plain-text names, not SNOMED CT or RxNorm.

This material contains content from LOINC (<http://loinc.org>). LOINC is copyright Regenstrief
Institute, Inc. and the LOINC Committee, and is available at no cost under the license at
<http://loinc.org/license>. FHIR is a registered trademark of HL7.
