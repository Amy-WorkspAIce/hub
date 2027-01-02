import json

import httpx

from tests.conftest import AUTH, wait_job

DIRECTORY = {
    "id": "directory",
    "name": "Directory",
    "image": "amy/directory",
    "port": 8560,
    "data": "/data",
    "settings": [{"name": "AMY_FETCH_ALLOW_HOSTS", "label": "Hosts"}],
    "uses": {"immich": {"env": {"url": "AMY_IMMICH_URL"}, "why": "Faces on contacts"}},
}
GAMES = {
    "id": "games",
    "name": "Games",
    "image": "amy/games",
    "port": 8580,
    "uses": {
        "steam": {"env": {"api_key": "AMY_STEAM_API_KEY"}},
        "igdb": {"env": {"client_id": "AMY_IGDB_CLIENT_ID", "client_secret": "AMY_IGDB_SECRET"}},
        "ntfy": {},
    },
}


def _local(tmp_path, *manifests):
    (tmp_path / "apps.d").mkdir(exist_ok=True)
    for m in manifests:
        (tmp_path / "apps.d" / f"{m['id']}.json").write_text(json.dumps(m))


def _env(docker, app_id: str) -> dict:
    cfg = docker.containers[f"amy-{app_id}"]["config"]
    return dict(e.split("=", 1) for e in cfg["Env"])


def _service(body: dict, kind: str) -> dict:
    return next(s for s in body["services"] if s["id"] == kind)


def test_linking_immich_reaches_directory_and_its_allow_list(tmp_path, make_client, docker):
    _local(tmp_path, DIRECTORY)
    with make_client() as c:
        r = c.post("/api/apps", headers=AUTH,
                   json={"id": "directory", "settings": {"AMY_FETCH_ALLOW_HOSTS": "nas.lan"}})  # fmt: skip
        assert r.status_code == 202 and wait_job(c, "directory")["error"] is None
        assert "AMY_IMMICH_URL" not in _env(docker, "directory")

        view = _service(c.get("/api/linked-services", headers=AUTH).json(), "immich")
        assert not view["linked"]
        assert view["apps"] == [{"id": "directory", "name": "Directory",
                                 "why": "Faces on contacts", "allowed": True}]  # fmt: skip

        bad = c.put("/api/linked-services/immich", headers=AUTH,
                    json={"values": {"url": "http://localhost:2283"}})  # fmt: skip
        assert bad.status_code == 400 and "own container" in bad.json()["detail"]
        assert "http://testserver:2283" in bad.json()["detail"]

        r = c.put("/api/linked-services/immich", headers=AUTH,
                  json={"values": {"url": "192.168.50.132:2283/photos/"}})  # fmt: skip
        assert r.status_code == 200 and r.json()["restarted"] == ["directory"]
        assert (
            _service(r.json(), "immich")["fields"][0]["value"]
            == "http://192.168.50.132:2283/photos"
        )
        env = _env(docker, "directory")
        assert env["AMY_IMMICH_URL"] == "http://192.168.50.132:2283/photos"
        assert env["AMY_FETCH_ALLOW_HOSTS"] == "nas.lan,192.168.50.132"
        assert docker.containers["amy-directory"]["state"] == "running"

        r = c.put("/api/linked-services/immich", headers=AUTH,
                  json={"values": {"url": "http://192.168.50.132:2283"}, "apps": []})  # fmt: skip
        assert "AMY_IMMICH_URL" not in _env(docker, "directory")
        assert _service(r.json(), "immich")["apps"][0]["allowed"] is False

        r = c.delete("/api/linked-services/immich", headers=AUTH)
        assert not _service(r.json(), "immich")["linked"]
        assert _env(docker, "directory")["AMY_FETCH_ALLOW_HOSTS"] == "nas.lan"
        events = c.get("/api/apps/directory/history", headers=AUTH).json()["events"]
        kinds = [e["kind"] for e in events]
        assert "linked" in kinds


def test_secrets_are_never_sent_back_and_keep_when_left_empty(tmp_path, make_client, docker):
    _local(tmp_path, GAMES)
    with make_client() as c:
        c.post("/api/apps", headers=AUTH, json={"id": "games"})
        wait_job(c, "games")
        c.put("/api/linked-services/igdb", headers=AUTH,
              json={"values": {"client_id": "cid", "client_secret": "s3cret"}})  # fmt: skip
        view = _service(c.get("/api/linked-services", headers=AUTH).json(), "igdb")
        secret = next(f for f in view["fields"] if f["id"] == "client_secret")
        assert secret == {**secret, "value": "", "set": True, "secret": True}
        assert "s3cret" not in json.dumps(view)
        c.put("/api/linked-services/igdb", headers=AUTH, json={"values": {"client_id": "cid2"}})
        env = _env(docker, "games")
        assert env["AMY_IGDB_CLIENT_ID"] == "cid2" and env["AMY_IGDB_SECRET"] == "s3cret"
        empty = c.put("/api/linked-services/steam", headers=AUTH, json={"values": {}})
        assert empty.status_code == 400 and "api key" in empty.json()["detail"]


def test_settings_apps_had_move_into_linked_services(tmp_path, make_client, docker):
    _local(tmp_path, GAMES)
    with make_client() as c:
        c.post("/api/apps", headers=AUTH,
               json={"id": "games", "settings": {"AMY_STEAM_API_KEY": "old-key"}})  # fmt: skip
        wait_job(c, "games")
    store = tmp_path / "secrets" / "apps.json"
    data = json.loads(store.read_text())
    data["games"]["manifest"]["uses"] = GAMES["uses"]
    data["games"]["env"]["AMY_STEAM_API_KEY"] = "old-key"
    store.write_text(json.dumps(data))
    with make_client() as c:
        view = _service(c.get("/api/linked-services", headers=AUTH).json(), "steam")
        assert view["linked"] and view["fields"][0]["set"]
        apps = c.get("/api/apps", headers=AUTH).json()["apps"]
        games = next(a for a in apps if a["id"] == "games")
        assert "AMY_STEAM_API_KEY" not in games["settings"]
        c.post("/api/apps/games/update", headers=AUTH)
        wait_job(c, "games")
    assert _env(docker, "games")["AMY_STEAM_API_KEY"] == "old-key"


def test_the_test_button_tries_the_service_from_the_hub(client, github):
    def immich(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/server/ping":
            return httpx.Response(200, json={"res": "pong"})
        return httpx.Response(404)

    github.others["photos.lan"] = immich
    github.others["wrong.lan"] = lambda r: httpx.Response(200, text="<html>")
    ok = client.post("/api/linked-services/immich/test", headers=AUTH,
                     json={"values": {"url": "http://photos.lan:2283"}}).json()  # fmt: skip
    assert ok == {"ok": True, "message": "Immich answered."}
    wrong = client.post("/api/linked-services/immich/test", headers=AUTH,
                        json={"values": {"url": "http://wrong.lan"}}).json()  # fmt: skip
    assert not wrong["ok"] and "not like Immich" in wrong["message"]
    local = client.post("/api/linked-services/immich/test", headers=AUTH,
                        json={"values": {"url": "http://127.0.0.1:2283"}}).json()  # fmt: skip
    assert not local["ok"] and "own container" in local["message"]
    assert client.get("/api/linked-services/nope", headers=AUTH).status_code in (404, 405)


def test_addresses_are_cleaned_or_refused_plainly():
    import pytest

    from app.linked import KINDS, LinkedError, clean_url

    immich = KINDS["immich"]
    assert clean_url(immich, " HTTP://NAS.Lan:2283. ", None) == "http://nas.lan:2283"
    assert clean_url(immich, "192.168.50.132:2283./", None) == "http://192.168.50.132:2283"
    assert clean_url(immich, "https://photos.example.com./", None) == "https://photos.example.com"
    assert clean_url(immich, "http://[fd00::5]:2283", None) == "http://[fd00::5]:2283"
    for bad, says in (
        ("http://nas.lan:22x83", "isn't a number"),
        ("http://nas.lan:70000", "isn't a number"),
        ("http://nas.lan:0", "1 to 65535"),
        ("ftp://nas.lan", "http://"),
        ("http://nas lan:2283", "spaces"),
        ("http://nas.lan:2283/?a=1", "anything after"),
        ("http://na$s.lan", "isn't a server name"),
        ("http://:2283", "server name or IP"),
    ):
        with pytest.raises(LinkedError, match=says):
            clean_url(immich, bad, None)


def test_a_saved_address_with_a_trailing_dot_is_fixed_and_passed_on(tmp_path, make_client, docker):
    import time

    _local(tmp_path, DIRECTORY)
    with make_client() as c:
        c.post("/api/apps", headers=AUTH, json={"id": "directory"})
        wait_job(c, "directory")
        c.put("/api/linked-services/immich", headers=AUTH,
              json={"values": {"url": "http://192.168.50.132:2283"}})  # fmt: skip
    saved = tmp_path / "secrets" / "linked.json"
    data = json.loads(saved.read_text())
    data["immich"]["values"]["url"] = "http://192.168.50.132:2283."
    saved.write_text(json.dumps(data))
    with make_client() as c:
        view = _service(c.get("/api/linked-services", headers=AUTH).json(), "immich")
        assert view["fields"][0]["value"] == "http://192.168.50.132:2283"
        for _ in range(50):
            if _env(docker, "directory").get("AMY_IMMICH_URL") == "http://192.168.50.132:2283":
                break
            time.sleep(0.1)
        assert _env(docker, "directory")["AMY_IMMICH_URL"] == "http://192.168.50.132:2283"


def test_the_test_button_explains_a_bad_port(client):
    r = client.post("/api/linked-services/immich/test", headers=AUTH,
                    json={"values": {"url": "http://nas.lan:22x83"}})  # fmt: skip
    assert r.status_code == 200 and not r.json()["ok"] and "isn't a number" in r.json()["message"]
