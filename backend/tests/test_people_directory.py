import base64
import hashlib
import hmac
import json
import time

from tests.conftest import wait_job
from tests.fakes import NOTEBOOK_MANIFEST, FakeGitHub
from tests.test_auth import AUTH, H, setup_admin


def _claims(token: str) -> dict:
    payload = token.split(".")[0]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _call_token(secret: str, app_id: str, **over) -> str:
    claims = {"kind": "app-call", "iss": app_id, "aud": "hub", "exp": int(time.time()) + 60}
    payload = _b64(json.dumps({**claims, **over}).encode())
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{_b64(sig)}"


def _install_notebook(client, github) -> str:
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    github.manifests["Amy-WorkspAIce/notebook"] = {
        **NOTEBOOK_MANIFEST, "key_env": "AMY_API_KEY", "identity_env": "AMY_HUB_SECRET"}  # fmt: skip
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps", headers=AUTH, json={"id": "ai-platform", "variant": "slim"})
    wait_job(client, "ai-platform")
    client.post("/api/apps", headers=AUTH, json={"id": "notebook"})
    wait_job(client, "notebook")
    return client.app.state.apps.identity_secret("notebook")


def _add(client, name: str, role: str = "member", app_roles: dict | None = None) -> dict:
    body = {"username": name, "password": "member pass", "role": role}
    if app_roles:
        body["app_roles"] = app_roles
    return client.post("/api/users", headers=H, json=body).json()


def _wait_events(github, n: int) -> None:
    deadline = time.time() + 5
    while len(github.account_events) < n and time.time() < deadline:
        time.sleep(0.02)


def test_apps_get_the_hub_address(client, github):
    setup_admin(client)
    _install_notebook(client, github)
    app = client.app.state.store.apps()["notebook"]
    assert client.app.state.apps._env(app)["AMY_HUB_URL"].endswith(":8480")


def test_directory_lists_accounts_for_the_calling_app(client, github):
    setup_admin(client)
    secret = _install_notebook(client, github)
    _add(client, "alice")
    _add(client, "albert", app_roles={"notebook": "admin"})
    _add(client, "sally")
    auth = {"Authorization": f"Bearer {_call_token(secret, 'notebook')}"}
    r = client.get("/api/people/directory?q=AL", headers=auth)
    assert r.status_code == 200
    people = r.json()["people"]
    assert [p["username"] for p in people] == ["albert", "alex", "alice", "sally"]
    assert {p["username"]: p["role"] for p in people}["albert"] == "admin"
    one = client.get("/api/people/directory?q=al&limit=1", headers=auth).json()
    assert len(one["people"]) == 1 and one["total"] == 4


def test_directory_refuses_anyone_but_an_app(client, github):
    setup_admin(client)
    secret = _install_notebook(client, github)
    path = "/api/people/directory?q=a"
    assert client.get(path).status_code == 401
    assert client.get(path, headers=AUTH).status_code == 401
    bad = {"Authorization": f"Bearer {_call_token('wrong secret', 'notebook')}"}
    assert client.get(path, headers=bad).status_code == 401
    old = {"Authorization": f"Bearer {_call_token(secret, 'notebook', exp=int(time.time()) - 5)}"}
    assert client.get(path, headers=old).status_code == 401
    far = {
        "Authorization": f"Bearer {_call_token(secret, 'notebook', exp=int(time.time()) + 9999)}"
    }
    assert client.get(path, headers=far).status_code == 401
    other = {"Authorization": f"Bearer {_call_token(secret, 'docs')}"}
    assert client.get(path, headers=other).status_code == 401


def test_changing_a_role_tells_apps(client, github):
    setup_admin(client)
    _install_notebook(client, github)
    sam = _add(client, "sam")
    github.account_events.clear()
    r = client.patch(
        f"/api/users/{sam['id']}", headers=H, json={"app_roles": {"notebook": "admin"}}
    )
    assert r.status_code == 200
    _wait_events(github, 1)
    claims = _claims(github.account_events[0][1])
    assert github.account_events[0][0] == "notebook"
    assert claims["kind"] == "account-changed" and claims["name"] == "sam"
    assert claims["role"] == "admin" and claims["sign_out"] is False
    client.patch(f"/api/users/{sam['id']}", headers=H, json={"app_roles": {}})
    _wait_events(github, 2)
    assert _claims(github.account_events[1][1])["role"] == "member"
    client.patch(f"/api/users/{sam['id']}", headers=H, json={"password": "a new password"})
    _wait_events(github, 3)
    assert _claims(github.account_events[2][1])["sign_out"] is True
    events = client.get("/api/apps/history", headers=AUTH).json()["events"]
    assert any(e["kind"] == "account changed" and e["app"] == "notebook" for e in events)


def test_no_event_when_nothing_about_access_changed(client, github):
    setup_admin(client)
    _install_notebook(client, github)
    sam = _add(client, "sam")
    github.account_events.clear()
    client.patch(f"/api/users/{sam['id']}", headers=H, json={"role": "member"})
    time.sleep(0.2)
    assert github.account_events == []
