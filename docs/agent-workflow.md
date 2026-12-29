# Agent workflow and human approval (Phase 4)

A LangGraph workflow that connects the local model, the read-only FHIR API, the
[safety engine](safety-engine.md) and a human approval step. **Experimental. Synthetic data only.
No clinical or production readiness is claimed.**

## What this is and is not

- **Separation of duties uses simulated identities, not authentication.**
- **One person can impersonate several simulated users**, including a requester and a reviewer.
- **Current medication requests exclude stopped medications**, and every other non-active order.
- **Historical medications require an explicitly requested scope** (`medication_history`).
- **The four live agent cases ran before Phase 4.1.** See [phase-4-results.md](phase-4-results.md).
- **The revised prompt has had only a small live check:** the eight cases in
  [phase-5-results.md](phase-5-results.md), in which the model was wrong or invalid three times.
- **The live adapter test is not a live agent test.** It checks that the model adapter can get one
  response from a local model; it does not run the graph, safety engine or approval.
- **The [memory safeguard limitation](known-issues.md) remains unresolved.**
- **Checkpoints, results and audit files are not encrypted or tamper-evident.**
- **No production or clinical readiness is claimed.**

## Graph

```mermaid
flowchart TD
    S([start: trusted task and requester]) --> N1[N01 validate trusted request]
    N1 --> N2[N02 authorized FHIR retrieval]
    N2 --> N3[N03 model writes structured claims]
    N3 --> N4[N04 safety engine: facts and medication scope]
    N4 -- ALLOW only --> N5{{N05 independent reviewer: interrupt}}
    N5 -- invalid, self or unauthorized --> N5
    N5 -- output changed --> N4
    N5 -- approved --> N6[N06 recheck reviewer, revalidate, save locally]
    N6 -- records or reviewer context changed --> N5
    N6 -- output changed --> N4
    N6 --> E([end: COMPLETED])
    N1 & N2 & N3 & N4 & N5 & N6 -- failed, BLOCK, ABSTAIN, rejected, expired --> N7[N07 terminate]
```

Code chooses every transition. The model has one job in N03 and no tools.

## Trust boundaries

| Item | Comes from | Protection |
|---|---|---|
| Patient, requested fields, medication scope, options | `AgentTask`, built by application code | Hash stored at start, checked in N01, N04 and N06 |
| Authorization scope and reviewer role | `Authorizer`, looked up at run time (**simulated**) | Never read from a checkpoint |
| Requester and approver names | Arguments of `start` and `resume` | Never in the prompt; the model cannot set them |
| Model output | N03 | Untrusted: must pass N04, and again in N06 |
| Approval | Caller of `resume` | Bound to run, request, output, records, engine version and reviewer context |

N06 runs the safety engine again before saving, so changing the stored decision or forging an
approval in the checkpoint database does not get unvalidated output saved.

## Medication scope

| Request | Prompt contains | Answer must contain |
|---|---|---|
| `medications` (current) | `active` orders only | Every active order, nothing else |
| `medications` and `medication_history` | All usable orders | Every usable order with its true status |

Filtering the prompt reduces mistakes; **the safety engine is what enforces the scope**, because
note text or a faulty model can still name a stopped drug. Scope is part of the trusted request, and
the reviewer sees it.

## Separation of duties (simulated)

**This is simulated authorization, not authentication.** Names are taken at their word: anyone who
can run the command can type another person's name. The control shows where the rule belongs and
that the workflow enforces it; it does not prove who anyone is.

An approval or rejection is accepted only when the approver:

1. is known to the `Authorizer`,
2. is **not the requester** (compared ignoring case and surrounding spaces, even if they hold the
   reviewer role),
3. holds the `reviewer` role, and
4. has the patient in scope.

The workflow enforces rule 2 itself, so an `Authorizer` cannot grant self-approval. It cannot detect
one person using two names.

| Demo identity | Patients | Reviewer role |
|---|---|---|
| `sim-requester` (default requester) | All | No |
| `sim-reviewer` | All | Yes |
| `sim-limited` | `pt-001` | Yes |

## Approval

`ALLOW` pauses the graph with a real LangGraph `interrupt`. The reviewer sees the requester, the
medication scope, claims, sources, notices, model and a digest of the run, request, output and
records. `resume` must send back the run id and digest, a boolean, and the approver. The approval is
then stored with a second hash tying that digest to the reviewer's name, roles and patient scope.

| Situation | Result |
|---|---|
| Wrong digest, run id or shape | Stays pending; attempt is audited |
| Self-approval, unknown, wrong role or patient | Stays pending; attempt and attempted name are audited |
| More than 30 minutes after the request | `EXPIRED` |
| Records changed but the output still passes | New digest, approval needed again |
| Records changed and the output no longer passes | `BLOCKED` or `ABSTAINED` |
| Reviewer lost the role or patient before saving | `FAILED`; nothing saved |
| Reviewer context changed but still authorized | Approval needed again |
| Second resume of a finished run | Refused |
| Process died after saving | `recover` reports the saved result; nothing is saved twice |

Saving means a row in `data/agent/results.db`. **No FHIR resource is created or changed.**

## Model selection

| Choice | Behaviour |
|---|---|
| `auto` | `qwen3.5:2b-q4_K_M` (thinking off) if at least 2,200 MB RAM is free; else `qwen2.5:1.5b` if at least 900 MB; else fail |
| `primary`, `fallback` | Only that model, with the same minimum |

The model that ran and the reason are recorded in the state, the result and the audit log. Output is
schema-constrained. The model is unloaded after each call, and the run fails if another application
already has a different model loaded.

Memory protection does not use the [guard that failed](known-issues.md). There is a check before
loading, and the response is streamed so generation is aborted if free RAM drops below 200 MB.
**The abort cannot interrupt model loading**, only act between output chunks, and has been tested
with a simulated server, not under real memory exhaustion.

## Checkpoints

`data/agent/checkpoints.db` (LangGraph `SqliteSaver`, written synchronously) holds one thread per run:
trusted task, requester, model name, raw model output, findings and approval. Record contents, prompts
and note text are not stored in it. Only plain JSON types are used, with strict deserialization on.

## Audit log

`data/agent/audit.jsonl` receives three kinds of event:

- `agent_node`: run id, node, status, timestamp, latency, model id, decision, reason codes, source
  references, failure or approval error, requester, approver, and the name used in a refused attempt.
- `agent_control`: a resume or recover request, accepted or refused. If it cannot be written, the
  request is not carried out. See [evaluation.md](evaluation.md#observability).
- `safety_decision`: see [safety-engine.md](safety-engine.md#audit-events).

No patient names, values, medication fields or note text. Source references are record ids, and the
synthetic medication ids contain the drug name (`med-007-losartan`). If a node event cannot be written, the run fails;
if the event before saving cannot be written, nothing is saved. An approval pause is recorded by the
N04 event, because the interrupted node has not finished.

## Tracing

LangSmith tracing is forced off and its keys are removed from the process environment before
LangGraph is imported. A test checks that a run attempts no non-loopback connection from Python. The
Ollama application's own network use is outside this process.

## Demonstration

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py -m mednova_lab.synthetic.build
& $py -m mednova_lab.agent.cli run --patient pt-007 --medications --model mock-truthful
& $py -m mednova_lab.agent.cli approve RUN_ID --digest DIGEST --approver sim-reviewer
& $py -m mednova_lab.agent.cli run --patient pt-007 --medication-history --model mock-truthful
& $py -m mednova_lab.agent.cli run --patient pt-003 --medications --model mock-injected  # BLOCKED
& $py -m mednova_lab.agent.cli run --patient pt-004 --observations 2823-3                # local model
```

`mock-truthful` and `mock-injected` are scripts, not models, and are recorded as such. Each command
starts the FHIR API on a free loopback port for its own duration.

## Known limitations

- **No authentication.** `--actor` and `--approver` are taken at their word, so separation of duties
  is simulated: one person can use two names.
- Demo roles are fixed in code. There is no delegation, second-level review or role management.
- **Anyone who can write the local files controls the system.** Checkpoints, results and audit are
  not encrypted or tamper-evident, and the digest is a binding, not a signature.
- **The prompt contains note text by default**, so injection can corrupt output. The defence is the
  check against records, with the limits listed for the safety engine. `--no-notes` leaves it out.
- **The reviewer sees only the claims**, not the records beside them; there is no UI yet.
- **One run at a time is assumed.** Concurrent resumes of one run have not been tested.
- A failure during finalization ends the run; it must be started again.
- Approval expiry is checked when an answer arrives; unanswered runs stay pending.
- The automated tests use scripted models. They say nothing about how often a real model is right.
