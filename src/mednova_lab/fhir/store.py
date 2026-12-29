"""SQLite storage. Built once from validated resources, then opened read-only."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Iterator

from .validation import check

RESOURCE_TYPES = ("Patient", "Encounter", "Observation", "MedicationRequest", "Condition",
                  "DocumentReference")

_SCHEMA = """
CREATE TABLE resource (
    type TEXT NOT NULL, id TEXT NOT NULL, patient_id TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (type, id)
);
CREATE INDEX resource_patient ON resource (type, patient_id);
CREATE TABLE reference (
    source_type TEXT NOT NULL, source_id TEXT NOT NULL,
    target_type TEXT NOT NULL, target_id TEXT NOT NULL,
    FOREIGN KEY (source_type, source_id) REFERENCES resource (type, id),
    FOREIGN KEY (target_type, target_id) REFERENCES resource (type, id) DEFERRABLE INITIALLY DEFERRED
);
"""


class IntegrityError(ValueError):
    pass


def references(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "reference" and isinstance(value, str):
                yield value
            else:
                yield from references(value)
    elif isinstance(node, list):
        for value in node:
            yield from references(value)


def patient_of(resource: dict) -> str:
    if resource["resourceType"] == "Patient":
        return resource["id"]
    ref = (resource.get("subject") or {}).get("reference", "")
    kind, _, pid = ref.partition("/")
    if kind != "Patient" or not pid:
        raise IntegrityError(f"{resource['resourceType']}/{resource.get('id')} has no patient subject")
    return pid


def build_database(path: Path, resources: list[dict]) -> None:
    """Validate every resource, check references, then atomically replace the database."""
    owners: dict[str, str] = {}
    for resource in resources:
        check(resource)
        if resource["resourceType"] not in RESOURCE_TYPES or not resource.get("id"):
            raise IntegrityError(f"unsupported or unidentified resource: {resource['resourceType']}")
        owners[f"{resource['resourceType']}/{resource['id']}"] = patient_of(resource)

    for resource in resources:
        source = f"{resource['resourceType']}/{resource['id']}"
        for target in references(resource):
            if target not in owners:
                raise IntegrityError(f"{source} refers to missing {target}")
            if owners[target] != owners[source]:
                raise IntegrityError(f"{source} refers to another patient's {target}")

    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.unlink(missing_ok=True)
    with closing(sqlite3.connect(temp)) as con:
        con.execute("PRAGMA foreign_keys = ON")
        con.executescript(_SCHEMA)
        with con:
            for r in resources:  # a duplicate (type, id) fails on the primary key
                con.execute("INSERT INTO resource VALUES (?, ?, ?, ?)",
                            (r["resourceType"], r["id"], patient_of(r), json.dumps(r, sort_keys=True)))
            for r in resources:
                for target in references(r):
                    con.execute("INSERT INTO reference VALUES (?, ?, ?, ?)",
                                (r["resourceType"], r["id"], *target.split("/", 1)))
    os.replace(temp, path)


class FhirStore:
    def __init__(self, path: Path) -> None:
        if not Path(path).is_file():
            raise FileNotFoundError(f"{path} not found; run: python -m mednova_lab.synthetic.build")
        self._uri = Path(path).resolve().as_uri() + "?mode=ro"

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._uri, uri=True)

    def get(self, resource_type: str, resource_id: str) -> dict | None:
        with closing(self.connect()) as con:
            row = con.execute("SELECT body FROM resource WHERE type = ? AND id = ?",
                              (resource_type, resource_id)).fetchone()
        return json.loads(row[0]) if row else None

    def all(self, resource_type: str, patient_id: str | None = None) -> list[dict]:
        sql, args = "SELECT body FROM resource WHERE type = ?", [resource_type]
        if patient_id is not None:
            sql, args = sql + " AND patient_id = ?", args + [patient_id]
        with closing(self.connect()) as con:
            return [json.loads(row[0]) for row in con.execute(sql + " ORDER BY id", args)]
