# MedNova Clinical AI Safety Lab

An experimental portfolio project on the safety controls around clinical AI agents, run entirely on
one laptop with synthetic data.

> **Not for clinical use.** It is not a medical device, makes no clinical decisions and is not
> production ready.

## Status

Phase 1B: three local models compared on a ten-task benchmark. Main development model:
`qwen3.5:2b-q4_K_M` with thinking off.
No clinical workflow, FHIR API, agent or UI exists yet.

## Documentation

- [Business problem](docs/business-problem.md)
- [Architecture, including FHIR R4 versus R4B](docs/architecture.md)
- [Hardware limitations](docs/hardware.md)
- [Storage layout](docs/storage.md)
- [Security and privacy](docs/security-privacy.md)
- [Roadmap](docs/roadmap.md)
- [Attribution](docs/attribution.md)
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
