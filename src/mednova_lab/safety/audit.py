"""Local structured audit events. Identifiers and codes only: no names, values or note text."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Protocol


class AuditLog(Protocol):
    def write(self, event: dict) -> None:
        """Persist the event or raise. A failure turns the decision into BLOCK."""


class JsonlAuditLog:
    """Appends one JSON object per line. Not tamper-evident."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def write(self, event: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())


class MemoryAuditLog:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def write(self, event: dict) -> None:
        self.events.append(event)
