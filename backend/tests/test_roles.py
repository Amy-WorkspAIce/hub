"""Account roles and permissions (AMY-156): per-app roles for people, presets for service
accounts, and an audit log of every change."""

import json

from tests.conftest import AUTH, wait_job
from tests.test_auth import H, setup_admin
from tests.test_home import claims, install_home
from tests.test_service_accounts import TASKS, wait_for


def updated_to(client, scope: str) -> None:
    """Wait until the installed Tasks declares ``scope`` (its update finished)."""

    def has() -> bool:
        apps = client.get("/api/service-accounts", headers=AUTH).json()["apps"]
        tasks = next(a for a in apps if a["id"] == "tasks")
        return any(s["id"] == scope for s in tasks["scopes"])

    wait_for(has)


def sam(client) -> dict:
    r = client.post("/api/users", headers=H,
                    json={"username": "sam", "password": "member pass", "role": "member"})  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()


def test_per_app_role_reaches_the_next_token(client, docker, github):
    setup_admin(client)
    env = install_home(client, docker, github)
    home = {"Authorization": f"Bearer {env['AMY_API_KEY']}"}
    user = sam(client)
    apps = client.get("/api/users/apps", headers=H).json()["apps"]
    assert [a["id"] for a in apps] == ["notebook"]

    r = client.patch(
        f"/api/users/{user['id']}", headers=H, json={"app_roles": {"notebook": "admin"}}
    )
    assert r.status_code == 200 and r.json()["app_roles"] == {"notebook": "admin"}
    assert r.json()["role"] == "member"

    def role(kind):
        out = client.post("/api/home/tokens", headers=home,
                          json={"user_id": user["id"], "app_id": "notebook", "kind": kind}).json()  # fmt: skip
        return claims(out["identity"] if kind == "open" else out["access"])["role"]

    assert role("open") == "admin" and role("access") == "admin"

    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "sam", "password": "member pass"})
    assert claims(client.get("/api/apps/notebook/sign-in").json()["identity"])["role"] == "admin"
    me = client.get("/api/auth/status").json()["user"]
    assert me["role"] == "member" and [a["id"] for a in me["admin_in"]] == ["notebook"]
    assert client.patch(f"/api/users/{user['id']}", headers=H,
                        json={"role": "admin"}).status_code == 403  # fmt: skip
    assert client.get("/api/users/changes", headers=H).status_code == 403
    assert client.post("/api/apps/notebook/stop", headers=H).status_code == 403

    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "alex", "password": "correct horse"})
    r = client.patch(f"/api/users/{user['id']}", headers=H, json={"app_roles": {}})
    assert r.json()["app_roles"] == {}
    assert role("open") == "member"


def test_overrides_follow_the_suite_role_and_last_admin_is_kept(client, docker, github):
    setup_admin(client)
    install_home(client, docker, github)
    alex = client.get("/api/auth/status").json()["user"]
    r = client.patch(
        f"/api/users/{alex['id']}", headers=H, json={"app_roles": {"notebook": "member"}}
    )
    assert r.json()["app_roles"] == {"notebook": "member"} and r.json()["role"] == "admin"
    assert client.get("/api/auth/status").json()["user"]["admin_in"] == []
    assert client.patch(f"/api/users/{alex['id']}", headers=H,
                        json={"role": "member"}).status_code == 400  # fmt: skip

    user = sam(client)
    r = client.patch(
        f"/api/users/{user['id']}", headers=H, json={"app_roles": {"notebook": "admin"}}
    )
    r = client.patch(f"/api/users/{user['id']}", headers=H, json={"role": "admin"})
    assert r.json()["role"] == "admin" and r.json()["app_roles"] == {}
    bad = client.patch(f"/api/users/{user['id']}", headers=H, json={"app_roles": {"nope": "admin"}})
    assert bad.status_code == 400
    bad = client.patch(
        f"/api/users/{user['id']}", headers=H, json={"app_roles": {"notebook": "god"}}
    )
    assert bad.status_code == 400


def test_invites_carry_app_roles(client, docker, github):
    setup_admin(client)
    env = install_home(client, docker, github)
    home = {"Authorization": f"Bearer {env['AMY_API_KEY']}"}
    r = client.post("/api/signup/invites", headers=H,
                    json={"role": "member", "app_roles": {"notebook": "admin"}})  # fmt: skip
    assert r.status_code == 201, r.text
    made = client.post("/api/home/signup", headers=home, json={
        "username": "kim", "password": "member pass", "invite": r.json()["code"]}).json()  # fmt: skip
    users = {u["username"]: u for u in client.get("/api/users", headers=H).json()}
    assert users["kim"]["app_roles"] == {"notebook": "admin"} and made["user"]["role"] == "member"
    history = client.get(f"/api/users/{users['kim']['id']}/history", headers=H).json()["events"]
    assert history[0]["kind"] == "added" and "invite from alex" in history[0]["by"]


def test_role_changes_are_audited(client, docker, github):
    setup_admin(client)
    install_home(client, docker, github)
    user = sam(client)
    client.patch(f"/api/users/{user['id']}", headers=H, json={"app_roles": {"notebook": "admin"}})
    client.patch(f"/api/users/{user['id']}", headers=H, json={"password": "another pass"})
    events = client.get(f"/api/users/{user['id']}/history", headers=H).json()["events"]
    assert [e["kind"] for e in events] == ["password", "role", "added"]
    assert events[1]["by"] == "alex" and "Notebook: admin" in events[1]["detail"]
    client.delete(f"/api/users/{user['id']}", headers=H)
    assert client.get("/api/users/changes", headers=H).json()["events"][0]["kind"] == "removed"


def test_admin_preset_follows_app_updates(tmp_path, client, github):
    (tmp_path / "apps.d").mkdir(exist_ok=True)
    (tmp_path / "apps.d" / "tasks.json").write_text(json.dumps(TASKS))
    client.post("/api/apps", headers=AUTH, json={"id": "tasks"})
    assert wait_job(client, "tasks")["error"] is None
    r = client.post("/api/service-accounts", headers=AUTH, json={
        "name": "Bot", "apps": {"tasks": {"preset": "admin"}, "hub": {"preset": "read"}}})  # fmt: skip
    assert r.status_code == 201, r.text
    account = r.json()["account"]
    grants = {a["id"]: a["grants"] for a in account["apps"]}
    assert grants["tasks"]["scopes"] == ["projects:admin", "tasks:read", "tasks:write"]
    assert grants["hub"]["scopes"] == [
        "catalog:read", "history:read", "logs:read", "settings:read", "status:read"]  # fmt: skip
    pushed = github.service_calls[-1][3]["grants"]
    assert "preset" not in pushed and "projects:admin" in pushed["scopes"]
    key = r.json()["key"]
    bot = {"Authorization": f"Bearer {key}"}
    assert client.get("/api/apps", headers=bot).status_code == 200
    assert client.post("/api/apps/tasks/stop", headers=bot).status_code == 403
    assert client.get("/api/users", headers=bot).status_code == 403

    newer = {**TASKS, "scopes": [*TASKS["scopes"], {"id": "forms:answer", "label": "Answer",
                                                    "write": True}]}  # fmt: skip
    (tmp_path / "apps.d" / "tasks.json").write_text(json.dumps(newer))
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps/tasks/update", headers=AUTH)
    updated_to(client, "forms:answer")
    client.post(f"/api/service-accounts/{account['id']}/sync", headers=AUTH)
    listing = client.get("/api/service-accounts", headers=AUTH).json()["accounts"][0]
    tasks = next(a for a in listing["apps"] if a["id"] == "tasks")
    assert "forms:answer" in tasks["grants"]["scopes"]
    assert "forms:answer" in github.service_calls[-1][3]["grants"]["scopes"]
    events = client.get(f"/api/service-accounts/{account['id']}/history", headers=AUTH).json()
    assert any("now also forms:answer" in e["detail"] for e in events["events"])

    client.put(f"/api/service-accounts/{account['id']}", headers=AUTH,
               json={"apps": {"tasks": {"scopes": ["tasks:read"]}}})  # fmt: skip
    events = client.get(f"/api/service-accounts/{account['id']}/history", headers=AUTH).json()
    details = [e["detail"] for e in events["events"]]
    assert "Removed Admin Dashboard" in details
    assert any(d.startswith("Tasks: tasks:read (was Admin") for d in details)


def test_existing_grants_are_not_widened(tmp_path, client, github):
    (tmp_path / "apps.d").mkdir(exist_ok=True)
    (tmp_path / "apps.d" / "tasks.json").write_text(json.dumps(TASKS))
    client.post("/api/apps", headers=AUTH, json={"id": "tasks"})
    wait_job(client, "tasks")
    r = client.post("/api/service-accounts", headers=AUTH, json={
        "name": "Bot", "apps": {"tasks": {"scopes": ["tasks:read"]}}})  # fmt: skip
    newer = {**TASKS, "scopes": [*TASKS["scopes"], {"id": "notes:read", "label": "Notes"}]}
    (tmp_path / "apps.d" / "tasks.json").write_text(json.dumps(newer))
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.get("/api/catalog?refresh=true", headers=AUTH)
    client.post("/api/apps/tasks/update", headers=AUTH)
    updated_to(client, "notes:read")
    client.post(f"/api/service-accounts/{r.json()['account']['id']}/sync", headers=AUTH)
    listing = client.get("/api/service-accounts", headers=AUTH).json()["accounts"][0]
    assert listing["apps"][0]["grants"]["scopes"] == ["tasks:read"]
    bad = client.post("/api/service-accounts", headers=AUTH, json={
        "name": "Bot2", "apps": {"tasks": {"preset": "root"}}})  # fmt: skip
    assert bad.status_code == 400
