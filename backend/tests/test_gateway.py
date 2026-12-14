"""The HTTPS gateway (AMY-12): the hub and each app over HTTPS on their own port."""

import json

import pytest

from tests.conftest import AUTH, wait_job

TASKS = {
    "schema": 1, "id": "tasks", "name": "Tasks", "image": "ghcr.io/amy-workspaice/tasks",
    "port": 8530, "key_env": "AMY_API_KEY",
}  # fmt: skip
DOCS = TASKS | {"id": "docs", "name": "Docs", "image": "ghcr.io/amy-workspaice/docs", "port": 8500}
SOCKET = "/var/run/tailscale/tailscaled.sock"


@pytest.fixture
def hub(tmp_path, make_client, docker, github):
    # The hub's own container, so it can find itself on the suite network.
    docker.containers["amy-hub"] = {
        "config": {"HostConfig": {"PortBindings": {"8480/tcp": [{"HostPort": "8480"}]}},
                   "Labels": {}, "Env": []},
        "state": "running",
    }  # fmt: skip
    (tmp_path / "apps.d").mkdir(exist_ok=True)
    (tmp_path / "apps.d" / "tasks.json").write_text(json.dumps(TASKS))
    (tmp_path / "apps.d" / "docs.json").write_text(json.dumps(DOCS))
    with make_client(hub_container="amy-hub") as c:
        c.post("/api/apps", headers=AUTH, json={"id": "tasks"})
        assert wait_job(c, "tasks")["error"] is None
        yield c


def caddyfile(docker) -> str:
    env = docker.containers["amy-gateway"]["config"]["Env"]
    return next(e for e in env if e.startswith("AMY_CADDYFILE=")).split("=", 1)[1]


def test_off_by_default(hub, docker):
    assert hub.get("/api/gateway", headers=AUTH).json()["state"] == "off"
    assert "amy-gateway" not in docker.containers
    assert hub.get("/api/apps", headers=AUTH).json()["gateway"] is None


def test_turn_on_with_lan_and_tailscale(hub, docker, tmp_path):
    r = hub.put("/api/gateway", headers=AUTH, json={
        "enabled": True, "lan_names": ["192.168.50.132", "Tower.local"],
        "tailscale_name": "tower.tail1234.ts.net"})  # fmt: skip
    assert r.status_code == 200, r.text
    status = r.json()
    assert status["ports"] == {"hub": 9480, "tasks": 9530} and status["error"] is None
    assert status["lan_names"] == ["192.168.50.132", "tower.local"]

    c = docker.containers["amy-gateway"]
    cfg = c["config"]
    assert cfg["Image"] == "caddy:2" and c["state"] == "running"
    assert set(cfg["HostConfig"]["PortBindings"]) == {"9480/tcp", "9530/tcp"}
    mounts = {m["Target"]: m for m in cfg["HostConfig"]["Mounts"]}
    assert mounts["/data"]["Source"] == "amy-gateway-data"
    assert mounts[SOCKET]["ReadOnly"] is True  # Tailscale certificates
    assert "amy-suite" in cfg["NetworkingConfig"]["EndpointsConfig"]
    # No admin endpoint reachable from the network.
    text = caddyfile(docker)
    assert "admin localhost:2019" in text and "default_sni 192.168.50.132" in text
    assert "https://192.168.50.132:9530, https://tower.local:9530 {\n\ttls internal\n" \
           "\treverse_proxy tasks:8530\n}" in text  # fmt: skip
    assert "https://tower.tail1234.ts.net:9530 {\n\treverse_proxy tasks:8530\n}" in text
    assert "reverse_proxy amy-hub:8480" in text

    apps = hub.get("/api/apps", headers=AUTH).json()
    assert apps["gateway"] == {"hub_port": 9480,
                               "names": ["192.168.50.132", "tower.local", "tower.tail1234.ts.net"]}  # fmt: skip
    assert apps["apps"][0]["gateway_port"] == 9530

    # Settings that didn't change leave the running gateway alone.
    docker.containers["amy-gateway"]["marker"] = True
    hub.put("/api/gateway", headers=AUTH, json={
        "enabled": True, "lan_names": ["192.168.50.132", "tower.local"],
        "tailscale_name": "tower.tail1234.ts.net"})  # fmt: skip
    assert docker.containers["amy-gateway"].get("marker")


def test_new_and_removed_apps_get_and_lose_ports(hub, docker):
    hub.put("/api/gateway", headers=AUTH, json={"enabled": True, "lan_names": ["10.0.0.5"]})
    assert "tailscale" not in json.dumps(docker.containers["amy-gateway"]["config"]["HostConfig"])
    hub.post("/api/apps", headers=AUTH, json={"id": "docs"})
    assert wait_job(hub, "docs")["error"] is None
    import time

    for _ in range(100):  # the started hook runs in the background
        if "9500/tcp" in docker.containers["amy-gateway"]["config"]["HostConfig"]["PortBindings"]:
            break
        time.sleep(0.05)
    assert hub.get("/api/gateway", headers=AUTH).json()["ports"] == {
        "hub": 9480, "tasks": 9530, "docs": 9500}  # fmt: skip
    assert "reverse_proxy docs:8500" in caddyfile(docker)

    hub.delete("/api/apps/docs", headers=AUTH)
    assert hub.get("/api/gateway", headers=AUTH).json()["ports"] == {"hub": 9480, "tasks": 9530}
    assert "docs:8500" not in caddyfile(docker)

    hub.put("/api/gateway", headers=AUTH, json={"enabled": False, "lan_names": ["10.0.0.5"]})
    assert "amy-gateway" not in docker.containers
    assert hub.get("/api/apps", headers=AUTH).json()["gateway"] is None


def test_without_tailscale_on_the_server(hub, docker):
    docker.missing_paths.add(SOCKET)
    status = hub.put("/api/gateway", headers=AUTH, json={
        "enabled": True, "lan_names": ["10.0.0.5"], "tailscale_name": "tower.t.ts.net"}).json()  # fmt: skip
    assert status["error"] is None and "Tailscale isn't running" in status["warning"]
    assert docker.containers["amy-gateway"]["state"] == "running"
    assert "ts.net" not in caddyfile(docker) and "https://10.0.0.5:9530" in caddyfile(docker)


def test_checks_and_permissions(hub, docker):
    bad = [
        {"enabled": True, "lan_names": []},
        {"enabled": True, "lan_names": ["http://x"]},
        {"enabled": True, "lan_names": ["tower.t.ts.net"]},
        {"enabled": True, "lan_names": ["10.0.0.5"], "tailscale_name": "tower.local"},
    ]
    for body in bad:
        assert hub.put("/api/gateway", headers=AUTH, json=body).status_code == 400, body
    assert "amy-gateway" not in docker.containers
    assert hub.put("/api/gateway", json={"enabled": False}).status_code == 401


def test_ca_certificate(hub, docker):
    assert hub.get("/api/gateway/ca.crt").status_code == 404
    hub.put("/api/gateway", headers=AUTH, json={"enabled": True, "lan_names": ["10.0.0.5"]})
    pem = b"-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"
    docker.containers["amy-gateway"]["files"] = {"/data/caddy/pki/authorities/local/root.crt": pem}
    r = hub.get("/api/gateway/ca.crt")  # public: anyone installing it on a device
    assert r.status_code == 200 and r.content == pem
    assert r.headers["content-type"].startswith("application/x-x509-ca-cert")
