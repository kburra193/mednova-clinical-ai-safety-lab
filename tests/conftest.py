import pytest
from fastapi.testclient import TestClient

from mednova_lab.fhir.api import create_app
from mednova_lab.fhir.store import build_database
from mednova_lab.synthetic.generate import generate


@pytest.fixture(scope="session")
def resources():
    return generate()


@pytest.fixture(scope="session")
def db_path(tmp_path_factory, resources):
    path = tmp_path_factory.mktemp("fhir") / "test.db"
    build_database(path, resources)
    return path


@pytest.fixture(scope="session")
def client(db_path):
    return TestClient(create_app(db_path), base_url="http://127.0.0.1:8765")
