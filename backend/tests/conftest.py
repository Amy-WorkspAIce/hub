import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.docker import Docker
from app.main import create_app
from tests.fakes import FakeDocker, FakeGitHub

AUTH = {"Authorization": "Bearer test-key"}


@pytest.fixture
def docker():
    return FakeDocker()


@pytest.fixture
def github():
    return FakeGitHub()


@pytest.fixture
def make_client(tmp_path, docker, github):
    def make(**overrides):
        settings = Settings(
            data_dir=tmp_path,
            api_key="test-key",
            static_dir=tmp_path / "no-static",
            update_check_hours=0,
            **overrides,
        )
        app = create_app(
            settings,
            docker=Docker("tcp://docker:2375", transport=docker.transport()),
            http=httpx.AsyncClient(transport=github.transport()),
        )
        return TestClient(app)

    return make


@pytest.fixture
def client(make_client):
    with make_client() as c:
        yield c


def wait_job(client: TestClient, app_id: str, timeout: float = 5) -> dict:
    """Poll until the app's install/update job finishes; returns the job."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get("/api/apps", headers=AUTH).json()
        for a in body["apps"]:
            if a["id"] == app_id and a["job"] and a["job"]["done"]:
                return a["job"]
        for p in body["pending"]:
            if p["id"] == app_id and p["job"]["done"]:
                return p["job"]
        time.sleep(0.02)
    raise AssertionError(f"job for {app_id} didn't finish")
