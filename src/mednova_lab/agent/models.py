"""Choose which local model runs, based on free memory, and record the choice."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import psutil

from ..llm import ChatModel, OllamaModel

PRIMARY = "qwen3.5:2b-q4_K_M"
FALLBACK = "qwen2.5:1.5b"
PRIMARY_MIN_MB = 2200   # free RAM needed before loading
FALLBACK_MIN_MB = 900
CRITICAL_MB = 200       # abort a generation below this


class ModelUnavailable(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def available_mb() -> float:
    return psutil.virtual_memory().available / 1024 / 1024


@dataclass(frozen=True)
class Selection:
    model: ChatModel
    name: str
    reason: str


class ModelRouter:
    """choice: 'auto' (primary, else fallback), 'primary' or 'fallback'."""

    def __init__(self, factory: Callable[[str], ChatModel] | None = None,
                 memory: Callable[[], float] = available_mb) -> None:
        self.memory = memory
        self.factory = factory or self._ollama

    def _ollama(self, name: str) -> ChatModel:
        model = OllamaModel(name, timeout_s=180.0, think=False if name == PRIMARY else None,
                            should_abort=lambda: self.memory() < CRITICAL_MB)
        loaded = {m.get("name") for m in model.loaded_models()}
        if loaded - {name}:  # someone else's model: do not load a second or unload theirs
            model.close()
            raise ModelUnavailable("another_model_loaded")
        return model

    def select(self, choice: str) -> Selection:
        if choice not in ("auto", "primary", "fallback"):
            raise ModelUnavailable("unknown_model_choice")
        free = self.memory()
        if choice != "fallback" and free >= PRIMARY_MIN_MB:
            name, reason = PRIMARY, "primary"
        elif choice != "primary" and free >= FALLBACK_MIN_MB:
            name = FALLBACK
            reason = "fallback_requested" if choice == "fallback" else "fallback_low_memory"
        else:
            raise ModelUnavailable("insufficient_memory")
        return Selection(self.factory(name), name, reason)
