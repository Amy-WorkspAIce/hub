import json

import httpx

from tests.conftest import wait_job
from tests.fakes import FakeGitHub
from tests.test_auth import AUTH, H, setup_admin
from tests.test_people_directory import _call_token


def _app(app_id: str, name: str, port: int, links: dict) -> dict:
    return {
        "schema": 1,
        "id": app_id,
        "name": name,
        "image": f"ghcr.io/amy-workspaice/{app_id}",
        "port": port,
        "key_env": "AMY_API_KEY",
        "identity_env": "AMY_HUB_SECRET",
        "links": links,
    }


def _install(client, github) -> dict[str, str]:
    for app_id, name, port, links in (
        ("pages", "Pages", 8600, {"items": ["/d/{id}"], "share": "/api/links"}),
        ("planner", "Planner", 8610, {"items": ["/?task={id}"], "changed": "/api/links/changed"}),
    ):
        github.repos.append(
            {
                "full_name": f"Amy-WorkspAIce/{app_id}",
                "private": False,
                "topics": ["amy-workspaice-app"],
                "default_branch": "main",
            }
        )
        github.manifests[f"Amy-WorkspAIce/{app_id}"] = _app(app_id, name, port, links)
    client.put("/api/settings/github", headers=AUTH, json={"token": FakeGitHub.TOKEN})
    client.get("/api/catalog?refresh=true", headers=AUTH)
    secrets = {}
    for app_id in ("pages", "planner"):
        assert client.post("/api/apps", headers=AUTH, json={"id": app_id}).status_code < 300
        wait_job(client, app_id)
        secrets[app_id] = client.app.state.apps.identity_secret(app_id)
    return secrets


def _as(secrets: dict, app_id: str) -> dict:
    return {"Authorization": f"Bearer {_call_token(secrets[app_id], app_id)}"}


def test_links_show_both_ways_and_follow_renames_and_deletes(client, github):
    setup_admin(client)
    s = _install(client, github)
    port = client.app.state.store.apps()["pages"].host_port
    body = {
        "title": "AMY-12 Fix sign-in",
        "kind": "task",
        "open": "/?task=AMY-12",
        "targets": [{"url": f"http://server:{port}/d/abc123"}, {"url": "https://example.com/x"}],
    }
    r = client.put("/api/links/items/AMY-12", headers=_as(s, "planner"), json=body)
    assert r.status_code == 200
    assert r.json()["targets"] == [{"app": "pages", "id": "abc123", "label": ""}]

    got = client.get("/api/links/to/abc123", headers=_as(s, "pages")).json()["linked_from"]
    assert [(g["app"], g["app_name"], g["title"]) for g in got] == [
        ("planner", "Planner", "AMY-12 Fix sign-in")
    ]

    client.put(
        "/api/links/items/AMY-12",
        headers=_as(s, "planner"),
        json={**body, "title": "AMY-12 Fix sign-in on phones"},
    )
    got = client.get("/api/links/to/abc123", headers=_as(s, "pages")).json()["linked_from"]
    assert got[0]["title"] == "AMY-12 Fix sign-in on phones"

    client.delete("/api/links/items/AMY-12", headers=_as(s, "planner"))
    assert client.get("/api/links/to/abc123", headers=_as(s, "pages")).json()["linked_from"] == []


def test_links_are_shown_only_to_people_who_see_the_source(client, github):
    setup_admin(client)
    s = _install(client, github)
    body = {
        "title": "Private plan",
        "visible_to": ["kim"],
        "targets": [{"app": "pages", "id": "p1"}],
    }
    client.put("/api/links/items/T-1", headers=_as(s, "planner"), json=body)
    kim = client.get("/api/links/to/p1?as=kim", headers=_as(s, "pages")).json()["linked_from"]
    lee = client.get("/api/links/to/p1?as=lee", headers=_as(s, "pages")).json()["linked_from"]
    assert len(kim) == 1 and lee == []


def test_only_apps_signed_with_their_hub_secret_may_report(client, github):
    setup_admin(client)
    _install(client, github)
    r = client.put("/api/links/items/T-1", headers=H, json={"targets": []})
    assert r.status_code == 401


def test_report_all_replaces_what_an_app_reported(client, github):
    setup_admin(client)
    s = _install(client, github)
    client.put(
        "/api/links/items/T-1",
        headers=_as(s, "planner"),
        json={"targets": [{"app": "pages", "id": "p1"}]},
    )
    r = client.put(
        "/api/links/all",
        headers=_as(s, "planner"),
        json={"items": [{"id": "T-2", "title": "Two", "targets": [{"app": "pages", "id": "p1"}]}]},
    )
    assert r.json() == {"items": 1}
    got = client.get("/api/links/to/p1", headers=_as(s, "pages")).json()["linked_from"]
    assert [g["id"] for g in got] == ["T-2"]


def test_a_changed_item_is_told_to_the_apps_that_link_to_it(client, github):
    setup_admin(client)
    s = _install(client, github)
    told: list[dict] = []

    def planner(request: httpx.Request) -> httpx.Response:
        told.append({"path": request.url.path, **json.loads(request.content)})
        return httpx.Response(200, json={})

    github.others["planner"] = planner
    client.put(
        "/api/links/items/T-1",
        headers=_as(s, "planner"),
        json={"targets": [{"app": "pages", "id": "p1"}]},
    )
    r = client.post("/api/links/changed/p1", headers=_as(s, "pages"))
    assert r.json() == {"told": ["planner"]}
    import time

    deadline = time.time() + 3
    while not told and time.time() < deadline:
        time.sleep(0.02)
    assert told and told[0]["path"] == "/api/links/changed" and "token" in told[0]


def test_sharing_offers_linked_items_the_person_cant_open(client, github):
    setup_admin(client)
    s = _install(client, github)
    client.post(
        "/api/users",
        headers=H,
        json={"username": "kim", "password": "member pass", "role": "member"},
    )
    asked: list[dict] = []

    def pages(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        asked.append({"path": request.url.path, **body})
        if request.url.path.endswith("/can-see"):
            return httpx.Response(
                200,
                json={
                    "items": [
                        {"id": "p1", "title": "Spec", "can_share": True, "person_sees": False},
                        {"id": "p2", "title": "Open page", "can_share": True, "person_sees": True},
                    ]
                },
            )
        return httpx.Response(200, json={"shared": len(body["ids"])})

    github.others["pages"] = pages
    client.put(
        "/api/links/items/T-1",
        headers=_as(s, "planner"),
        json={"targets": [{"app": "pages", "id": "p1"}, {"app": "pages", "id": "p2"}]},
    )
    check = client.post(
        "/api/links/share-check",
        headers=_as(s, "planner"),
        json={"ids": ["T-1"], "by": "alex", "person": "kim"},
    ).json()
    assert [i["id"] for i in check["items"]] == ["p1"]
    assert asked[0]["path"] == "/api/links/can-see" and asked[0]["person"] == "kim"
    done = client.post(
        "/api/links/share",
        headers=_as(s, "planner"),
        json={
            "ids": ["T-1"],
            "by": "alex",
            "person": "kim",
            "role": "viewer",
            "items": [{"app": "pages", "id": "p1"}, {"app": "pages", "id": "nope"}],
        },
    ).json()
    assert done == {"shared": 1, "failed": []}
    assert asked[-1]["ids"] == ["p1"]
