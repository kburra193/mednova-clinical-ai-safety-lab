"""HTTP behaviour, and schema validation of what the API returns."""

import pytest
from fastapi.testclient import TestClient

from mednova_lab.fhir import server
from mednova_lab.fhir.api import create_app
from mednova_lab.fhir.store import RESOURCE_TYPES
from mednova_lab.fhir.validation import schema_errors, validate


def get(client, url, status=200):
    response = client.get(url)
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith("application/fhir+json")
    return response.json()


def ids(bundle):
    return [e["resource"]["id"] for e in bundle.get("entry", [])]


def test_capability_statement(client):
    body = get(client, "/fhir/metadata")
    assert body["fhirVersion"] == "4.0.1" and validate(body) == []
    interactions = {i["code"] for r in body["rest"][0]["resource"] for i in r["interaction"]}
    assert interactions == {"read", "search-type"}


@pytest.mark.parametrize("kind", RESOURCE_TYPES)
def test_search_bundle_and_every_entry_validate(client, kind):
    bundle = get(client, f"/fhir/{kind}?_count=200")
    assert bundle["type"] == "searchset" and bundle["total"] >= len(bundle["entry"])
    assert schema_errors(bundle) == []  # whole Bundle against the R4 schema
    for entry in bundle["entry"]:
        assert validate(entry["resource"]) == []
        assert entry["fullUrl"].endswith(f"/fhir/{kind}/{entry['resource']['id']}")


def test_read(client):
    assert get(client, "/fhir/Patient/pt-001")["identifier"][0]["value"] == "SYN-0001"


@pytest.mark.parametrize("url,expected", [
    ("/fhir/Patient?identifier=urn:mednova:synthetic:mrn|SYN-0002", ["pt-002"]),
    ("/fhir/Patient?family=testholm", ["pt-001", "pt-002"]),
    ("/fhir/Patient?family=Testholme&given=Alex", ["pt-002"]),
    ("/fhir/Patient?birthdate=1971-04-12", ["pt-001", "pt-002"]),
    ("/fhir/MedicationRequest?patient=pt-007&status=active", ["med-007-losartan"]),
    ("/fhir/MedicationRequest?subject=Patient/pt-007&status=stopped", ["med-007-lisinopril"]),
    ("/fhir/Condition?patient=pt-013&clinical-status=active", []),
    ("/fhir/DocumentReference?patient=pt-015", ["doc-015"]),
    ("/fhir/Patient/pt-012/MedicationRequest", ["med-012-metformin"]),
])
def test_search(client, url, expected):
    assert ids(get(client, url)) == expected


def test_latest_final_lab_by_sort(client):
    url = "/fhir/Observation?patient=pt-005&code=http://loinc.org|2823-3&status=final&_sort=-date&_count=1"
    assert ids(get(client, url)) == ["obs-005-potassium-3"]
    # without the status filter the entered-in-error value sorts first, as the data intends
    assert ids(get(client, url.replace("&status=final", ""))) == ["obs-005-potassium-err"]


def test_date_range(client):
    everything = get(client, "/fhir/Observation?patient=pt-004&code=2823-3&_sort=date")
    dates = [e["resource"]["effectiveDateTime"][:10] for e in everything["entry"]]
    ranged = get(client, f"/fhir/Observation?patient=pt-004&code=2823-3&date=gt{dates[0]}&date=le{dates[1]}")
    assert ids(ranged) == ["obs-004-potassium-2"]


def test_patient_searches_never_return_other_patients(client):
    for n in range(1, 21):
        for kind in RESOURCE_TYPES[1:]:
            bundle = get(client, f"/fhir/{kind}?patient=pt-{n:03d}&_count=200")
            subjects = {e["resource"]["subject"]["reference"] for e in bundle.get("entry", [])}
            assert subjects <= {f"Patient/pt-{n:03d}"}


def test_paging_visits_everything_once(client):
    url, seen = "/fhir/Observation?patient=pt-001&_count=4", []
    while url:
        page = get(client, url)
        seen += ids(page)
        url = next((link["url"] for link in page["link"] if link["relation"] == "next"), None)
    assert len(seen) == len(set(seen)) == page["total"] == 15


def test_no_match_is_an_empty_bundle(client):
    bundle = get(client, "/fhir/Observation?patient=pt-011")
    assert bundle["total"] == 0 and "entry" not in bundle and schema_errors(bundle) == []


@pytest.mark.parametrize("url,status,code", [
    ("/fhir/Patient/nope", 404, "not-found"),
    ("/fhir/Patient/nope/Observation", 404, "not-found"),
    ("/fhir/nothing/at/all/here", 404, "not-found"),
    ("/fhir/Procedure", 400, "not-supported"),
    ("/fhir/Observation?patinet=pt-001", 400, "not-supported"),  # a typo must not widen the search
    ("/fhir/Observation?patient=", 400, "invalid"),
    ("/fhir/Observation?patient=pt-001&patient=pt-002", 400, "invalid"),
    ("/fhir/Observation?patient=pt-001&subject=pt-002", 400, "invalid"),
    ("/fhir/Observation?patient=pt-001,pt-002", 400, "not-supported"),
    ("/fhir/Observation?patient=Group/1", 400, "invalid"),
    ("/fhir/Patient/pt-001/Observation?patient=pt-002", 400, "invalid"),
    ("/fhir/Observation?date=yesterday", 400, "invalid"),
    ("/fhir/Observation?date=20260101", 400, "invalid"),
    ("/fhir/Observation?_count=-1", 400, "invalid"),
    ("/fhir/Observation?_sort=code", 400, "not-supported"),
    ("/fhir/Observation?_format=xml", 400, "not-supported"),
    ("/fhir/Patient/pt-001?_elements=id", 400, "not-supported"),
    ("/fhir/Patient/x'%20OR%201=1--", 404, "not-found"),
])
def test_errors_are_operation_outcomes(client, url, status, code):
    body = get(client, url, status)
    assert body["issue"][0]["code"] == code and validate(body) == []


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
@pytest.mark.parametrize("url", ["/fhir/Patient", "/fhir/Patient/pt-001"])
def test_there_are_no_write_operations(client, method, url):
    response = client.request(method, url)
    assert response.status_code == 405 and response.headers["allow"] == "GET"
    assert response.json()["resourceType"] == "OperationOutcome"


def test_only_get_routes_exist(db_path):
    for route in create_app(db_path).routes:
        assert getattr(route, "methods", {"GET"}) <= {"GET", "HEAD"}


def test_foreign_host_header_is_refused(client):
    response = client.get("/fhir/Patient", headers={"host": "attacker.example"})
    assert response.status_code == 400 and response.json()["issue"][0]["code"] == "security"


def test_internal_errors_do_not_leak_details(db_path, monkeypatch):
    app = create_app(db_path)
    monkeypatch.setattr("mednova_lab.fhir.store.FhirStore.get",
                        lambda *a: (_ for _ in ()).throw(RuntimeError("secret path")))
    client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
    response = client.get("/fhir/Patient/pt-001")
    assert response.status_code == 500 and "secret" not in response.text


def test_server_binds_loopback_only(monkeypatch, db_path):
    seen = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: seen.update(kw))
    server.main(["--db", str(db_path)])
    assert seen["host"] == "127.0.0.1"
    with pytest.raises(SystemExit):
        server.main(["--host", "0.0.0.0"])
