# Reference research attribution

This project is inspired by the research methodology of
[abdullah9sa/nordic-medgemma2-audit](https://github.com/abdullah9sa/nordic-medgemma2-audit).

- **What was consulted:** its README and REPORT, as published on 2026-12-28. Its source code was
  not read for this project.
- **Ideas taken:** evaluating a medical model on FHIR tool tasks, putting a deterministic guard in
  front of FHIR calls, classifying failures, and measuring serving latency.
- **Not taken:** source code, datasets, adapters or results. All code here is written independently.
- **License:** no license file was found in that repository on 2026-12-28.
- **Differences:** that work used vLLM on two 16 GB cloud GPUs. This lab runs on an 8 GB laptop
  with Ollama, so its numbers are not comparable and are not reproduced here.

## Models

`qwen2.5:1.5b` is a general-purpose model, not a medical one. MedGemma models, if added later, are
governed by the
[Health AI Developer Foundations terms](https://developers.google.com/health-ai-developer-foundations/terms).
