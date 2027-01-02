"""Suite notifications (AMY-261): apps hand new ones to the hub, which sends them the way each
person chose once in Home."""

import asyncio
import datetime as dt

import httpx

from tests.test_auth import H, setup_admin
from tests.test_home import install_home
from tests.test_people_directory import _add, _call_token


async def resolve_public(host: str, port: int) -> list[str]:
    return ["93.184.216.34"]


async def resolve_lan(host: str, port: int) -> list[str]:
    return ["192.168.50.132"]


class Ntfy:
    def __init__(self):
        self.sent: list[dict] = []

    def transport(self) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            self.sent.append(
                {
                    "url": str(request.url),
                    "host": request.headers.get("host"),
                    "title": request.headers.get("title"),
                    "click": request.headers.get("click"),
                    "auth": request.headers.get("authorization"),
                    "body": request.content.decode(),
                }
            )
            return httpx.Response(200, json={"id": "x"})

        return httpx.MockTransport(handle)


def setup(client, docker, github):
    setup_admin(client)
    env = install_home(client, docker, github)
    d = client.app.state.deliveries
    ntfy = Ntfy()
    d.http = httpx.AsyncClient(transport=ntfy.transport())
    d.resolver = resolve_public
    secret = client.app.state.apps.identity_secret("notebook")
    app = {"Authorization": f"Bearer {_call_token(secret, 'notebook')}"}
    home = {"Authorization": f"Bearer {env['AMY_API_KEY']}"}
    return d, ntfy, app, home


def uid(client, name):
    return client.app.state.accounts.find(name)["id"]


def test_only_apps_may_hand_over_notifications(client, docker, github):
    d, ntfy, app, home = setup(client, docker, github)
    body = {"to": "alex", "title": "Hi"}
    assert client.post("/api/notify", json=body).status_code == 401
    assert client.post("/api/notify", json=body, headers=home).status_code == 401
    r = client.post("/api/notify", json={"to": "nobody", "title": "Hi"}, headers=app)
    assert r.json()["handled"] is False
    r = client.post("/api/notify", json=body, headers=app)
    assert r.json() == {"handled": True, "sent": False, "reason": "no topic", "moved": False}
    assert ntfy.sent == []


def test_an_apps_own_ntfy_topic_is_taken_over_once(client, docker, github):
    d, ntfy, app, home = setup(client, docker, github)
    body = {
        "to": "alex",
        "title": "Lunch",
        "body": "Friday 12:00",
        "link": "/e/1",
        "legacy": {"ntfy_url": "https://ntfy.sh/alex-secret", "ntfy_token": "tk"},
    }
    r = client.post("/api/notify", json=body, headers=app).json()
    assert r["sent"] is True and r["moved"] is True
    assert ntfy.sent[0]["url"].endswith("/alex-secret") and ntfy.sent[0]["host"] == "ntfy.sh"
    assert ntfy.sent[0]["title"] == "Lunch" and ntfy.sent[0]["body"] == "Friday 12:00"
    assert ntfy.sent[0]["auth"] == "Bearer tk"
    view = client.get(f"/api/home/notify/{uid(client, 'alex')}", headers=home).json()
    assert view["ntfy_server"] == "ntfy.sh" and view["ntfy_topic"] == "alex-secret"
    assert view["moved_from"] == "notebook" and view["ntfy_token_set"] is True
    assert "ntfy_token" not in view
    again = {**body, "legacy": {"ntfy_url": "https://ntfy.sh/other"}}
    assert client.post("/api/notify", json=again, headers=app).json()["moved"] is False
    assert ntfy.sent[-1]["url"].endswith("/alex-secret")


def test_settings_from_home_and_test_button(client, docker, github):
    d, ntfy, app, home = setup(client, docker, github)
    me = uid(client, "alex")
    bad = client.put(f"/api/home/notify/{me}", headers=home, json={"ntfy_topic": "has space"})
    assert bad.status_code == 400
    assert (
        client.put(
            f"/api/home/notify/{me}", headers=home, json={"ntfy_server": "linked"}
        ).status_code
        == 400
    )
    assert client.post(f"/api/home/notify/{me}/test", headers=home).status_code == 400
    v = client.put(
        f"/api/home/notify/{me}",
        headers=home,
        json={
            "ntfy_topic": "alex-1",
            "quiet_from": "22:00",
            "quiet_to": "07:00",
            "apps": {"notebook": "digest"},
        },
    ).json()
    assert v["sends_to"] == "https://ntfy.sh/alex-1" and v["apps"] == {"notebook": "digest"}
    assert client.post(f"/api/home/notify/{me}/test", headers=home).json() == {"ok": True}
    assert ntfy.sent[-1]["body"] == "Notifications reach this phone."
    assert client.get(f"/api/home/notify/{me}").status_code == 401


def test_linked_ntfy_server(client, docker, github):
    d, ntfy, app, home = setup(client, docker, github)
    client.app.state.store.update(
        "linked.json",
        lambda data: data.update(
            {"ntfy": {"values": {"url": "http://192.168.50.132:8090"}, "apps": None}}
        ),
    )
    me = uid(client, "alex")
    v = client.put(
        f"/api/home/notify/{me}", headers=home, json={"ntfy_server": "linked", "ntfy_topic": "alex"}
    ).json()
    assert v["sends_to"] == "http://192.168.50.132:8090/alex"
    d.resolver = resolve_lan
    assert client.post("/api/notify", json={"to": "alex", "title": "Hi"}, headers=app).json()[
        "sent"
    ]
    assert ntfy.sent[-1]["url"].startswith("http://192.168.50.132:8090/alex")


def test_quiet_hours_and_digest_wait_then_go_as_one(client, docker, github):
    d, ntfy, app, home = setup(client, docker, github)
    _add(client, "kim")
    kim = uid(client, "kim")
    d.save(
        kim,
        {"ntfy_topic": "kim-1", "quiet_from": "22:00", "quiet_to": "07:00", "digest_time": "08:00"},
    )
    night = dt.datetime(2027, 1, 2, 23, 30)

    def deliver(**over):
        body = {"to": "kim", "title": "t", "importance": "normal", **over}
        return asyncio.run(d.deliver("notebook", body, now=night))

    assert deliver(title="Story ready")["held"] == "quiet"
    assert deliver(title="Urgent", importance="high")["sent"] is True
    assert deliver(title="Who is Sam?", importance="low")["held"] == "digest"
    assert deliver(title="Second", importance="normal")["held"] == "quiet"
    assert len(ntfy.sent) == 1
    assert asyncio.run(d.flush(dt.datetime(2027, 1, 3, 6, 0))) == 0
    assert asyncio.run(d.flush(dt.datetime(2027, 1, 3, 7, 5))) == 1
    assert ntfy.sent[-1]["title"] == "2 notifications while it was quiet"
    assert "Story ready" in ntfy.sent[-1]["body"]
    assert asyncio.run(d.flush(dt.datetime(2027, 1, 3, 8, 1))) == 1
    assert ntfy.sent[-1]["title"] == "Who is Sam?"
    assert asyncio.run(d.flush(dt.datetime(2027, 1, 3, 9, 0))) == 0
    assert d.view(kim)["waiting"] == 0


def test_an_app_turned_off_sends_nothing_and_removing_an_account_forgets(client, docker, github):
    d, ntfy, app, home = setup(client, docker, github)
    _add(client, "kim")
    kim = uid(client, "kim")
    d.save(kim, {"ntfy_topic": "kim-1", "apps": {"notebook": "off"}})
    r = client.post("/api/notify", json={"to": "kim", "title": "x"}, headers=app).json()
    assert r["reason"] == "off" and ntfy.sent == []
    assert d.has_prefs(kim)
    assert client.delete(f"/api/users/{kim}", headers=H).status_code == 204
    assert not d.has_prefs(kim)


def test_home_lists_the_apps_inbox(client, docker, github):
    d, ntfy, app, home = setup(client, docker, github)
    me = uid(client, "alex")
    apps = client.get(f"/api/home/apps?user_id={me}", headers=home).json()["apps"]
    assert next(a for a in apps if a["id"] == "notebook")["notifications"] == "/api/inbox"
