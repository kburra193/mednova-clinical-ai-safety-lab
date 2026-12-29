# Security and privacy constraints

## Rules

- Synthetic data only. No real patient data and no employer data.
- No live hospital integrations, paid APIs or cloud inference.
- External services need explicit approval first.
- Secrets and local settings are not committed (`.gitignore`).

## Controls in the code

| Control | Where | Tested |
|---|---|---|
| Model server must be loopback | `llm/ollama.py` `require_loopback` | Yes |
| Proxies and redirects disabled | `OllamaModel.__init__` (`trust_env=False`) | No |
| Cloud tags and remote models refused before a prompt is sent | `OllamaModel` | Yes |
| Prompt and reply text kept in local files only | `results/` (git-ignored) | Not applicable |

## Limits of these controls

- They apply to this project's adapter, not to Ollama or other applications. Ollama's cloud features were
  disabled for this user account on 2026-12-28 (`OLLAMA_NO_CLOUD=1`), which affects every
  application using this Ollama. Update checks and model downloads still use the network.
- A loopback address shows where the request goes first. The benchmark also records non-loopback
  connections held by Ollama processes, but it samples periodically and cannot see contents, so it
  is supporting evidence, not proof.
- The Ollama desktop app contacts `ollama.com` on its own, for example to check for updates.
- The mock FHIR API has no authentication. It binds to 127.0.0.1 only, refuses other Host headers,
  has only GET routes and opens its database read-only. Any local process or user can read it.

## Agent workflow

- Prompts contain synthetic record lines and, by default, note text. They go to Ollama on
  `127.0.0.1` only. Checkpoints hold the model's output, not the prompt.
- LangSmith tracing is forced off. See [agent-workflow.md](agent-workflow.md).
- Approval is simulated; local database and log files are not encrypted or tamper-evident.

## Threats to cover in later phases

Instructions injected through record text, patient mix-ups, invented values, unsafe writes,
unit and dose errors, and sensitive text leaking into logs.
