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

    from tests.fakes import TAVERN_MANIFEST, FakeGitHub

    setup_admin(client)
    client.post("/api/users", headers=H,
                json={"username": "sam", "password": "member pass", "role": "member"})  # fmt: skip
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    github.manifests["Amy-WorkspAIce/tavern"] = {
        **TAVERN_MANIFEST, "key_env": "AMY_API_KEY", "identity_env": "AMY_HUB_SECRET"}  # fmt: skip
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "tavern"})
    wait_job(client, "tavern")
    env = dict(e.split("=", 1) for e in docker.containers["amy-tavern"]["config"]["Env"])
    secret = env["AMY_HUB_SECRET"]
    assert secret and secret != env["AMY_API_KEY"]

    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "sam", "password": "member pass"})
    apps = {a["id"]: a for a in client.get("/api/apps").json()["apps"]}
    assert (
        apps["tavern"]["accounts"] is True
        and apps["tavern"]["settings"]["AMY_HUB_SECRET"] == "••••••"
    )
    out = client.get("/api/apps/tavern/sign-in").json()
    assert "key" not in out
    payload, sig = out["identity"].split(".")
    want = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    assert base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4)) == want
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["aud"] == "tavern" and claims["name"] == "sam" and claims["role"] == "member"
    assert 0 < claims["exp"] - time.time() <= 120
    assert client.get("/api/apps/tavern/credentials").status_code == 403
    assert client.get("/api/apps/ai-platform/sign-in").json()["key"].startswith("amy-")
    client.post("/api/auth/logout")
    assert client.get("/api/apps/tavern/sign-in", headers=AUTH).status_code == 400
    assert (
        client.get("/api/apps/tavern/credentials", headers=AUTH).json()["key"] == env["AMY_API_KEY"]
    )


def test_deleting_an_account_tells_apps_that_take_hub_accounts(client, docker, github):
    import base64
    import json
    import time

    from tests.fakes import TAVERN_MANIFEST, FakeGitHub

    setup_admin(client)
    sam = client.post("/api/users", headers=H,
                      json={"username": "sam", "password": "member pass", "role": "member"}).json()  # fmt: skip
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    github.manifests["Amy-WorkspAIce/tavern"] = {
        **TAVERN_MANIFEST, "key_env": "AMY_API_KEY", "identity_env": "AMY_HUB_SECRET"}  # fmt: skip
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "tavern"})
    wait_job(client, "tavern")
    assert client.delete(f"/api/users/{sam['id']}", headers=H).status_code == 204
    deadline = time.time() + 5
    while not github.account_events and time.time() < deadline:
        time.sleep(0.02)
    assert [host for host, _ in github.account_events] == ["tavern"]
    payload = github.account_events[0][1].split(".")[0]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["kind"] == "account-deleted" and claims["name"] == "sam"
    assert claims["aud"] == "tavern" and claims["jti"]
    events = client.get("/api/apps/history", headers=AUTH).json()["events"]
    assert any(e["kind"] == "account removed" and e["app"] == "tavern" for e in events)
    assert client.delete(f"/api/users/{sam['id']}", headers=H).status_code == 404


def test_home_address_is_public_and_readable_from_apps(client):
    r = client.get("/api/auth/home-address")
    assert r.status_code == 200 and r.json() is None
    assert r.headers["access-control-allow-origin"] == "*"
