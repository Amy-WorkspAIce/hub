from app.auth import hash_password, verify_password
from tests.conftest import AUTH, wait_job

H = {"x-amy-hub": "1"}


def setup_admin(client, password="correct horse"):
    return client.post(
        "/api/auth/setup", json={"api_key": "test-key", "username": "alex", "password": password}
    )


def test_password_hashing():
    stored = hash_password("s3cret-pass")
    assert stored.startswith("scrypt$") and "s3cret" not in stored
    assert verify_password("s3cret-pass", stored) and not verify_password("wrong", stored)
    assert not verify_password("x", "garbage")


def test_first_run_setup_needs_the_api_key_once(client):
    assert client.get("/api/auth/status").json() == {
        "setup_required": True,
        "user": None,
        "home": None,
    }
    bad = client.post(
        "/api/auth/setup", json={"api_key": "nope", "username": "alex", "password": "correct horse"}
    )
    assert bad.status_code == 401
    assert setup_admin(client, "short").status_code == 400
    r = setup_admin(client)
    assert r.status_code == 200 and r.json()["user"]["role"] == "admin"
    assert "amy_hub_session" in r.cookies
    status = client.get("/api/auth/status").json()
    assert status["setup_required"] is False and status["user"]["username"] == "alex"
    assert setup_admin(client).status_code == 409


def test_login_logout_and_rate_limit(client):
    setup_admin(client)
    client.post("/api/auth/logout")
    assert client.get("/api/apps").status_code == 401
    assert (
        client.post(
            "/api/auth/login", json={"username": "ALEX", "password": "correct horse"}
        ).status_code
        == 200
    )
    assert client.get("/api/apps").status_code == 200
    client.post("/api/auth/logout")
    for _ in range(5):
        assert (
            client.post(
                "/api/auth/login", json={"username": "alex", "password": "nope"}
            ).status_code
            == 401
        )
    assert (
        client.post(
            "/api/auth/login", json={"username": "alex", "password": "correct horse"}
        ).status_code
        == 429
    )


def test_cookie_changes_need_the_csrf_header(client):
    setup_admin(client)
    assert client.post("/api/apps/check-updates").status_code == 403
    assert client.post("/api/apps/check-updates", headers=H).status_code == 200


def test_members_can_open_apps_but_not_manage(client, docker):
    setup_admin(client)
    r = client.post(
        "/api/users",
        headers=H,
        json={"username": "sam", "password": "member pass", "role": "member"},
    )
    assert r.status_code == 201 and "password" not in r.json()
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "sam", "password": "member pass"})
    assert client.get("/api/apps").status_code == 200
    assert client.get("/api/apps/ai-platform/credentials").json()["key"].startswith("amy-")
    assert client.get("/api/system").status_code == 200
    for method, path in [
        ("get", "/api/catalog"),
        ("post", "/api/apps"),
        ("post", "/api/apps/ai-platform/stop"),
        ("delete", "/api/apps/ai-platform"),
        ("get", "/api/apps/ai-platform/logs"),
        ("get", "/api/settings"),
        ("get", "/api/users"),
    ]:
        assert getattr(client, method)(path, headers=H).status_code == 403, path


def test_user_management_and_last_admin(client):
    setup_admin(client)
    users = client.get("/api/users", headers=H).json()
    admin_id = users[0]["id"]
    assert (
        client.post(
            "/api/users", headers=H, json={"username": "alex", "password": "whatever1"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/users", headers=H, json={"username": "bad name!", "password": "whatever1"}
        ).status_code
        == 400
    )
    sam = client.post(
        "/api/users", headers=H, json={"username": "sam", "password": "member pass"}
    ).json()
    assert sam["role"] == "member"
    assert (
        client.patch(f"/api/users/{admin_id}", headers=H, json={"role": "member"}).status_code
        == 400
    )
    assert client.delete(f"/api/users/{admin_id}", headers=H).status_code == 400
    assert (
        client.patch(f"/api/users/{sam['id']}", headers=H, json={"role": "admin"}).json()["role"]
        == "admin"
    )
    client.patch(f"/api/users/{sam['id']}", headers=H, json={"password": "new pass 123"})
    assert client.delete(f"/api/users/{sam['id']}", headers=H).status_code == 204
    assert [u["username"] for u in client.get("/api/users", headers=H).json()] == ["alex"]


def test_change_own_password_ends_other_sessions(client, make_client):
    setup_admin(client)
    with make_client() as other:
        other.post("/api/auth/login", json={"username": "alex", "password": "correct horse"})
        assert other.get("/api/apps").status_code == 200
        bad = client.put(
            "/api/auth/password", headers=H, json={"current": "wrong", "new": "brand new pass"}
        )
        assert bad.status_code == 400
        ok = client.put(
            "/api/auth/password",
            headers=H,
            json={"current": "correct horse", "new": "brand new pass"},
        )
        assert ok.status_code == 200
        assert client.get("/api/apps").status_code == 200
        assert other.get("/api/apps").status_code == 401


def test_open_signs_members_in_with_their_account(client, docker, github):
    """Apps with identity_env get a secret; Open hands them a signed token naming the person,
    and members no longer get those apps' keys."""
    import base64
    import hashlib
    import hmac
    import json
    import time

    from tests.fakes import NOTEBOOK_MANIFEST, FakeGitHub

    setup_admin(client)
    client.post("/api/users", headers=H,
                json={"username": "sam", "password": "member pass", "role": "member"})  # fmt: skip
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    github.manifests["Amy-WorkspAIce/notebook"] = {
        **NOTEBOOK_MANIFEST, "key_env": "AMY_API_KEY", "identity_env": "AMY_HUB_SECRET"}  # fmt: skip
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    env = dict(e.split("=", 1) for e in docker.containers["amy-notebook"]["config"]["Env"])
    secret = env["AMY_HUB_SECRET"]
    assert secret and secret != env["AMY_API_KEY"]

    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "sam", "password": "member pass"})
    apps = {a["id"]: a for a in client.get("/api/apps").json()["apps"]}
    assert (
        apps["notebook"]["accounts"] is True
        and apps["notebook"]["settings"]["AMY_HUB_SECRET"] == "••••••"
    )
    out = client.get("/api/apps/notebook/sign-in").json()
    assert "key" not in out
    payload, sig = out["identity"].split(".")
    want = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)) == want
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["aud"] == "notebook" and claims["name"] == "sam" and claims["role"] == "member"
    assert 0 < claims["exp"] - time.time() <= 120
    assert client.get("/api/apps/notebook/credentials").status_code == 403
    assert client.get("/api/apps/ai-platform/sign-in").json()["key"].startswith("amy-")
    client.post("/api/auth/logout")
    assert client.get("/api/apps/notebook/sign-in", headers=AUTH).status_code == 400
    assert (
        client.get("/api/apps/notebook/credentials", headers=AUTH).json()["key"]
        == env["AMY_API_KEY"]
    )


def test_deleting_an_account_tells_apps_that_take_hub_accounts(client, docker, github):
    import base64
    import json
    import time

    from tests.fakes import NOTEBOOK_MANIFEST, FakeGitHub

    setup_admin(client)
    sam = client.post("/api/users", headers=H,
                      json={"username": "sam", "password": "member pass", "role": "member"}).json()  # fmt: skip
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    github.manifests["Amy-WorkspAIce/notebook"] = {
        **NOTEBOOK_MANIFEST, "key_env": "AMY_API_KEY", "identity_env": "AMY_HUB_SECRET"}  # fmt: skip
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    assert client.delete(f"/api/users/{sam['id']}", headers=H).status_code == 204
    deadline = time.time() + 5
    while not github.account_events and time.time() < deadline:
        time.sleep(0.02)
    assert [host for host, _ in github.account_events] == ["notebook"]
    payload = github.account_events[0][1].split(".")[0]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["kind"] == "account-deleted" and claims["name"] == "sam"
    assert claims["aud"] == "notebook" and claims["jti"]
    events = client.get("/api/apps/history", headers=AUTH).json()["events"]
    assert any(e["kind"] == "account removed" and e["app"] == "notebook" for e in events)
    assert client.delete(f"/api/users/{sam['id']}", headers=H).status_code == 404


def test_home_address_is_public_and_readable_from_apps(client):
    r = client.get("/api/auth/home-address")
    assert r.status_code == 200 and r.json() is None
    assert r.headers["access-control-allow-origin"] == "*"


def _events(github, n, timeout=5):
    import base64
    import json
    import time

    deadline = time.time() + timeout
    while len(github.account_events) < n and time.time() < deadline:
        time.sleep(0.02)
    out = []
    for host, token in github.account_events:
        payload = token.split(".")[0]
        out.append(
            (host, json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))))
        )
    return out


def _install_accounts_app(client, github, dav=None):
    from tests.fakes import NOTEBOOK_MANIFEST, FakeGitHub

    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    manifest = {**NOTEBOOK_MANIFEST, "key_env": "AMY_API_KEY", "identity_env": "AMY_HUB_SECRET"}
    if dav:
        manifest["dav"] = dav
    github.manifests["Amy-WorkspAIce/notebook"] = manifest
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")


def test_renaming_an_account_tells_apps(client, docker, github):
    setup_admin(client)
    sam = client.post("/api/users", headers=H,
                      json={"username": "sam", "password": "member pass", "role": "member"}).json()  # fmt: skip
    _install_accounts_app(client, github)
    r = client.patch(f"/api/users/{sam['id']}", headers=H, json={"username": "samuel"})
    assert r.status_code == 200 and r.json()["username"] == "samuel"
    kinds = [(c["kind"], c["name"], c.get("new_name")) for _, c in _events(github, 1)]
    assert ("account-renamed", "sam", "samuel") in kinds
    taken = client.patch(f"/api/users/{sam['id']}", headers=H, json={"username": "alex"})
    assert taken.status_code == 400
    history = client.get(f"/api/users/{sam['id']}/history", headers=H).json()["events"]
    assert any(e["kind"] == "renamed" for e in history)


def test_removing_an_account_can_hand_things_over(client, docker, github):
    setup_admin(client)
    admin = client.get("/api/auth/status").json()["user"]
    sam = client.post("/api/users", headers=H,
                      json={"username": "sam", "password": "member pass", "role": "member"}).json()  # fmt: skip
    _install_accounts_app(client, github)
    assert (
        client.delete(f"/api/users/{sam['id']}?hand_to={sam['id']}", headers=H).status_code == 400
    )
    r = client.delete(f"/api/users/{sam['id']}?hand_to={admin['id']}", headers=H)
    assert r.status_code == 204
    claims = [c for _, c in _events(github, 1) if c["kind"] == "account-deleted"]
    assert claims and claims[0]["name"] == "sam" and claims[0]["hand_to"] == admin["username"]


def test_prefs_reach_tokens_theme_and_apps(client, docker, github):
    from app.identity import sign_in_token  # noqa: F401

    setup_admin(client)
    admin = client.get("/api/auth/status").json()["user"]
    _install_accounts_app(client, github)
    app = client.app
    prefs = app.state.preferences
    full = prefs.set_own(admin["id"], {"time_zone": "Europe/Paris", "clock": "12"})
    assert full["time_zone"] == "Europe/Paris" and full["week_start"] == "auto"
    assert app.state.apps.prefs_of(admin["id"])["clock"] == "12"
    theme = client.get("/api/theme?app=notebook").json()
    assert theme["prefs"]["time_zone"] == "Europe/Paris"
    import pytest

    from app.personal import PersonalError

    with pytest.raises(PersonalError):
        prefs.set_own(admin["id"], {"time_zone": "Mars/Base"})
    opened = app.state.apps.sign_in("notebook", admin["id"], admin["username"], "admin")
    import base64
    import json

    payload = opened["identity"].split(".")[0]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["prefs"]["time_zone"] == "Europe/Paris"


def test_devices_go_to_apps_with_phone_sync(client, docker, github):
    import asyncio

    setup_admin(client)
    admin = client.get("/api/auth/status").json()["user"]
    _install_accounts_app(client, github, dav={"kind": "caldav", "path": "/dav/"})
    app = client.app
    device, password = app.state.devices.add(admin["id"], "My phone")
    assert password and "hash" not in device
    asyncio.run(app.state.apps.send_devices(admin["id"], admin["username"]))
    sent = [c for _, c in _events(github, 1) if c["kind"] == "devices"]
    assert sent and sent[-1]["devices"][0]["label"] == "My phone"
    assert len(sent[-1]["devices"][0]["hash"]) == 64
