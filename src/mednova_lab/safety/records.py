"""Where authoritative records come from. The engine depends on this protocol only."""

from __future__ import annotations

from typing import Protocol

from ..fhir.store import FhirStore


class RecordSource(Protocol):
    def get(self, resource_type: str, resource_id: str) -> dict | None: ...

    def all(self, resource_type: str, patient_id: str | None = None) -> list[dict]: ...


StoreRecords = FhirStore  # the read-only SQLite store already satisfies the protocol
