"""Ollama backend restricted to on-device inference.

Guards (application level; they do not change any Ollama setting):
  1. The server URL must be a loopback IP address or "localhost".
  2. HTTP proxies and redirects are disabled.
  3. Models that Ollama reports as remote, or that carry a cloud tag, are refused.
"""

from __future__ import annotations

import ipaddress
import json
import time
from typing import Any, Callable
from urllib.parse import urlsplit

import httpx

from .base import (
    ChatModel,
    GenerationRequest,
    GenerationResult,
    ModelAborted,
    ModelError,
    ModelInfo,
    ModelTimeout,
    NonLocalInferenceError,
)

DEFAULT_URL = "http://127.0.0.1:11434"


def require_loopback(url: str) -> str:
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.scheme != "http":
        raise NonLocalInferenceError(f"Only plain http to loopback is allowed: {url!r}")
    if host != "localhost":
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = False
        if not loopback:
            raise NonLocalInferenceError(f"Non-loopback model server refused: {host!r}")
    return url.rstrip("/")


def _is_cloud_name(model: str) -> bool:
    tag = model.rsplit(":", 1)[-1].lower() if ":" in model else ""
    return tag == "cloud" or tag.endswith("-cloud")


class OllamaModel(ChatModel):
    def __init__(
        self,
        model: str,
        base_url: str = DEFAULT_URL,
        timeout_s: float = 600.0,
        keep_alive: str = "5m",
        transport: httpx.BaseTransport | None = None,
        think: bool | None = None,
        should_abort: Callable[[], bool] | None = None,
    ) -> None:
        if _is_cloud_name(model):
            raise NonLocalInferenceError(f"Cloud model tag refused: {model!r}")
        self.model = model
        self.keep_alive = keep_alive
        # Checked between streamed chunks; it cannot interrupt the initial model load.
        self.should_abort = should_abort
        self.think = think  # None leaves the model's own default
        self._client = httpx.Client(
            base_url=require_loopback(base_url),
            timeout=timeout_s,
            trust_env=False,
            follow_redirects=False,
            transport=transport,
        )
        self._info: ModelInfo | None = None

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "OllamaModel":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise ModelTimeout(f"Ollama request {path} timed out") from exc
        except httpx.HTTPError as exc:
            raise ModelError(f"Ollama request {path} failed: {exc}") from exc
        if response.status_code != 200:
            raise ModelError(f"Ollama {path} returned HTTP {response.status_code}: {response.text[:200]}")
        try:
            return response.json()
        except ValueError as exc:
            raise ModelError(f"Ollama {path} returned non-JSON") from exc

    def server_version(self) -> str:
        return self._call("GET", "/api/version")["version"]

    def loaded_models(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/ps").get("models", [])

    def info(self) -> ModelInfo:
        """Describe the model, and refuse it if Ollama would run it remotely."""
        if self._info is None:
            shown = self._call("POST", "/api/show", json={"model": self.model})
            if shown.get("remote_host") or shown.get("remote_model"):
                raise NonLocalInferenceError(f"{self.model!r} is a remote (cloud) model")
            details = shown.get("details", {})
            tags = self._call("GET", "/api/tags").get("models", [])
            digest = next((m.get("digest") for m in tags if m.get("name") == self.model), None)
            self._info = ModelInfo(
                name=self.model,
                backend="ollama",
                family=details.get("family"),
                parameter_size=details.get("parameter_size"),
                quantization=details.get("quantization_level"),
                capabilities=tuple(shown.get("capabilities", ())),
                digest=digest,
            )
        return self._info

    def generate(self, request: GenerationRequest) -> GenerationResult:
        self.info()  # no prompt leaves this method before the model is verified local
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.prompt},
            ],
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": request.temperature,
                "seed": request.seed,
                "num_predict": request.max_tokens,
                "num_ctx": request.context_tokens,
            },
        }
        if self.think is not None:
            body["think"] = self.think
        if request.json_schema is not None:
            body["format"] = request.json_schema

        started = time.perf_counter()
        if self.should_abort is None:
            data = self._call("POST", "/api/chat", json=body)
        else:
            data = self._stream_chat(body)
        latency = time.perf_counter() - started

        text = data.get("message", {}).get("content")
        if not isinstance(text, str):
            raise ModelError("Ollama response has no message content")
        count, duration_ns = data.get("eval_count"), data.get("eval_duration")
        load_ns = data.get("load_duration")
        return GenerationResult(
            text=text,
            model=self.model,
            latency_s=latency,
            load_s=load_ns / 1e9 if load_ns is not None else None,
            prompt_tokens=data.get("prompt_eval_count"),
            output_tokens=count,
            output_tokens_per_s=count / (duration_ns / 1e9) if count and duration_ns else None,
            truncated=data.get("done_reason") == "length",
        )

    def _stream_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        """Stream so that leaving the block closes the connection and stops generation."""
        parts: list[str] = []
        try:
            with self._client.stream("POST", "/api/chat", json=body | {"stream": True}) as response:
                if response.status_code != 200:
                    raise ModelError(f"Ollama /api/chat returned HTTP {response.status_code}")
                for line in response.iter_lines():
                    if self.should_abort():
                        raise ModelAborted("generation aborted by the caller's check")
                    if not line:
                        continue
                    chunk = json.loads(line)
                    if "error" in chunk:
                        raise ModelError("Ollama reported an error during generation")
                    parts.append(chunk.get("message", {}).get("content", ""))
                    if chunk.get("done"):
                        return chunk | {"message": {"content": "".join(parts)}}
        except httpx.TimeoutException as exc:
            raise ModelTimeout("Ollama request /api/chat timed out") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ModelError(f"Ollama stream failed: {type(exc).__name__}") from exc
        raise ModelError("Ollama stream ended before completion")

    def unload(self) -> None:
        self._call("POST", "/api/generate", json={"model": self.model, "keep_alive": 0})
