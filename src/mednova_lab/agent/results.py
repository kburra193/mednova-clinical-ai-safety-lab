"""Trusted-request fingerprints and finalized results. Never writes to the FHIR data."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path


class ResultStore:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as con, con:
            con.execute("CREATE TABLE IF NOT EXISTS runs (run_id TEXT PRIMARY KEY, request_sha TEXT NOT NULL)")
            con.execute("CREATE TABLE IF NOT EXISTS results (run_id TEXT PRIMARY KEY, body TEXT NOT NULL)")

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def register(self, run_id: str, request_sha: str) -> None:
        with closing(self._connect()) as con, con:
            con.execute("INSERT INTO runs VALUES (?, ?)", (run_id, request_sha))

    def request_sha(self, run_id: str) -> str | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT request_sha FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        return row[0] if row else None

    def save(self, run_id: str, result: dict) -> bool:
        """Insert once. False means this run was already finalized; nothing is overwritten."""
        try:
            with closing(self._connect()) as con, con:
                con.execute("INSERT INTO results VALUES (?, ?)", (run_id, json.dumps(result, sort_keys=True)))
        except sqlite3.IntegrityError:
            return False
        return True

    def get(self, run_id: str) -> dict | None:
        with closing(self._connect()) as con:
            row = con.execute("SELECT body FROM results WHERE run_id = ?", (run_id,)).fetchone()
        return json.loads(row[0]) if row else None
