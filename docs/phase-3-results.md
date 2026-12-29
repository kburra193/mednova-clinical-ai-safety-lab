# Phase 3 test results

Run 2026-12-28 on the laptop in [hardware.md](hardware.md). No model inference is used by the
safety engine or its tests.

| Suite | Result |
|---|---|
| Safety engine (`test_safety.py`) | 109 passed |
| FHIR API, FHIR data, adapter, benchmark | 108 passed |
| All unit and API tests together | 217 passed |
| Live local model check (unrelated to the engine) | 1 passed |
| Secret scan, working tree | 54 files, no findings, 1 documented exception |

## Do the tests notice a broken guardrail?

A one-off check removed or weakened one rule at a time in a temporary copy and reran the safety
tests. The script is not kept in the repository.

- 19 single defects covering G01 to G08: 18 made at least one test fail.
- The one unnoticed was the first of two ownership checks on cited records. The second still blocked
  with the same reason. With both removed, 3 tests failed.

This is a small, hand-picked set of defects, not full mutation testing.

## Found during review and fixed

- A cited note was read before being rejected. It is now refused on its resource type alone.
- A dose range produced `BLOCK` with a misleading "false absence" reason. It now abstains.

## Not measured

No model output has been run through the engine, so there are no figures for how often it blocks
real model answers or wrongly blocks correct ones. That belongs to the evaluation phase. The
false-block test here uses truthful answers built from the records themselves. See the
[limitations](safety-engine.md#known-limitations).
