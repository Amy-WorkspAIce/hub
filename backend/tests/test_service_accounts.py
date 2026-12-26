import hashlib
import json
import secrets
import time

import pytest

from tests.conftest import AUTH, wait_job

TASKS = {
    "schema": 1, "id": "tasks", "name": "Tasks", "image": "ghcr.io/amy-workspaice/tasks",
    "port": 8530, "key_env": "AMY_API_KEY", "service_accounts": "/api/service-keys/hub",
    "scopes": [
        {"id": "tasks:read", "label": "Read tasks"},
        {"id": "tasks:write", "label": "Change tasks", "write": True},
        {"id": "projects:admin", "label": "Manage projects", "write": True},
    ],
}  # fmt: skip
EDITOR = ["tasks:read", "tasks:write"]


def sha(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def wait_for(cond, timeout=5):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("timed out")


@pytest.fixture
def hub(tmp_path, client, github):
    (tmp_path / "apps.d").mkdir(exist_ok=True)
    (tmp_path / "apps.d" / "tasks.json").write_text(json.dumps(TASKS))
    client.post("/api/apps", headers=AUTH, json={"id": "tasks"})
    assert wait_job(client, "tasks")["error"] is None
    github.service_calls.clear()
    return client


def test_admin_creates_rotates_and_revokes(hub, github, docker):
    r = hub.post("/api/service-accounts", headers=AUTH, json={
        "name": "Claude", "description": "Dev agent",
        "apps": {"tasks": {"projects": ["AMY"], "role": "editor"}},
    })  # fmt: skip
    assert r.status_code == 201, r.text
    key, account = r.json()["key"], r.json()["account"]
    assert key.startswith("amy_") and len(key) > 40
    env = dict(e.split("=", 1) for e in docker.containers["amy-tasks"]["config"]["Env"])
    method, host, account_id, body, auth = github.service_calls[-1]
    assert (method, host, account_id, auth) == (
        "PUT",
        "tasks",
        account["id"],
        f"Bearer {env['AMY_API_KEY']}",
    )
    assert body == {
        "name": "Claude",
        "key_hash": sha(key),
        "grants": {"projects": ["AMY"], "role": "editor", "scopes": EDITOR},
        "sponsor": None,
    }
    assert account["apps"][0]["sync"]["ok"] is True

    listing = hub.get("/api/service-accounts", headers=AUTH).json()
    assert "key_hash" not in json.dumps(listing) and key not in json.dumps(listing)
    assert [a["id"] for a in listing["apps"]] == ["hub", "tasks"]

    me = hub.get("/api/service-accounts/me", headers={"Authorization": f"Bearer {key}"}).json()
    assert me["status"] == "active" and me["apps"][0]["id"] == "tasks" and me["apps"][0]["port"]

    new = hub.post(f"/api/service-accounts/{account['id']}/rotate", headers=AUTH).json()["key"]
    assert github.service_calls[-1][3]["key_hash"] == sha(new)
    assert (
        hub.get("/api/service-accounts/me", headers={"Authorization": f"Bearer {key}"}).status_code
        == 401
    )

    assert (
        hub.post("/api/service-accounts", headers=AUTH, json={"name": "claude"}).status_code == 409
    )
    assert (
        hub.post("/api/service-accounts", headers=AUTH, json={"name": "x", "apps": {}}).status_code
        == 400
    )
    assert hub.post("/api/service-accounts", headers=AUTH,
                    json={"name": "ci", "apps": {"docs": {}}}).status_code == 400  # fmt: skip

    hub.put(f"/api/service-accounts/{account['id']}", headers=AUTH, json={"apps": {}})
    assert github.service_calls[-1][:3] == ("DELETE", "tasks", account["id"])
    assert hub.delete(f"/api/service-accounts/{account['id']}", headers=AUTH).status_code == 204
    assert hub.get("/api/service-accounts", headers=AUTH).json()["accounts"] == []


def test_requests_off_by_default_then_approved(hub, github):
    key = "amy_" + secrets.token_urlsafe(32)
    ask = {"name": "Claude", "description": "Claude Code, for AMY dev",
           "apps": {"tasks": {"projects": ["AMY"], "role": "editor"}}, "key": key}  # fmt: skip
    assert hub.post("/api/service-account-requests", json=ask).status_code == 403
    hub.put("/api/settings/service-account-requests", headers=AUTH, json={"enabled": True})

    weak = ask | {"key": "amy_short"}
    assert hub.post("/api/service-account-requests", json=weak).status_code == 400
    r = hub.post("/api/service-account-requests", json=ask)
    assert r.status_code == 202, r.text
    rid = r.json()["id"]
    assert hub.post("/api/service-account-requests", json=ask).status_code == 409

    bearer = {"Authorization": f"Bearer {key}"}
    assert hub.get("/api/service-accounts/me", headers=bearer).json()["status"] == "pending"
    listing = hub.get("/api/service-accounts", headers=AUTH).json()
    assert listing["requests"][0]["name"] == "Claude" and key not in json.dumps(listing)
    assert "key_hash" not in json.dumps(listing)
    assert github.service_calls == []

    account = hub.post(f"/api/service-account-requests/{rid}/approve", headers=AUTH, json={}).json()
    assert account["source"] == "request" and account["created_by"] == "API key"
    assert github.service_calls[-1][3]["key_hash"] == sha(key)
    me = hub.get("/api/service-accounts/me", headers=bearer).json()
    assert me["status"] == "active" and me["name"] == "Claude"
    assert hub.post(f"/api/service-account-requests/{rid}/deny", headers=AUTH).status_code == 409


def test_denied_request_and_unknown_keys(hub):
    hub.put("/api/settings/service-account-requests", headers=AUTH, json={"enabled": True})
    key = "amy_" + secrets.token_urlsafe(32)
    rid = hub.post("/api/service-account-requests",
                   json={"name": "bot", "apps": {"tasks": {}}, "key": key}).json()["id"]  # fmt: skip
    hub.post(f"/api/service-account-requests/{rid}/deny", headers=AUTH)
    bearer = {"Authorization": f"Bearer {key}"}
    assert hub.get("/api/service-accounts/me", headers=bearer).json()["status"] == "denied"
    other = {"Authorization": "Bearer amy_" + secrets.token_urlsafe(32)}
    assert hub.get("/api/service-accounts/me", headers=other).status_code == 401
    assert hub.get("/api/service-accounts/me").status_code == 401
    assert hub.get("/api/service-accounts", headers=bearer).status_code == 401


def test_restarted_app_gets_its_accounts_again(hub, github):
    hub.post("/api/service-accounts", headers=AUTH, json={"name": "ci", "apps": {"tasks": {}}})
    github.service_calls.clear()
    hub.post("/api/apps/tasks/restart", headers=AUTH)
    wait_for(lambda: any(c[0] == "PUT" for c in github.service_calls))
    assert github.service_calls[0][3]["name"] == "ci"


def test_read_only_hub_status(hub, github, docker):
    """AMY-115: an account given the hub reads its status (apps, versions, history, logs with
    keys hidden) and can change nothing; one without it reads nothing."""
    from app import routes

    routes._VERSIONS.clear()
    github.health_versions["tasks"] = "0.13.0"
    r = hub.post("/api/service-accounts", headers=AUTH, json={
        "name": "Watcher", "apps": {"hub": {}, "tasks": {}}})  # fmt: skip
    assert r.status_code == 201, r.text
    key, account = r.json()["key"], r.json()["account"]
    assert {a["id"]: a["sync"]["ok"] for a in account["apps"]} == {"hub": True, "tasks": True}
    assert [c[1] for c in github.service_calls] == ["tasks"]
    me = {"Authorization": f"Bearer {key}"}

    apps = hub.get("/api/apps", headers=me)
    assert apps.status_code == 200, apps.text
    tasks = apps.json()["apps"][0]
    assert tasks["id"] == "tasks" and tasks["version"] == "0.13.0" and tasks["state"] == "running"
    assert "settings" not in tasks
    assert "settings" in hub.get("/api/apps", headers=AUTH).json()["apps"][0]
    assert hub.get("/api/system", headers=me).status_code == 200
    assert hub.get("/api/apps/history", headers=me).status_code == 200
    assert hub.get("/api/apps/tasks/history", headers=me).status_code == 200

    docker.logs_text = (b"Your API key (shown once): amy-AbCdEfGhIjKlMnOpQrStUv\n"
                        b"token=ghp_abcdefghijklmnopqrstuvwxyz123456 ok\nstarted on 8530\n")  # fmt: skip
    logs = hub.get("/api/apps/tasks/logs", headers=me).json()["logs"]
    assert "amy-AbCd" not in logs and "ghp_" not in logs and "[hidden]" in logs
    assert "started on 8530" in logs
    assert "amy-AbCd" in hub.get("/api/apps/tasks/logs", headers=AUTH).json()["logs"]

    for method, path in [("POST", "/api/apps/tasks/stop"), ("POST", "/api/apps/update-all"),
                         ("DELETE", "/api/apps/tasks"), ("GET", "/api/settings"),
                         ("GET", "/api/apps/tasks/credentials"), ("GET", "/api/catalog"),
                         ("GET", "/api/service-accounts"), ("POST", "/api/apps/check-updates")]:  # fmt: skip
        assert hub.request(method, path, headers=me).status_code in (401, 403), (method, path)
    assert docker.containers["amy-tasks"]["state"] == "running"

    hub.put(f"/api/service-accounts/{account['id']}", headers=AUTH, json={"apps": {"tasks": {}}})
    assert hub.get("/api/apps", headers=me).status_code == 401


def test_scopes(hub, github, docker):
    """AMY-116: every hub route has a scope; accounts get the hub scopes an admin ticked, and
    apps get their scopes pushed in the grants."""
    from app.scopes import SCOPES

    assert SCOPES.uncovered(hub.app) == []
    listing = hub.get("/api/service-accounts", headers=AUTH).json()
    hub_view = next(a for a in listing["apps"] if a["id"] == "hub")
    assert {s["id"] for s in hub_view["scopes"]} >= {"status:read", "apps:write"}

    r = hub.post("/api/service-accounts", headers=AUTH, json={
        "name": "Operator", "apps": {
            "hub": {"scopes": ["status:read", "apps:write", "fly:read"]},
            "tasks": {"projects": ["AMY"], "role": "editor", "scopes": ["tasks:read"]}}})  # fmt: skip
    assert r.status_code == 201, r.text
    key, account = r.json()["key"], r.json()["account"]
    hub_sync = next(a for a in account["apps"] if a["id"] == "hub")["sync"]
    assert "The Admin Dashboard has no scope fly:read" in hub_sync["notes"]
    pushed = github.service_calls[-1]
    assert pushed[1] == "tasks" and pushed[3]["grants"]["scopes"] == ["tasks:read"]
    me = {"Authorization": f"Bearer {key}"}

    assert hub.get("/api/apps", headers=me).status_code == 200
    r = hub.get("/api/apps/history", headers=me)
    assert r.status_code == 403 and "history:read" in r.json()["detail"]
    assert hub.post("/api/apps/tasks/restart", headers=me).status_code not in (401, 403)
    for method, path in [("GET", "/api/users"), ("GET", "/api/service-accounts"),
                         ("GET", "/api/apps/tasks/credentials"), ("GET", "/api/backups")]:  # fmt: skip
        assert hub.request(method, path, headers=me).status_code == 403, (method, path)

    mine = hub.get("/api/service-accounts/me", headers=me).json()
    scopes = {a["id"]: a["scopes"] for a in mine["apps"]}
    assert scopes == {"hub": ["apps:write", "status:read"], "tasks": ["tasks:read"]}


def test_a_person_who_makes_an_account_is_its_sponsor_amy_183(hub, github):
    """Apps share what a bot makes with its sponsor, so the hub sends who that is: the admin
    who made or approved the account (not the API key)."""
    r = hub.post("/api/auth/setup", json={"api_key": "test-key", "username": "alex",
                                          "password": "correct horse"})  # fmt: skip
    assert r.status_code == 200, r.text
    made = hub.post("/api/service-accounts", headers={"X-Amy-Hub": "1"}, json={
        "name": "Storybook", "apps": {"tasks": {"projects": ["SBE"], "role": "editor"}},
    })  # fmt: skip
    assert made.status_code == 201, made.text
    assert github.service_calls[-1][3]["sponsor"] == "alex"
    apps = hub.get("/api/service-accounts").json()["apps"]
    tasks = next(a for a in apps if a["id"] == "tasks")
    assert tasks["items"] == {"key": "projects", "label": "Projects"}


def test_amy_129_older_grants_get_least_privilege_scopes(hub, github):
    store = hub.app.state.store

    def add(data):
        data.setdefault("accounts", {})
        for aid, name, grants in [
            ("old1", "Storybook", {"tasks": {"projects": ["SBE"], "role": "editor"}, "hub": {}}),
            ("old2", "Reader", {"tasks": {"projects": ["AMY"], "role": "viewer"},
                                "sheets": {}}),
        ]:  # fmt: skip
            data["accounts"][aid] = {
                "id": aid, "name": name, "description": "", "apps": grants,
                "key_hash": sha(aid + "x" * 40), "created_by": "api-key",
                "created_at": time.time(), "source": "admin", "sync": {},
            }  # fmt: skip

    store.update("service-accounts.json", add)
    assert hub.post("/api/service-accounts/old1/sync", headers=AUTH).status_code == 200
    accounts = {a["id"]: a for a in store.read("service-accounts.json")["accounts"].values()}
    assert accounts["old1"]["apps"]["tasks"]["scopes"] == EDITOR
    assert accounts["old1"]["apps"]["hub"]["scopes"] == ["history:read", "logs:read", "status:read"]
    assert accounts["old2"]["apps"]["tasks"]["scopes"] == ["tasks:read"]
    assert "scopes" not in accounts["old2"]["apps"]["sheets"]
    pushed = [c for c in github.service_calls if c[2] == "old1"][-1]
    assert pushed[3]["grants"]["scopes"] == EDITOR

    changes = hub.get("/api/service-accounts", headers=AUTH).json()["scope_changes"]
    lost = {(c["name"], c["app"]): c["withheld"] for c in changes}
    assert lost[("Storybook", "tasks")] == ["projects:admin"]
    assert lost[("Reader", "tasks")] == [] and lost[("Storybook", "hub")] == []
    events = hub.get("/api/hub/history", headers=AUTH).json()["events"]
    detail = next(e["detail"] for e in events if "Storybook in Tasks" in e["detail"])
    assert "tasks:read, tasks:write" in detail and "no longer: projects:admin" in detail

    hub.app.state.service_accounts.scope_older_grants()
    assert len(hub.get("/api/service-accounts", headers=AUTH).json()["scope_changes"]) == 3
    r = hub.post("/api/service-accounts/scope-changes/dismiss", headers=AUTH)
    assert r.status_code == 204
    assert hub.get("/api/service-accounts", headers=AUTH).json()["scope_changes"] == []


def test_amy_129_new_grants_never_get_admin_by_default(hub, github):
    r = hub.post("/api/service-accounts", headers=AUTH, json={
        "name": "Helper", "apps": {"tasks": {"projects": ["AMY"], "role": "editor"}}})  # fmt: skip
    assert r.status_code == 201, r.text
    assert github.service_calls[-1][3]["grants"]["scopes"] == EDITOR
    listing = hub.get("/api/service-accounts", headers=AUTH).json()
    tasks = next(a for a in listing["apps"] if a["id"] == "tasks")
    assert {s["id"]: s["admin"] for s in tasks["scopes"]}["projects:admin"] is True
    from app.service_accounts import _granted

    assert _granted("tasks", {"projects": ["AMY"], "role": "editor"}) == []
    assert _granted("hub", {}) == []


def test_amy_249_a_manifest_says_what_making_a_granted_item_needs():
    from app.manifest import GrantItems
    from app.service_accounts import grant_items

    items = GrantItems(key="projects", label="Projects", create_scope="tasks:write")
    assert items.model_dump() == {"key": "projects", "label": "Projects",
                                  "create_scope": "tasks:write"}  # fmt: skip
    assert GrantItems(key="spaces", label="Spaces").create_scope is None
    assert grant_items("tasks", None) == {"key": "projects", "label": "Projects"}
