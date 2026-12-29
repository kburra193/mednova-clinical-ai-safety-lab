"""Model-independent interface. Application code depends on this module only."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


class ModelError(RuntimeError):
    """The model backend failed or returned something unusable."""


class ModelTimeout(ModelError):
    """The backend did not answer in time."""


class ModelAborted(ModelError):
    """The caller's abort check stopped the generation."""


class NonLocalInferenceError(ModelError):
    """A configuration would send prompts off this machine."""


@dataclass(frozen=True)
class GenerationRequest:
    system: str
    prompt: str
    # None = free-form text. A JSON Schema asks the backend to constrain output to it.
    # Backends that cannot constrain output must raise ModelError, not ignore it.
    json_schema: dict[str, Any] | None = None
    temperature: float = 0.0
    seed: int = 42
    max_tokens: int = 400
    context_tokens: int = 4096


@dataclass(frozen=True)
class GenerationResult:
    text: str
    model: str
    latency_s: float  # wall clock measured by the adapter
    load_s: float | None = None
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    output_tokens_per_s: float | None = None
    truncated: bool = False


@dataclass(frozen=True)
class ModelInfo:
    name: str
    backend: str
    family: str | None
    parameter_size: str | None
    quantization: str | None
    capabilities: tuple[str, ...] = ()
    digest: str | None = None


class ChatModel(ABC):
    @abstractmethod
    def info(self) -> ModelInfo: ...

    @abstractmethod
    def generate(self, request: GenerationRequest) -> GenerationResult: ...

    @abstractmethod
    def unload(self) -> None:
        """Release model memory if the backend supports it."""
