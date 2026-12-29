# Implementation roadmap

Each phase starts only after the previous one is reviewed and approved.

| Phase | Deliverable | Done when |
|---|---|---|
| 0 | Hardware and tool assessment | Done |
| 1A | Environment, model adapter, baseline benchmark | See `phase-1a-results.md` |
| 1B | Compare candidate models (downloads need separate approval) | Done: see `phase-1b-results.md` |
| 2 | Synthetic patients and mock FHIR API | Done: R4 schema and rule validation, API tests (see `fhir-api.md`) |
| 3 | Guardrails | Done (experimental): see `safety-engine.md` |
| 4 | LangGraph agent and human approval | Done (experimental): see `agent-workflow.md` and `phase-4-results.md` |
| 5 | Agent evaluation | Done (experimental): see `evaluation.md` and `phase-5-results.md` |
| 6 | FastAPI and React UI | Local end-to-end demo; scripted mode by default, live inference explicitly enabled |
| 7 | Interview package | Decision records, limitations, demo script |
