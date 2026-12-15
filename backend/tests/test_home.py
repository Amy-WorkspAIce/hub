"""The Home API (ADR-0017): only Home's key, sign-in, signup modes, invites, tokens."""

import base64
import json

from tests.conftest import AUTH, wait_job
from tests.fakes import TAVERN_MANIFEST, FakeGitHub
from tests.test_auth import H, setup_admin

HOME_MANIFEST = {
    "schema": 1, "id": "home", "name": "Home", "image": "ghcr.io/amy-workspaice/home",
    "port": 8540, "key_env": "AMY_API_KEY", "home": {"url_env": "AMY_HUB_URL"},
}  # fmt: skip


def claims(token):
    payload = token.split(".")[0]
    return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))


def install_home(client, docker, github):
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    github.repos.append({"full_name": "Amy-WorkspAIce/home", "private": False,
                         "topics": ["amy-workspaice-app"], "default_branch": "main"})  # fmt: skip
    github.manifests["Amy-WorkspAIce/home"] = HOME_MANIFEST
    github.manifests["Amy-WorkspAIce/tavern"] = {
        **TAVERN_MANIFEST, "key_env": "AMY_API_KEY", "identity_env": "AMY_HUB_SECRET",
        "files": "/api/files"}  # fmt: skip
    client.get("/api/catalog?refresh=true", headers=AUTH)
    for app_id in ("ai-platform", "tavern", "home"):
        body = {"id": app_id, "variant": "slim"} if app_id == "ai-platform" else {"id": app_id}
        client.post("/api/apps", headers=AUTH, json=body)
        wait_job(client, app_id)
    env = dict(e.split("=", 1) for e in docker.containers["amy-home"]["config"]["Env"])
    return env


def test_home_api(client, docker, github):
    setup_admin(client)
    env = install_home(client, docker, github)
    assert env["AMY_HUB_URL"] == "http://amy-hub:8480"
    home = {"Authorization": f"Bearer {env['AMY_API_KEY']}"}
    # Only Home's key: not the hub's, not nobody.
    assert (
        client.post(
            "/api/home/login", headers=AUTH, json={"username": "a", "password": "b"}
        ).status_code
        == 401
    )
    assert client.get("/api/home/signup").status_code == 401

    r = client.post(
        "/api/home/login", headers=home, json={"username": "alex", "password": "correct horse"}
    )
    alex = r.json()["user"]
    assert r.status_code == 200 and alex["role"] == "admin"
    assert client.post("/api/home/login", headers=home,
                       json={"username": "alex", "password": "nope", "client": "1.2.3.4"}).status_code == 401  # fmt: skip

    # Signup: invite links by default.
    assert client.get("/api/home/signup", headers=home).json()["mode"] == "invite"
    new = {"username": "sam", "password": "member pass"}
    assert client.post("/api/home/signup", headers=home, json=new).status_code == 403
    made = client.post(
        "/api/signup/invites", headers=H, json={"role": "member", "note": "Sam"}
    ).json()
    code = made["code"]
    assert made["home"]["port"] and "hash" not in made["invite"]
    info = client.get(f"/api/home/signup?invite={code}", headers=home).json()
    assert info["invite"] == {"role": "member"} and info["invite_valid"] is True
    r = client.post("/api/home/signup", headers=home, json={**new, "invite": code})
    assert r.status_code == 201 and r.json()["user"]["role"] == "member"
    again = client.post(
        "/api/home/signup",
        headers=home,
        json={"username": "kim", "password": "member pass", "invite": code},
    )
    assert again.status_code == 400  # used
    assert client.get("/api/signup", headers=H).json()["invites"][0]["status"] == "used"

    # Open signup, then off.
    assert client.put("/api/signup", headers=H, json={"mode": "open"}).status_code == 200
    r = client.post(
        "/api/home/signup", headers=home, json={"username": "kim", "password": "member pass"}
    )
    assert r.status_code == 201 and r.json()["user"]["role"] == "member"
    client.put("/api/signup", headers=H, json={"mode": "off"})
    assert (
        client.post(
            "/api/home/signup", headers=home, json={"username": "lee", "password": "member pass"}
        ).status_code
        == 403
    )
    assert client.put("/api/signup", headers=H, json={"mode": "maybe"}).status_code == 400

    # Apps and tokens.
    sam = client.post("/api/home/login", headers=home, json=new).json()["user"]
    apps = {
        a["id"]: a
        for a in client.get(f"/api/home/apps?user_id={sam['id']}", headers=home).json()["apps"]
    }
    assert set(apps) == {"ai-platform", "tavern"}  # not Home itself
    assert apps["tavern"]["files"] == "/api/files" and apps["tavern"]["accounts"] is True
    assert apps["tavern"]["internal_url"] == "http://tavern:8490"
    access = client.post("/api/home/tokens", headers=home,
                         json={"user_id": sam["id"], "app_id": "tavern", "kind": "access"}).json()["access"]  # fmt: skip
    c = claims(access)
    assert (
        c["kind"] == "access"
        and c["name"] == "sam"
        and c["aud"] == "tavern"
        and c["exp"] - c["iat"] == 300
    )
    opened = client.post("/api/home/tokens", headers=home,
                         json={"user_id": sam["id"], "app_id": "tavern", "kind": "open"}).json()  # fmt: skip
    assert "kind" not in claims(opened["identity"])
    # Older apps have no access tokens.
    assert client.post("/api/home/tokens", headers=home,
                       json={"user_id": sam["id"], "app_id": "ai-platform", "kind": "access"}).status_code == 400  # fmt: skip

    # Password change and a removed account.
    assert client.put(f"/api/home/users/{sam['id']}/password", headers=home,
                      json={"current": "wrong", "new": "new password"}).status_code == 400  # fmt: skip
    assert client.put(f"/api/home/users/{sam['id']}/password", headers=home,
                      json={"current": "member pass", "new": "new password"}).status_code == 200  # fmt: skip
    client.delete(f"/api/users/{sam['id']}", headers=H)
    assert client.get(f"/api/home/users/{sam['id']}", headers=home).status_code == 404
    # The hub's sign-in page points members to Home.
    assert client.get("/api/auth/status").json()["home"]["port"]


def test_members_cant_manage_signup(client):
    setup_admin(client)
    client.post(
        "/api/users",
        headers=H,
        json={"username": "sam", "password": "member pass", "role": "member"},
    )
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "sam", "password": "member pass"})
    assert client.get("/api/signup").status_code == 403
    assert client.post("/api/signup/invites", headers=H, json={}).status_code == 403


def test_homes_key_never_leaves_the_hub(client, docker, github):
    setup_admin(client)
    install_home(client, docker, github)
    assert client.get("/api/apps/home/credentials", headers=AUTH).status_code == 400
    out = client.get("/api/apps/home/sign-in", headers=H).json()
    assert "key" not in out and "identity" not in out
