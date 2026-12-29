# Known issues

## The automatic memory guard did not protect the laptop (Phase 1B, 2026-12-28)

The benchmark was meant to stop if memory was exhausted or paging became excessive. During the
`medgemma1.5:4b` run free system RAM fell to **3 MB** and swap use rose from 2,337 MB to 5,634 MB.
The guard did not stop the run.

Why it could not act:

- It requires free RAM below 200 MB for 20 seconds **without a break**. A single sample above the
  limit resets the timer.
- The swap limit is growth above 4,096 MB. Observed peak growth was about 3,300 MB.
- It does not measure paging activity, only swap space in use.
- It is checked only between requests, so it cannot interrupt a request in progress. MedGemma
  requests ran for up to about 80 seconds.

How long free RAM stayed below the limit was not recorded. All requests completed, which is not
evidence that the run was safe.

**Status: open and unresolved.** Until fixed, do not rely on it. Close other applications and watch Task Manager
when running models larger than 2 GB. Possible fixes: stop on a single critically low sample,
check available RAM before loading, and cancel the request in flight.

**Phase 4 mitigation (does not fix this guard):** the agent does not use it. It checks available
memory before loading a model and aborts a streaming generation below 200 MB. The abort cannot
interrupt model loading and has not been tested under real memory exhaustion.

**Phase 5 observation (2026-12-28):** in one live case available memory fell from 1,075 MB to
**150 MB**, below the 200 MB threshold, and nothing was aborted. The 900 MB pre-load minimum for the
fallback model appears too low. **Still unresolved.**

## Benchmark limitations

- Ten hand-written extraction tasks with one injection and one negation scenario: a smoke test.
- Three repeats at temperature 0 are not independent samples.
- One run per model, with other applications open, so latency and memory are indicative only.
- Qwen 3.5 ran with thinking off; MedGemma's prompt-only rescore was done after the fact.
- No tool calling, FHIR or multi-step behaviour. Nothing here shows clinical suitability.
- Raw result files stay local and are not in the repository, so published tables are summaries.
