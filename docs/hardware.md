# Hardware limitations

Inspected 2026-12-28.

| Item | Value |
|---|---|
| Laptop | Dell Latitude 3440, Windows 11 Pro |
| CPU | Intel Core i5-1235U, 10 cores, 12 threads |
| RAM | 7.7 GB usable; under 1 GB free during normal desktop use |
| GPU | Intel UHD integrated; inference observed running 100% on CPU |
| Disk | D: 295 GB free; C: 11.9 GB free |

Consequences:

- Small quantised models only. Latency depends on what else is running.
- MedGemma 2 E4B at Q4 (6.6 GB on Ollama) is not practical here. It has not been downloaded or run.
- No fine-tuning, Docker or WSL.

## Where files live

Models and caches are on D:. See [storage.md](storage.md).
