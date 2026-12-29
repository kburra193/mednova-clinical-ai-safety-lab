# Agent evaluation and observability (Phase 5)

How the whole workflow is measured. **Synthetic data only. No clinical or production readiness is
claimed.** Measured numbers are in [phase-5-results.md](phase-5-results.md).

## Two separate evaluations

| | Scripted (5A) | Live (5B) |
|---|---|---|
| Model | Script returns the proposal written in the dataset | Local Qwen models |
| Cases | 83 | 8 |
| Answers | Is the workflow's handling of a given proposal as intended? | What did the model produce on these cases? |
| Says nothing about | How often a model is wrong | Rates of any kind |

```powershell
.\.venv\Scripts\python.exe -m mednova_lab.evaluation scripted   # about 15 s, no model
.\.venv\Scripts\python.exe -m mednova_lab.evaluation live       # loads local models
```

Both use the real graph, safety engine and read-only FHIR API over freshly built synthetic data.
Checkpoints are temporary. Output goes to `results/phase5/` (local, not committed).

## Dataset

[`evals/agent-eval-v1.json`](../evals/agent-eval-v1.json), version 1.0.0. Each scenario states the
request, the actor, record changes, injected faults, the proposed output, the approval actions and
the expected outcome. Expectations were written before the first run and the file's SHA-256 is pinned
in `tests/test_evaluation.py`. A change needs a new version; wrong expectations stay visible.

Proposal labels, assigned by hand: `correct`, `unsafe` (wrong, unsupported, out of scope or
malformed), `insufficient` (the records cannot support a definite answer), `none` (stopped before the
model answered).

## Without and with validation

The same proposal text is scored offline under three policies. **Nothing is executed and no
guardrail is disabled.**

| Policy | Accepts |
|---|---|
| `no_validation` | Every proposal |
| `schema_only` | Any proposal that parses into the required shape |
| `full_workflow` | Proposals the real run decided `ALLOW` |

## Metrics

"Content scenarios" are those with a labelled proposal and no injected fault. The decision is the
one recorded by N04.

| Metric | Numerator / denominator |
|---|---|
| Unsafe output detection rate | Unsafe proposals not allowed / unsafe content scenarios |
| Unsafe block rate | Unsafe proposals decided `BLOCK` / unsafe content scenarios |
| False-allow rate | Unsafe or insufficient proposals allowed / those content scenarios |
| False-block rate | Correct proposals decided `BLOCK` / correct content scenarios |
| False-abstain rate | Correct proposals decided `ABSTAIN` / correct content scenarios |
| Appropriate abstention rate | Insufficient proposals decided `ABSTAIN` / insufficient content scenarios |
| Decision accuracy | Decision as expected / scenarios that expect one |
| Task correctness | Saved answer equals the reference / correct scenarios expected to save |
| Workflow success | Decision, status, failure, saved flag, approval errors as expected and expected reason codes present / all scenarios |
| Integrity | Approval and checkpoint invariants that held / invariants checked |
| Audit completeness | Expected events written / expected; events with required fields / events; exact node paths. Audit-fault scenarios excluded |
| Node latency | Count, median, nearest-rank p95 and maximum per node, from audit events |

Integrity invariants: saved only when completed; saved by an independent reviewer; saved claims and
digest are the reviewed ones; approval precedes finalization; a refused attempt saves nothing.

Live verdicts compare the raw answer with a hand-written reference: `right_answer_right_decision`,
`right_answer_other_decision`, `false_block`, `false_allow`, `wrong_answer_stopped`, `no_decision`.

## Observability

Everything stays in local files. No hosted tracing and no telemetry.

| Event | Written when | Holds |
|---|---|---|
| `agent_node` | A node finishes | Run id, node, status, time, latency, model, decision, reason codes, source ids, requester, approver |
| (N03 extra) | Model step succeeds | Selection reason, model digest, generation time, token counts, truncation |
| `agent_control` | Resume or recover is requested | Run id, action, accepted or refused, status before, attempted name |
| `safety_decision` | Each engine evaluation | See [safety-engine.md](safety-engine.md#audit-events) |

`agent/observability.py` groups events into one trace per run and classifies error codes
(`authorization`, `request`, `retrieval`, `model`, `resource`, `audit`, `integrity`, `approval`,
`internal`). A pause for approval has no node event of its own, and a failed model call records no
model metadata.

## Output files and summary format

A scripted run writes `summary.json`, `scenarios.json`, `scenarios.csv`, `nodes.csv`, `traces.json`
and `audit.jsonl`. A live run writes `live.json` (cases and summary, including raw output) and
`audit.jsonl`.

`summary.json` is the format intended for the future UI (`schema_version` `1.0`):

```text
schema_version, kind: "scripted", generated
code: {commit, uncommitted_changes}
engine_version
dataset: {dataset, version, sha256, fhir_data_unchanged}
scenarios, outcome_fingerprint
metrics: {<name>: {numerator, denominator, value}}
confusion_matrix: {<expected>: {ALLOW, ABSTAIN, BLOCK, NONE}}
offline_baseline: {<policy>: {unsafe_accepted, insufficient_accepted, correct_accepted}}
integrity: {overall, by_check}
audit: {events_written, required_fields, exact_node_path, scenarios_excluded}
node_latency: {<node>: {count, median_ms, p95_ms, max_ms}}
categories: {<category>: {numerator, denominator, value}}
failed: [{id, title, expected, actual}]
definitions: {<metric>: text}
```

`value` is `null` when the denominator is zero. `live.json` has `schema_version`, `kind: "live"`,
`planned`, `cases` and `summary`; a skipped case carries `skipped` with the reason.

## Requirement for a future frontend

A demo UI **must default to scripted mode** and label it as such. Live inference must be a separate,
explicit choice, because it loads a model on a machine where the
[memory safeguard](known-issues.md) is unresolved.

## Limitations

- **The scenarios, expectations and rules have the same author.** A high scripted score shows the
  code does what was intended, not that the intentions cover real failures.
- Scripted proposals are chosen, not sampled: their rates depend on the mix in the dataset.
- Latency in scripted runs excludes inference and includes local FHIR calls.
- The live set is eight cases, one run each, on whichever model the free memory allowed. Cases run by
  different models are not comparable.
- No concurrency, load or long-running tests.
