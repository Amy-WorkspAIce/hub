"""Suite backups, restore and export (AMY-63)."""

import datetime as dt
import io
import json
import tarfile
import time
import zipfile

import pytest

from tests.conftest import AUTH, wait_job
from tests.test_service_accounts import TASKS

DOCS = {k: v for k, v in TASKS.items() if k != "service_accounts"} | {
    "id": "docs", "name": "Docs", "image": "ghcr.io/amy-workspaice/docs", "port": 8500}  # fmt: skip


@pytest.fixture
def hub(tmp_path, client):
    (tmp_path / "apps.d").mkdir(exist_ok=True)
    for m in (TASKS, DOCS):  # both before the first install: the catalog is cached
        (tmp_path / "apps.d" / f"{m['id']}.json").write_text(json.dumps(m))
    for m in (TASKS, DOCS):
        client.post("/api/apps", headers=AUTH, json={"id": m["id"]})
        assert wait_job(client, m["id"])["error"] is None
    return client


def finished(client, timeout=10):
    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get("/api/backups", headers=AUTH).json()
        if body["running"] is None and body["backups"]:
            return body
        time.sleep(0.05)
    raise AssertionError("backup didn't finish")


def test_back_up_restore_and_export(hub, github, docker, tmp_path):
    github.backups["tasks"] = b"tasks-archive"
    github.old_apps.add("docs")  # an older version: no backups yet (404)
    assert hub.get("/api/backups").status_code == 401
    assert hub.post("/api/backups/run", headers=AUTH).status_code == 202
    body = finished(hub)
    b = body["backups"][0]
    assert body["in_data_volume"] and body["folder"].endswith("backups")
    assert b["apps"]["hub"]["ok"] and b["apps"]["tasks"]["ok"]
    assert not b["apps"]["docs"]["ok"] and "update it" in b["apps"]["docs"]["error"]
    assert set(b["files"]) == {"hub.tar.gz", "tasks.tar.gz"} and not b["ok"]

    # The hub's own backup has its state but not the backups folder itself.
    raw = hub.get(f"/api/backups/{b['id']}/hub.tar.gz", headers=AUTH).content
    names = tarfile.open(fileobj=io.BytesIO(raw)).getnames()
    assert "amy-backup.json" in names and not any(n.startswith("data/backups") for n in names)
    assert hub.get(f"/api/backups/{b['id']}/tasks.tar.gz", headers=AUTH).content == b"tasks-archive"
    assert hub.get(f"/api/backups/{b['id']}/..%2Fx.tar.gz", headers=AUTH).status_code == 404

    # Restoring sends the archive with the app's own key, then restarts it.
    r = hub.post(f"/api/backups/{b['id']}/restore/tasks", headers=AUTH)
    assert r.status_code == 200, r.text
    host, sent, key = github.restores[-1]
    assert (host, sent) == ("tasks", b"tasks-archive") and key and key != "Bearer test-key"
    assert hub.post(f"/api/backups/{b['id']}/restore/docs", headers=AUTH).status_code == 404
    # The hub's own: staged for its next start.
    assert hub.post(f"/api/backups/{b['id']}/restore/hub", headers=AUTH).json()["restart_hub"]
    assert (tmp_path / ".restore-pending" / "amy-backup.json").is_file()

    # Export everything: each app's export in its own folder, with a report.
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("projects/AMY/tasks.csv", "key\nAMY-1\n")
    github.exports["tasks"] = inner.getvalue()
    out = zipfile.ZipFile(io.BytesIO(hub.get("/api/backups/export", headers=AUTH).content))
    assert out.read("tasks/projects/AMY/tasks.csv") == b"key\nAMY-1\n"
    report = json.loads(out.read("export.json"))["apps"]
    assert report["tasks"] == "ok" and "update it" in report["docs"]

    assert hub.delete(f"/api/backups/{b['id']}", headers=AUTH).status_code == 204
    assert hub.get("/api/backups", headers=AUTH).json()["backups"] == []


def test_schedule_and_keep(hub, github):
    github.backups["tasks"] = b"x"
    bad = hub.put("/api/backups", headers=AUTH, json={"enabled": True, "hour": 24, "keep": 3})
    assert bad.status_code == 400
    hub.put("/api/backups", headers=AUTH, json={"enabled": True, "hour": 3, "keep": 2})
    backups = hub.app.state.backups
    at = dt.datetime(2026, 12, 14, 2, 59)
    assert not backups.due(at) and backups.due(at.replace(hour=3, minute=5))
    for _ in range(3):
        hub.post("/api/backups/run", headers=AUTH)
        finished(hub)
        time.sleep(1.05)  # backups are named by the second
    assert len(hub.get("/api/backups", headers=AUTH).json()["backups"]) == 2
    assert not backups.due(dt.datetime.now().replace(hour=23))  # ran today already
