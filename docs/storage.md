# Storage layout (Phase 1A.1, 2026-12-28)

| Content | Location | How it is set |
|---|---|---|
| Ollama models (all applications) | `D:\AI\ollama\models` | User environment variable `OLLAMA_MODELS` |
| pip cache | `D:\AI\cache\pip` | `.venv\pip.ini` and `scripts\env.ps1` |
| npm cache | `D:\AI\cache\npm` | `.npmrc` and `scripts\env.ps1` |
| Hugging Face cache (not used yet) | `D:\AI\cache\huggingface` | `HF_HOME` in `scripts\env.ps1` |
| Temp files | `D:\AI\cache\tmp` | `scripts\env.ps1` |
| Virtual environment, results, future databases and datasets | inside this project | project paths |

Run `. .\scripts\env.ps1` in each new PowerShell session before installing anything. A future
`frontend/` folder has its own npm project root, so it relies on `env.ps1` or its own `.npmrc`.
The pip, npm and Hugging Face settings apply to this project only.

Still on C:, unchanged: the Ollama and Python installations, Ollama's logs and app database
(`%LOCALAPPDATA%\Ollama`), and the original model files.

## Cloud features

`OLLAMA_NO_CLOUD=1` is set as a user environment variable (Phase 1B). The server log reports
`Ollama cloud disabled: true`. To undo it:

```powershell
[Environment]::SetEnvironmentVariable('OLLAMA_NO_CLOUD', $null, 'User')
# then quit Ollama from the tray and start it again
```

## Migration check

17 files copied from `%USERPROFILE%\.ollama\models`; SHA-256 of every file matched, and all 11 blobs
matched the digest in their names. After the restart both models ran and loaded from D:.

## Rollback (while the originals exist)

```powershell
[Environment]::SetEnvironmentVariable('OLLAMA_MODELS', $null, 'User')
# then quit Ollama from the tray and start it again
```

Models downloaded after the migration exist only on D: and would not be visible after a rollback.

## Original files

`%USERPROFILE%\.ollama\models` (984 MB) is kept until the migration has been checked after a Windows reboot (`.\scripts\verify-ollama.ps1`) and deletion is approved.
