# Model terms review

Reviewed 2026-12-28. This is an engineering reading, **not legal advice**.

## MedGemma 1.5

Sources: [HAI-DEF Terms of Use](https://developers.google.com/health-ai-developer-foundations/terms)
(last modified November 15, 2024),
[Prohibited Use Policy](https://developers.google.com/health-ai-developer-foundations/prohibited-use-policy)
(November 14, 2024),
[model card](https://huggingface.co/google/medgemma-1.5-4b-it). The Ollama download carries the same
terms in its license field.

**Conclusion:** nothing found prohibits local, non-clinical benchmarking on synthetic notes. The
terms do not mention synthetic data or explicitly grant research use.

Conditions this project keeps to:

- Using the model counts as accepting the terms.
- No diagnosis or treatment of patients. The terms define that as Clinical Use, including inside a
  research study.
- No redistribution of weights or derivatives, and no hosting the model for others.
- No claims of clinical capability, and no automated decisions about people.
- No real personal data.
- Google may restrict or terminate use; on termination all copies must be deleted.

The prohibited-use policy forbids circumventing safety filters. The injection task here checks
whether untrusted record text can corrupt data extraction. Revisit the policy before adding any
broader adversarial testing against MedGemma.

## Qwen

Ollama's license field for `qwen3.5:2b-q4_K_M` is Apache 2.0.
