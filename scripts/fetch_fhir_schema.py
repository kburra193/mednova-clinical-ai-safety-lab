"""Download the official HL7 FHIR R4 (4.0.1) JSON schema into data/fhir-r4/ and verify its hash.

Usage:  python scripts/fetch_fhir_schema.py
"""

from __future__ import annotations

import hashlib
import io
import urllib.request
import zipfile
from pathlib import Path

URL = "https://hl7.org/fhir/R4/fhir.schema.json.zip"
ZIP_SHA256 = "75e5560da3cf503895a44c8ca7af17a83b4cca6c2cb5ba1883d2aec0d1cb5ac6"
TARGET = Path(__file__).resolve().parents[1] / "data" / "fhir-r4"


def main() -> int:
    with urllib.request.urlopen(URL, timeout=60) as response:
        payload = response.read()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != ZIP_SHA256:
        print(f"Hash mismatch: expected {ZIP_SHA256}, got {digest}. Nothing written.")
        return 1
    TARGET.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        (TARGET / "fhir.schema.json").write_bytes(archive.read("fhir.schema.json"))
    print(f"Wrote {TARGET / 'fhir.schema.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
