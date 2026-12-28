# Architecture

Only the model adapter and the benchmark exist today. Everything else is planned.

```mermaid
flowchart TD
    UI[React UI: patient view, approvals, traces, evaluations] --> API[FastAPI backend]
    API --> IG[Input guard]
    subgraph Agent [LangGraph workflow]
        IG --> F[Fetch FHIR data] --> D[Model drafts structured output]
        D --> OG[Output guard] --> H{Human approval} --> W[Simulated write]
    end
    F --> FHIR[Mock FHIR API, synthetic patients]
    D --> A[ChatModel adapter] --> O[Ollama on 127.0.0.1]
    W --> FHIR
    Agent --> DB[(SQLite: checkpoints and audit log)]
```

| Component | Status |
|---|---|
| `ChatModel` interface and Ollama adapter (`src/mednova_lab/llm/`) | Built |
| Benchmark harness (`src/mednova_lab/benchmark/`) | Built |
| Mock FHIR API, guardrails, agent, API, UI, audit log | Planned |

## Decisions

1. **Code controls the workflow.** The graph decides what is fetched and which actions are possible.
   The model extracts and drafts. It does not choose tools freely.
2. **Guardrails are plain code.** A second model is not used as the safety boundary.
3. **Model independence.** Callers use `ChatModel`, `GenerationRequest` and `GenerationResult`.
   A new backend implements `info`, `generate` and `unload`. A backend that cannot honour
   `json_schema` must raise an error. Output is always validated by the caller as well.
4. **Constrained decoding is not a safety control.** It can force the shape of a reply. It cannot
   make the values correct.
5. **Local observability.** Traces stay in SQLite; no hosted tracing service.
6. **Own mock FHIR server.** HAPI FHIR needs Java, which is avoided on this hardware.

## FHIR R4 and R4B

They are different published releases and must not be described as the same thing.

| | FHIR R4 | FHIR R4B |
|---|---|---|
| Version number | 4.0.1 | 4.3.0 |
| Target of this project | Yes (API contract) | No |
| Python `fhir.resources` | No plain R4 models in current releases | `fhir.resources.R4B` |

The plan is to model a small read subset (such as Patient, Observation, Condition,
MedicationRequest and AllergyIntolerance). Validating with R4B classes would show R4B conformance,
**not** R4 conformance. Phase 2 must therefore either validate against the official R4 4.0.1
definitions or document each resource used and its differences. Neither has been done yet.
