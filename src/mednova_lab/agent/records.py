"""RecordSource backed by the read-only FHIR API. Only GET requests are ever made."""

from __future__ import annotations

from urllib.parse import quote, urlsplit

import httpx


class RetrievalError(RuntimeError):
    pass


class HttpRecords:
    def __init__(self, client: httpx.Client) -> None:
        self._client = client  # its base_url points at the loopback API

    def _get(self, url: str, params: dict | None = None) -> httpx.Response:
        try:
            response = self._client.get(url, params=params)
        except httpx.HTTPError as exc:
            raise RetrievalError(f"FHIR request failed: {type(exc).__name__}") from exc
        if response.status_code not in (200, 404):
            raise RetrievalError(f"FHIR API returned HTTP {response.status_code}")
        return response

    def get(self, resource_type: str, resource_id: str) -> dict | None:
        response = self._get(f"/fhir/{quote(resource_type, safe='')}/{quote(resource_id, safe='')}")
        return None if response.status_code == 404 else response.json()

    def all(self, resource_type: str, patient_id: str | None = None) -> list[dict]:
        url: str | None = f"/fhir/{resource_type}"
        params: dict | None = {"_count": "200"}
        if patient_id is not None:
            params["patient"] = patient_id
        found: list[dict] = []
        while url:
            response = self._get(url, params)
            if response.status_code != 200:
                raise RetrievalError(f"FHIR search for {resource_type} failed")
            bundle = response.json()
            found += [entry["resource"] for entry in bundle.get("entry", [])]
            following = next((x["url"] for x in bundle["link"] if x["relation"] == "next"), None)
            url, params = None, None
            if following:  # keep only path and query, so the request stays on this server
                parts = urlsplit(following)
                url = f"{parts.path}?{parts.query}"
        return found
