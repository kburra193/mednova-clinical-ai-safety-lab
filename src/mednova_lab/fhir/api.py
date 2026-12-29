"""Read-only HTTP API. There are no routes that change data, and the database is opened read-only."""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from . import search
from .store import RESOURCE_TYPES, FhirStore

ALLOWED_HOSTS = {"127.0.0.1", "localhost"}  # guards against DNS rebinding
log = logging.getLogger(__name__)


class FhirResponse(JSONResponse):
    media_type = "application/fhir+json"


def outcome(status: int, code: str, message: str) -> FhirResponse:
    return FhirResponse(
        {"resourceType": "OperationOutcome",
         "issue": [{"severity": "error", "code": code, "diagnostics": message}]},
        status_code=status,
    )


def capability_statement() -> dict:
    resources = [
        {"type": kind,
         "interaction": [{"code": "read"}, {"code": "search-type"}],
         "searchParam": [{"name": "_id", "type": "token"}]
         + [{"name": n, "type": t} for n, t in search.PARAMETERS[kind].items() if not n.startswith("_")]}
        for kind in RESOURCE_TYPES
    ]
    return {
        "resourceType": "CapabilityStatement",
        "status": "draft",
        "experimental": True,
        "date": "2026-12-28",
        "kind": "instance",
        "fhirVersion": "4.0.1",
        "format": ["application/fhir+json"],
        "implementation": {"description": "MedNova synthetic read-only subset. Not FHIR compliant."},
        "rest": [{"mode": "server", "resource": resources}],
    }


def create_app(db_path: Path) -> FastAPI:
    store = FhirStore(db_path)
    # The interactive docs pages load scripts from a CDN, so they are switched off.
    app = FastAPI(title="MedNova mock FHIR R4", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def local_hosts_only(request: Request, call_next):
        if request.url.hostname not in ALLOWED_HOSTS:
            return outcome(400, "security", "Host header must be localhost or 127.0.0.1")
        return await call_next(request)

    @app.exception_handler(search.SearchError)
    async def bad_search(_: Request, exc: search.SearchError):
        return outcome(400, exc.code, str(exc))

    @app.exception_handler(HTTPException)
    async def http_error(_: Request, exc: HTTPException):
        if exc.status_code == 405:
            response = outcome(405, "not-supported", "This server is read-only; only GET is supported")
            response.headers["Allow"] = "GET"
            return response
        code = "not-found" if exc.status_code == 404 else "processing"
        return outcome(exc.status_code, code, str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected(_: Request, exc: Exception):
        log.error("Unhandled error", exc_info=exc)
        return outcome(500, "exception", "Internal error")  # no details to the caller

    def known(resource_type: str) -> None:
        if resource_type not in RESOURCE_TYPES:
            raise search.SearchError(f"Resource type {resource_type!r} is not supported", "not-supported")

    def bundle(request: Request, resource_type: str, params: list[tuple[str, str]],
               compartment: str | None = None) -> FhirResponse:
        query = search.parse(resource_type, params)
        if compartment is not None:
            if query["patient"] is not None:
                raise search.SearchError("patient/subject cannot be combined with a Patient path")
            query["patient"] = compartment
        found = search.apply(store.all(resource_type, query["patient"]), query)
        start, count = query["offset"], query["count"]
        page = found[start:start + count]
        base = str(request.base_url).rstrip("/") + "/fhir"
        url = str(request.url)
        links = [{"relation": "self", "url": url}]
        if count and start + count < len(found):
            following = [(k, v) for k, v in params if k != "_offset"] + [("_offset", str(start + count))]
            links.append({"relation": "next", "url": f"{url.split('?')[0]}?{urlencode(following)}"})
        body = {"resourceType": "Bundle", "type": "searchset", "total": len(found), "link": links}
        if page:
            body["entry"] = [{"fullUrl": f"{base}/{resource_type}/{r['id']}", "resource": r,
                              "search": {"mode": "match"}} for r in page]
        return FhirResponse(body)

    @app.get("/fhir/metadata")
    def metadata():
        return FhirResponse(capability_statement())

    @app.get("/fhir/{resource_type}")
    def search_type(resource_type: str, request: Request):
        known(resource_type)
        return bundle(request, resource_type, request.query_params.multi_items())

    @app.get("/fhir/{resource_type}/{resource_id}")
    def read(resource_type: str, resource_id: str, request: Request):
        known(resource_type)
        if any(k != "_format" for k in request.query_params):
            raise search.SearchError("Parameters are not supported on read", "not-supported")
        found = store.get(resource_type, resource_id)
        if found is None:
            raise HTTPException(404, f"{resource_type}/{resource_id} does not exist")
        return FhirResponse(found)

    @app.get("/fhir/Patient/{patient_id}/{resource_type}")
    def patient_compartment(patient_id: str, resource_type: str, request: Request):
        known(resource_type)
        if resource_type == "Patient":
            raise search.SearchError("Patient is not searchable inside a patient path", "not-supported")
        if store.get("Patient", patient_id) is None:
            raise HTTPException(404, f"Patient/{patient_id} does not exist")
        return bundle(request, resource_type, request.query_params.multi_items(), compartment=patient_id)

    return app
