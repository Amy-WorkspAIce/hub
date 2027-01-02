import json
import time

import pytest
from pydantic import ValidationError

from app.docker import DockerError, demux
from app.manifest import AppManifest
from tests.conftest import AUTH, wait_job
from tests.fakes import AI_MANIFEST, NOTEBOOK_MANIFEST, FakeGitHub


def test_health_is_public_and_api_needs_key(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/api/apps").status_code == 401
    assert client.get("/api/apps", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_manifest_validation():
    m = AppManifest.model_validate(AI_MANIFEST)
    assert m.variant(None).id == "full" and m.variant("slim").tag == "slim"
    with pytest.raises(KeyError):
        m.variant("nope")
    with pytest.raises(ValidationError):
        AppManifest.model_validate({**AI_MANIFEST, "id": "Bad Id"})
    with pytest.raises(ValidationError):
        AppManifest.model_validate({**AI_MANIFEST, "schema": 2})
    assert AppManifest.model_validate({**NOTEBOOK_MANIFEST}).variants[0].id == "default"


def test_discovery_public_then_private_with_token(client, github):
    cat = client.get("/api/catalog", headers=AUTH).json()
    assert [a["manifest"]["id"] for a in cat["apps"]] == ["ai-platform"]
    assert not cat["token_set"]

    bad = client.put("/api/settings/github", headers=AUTH, json={"token": "ghp_wrong_token_1"})
    assert bad.status_code == 400
    ok = client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    assert ok.json()["github"]["username"] == "alex"
    assert "read:packages" in ok.json()["github"]["scopes"]

    cat = client.get("/api/catalog", headers=AUTH).json()
    ids = {a["manifest"]["id"]: a for a in cat["apps"]}
    assert set(ids) == {"ai-platform", "notebook"} and ids["notebook"]["source"]["private"]
    assert ids["notebook"]["missing_services"] == ["ai"]


def test_catalog_falls_back_to_cache_when_github_is_down(client, github):
    client.get("/api/catalog", headers=AUTH)
    github.down = True
    cat = client.get("/api/catalog?refresh=true", headers=AUTH).json()
    assert cat["stale"] and [a["manifest"]["id"] for a in cat["apps"]] == ["ai-platform"]
    assert "Couldn't refresh" in cat["problems"][0]


def test_local_manifests(tmp_path, make_client):
    (tmp_path / "apps.d").mkdir()
    (tmp_path / "apps.d" / "x.json").write_text(
        '{"id": "x", "name": "X", "image": "x/y", "port": 9000}'
    )
    (tmp_path / "apps.d" / "bad.json").write_text("{nope")
    with make_client() as c:
        cat = c.get("/api/catalog", headers=AUTH).json()
    local = [a for a in cat["apps"] if a["source"]["kind"] == "local"]
    assert [a["manifest"]["id"] for a in local] == ["x"]


def test_install_ai_platform_then_notebook_is_wired(client, docker, github):
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})

    r = client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    assert r.status_code == 400 and "AI service" in r.json()["detail"]

    r = client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim",
                                                      "settings": {"AMY_HF_TOKEN": "hf_abc"}})  # fmt: skip
    assert r.status_code == 202
    job = wait_job(client, "ai-platform")
    assert job["error"] is None and job["phase"] == "Installed"

    c = docker.containers["amy-ai-platform"]
    cfg = c["config"]
    env = dict(e.split("=", 1) for e in cfg["Env"])
    assert c["state"] == "running" and cfg["Image"] == "ghcr.io/amy-workspaice/ai-platform:slim"
    assert env["AMY_API_KEY"].startswith("amy-") and env["AMY_HF_TOKEN"] == "hf_abc"
    assert cfg["HostConfig"]["NetworkMode"] == "amy-suite" and "amy-suite" in docker.networks
    assert cfg["HostConfig"]["Mounts"][0] == {
        "Type": "volume",
        "Source": "amy-ai-platform-data",
        "Target": "/data",
    }
    assert cfg["NetworkingConfig"]["EndpointsConfig"]["amy-suite"]["Aliases"] == ["ai-platform"]
    labels = cfg["Labels"]
    assert labels["net.unraid.docker.icon"].endswith(".png")
    assert labels["net.unraid.docker.webui"].startswith("http://[IP]:[PORT:")
    assert docker.pulls[0][2] == {
        "username": "alex",
        "password": FakeGitHub.TOKEN,
        "serveraddress": "ghcr.io",
    }

    r = client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    assert r.status_code == 202 and wait_job(client, "notebook")["error"] is None
    tenv = dict(e.split("=", 1) for e in docker.containers["amy-notebook"]["config"]["Env"])
    assert (
        tenv["AMY_AI_URL"] == "http://ai-platform:8484" and tenv["AMY_AI_KEY"] == env["AMY_API_KEY"]
    )

    apps = client.get("/api/apps", headers=AUTH).json()
    ai = next(a for a in apps["apps"] if a["id"] == "ai-platform")
    assert ai["state"] == "running" and ai["settings"]["AMY_API_KEY"] == "••••••"
    assert ai["settings"]["AMY_HF_TOKEN"] == "••••••"
    assert apps["services"]["ai"] == {"url": "http://ai-platform:8484", "source": "ai-platform"}


def test_catalog_marks_an_app_installed_as_soon_as_its_install_starts(client, docker):
    from app.apps import Job

    def flags() -> dict:
        cat = client.get("/api/catalog", headers=AUTH).json()
        a = next(a for a in cat["apps"] if a["manifest"]["id"] == "ai-platform")
        return {"installed": a["installed"], "installing": a["installing"]}

    assert flags() == {"installed": False, "installing": False}
    manager = client.app.state.apps
    manager.jobs["ai-platform"] = Job("ai-platform", "install")
    assert flags() == {"installed": True, "installing": True}
    manager.jobs["ai-platform"].done, manager.jobs["ai-platform"].error = True, "pull failed"
    assert flags() == {"installed": False, "installing": False}

    del manager.jobs["ai-platform"]
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform"})
    assert wait_job(client, "ai-platform")["error"] is None
    assert flags() == {"installed": True, "installing": False}
    assert client.delete("/api/apps/ai-platform", headers=AUTH).status_code < 300
    assert flags() == {"installed": False, "installing": False}


def test_ports_avoid_conflicts(make_client, docker):
    docker.foreign = [
        {"Names": ["/old-amy"], "Labels": {}, "State": "running", "Ports": [{"PublicPort": 8484}]}
    ]
    with make_client() as client:
        cat = client.get("/api/catalog", headers=AUTH).json()
        assert cat["apps"][0]["suggested_port"] == 8485
        r = client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "host_port": 8484})
        assert r.status_code == 400 and "already used" in r.json()["detail"]
        client.post("/api/apps", headers=AUTH, json={"id": "ai-platform"})
        wait_job(client, "ai-platform")
    binding = docker.containers["amy-ai-platform"]["config"]["HostConfig"]["PortBindings"]
    assert binding == {"8484/tcp": [{"HostPort": "8485"}]}


def test_https_port_gets_its_own_host_port(tmp_path, make_client, docker):
    (tmp_path / "apps.d").mkdir()
    (tmp_path / "apps.d" / "x.json").write_text(
        '{"id": "x", "name": "X", "image": "x/y", "port": 9000, "https_port": 9443}'
    )
    docker.foreign = [
        {"Names": ["/other"], "Labels": {}, "State": "running", "Ports": [{"PublicPort": 9443}]}
    ]
    with make_client() as client:
        client.post("/api/apps", headers=AUTH, json={"id": "x"})
        wait_job(client, "x")
        app = next(a for a in client.get("/api/apps", headers=AUTH).json()["apps"])
    assert app["host_port"] == 9000 and app["https_host_port"] == 9444
    cfg = docker.containers["amy-x"]["config"]
    assert cfg["HostConfig"]["PortBindings"]["9443/tcp"] == [{"HostPort": "9444"}]
    assert set(cfg["ExposedPorts"]) == {"9000/tcp", "9443/tcp"}


def test_gpu_runtime_and_fallback(make_client, docker):
    docker.runtimes = {"runc": {}, "nvidia": {}}
    with make_client() as client:
        client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "full"})
        assert wait_job(client, "ai-platform")["warning"] is None
    assert docker.containers["amy-ai-platform"]["config"]["HostConfig"]["Runtime"] == "nvidia"


def test_gpu_missing_installs_without_gpu(make_client, docker):
    with make_client() as client:
        client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "full"})
        job = wait_job(client, "ai-platform")
    assert job["error"] is None and "without GPU" in job["warning"]
    host = docker.containers["amy-ai-platform"]["config"]["HostConfig"]
    assert "DeviceRequests" not in host and "Runtime" not in host


def test_apps_dir_uses_bind_mounts(make_client, docker):
    with make_client(apps_dir="/mnt/user/appdata/amy/", puid=99, pgid=100) as client:
        client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
        wait_job(client, "ai-platform")
        cfg = docker.containers["amy-ai-platform"]["config"]
        assert cfg["HostConfig"]["Binds"] == ["/mnt/user/appdata/amy/ai-platform:/data"]
        assert "PUID=99" in cfg["Env"] and "PGID=100" in cfg["Env"]
        notes = client.delete("/api/apps/ai-platform?delete_data=true", headers=AUTH).json()[
            "notes"
        ]
        assert "was kept" in notes[0] and not docker.volumes_removed


def test_apps_get_the_hub_time_zone(make_client, docker):
    with make_client(tz="Europe/Amsterdam") as client:
        client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
        wait_job(client, "ai-platform")
        assert "TZ=Europe/Amsterdam" in docker.containers["amy-ai-platform"]["config"]["Env"]


def test_failed_pull_reports_and_cleans_up(client, docker):
    docker.pull_error = "denied: requested access to the resource is denied"
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    job = wait_job(client, "ai-platform")
    assert "read:packages" in job["error"]
    assert "amy-ai-platform" not in docker.containers
    assert client.get("/api/apps", headers=AUTH).json()["apps"] == []


def test_lifecycle_update_logs_uninstall(client, docker):
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    key = dict(e.split("=", 1) for e in docker.containers["amy-ai-platform"]["config"]["Env"])[
        "AMY_API_KEY"
    ]

    assert client.post("/api/apps/ai-platform/stop", headers=AUTH).json() == {"ok": True}
    assert docker.containers["amy-ai-platform"]["state"] == "exited"
    client.post("/api/apps/ai-platform/start", headers=AUTH)
    assert docker.containers["amy-ai-platform"]["state"] == "running"
    assert client.get("/api/apps/ai-platform/logs", headers=AUTH).json()["logs"] == "hello"

    repo = "ghcr.io/amy-workspaice/ai-platform"
    docker.dangling = [
        {"Id": "sha256:previous", "RepoDigests": [f"{repo}@sha256:aaa"]},
        {"Id": "sha256:amy-ai-platform", "RepoDigests": [f"{repo}@sha256:bbb"]},
        {"Id": "sha256:plex", "RepoDigests": ["plexinc/pms-docker@sha256:ccc"]},
    ]
    client.post("/api/apps/ai-platform/update", headers=AUTH)
    job = wait_job(client, "ai-platform")
    assert job["action"] == "update" and job["error"] is None and len(docker.pulls) == 2
    env = dict(e.split("=", 1) for e in docker.containers["amy-ai-platform"]["config"]["Env"])
    assert env["AMY_API_KEY"] == key
    assert docker.images_removed == ["sha256:previous"]

    assert client.post("/api/apps/ai-platform/explode", headers=AUTH).status_code == 404
    client.delete("/api/apps/ai-platform?delete_data=true", headers=AUTH)
    assert "amy-ai-platform" not in docker.containers and docker.volumes_removed == [
        "amy-ai-platform-data"
    ]
    assert client.post("/api/apps/ai-platform/start", headers=AUTH).status_code == 400


def test_external_ai_platform_and_rewire_on_update(client, docker, github):
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    github.ai_platforms["http://192.168.1.10:8484"] = "amy-existing"
    bad = client.put(
        "/api/settings/ai", headers=AUTH, json={"url": "http://192.168.1.10:8484", "key": "wrong"}
    )
    assert bad.status_code == 400 and "rejected" in bad.json()["detail"]
    ok = client.put(
        "/api/settings/ai",
        headers=AUTH,
        json={"url": "http://192.168.1.10:8484/", "key": "amy-existing"},
    )
    assert ok.json()["external_ai"] == {"url": "http://192.168.1.10:8484"}
    assert "amy-existing" not in ok.text

    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    env = dict(e.split("=", 1) for e in docker.containers["amy-notebook"]["config"]["Env"])
    assert env["AMY_AI_URL"] == "http://192.168.1.10:8484" and env["AMY_AI_KEY"] == "amy-existing"

    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    env = dict(e.split("=", 1) for e in docker.containers["amy-notebook"]["config"]["Env"])
    assert env["AMY_AI_URL"] == "http://ai-platform:8484"
    assert docker.containers["amy-notebook"]["state"] == "running"
    history = client.get("/api/apps/notebook/history", headers=AUTH).json()["events"]
    assert history[0]["kind"] == "connected" and "AI Platform" in history[0]["detail"]
    client.post("/api/apps/notebook/update", headers=AUTH)
    wait_job(client, "notebook")
    env = dict(e.split("=", 1) for e in docker.containers["amy-notebook"]["config"]["Env"])
    assert env["AMY_AI_URL"] == "http://ai-platform:8484"

    notes = client.delete("/api/apps/ai-platform", headers=AUTH).json()["notes"]
    assert "Notebook" in notes[0]


def test_unavailable_app_cant_install(client, github):
    github.manifests["Amy-WorkspAIce/ai-platform"] = {**AI_MANIFEST, "available": False}
    r = client.post("/api/apps", headers=AUTH, json={"id": "ai-platform"})
    assert r.status_code == 400 and "isn't available" in r.json()["detail"]
    assert client.post("/api/apps", headers=AUTH, json={"id": "nope"}).status_code == 404


def test_demux():
    frame = b"\x01\x00\x00\x00\x00\x00\x00\x03abc" + b"\x02\x00\x00\x00\x00\x00\x00\x02de"
    assert demux(frame) == "abcde"
    assert demux(b"plain tty output") == "plain tty output"


def test_settings_scoped_to_variants(client, docker, github):
    github.manifests["Amy-WorkspAIce/ai-platform"] = {
        **AI_MANIFEST,
        "settings": [{"name": "AMY_OLLAMA_URL", "label": "Ollama URL", "variants": ["slim"]}],
    }
    client.post(
        "/api/apps",
        headers=AUTH,
        json={
            "id": "ai-platform",
            "variant": "full",
            "settings": {"AMY_OLLAMA_URL": "http://x:11434"},
        },
    )
    wait_job(client, "ai-platform")
    env = dict(e.split("=", 1) for e in docker.containers["amy-ai-platform"]["config"]["Env"])
    assert "AMY_OLLAMA_URL" not in env


def test_hub_managed_keys_and_credentials(client, docker, github):
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    ai_env = dict(e.split("=", 1) for e in docker.containers["amy-ai-platform"]["config"]["Env"])
    creds = client.get("/api/apps/ai-platform/credentials", headers=AUTH).json()
    assert creds == {"key": ai_env["AMY_API_KEY"], "port": 8484}
    assert client.get("/api/apps/ai-platform/credentials").status_code == 401

    github.manifests["Amy-WorkspAIce/notebook"] = {**NOTEBOOK_MANIFEST, "key_env": "AMY_API_KEY"}
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    tenv = dict(e.split("=", 1) for e in docker.containers["amy-notebook"]["config"]["Env"])
    assert tenv["AMY_API_KEY"].startswith("amy-") and tenv["AMY_API_KEY"] != tenv["AMY_AI_KEY"]
    apps = {a["id"]: a for a in client.get("/api/apps", headers=AUTH).json()["apps"]}
    assert apps["notebook"]["has_key"] and apps["notebook"]["settings"]["AMY_API_KEY"] == "••••••"


def test_update_adds_a_key_to_older_installs(client, docker, github):
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    assert client.get("/api/apps/notebook/credentials", headers=AUTH).status_code == 400
    github.manifests["Amy-WorkspAIce/notebook"] = {**NOTEBOOK_MANIFEST, "key_env": "AMY_API_KEY"}
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps/notebook/update", headers=AUTH)
    wait_job(client, "notebook")
    assert (
        client.get("/api/apps/notebook/credentials", headers=AUTH).json()["key"].startswith("amy-")
    )


def test_update_available_badge(client, docker, github):
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    apps = client.get("/api/apps", headers=AUTH).json()
    assert apps["apps"][0]["update_available"] is False and apps["updates_checked_at"] is None

    github.registry["amy-workspaice/ai-platform:slim"] = "sha256:new"
    r = client.post("/api/apps/check-updates", headers=AUTH).json()
    assert r["updates"]["ai-platform"]["available"] is True
    apps = client.get("/api/apps", headers=AUTH).json()
    assert apps["apps"][0]["update_available"] is True and apps["updates_checked_at"]

    client.post("/api/apps/ai-platform/update", headers=AUTH)
    wait_job(client, "ai-platform")
    assert client.get("/api/apps", headers=AUTH).json()["apps"][0]["update_available"] is False
    docker.repo_digests["sha256:amy-ai-platform"] = [
        "ghcr.io/amy-workspaice/ai-platform@sha256:new"
    ]
    assert (
        client.post("/api/apps/check-updates", headers=AUTH).json()["updates"]["ai-platform"][
            "available"
        ]
        is False
    )

    github.registry.clear()
    r = client.post("/api/apps/check-updates", headers=AUTH).json()["updates"]["ai-platform"]
    assert r["available"] is None and "404" in r["error"]


def test_watchdog_starts_apps_that_failed_to_start(client, docker):
    import asyncio

    apps = client.app.state.apps
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps/ai-platform/stop", headers=AUTH)
    assert asyncio.run(apps.watch()) == []
    assert client.get("/api/apps", headers=AUTH).json()

    docker.start_error = 'could not select device driver "nvidia" with capabilities: [[gpu]]'
    assert client.post("/api/apps/ai-platform/start", headers=AUTH).status_code >= 400
    status = asyncio.run(apps.status())["ai-platform"]
    assert status["reason"].startswith("Couldn't start: could not select device driver")

    assert asyncio.run(apps.watch()) == []
    docker.start_error = None
    assert asyncio.run(apps.watch()) == []
    apps.revivals["ai-platform"] = (1, 0.0)
    assert asyncio.run(apps.watch()) == ["ai-platform"]
    assert docker.containers["amy-ai-platform"]["state"] == "running"
    assert "ai-platform" not in apps.revivals or asyncio.run(apps.watch()) == []


def test_apps_that_serve_mcp_are_connected_to_the_ai_platform(tmp_path, client, docker, github):
    import asyncio

    (tmp_path / "apps.d").mkdir(exist_ok=True)
    (tmp_path / "apps.d" / "docs.json").write_text(json.dumps({
        "schema": 1, "id": "docs", "name": "Docs", "image": "ghcr.io/amy-workspaice/docs",
        "port": 8500, "key_env": "AMY_API_KEY", "mcp": "/mcp",
        "requires": {"ai": {"url_env": "AMY_AI_URL", "key_env": "AMY_AI_KEY"}},
    }))  # fmt: skip
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    assert github.connector_calls == []

    client.post("/api/apps", headers=AUTH, json={"id": "docs"})
    assert wait_job(client, "docs")["error"] is None
    deadline = time.time() + 5
    while not github.connector_calls and time.time() < deadline:
        time.sleep(0.05)
    ai_env = dict(e.split("=", 1) for e in docker.containers["amy-ai-platform"]["config"]["Env"])
    docs_env = dict(e.split("=", 1) for e in docker.containers["amy-docs"]["config"]["Env"])
    method, app_id, body, auth = github.connector_calls[0]
    assert (method, app_id, auth) == ("PUT", "docs", f"Bearer {ai_env['AMY_API_KEY']}")
    assert body == {"name": "Docs", "url": "http://docs:8500/mcp",
                    "api_key": docs_env["AMY_API_KEY"], "source": "hub"}  # fmt: skip

    apps = client.app.state.apps
    github.ai_down = True
    assert asyncio.run(apps.connect_apps()) is False
    github.ai_down = False
    assert asyncio.run(apps.connect_apps()) is True
    assert asyncio.run(apps.connect_apps()) is True
    assert "re-connected" not in [e["kind"] for e in _history(client, "docs")]
    github.connectors.discard("docs")
    assert asyncio.run(apps.connect_apps()) is True
    assert _history(client, "docs")[0]["kind"] == "re-connected"

    client.delete("/api/apps/docs", headers=AUTH)
    assert github.connector_calls[-1][:2] == ("DELETE", "docs")


def test_missing_containers_are_recreated_and_recorded(client, docker):
    import asyncio

    apps = client.app.state.apps
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    assert asyncio.run(apps.watch()) == []

    del docker.containers["amy-ai-platform"]
    assert client.get("/api/apps", headers=AUTH).json()["apps"][0]["state"] == "missing"
    assert asyncio.run(apps.watch()) == ["ai-platform"]
    assert docker.containers["amy-ai-platform"]["state"] == "running"
    kinds = [
        e["kind"]
        for e in client.get("/api/apps/ai-platform/history", headers=AUTH).json()["events"]
    ]
    assert kinds[:2] == ["repaired", "missing"]

    del docker.containers["amy-ai-platform"]
    assert client.post("/api/apps/ai-platform/start", headers=AUTH).status_code == 200
    assert docker.containers["amy-ai-platform"]["state"] == "running"

    client.post("/api/apps/ai-platform/stop", headers=AUTH)
    asyncio.run(apps.watch())
    assert docker.containers["amy-ai-platform"]["state"] == "exited"
    assert client.get("/api/apps/history", headers=AUTH).json()["events"][0]["kind"] == "stopped"


def test_failed_update_restores_the_app(client, docker):
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    docker.create_failures = 1
    client.post("/api/apps/ai-platform/update", headers=AUTH)
    job = wait_job(client, "ai-platform")
    assert job["error"] and "restored" in job["warning"]
    assert docker.containers["amy-ai-platform"]["state"] == "running"


def test_uninstall_is_not_mistaken_for_missing(client, docker):
    import asyncio

    apps = client.app.state.apps
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    apps.removing.add("ai-platform")
    del docker.containers["amy-ai-platform"]
    assert asyncio.run(apps.watch()) == []
    assert "amy-ai-platform" not in docker.containers


def _install_two(client):
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    apps = client.app.state.apps
    for a in ("ai-platform", "notebook"):
        apps.updates[a] = {"available": True, "checked_at": 0, "error": None}
    return apps


def _wait_all(apps, ids):
    import time as _t

    for _ in range(400):
        finished = any(e["kind"] == "update all finished" for e in apps.history("hub"))
        if finished and all(apps.jobs[a].done for a in ids):
            return
        _t.sleep(0.05)
    raise AssertionError("updates didn't finish")


def _wait_for(check, what):
    for _ in range(400):
        if check():
            return
        time.sleep(0.05)
    raise AssertionError(what)


def test_update_all_restarts_each_app_as_soon_as_it_is_downloaded(client, docker, github):
    apps = _install_two(client)
    release = {"ai": False}
    pull = apps.docker.pull

    async def slow_ai(image, tag, auth=None, on_progress=None):
        import asyncio

        if "ai-platform" in image:
            done = 0
            while not release["ai"]:
                done += 1
                if on_progress:
                    on_progress("Downloading", done, 1000)
                await asyncio.sleep(0.02)
        return await pull(image, tag, auth, on_progress)

    apps.docker.pull = slow_ai
    queued = client.post("/api/apps/update-all", headers=AUTH).json()["queued"]
    assert sorted(queued) == ["ai-platform", "notebook"]
    _wait_for(lambda: apps.jobs["notebook"].done, "notebook waited for the AI Platform")
    assert apps.jobs["notebook"].phase == "Updated" and apps.jobs["notebook"].error is None
    assert not apps.jobs["ai-platform"].done
    assert apps.jobs["ai-platform"].phase.startswith("Downloading")
    release["ai"] = True
    _wait_all(apps, queued)
    assert all(apps.jobs[a].error is None for a in queued)
    assert apps.jobs["ai-platform"].phase == "Updated"
    assert docker.containers["amy-notebook"]["state"] == "running"
    kinds = [e["kind"] for e in apps.history("hub")]
    assert kinds.count("update all") == 1 and kinds.count("update all finished") == 1
    assert client.post("/api/apps/update-all", headers=AUTH).json()["queued"] == []


def test_waiting_rows_say_what_they_wait_for(client, docker, github):
    import asyncio

    apps = _install_two(client)
    apps._slots["download"] = asyncio.Semaphore(1)
    release = {"ai": False}
    pull = apps.docker.pull

    async def slow_ai(image, tag, auth=None, on_progress=None):
        if "ai-platform" in image:
            while not release["ai"]:
                if on_progress:
                    on_progress("Downloading", 250, 1000)
                await asyncio.sleep(0.02)
        return await pull(image, tag, auth, on_progress)

    apps.docker.pull = slow_ai
    queued = client.post("/api/apps/update-all", headers=AUTH).json()["queued"]
    assert queued == ["ai-platform", "notebook"]

    def row(app_id):
        listed = client.get("/api/apps", headers=AUTH).json()
        items = listed["apps"] if isinstance(listed, dict) else listed
        return next(a for a in items if a["id"] == app_id)["job"]

    _wait_for(lambda: "25%" in row("notebook")["phase"], "notebook didn't say what it waits for")
    assert row("notebook")["phase"] == "Waiting to download (after ai-platform 25%)"
    release["ai"] = True
    _wait_all(apps, queued)
    assert row("notebook")["phase"] == "Updated"


def test_a_stalled_download_fails_alone(client, docker, github):
    import asyncio

    apps = _install_two(client)
    apps.PULL_STALL, apps.PULL_CHECK = 0.3, 0.05
    pull = apps.docker.pull

    async def stuck(image, tag, auth=None, on_progress=None):
        if "notebook" in image:
            if on_progress:
                on_progress("Downloading", 10, 1000)
            await asyncio.sleep(3600)
        return await pull(image, tag, auth, on_progress)

    apps.docker.pull = stuck
    queued = client.post("/api/apps/update-all", headers=AUTH).json()["queued"]
    _wait_all(apps, queued)
    assert "stalled" in apps.jobs["notebook"].error
    assert apps.jobs["ai-platform"].error is None and apps.jobs["ai-platform"].phase == "Updated"
    assert docker.containers["amy-notebook"]["state"] == "running"
    finished = [e for e in apps.history("hub") if e["kind"] == "update all finished"][-1]
    assert finished["detail"] == "Updated ai-platform; failed: notebook"


def test_update_all_keeps_going_when_one_restart_fails(client, docker, github):
    apps = _install_two(client)
    create = apps.docker.create
    broken = {"once": True}

    async def flaky(name, *args, **kwargs):
        if name == "amy-notebook" and broken["once"]:
            broken["once"] = False
            raise DockerError("no space left on device")
        return await create(name, *args, **kwargs)

    apps.docker.create = flaky
    queued = client.post("/api/apps/update-all", headers=AUTH).json()["queued"]
    _wait_all(apps, queued)
    assert apps.jobs["notebook"].error and "restored" in apps.jobs["notebook"].warning
    assert apps.jobs["ai-platform"].error is None
    assert docker.containers["amy-notebook"]["state"] == "running"
    finished = [e for e in apps.history("hub") if e["kind"] == "update all finished"][-1]
    assert "failed: notebook" in finished["detail"]


def test_update_all_keeps_going_when_one_download_fails(client, docker, github):
    apps = _install_two(client)
    pull = apps.docker.pull

    async def flaky(image, *args, **kwargs):
        if "notebook" in image:
            raise DockerError("manifest unknown")
        return await pull(image, *args, **kwargs)

    apps.docker.pull = flaky
    queued = client.post("/api/apps/update-all", headers=AUTH).json()["queued"]
    _wait_all(apps, queued)
    assert apps.jobs["notebook"].error and apps.jobs["ai-platform"].error is None
    assert docker.containers["amy-notebook"]["state"] == "running"
    finished = [e for e in apps.history("hub") if e["kind"] == "update all finished"][-1]
    assert "failed: notebook" in finished["detail"]


def test_hub_joins_the_suite_network_once(make_client, docker):
    import asyncio

    docker.containers["amy-hub"] = {"config": {}, "state": "running"}
    client = make_client(hub_container="amy-hub")
    apps = client.app.state.apps
    assert asyncio.run(apps.join_suite_network()) is True
    assert "amy-suite" in docker.containers["amy-hub"]["networks"]
    assert "amy-suite" in docker.networks
    assert asyncio.run(apps.join_suite_network()) is False


def test_uninstall_notes_tell_required_from_optional_uses(client, docker, github):
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    github.manifests["Amy-WorkspAIce/docs"] = {
        **NOTEBOOK_MANIFEST, "id": "docs", "name": "Docs", "image": "ghcr.io/amy-workspaice/docs",
        "port": 8500, "requires": {"ai": {"url_env": "AMY_AI_URL", "key_env": "AMY_AI_KEY",
                                          "optional": True}},
    }  # fmt: skip
    github.repos.append({"full_name": "Amy-WorkspAIce/docs", "private": False,
                         "topics": ["amy-workspaice-app"], "default_branch": "main"})  # fmt: skip
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps", headers=AUTH, json={"id": "docs"})
    wait_job(client, "docs")
    notes = client.delete("/api/apps/ai-platform", headers=AUTH).json()["notes"]
    text = " ".join(notes)
    assert "Notebook used AI Platform and won't work" in text
    assert "Docs used AI Platform for extras; they keep working" in text


def test_hoster_customization(make_client, docker):
    """Admins turn parts of an app off, and give it its own frontend folder (AMY-87)."""
    with make_client(apps_dir="/mnt/user/appdata/amy") as client:
        client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
        wait_job(client, "ai-platform")
        got = client.get("/api/apps/ai-platform/customize", headers=AUTH).json()
        assert [(f["id"], f["on"]) for f in got["features"]] == [
            ("folders", True),
            ("images", False),
        ]
        assert got["frontend_location"] == "/mnt/user/appdata/amy/ai-platform-frontend"
        theme = client.get("/api/theme?app=ai-platform").json()
        assert theme["features"] == {"folders": True, "images": False}
        port = next(
            a
            for a in client.get("/api/apps", headers=AUTH).json()["apps"]
            if a["id"] == "ai-platform"
        )["host_port"]
        assert theme["apps"]["ai-platform"]["port"] == port
        r = client.put("/api/apps/ai-platform/customize", headers=AUTH,
                       json={"features": {"folders": False, "images": True}})  # fmt: skip
        assert r.status_code == 200
        assert client.get("/api/theme?app=ai-platform").json()["features"] == {
            "folders": False, "images": True,
        }  # fmt: skip
        assert client.get("/api/theme?app=nope").json()["features"] == {}
        bad = client.put("/api/apps/ai-platform/customize", headers=AUTH,
                         json={"features": {"nonsense": False}})  # fmt: skip
        assert bad.status_code == 400 and "no part called nonsense" in bad.json()["detail"]
        r = client.put("/api/apps/ai-platform/customize", headers=AUTH, json={"own_frontend": True})
        assert r.status_code == 200 and r.json()["own_frontend"]
        cfg = docker.containers["amy-ai-platform"]["config"]
        assert (
            "/mnt/user/appdata/amy/ai-platform-frontend:/app/custom:ro"
            in cfg["HostConfig"]["Binds"]
        )
        assert "AMY_STATIC_DIR=/app/custom" in cfg["Env"]
        client.put("/api/apps/ai-platform/customize", headers=AUTH, json={"own_frontend": False})
        cfg = docker.containers["amy-ai-platform"]["config"]
        assert cfg["HostConfig"]["Binds"] == ["/mnt/user/appdata/amy/ai-platform:/data"]
        assert not any(e.startswith("AMY_STATIC_DIR=") for e in cfg["Env"])


def test_own_frontend_in_a_volume(client, docker):
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.put("/api/apps/ai-platform/customize", headers=AUTH, json={"own_frontend": True})
    mounts = docker.containers["amy-ai-platform"]["config"]["HostConfig"]["Mounts"]
    assert {"Type": "volume", "Source": "amy-ai-platform-frontend", "Target": "/app/custom",
            "ReadOnly": True} in mounts  # fmt: skip
    client.delete("/api/apps/ai-platform?delete_data=true", headers=AUTH)
    assert "amy-ai-platform-frontend" in docker.volumes_removed


def test_stopped_apps_are_connected_but_stay_stopped(client, docker, github):
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    github.ai_platforms["http://192.168.1.10:8484"] = "amy-existing"
    client.put("/api/settings/ai", headers=AUTH,
               json={"url": "http://192.168.1.10:8484", "key": "amy-existing"})  # fmt: skip
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    client.post("/api/apps/notebook/stop", headers=AUTH)

    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    assert wait_job(client, "ai-platform")["phase"] == "Installed"
    notebook = docker.containers["amy-notebook"]
    env = dict(e.split("=", 1) for e in notebook["config"]["Env"])
    ai_env = dict(e.split("=", 1) for e in docker.containers["amy-ai-platform"]["config"]["Env"])
    assert env["AMY_AI_URL"] == "http://ai-platform:8484"
    assert env["AMY_AI_KEY"] == ai_env["AMY_API_KEY"]
    assert notebook["state"] != "running"

    client.post("/api/apps/ai-platform/update", headers=AUTH)
    wait_job(client, "ai-platform")
    events = client.get("/api/apps/notebook/history", headers=AUTH).json()["events"]
    assert [e["kind"] for e in events].count("connected") == 1


def test_docker_events_say_who_removed_a_container(client, docker):
    apps = client.app.state.apps
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")

    def event(action, **attrs):
        return {"Type": "container", "Action": action, "time": int(time.time()),
                "Actor": {"Attributes": {"amy.hub.app": "ai-platform", **attrs}}}  # fmt: skip

    apps.expected.clear()
    apps.on_docker_event(event("kill", signal="15"))
    apps.on_docker_event(event("die", exitCode="143"))
    apps.on_docker_event(event("destroy"))
    apps.on_docker_event({"Action": "destroy", "Actor": {"Attributes": {}}})
    hist = client.get("/api/apps/ai-platform/history", headers=AUTH).json()["events"]
    kinds = [e["kind"] for e in hist]
    assert kinds[:2] == ["removed outside the hub", "stopped outside the hub"]
    assert "crashed" not in kinds and "signal 15" not in hist[1]["detail"]
    assert "15" in hist[1]["detail"]

    apps.on_docker_event(event("die", exitCode="1"))

    client.post("/api/apps/ai-platform/update", headers=AUTH)
    wait_job(client, "ai-platform")
    apps.on_docker_event(event("kill", signal="9"))
    apps.on_docker_event(event("destroy"))
    first = client.get("/api/apps/ai-platform/history", headers=AUTH).json()["events"][0]
    assert first["kind"] == "container removed" and "update" in first["detail"]


def test_a_crash_without_a_kill_is_recorded(client, docker):
    apps = client.app.state.apps
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    apps.expected.clear()
    apps.on_docker_event({"Action": "die", "time": int(time.time()),
                          "Actor": {"Attributes": {"amy.hub.app": "ai-platform",
                                                   "exitCode": "1"}}})  # fmt: skip
    first = client.get("/api/apps/ai-platform/history", headers=AUTH).json()["events"][0]
    assert first["kind"] == "crashed" and "code 1" in first["detail"]


def test_the_docker_event_stream_is_read(tmp_path):
    import asyncio

    import httpx

    from app.docker import Docker

    lines = [{"Action": "destroy", "timeNano": 1}, {"Action": "kill", "timeNano": 2}]

    def handle(request):
        assert request.url.path == "/events"
        assert json.loads(request.url.params["filters"])["type"] == ["container"]
        return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines) + "\nnot json\n")

    async def read():
        d = Docker("tcp://docker:2375", transport=httpx.MockTransport(handle))
        out = [e async for e in d.events({"type": ["container"]}, since=5)]
        await d.close()
        return out

    assert [e["Action"] for e in asyncio.run(read())] == ["destroy", "kill"]


def test_watchdog_errors_are_recorded_and_others_still_checked(tmp_path, client, docker):
    import asyncio

    (tmp_path / "apps.d").mkdir(exist_ok=True)
    (tmp_path / "apps.d" / "docs.json").write_text(json.dumps({
        "schema": 1, "id": "docs", "name": "Docs", "image": "ghcr.io/amy-workspaice/docs",
        "port": 8500, "key_env": "AMY_API_KEY",
    }))  # fmt: skip
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    apps = client.app.state.apps
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "docs"})
    wait_job(client, "docs")
    del docker.containers["amy-docs"]
    real = apps.docker.inspect

    async def broken(name):
        if name == "amy-ai-platform":
            raise RuntimeError("socket hiccup")
        return await real(name)

    apps.docker.inspect = broken
    assert asyncio.run(apps.watch()) == ["docs"]
    asyncio.run(apps.watch())
    errors = [e for e in client.get("/api/apps/ai-platform/history", headers=AUTH).json()[
        "events"] if e["kind"] == "watchdog error"]  # fmt: skip
    assert len(errors) == 1 and "socket hiccup" in errors[0]["detail"]


def test_the_hubs_own_log_and_history(client):
    import logging

    logging.getLogger("app.test").warning("Something to find later key=abc123")
    logs = client.get("/api/hub/logs?tail=50", headers=AUTH).json()["logs"]
    assert "Something to find later" in logs
    events = client.get("/api/hub/history", headers=AUTH).json()["events"]
    assert events and events[-1]["kind"] == "started"


def _history(client, app_id):
    return client.get(f"/api/apps/{app_id}/history", headers=AUTH).json()["events"]


def test_a_repair_waits_for_a_container_name_still_in_use(client, docker):
    import asyncio

    apps = client.app.state.apps
    apps.CREATE_POLL = 0
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")

    del docker.containers["amy-ai-platform"]
    docker.create_conflicts, docker.removing = 1, 1
    assert asyncio.run(apps.watch()) == ["ai-platform"]
    assert docker.containers["amy-ai-platform"]["state"] == "running"
    assert docker.containers["amy-ai-platform"]["config"]["Image"]
    first = _history(client, "ai-platform")[0]
    assert first["kind"] == "repaired" and "recreated" in first["detail"]


def test_a_repair_keeps_a_container_that_came_back_running(client, docker):
    import asyncio

    apps = client.app.state.apps
    apps.CREATE_POLL = 0
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")

    del docker.containers["amy-ai-platform"]
    docker.create_conflicts, docker.conflict_state = 1, "running"
    assert asyncio.run(apps.watch()) == ["ai-platform"]
    assert docker.containers["amy-ai-platform"]["config"] == {}
    first = _history(client, "ai-platform")[0]
    assert first["kind"] == "repaired" and "already running" in first["detail"]


def test_an_update_retries_when_the_name_is_taken(client, docker):
    apps = client.app.state.apps
    apps.CREATE_POLL = 0
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")

    docker.create_conflicts, docker.conflict_state = 1, "running"
    assert client.post("/api/apps/ai-platform/update", headers=AUTH).status_code == 200
    job = wait_job(client, "ai-platform")
    assert not job.get("error"), job
    assert docker.containers["amy-ai-platform"]["config"]["Image"]
    assert docker.containers["amy-ai-platform"]["state"] == "running"


def test_a_name_that_stays_taken_still_fails_after_the_wait(client, docker):
    import asyncio

    apps = client.app.state.apps
    apps.CREATE_POLL, apps.CREATE_WAIT = 0, 0
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")

    del docker.containers["amy-ai-platform"]
    docker.create_conflicts = 5
    asyncio.run(apps.watch())
    assert _history(client, "ai-platform")[0]["kind"] == "repair failed"


def test_installed_apps_are_listed_by_name(tmp_path):
    from app.store import InstalledApp, Store

    store = Store(tmp_path)
    for manifest, port in ((NOTEBOOK_MANIFEST, 8490), (AI_MANIFEST, 8484)):
        m = AppManifest.model_validate(manifest)
        store.save_app(InstalledApp(id=m.id, manifest=m, variant="default", host_port=port))
    assert [a.manifest.name for a in store.apps().values()] == ["AI Platform", "Notebook"]
