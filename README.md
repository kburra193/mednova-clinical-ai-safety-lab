# MedNova Clinical AI Safety Lab

An experimental portfolio project on the safety controls around clinical AI agents, run entirely on
one laptop with synthetic data.

> **Not for clinical use.** It is an experimental platform built on synthetic data. It is not a
> medical device, makes no clinical decisions, and has not been clinically validated or made
> production ready.

## Limitations

- **Synthetic data only.** Every patient is fictional. Values are not clinically realistic.
- **The FHIR API is read-only and local.** It listens on `127.0.0.1` only.
- **No authentication or authorisation is implemented yet.** Any local process or user can read it.
- **No claim of full FHIR R4 compliance.** It is a small subset, checked against the official 4.0.1
  JSON schema plus project rules. **The official HL7 validator has not been run.**
- **LOINC codes were entered by hand and have not been independently verified.**
- **Medication and condition code systems are artificial**, not RxNorm or SNOMED CT.
- **The safety engine checks agreement with source records, not clinical correctness.** It supports
  only medication and observation claims and does not validate medication route or frequency.
- **Authorization is simulated.** Patient identity and permitted questions must come from trusted
  application code, not the model.
- **Only a few live model cases have been run** (4 in Phase 4, 8 in Phase 5), so real-world block and
  false-block rates are unmeasured. Scripted scores come from scenarios written by the rules' author. Its controlled defect tests are not comprehensive mutation
  testing.
- **Separation of duties uses simulated identities, not authentication.** One person can impersonate
  several simulated users.
- **Current medication requests exclude stopped medications**; history needs an explicitly requested
  scope.
- **The four Phase 4 live cases ran before Phase 4.1**; the revised prompt has since run on the eight
  Phase 5 cases only. The live adapter test is not a live agent test.
- **Checkpoints, results and audit files are not encrypted or tamper-evident.**
- **A memory safeguard is known to have failed:** the benchmark's automatic stop did not act when
  free RAM fell to 3 MB. It is not fixed. See [known issues](docs/known-issues.md).

## Status

Phase 1B: three local models compared on a ten-task benchmark. Main development model:
`qwen3.5:2b-q4_K_M` with thinking off.
Phase 2: a synthetic hospital behind a read-only mock FHIR R4 API.
Phase 3: a deterministic safety engine that checks structured claims against the records.
Phase 4: a LangGraph workflow with human approval connects the local model, FHIR API and safety
engine (command line only).
Phase 5: an evaluation of the whole workflow (83 scripted scenarios, 8 live cases) with local traces.
No UI exists yet.

## Documentation

- [Business problem](docs/business-problem.md)
- [Architecture, including FHIR R4 versus R4B](docs/architecture.md)
- [Hardware limitations](docs/hardware.md)
- [Storage layout](docs/storage.md)
- [Security and privacy](docs/security-privacy.md)
- [Roadmap](docs/roadmap.md)
- [Attribution](docs/attribution.md)
- [Mock FHIR API: supported and unsupported](docs/fhir-api.md)
- [Safety engine and decision matrix](docs/safety-engine.md)
- [Phase 3 test results](docs/phase-3-results.md)
- [Agent workflow, approval, checkpoints and audit](docs/agent-workflow.md)
- [Phase 4 results](docs/phase-4-results.md)
- [Evaluation method, metrics and observability](docs/evaluation.md)
- [Phase 5 results](docs/phase-5-results.md)
- [Phase 1A results](docs/phase-1a-results.md)
- [Phase 1B model comparison](docs/phase-1b-results.md)
- [Model terms review](docs/model-terms.md)
- [Known issues and limitations](docs/known-issues.md)

## Setup (Windows PowerShell)

Needs Python 3.12 and Ollama with `qwen2.5:1.5b` already present.

```powershell
py -3.12 -m venv .venv
. .\scripts\env.ps1   # caches and temp files on D:
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
.\.venv\Scripts\python.exe scripts\fetch_fhir_schema.py       # needed by the tests
.\.venv\Scripts\python.exe -m mednova_lab.synthetic.build
```

## Verify

```powershell
.\.venv\Scripts\python.exe -m pytest                      # unit tests, no model needed
.\.venv\Scripts\python.exe -m pytest -m live              # one call to local Ollama
.\.venv\Scripts\python.exe -m mednova_lab.benchmark.run --model qwen3.5:2b-q4_K_M --no-think
.\.venv\Scripts\python.exe -m mednova_lab.benchmark.compare results\A.json results\B.json
.\scripts\verify-ollama.ps1                                # settings and models
```

The benchmark stops if Ollama already has a model loaded, so it does not disturb other applications
using the same server. `results/` stays on this machine and is not committed.
