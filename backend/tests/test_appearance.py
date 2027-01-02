"""Appearance: color schemes stay readable, people's themes, the suite's look, what apps get."""

import pytest

from app import appearance
from tests.conftest import AUTH
from tests.fakes import FakeGitHub
from tests.test_auth import H, setup_admin

PAGES = {"dark": ("#0A0612", "#120B22", "#1C1233"), "light": ("#FBF8FF", "#FFFFFF", "#F2ECFB")}


def _luminance(hex_color: str) -> float:
    rgb = [int(hex_color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def contrast(a: str, b: str) -> float:
    hi, lo = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("accent", appearance.ACCENTS)
@pytest.mark.parametrize("mode", ["dark", "light"])
def test_every_color_scheme_is_readable(accent, mode):
    primary, on_primary, assistant, on_assistant = appearance.ACCENTS[accent][mode]
    assert contrast(primary, on_primary) >= 4.5
    assert contrast(assistant, on_assistant) >= 4.5
    for page in PAGES[mode]:
        assert contrast(assistant, page) >= 4.5
        assert contrast(primary, page) >= 3


@pytest.mark.parametrize("mode", ["dark", "light"])
def test_high_contrast_text_is_stronger(mode):
    for key in ("--ink-muted", "--ink-faint"):
        for page in PAGES[mode]:
            assert contrast(appearance.HIGH_CONTRAST[mode][key], page) >= 7


def test_css_follows_the_theme():
    base = {"mode": "dark", "accent": "neon", "contrast": "normal", "font": "brand"}
    assert appearance.build_css(base, []) == ""
    ocean = appearance.build_css({**base, "accent": "ocean", "contrast": "high"}, ["a{b:c}"])
    assert "--magenta: #4D9BFF" in ocean and ':root[data-theme="light"]' in ocean
    assert "prefers-color-scheme: light" in ocean and "--ink-muted: #E4DCF7" in ocean
    assert ocean.endswith("a{b:c}")
    assert "system-ui" in appearance.build_css({**base, "font": "system"}, [])
    with pytest.raises(ValueError, match="Unknown accent"):
        appearance.clean_theme({"accent": "rainbow"}, partial=True)


def test_people_pick_their_own_theme_over_the_defaults(client):
    setup_admin(client)
    got = client.get("/api/theme").json()
    assert got["theme"] == appearance.DEFAULT and got["signed_in"] is True and got["css"] == ""
    r = client.put("/api/account/theme", headers=H, json={"mode": "light", "accent": "forest"})
    assert r.status_code == 200 and r.json()["own"] == {"mode": "light", "accent": "forest"}
    got = client.get("/api/theme").json()
    assert got["theme"]["mode"] == "light" and "--magenta: #15803D" in got["css"]
    assert got["account_url"].endswith("/account")
    assert client.put("/api/account/theme", headers=H, json={"mode": "pink"}).status_code == 400
    assert client.put("/api/account/theme", json={"mode": "dark"}).status_code == 403

    client.put("/api/settings/appearance", headers=H, json={"default": {"contrast": "high"}})
    got = client.get("/api/theme").json()["theme"]
    assert got == {"mode": "light", "accent": "forest", "contrast": "high", "font": "brand"}

    client.post("/api/auth/logout")
    assert client.get("/api/theme").json()["theme"]["mode"] == "dark"
    assert client.get("/api/theme").json()["signed_in"] is False


def test_only_apps_on_the_same_machine_may_read_it_with_the_cookie(client):
    same = client.get("/api/theme", headers={"Origin": "http://testserver:8530"})
    assert same.headers["access-control-allow-origin"] == "http://testserver:8530"
    assert same.headers["access-control-allow-credentials"] == "true"
    other = client.get("/api/theme", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in other.headers


def test_admins_set_name_logo_and_custom_css(client):
    setup_admin(client)
    r = client.put(
        "/api/settings/appearance",
        headers=AUTH,
        json={
            "name": "  Acme   Works ",
            "css": {"*": ".x{color:red}", "tasks": ".y{}", "docs": " "},
        },
    )
    assert r.status_code == 200
    assert r.json()["name"] == "Acme Works" and r.json()["css"] == {
        "*": ".x{color:red}",
        "tasks": ".y{}",
    }
    tasks = client.get("/api/theme?app=tasks").json()
    assert tasks["brand"]["name"] == "Acme Works"
    assert ".x{color:red}" in tasks["css"] and ".y{}" in tasks["css"]
    assert ".y{}" not in client.get("/api/theme?app=docs").json()["css"]
    bad = client.put("/api/settings/appearance", headers=AUTH, json={"css": {"../x": "a"}})
    assert bad.status_code == 400

    assert client.get("/api/theme").json()["brand"]["logo"] is None
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    assert (
        client.put("/api/settings/appearance/logo", headers=AUTH, content=b"hello").status_code
        == 400
    )
    assert client.put("/api/settings/appearance/logo", headers=AUTH, content=png).status_code == 200
    url = client.get("/api/theme").json()["brand"]["logo"]
    assert "/api/brand/logo?v=" in url
    served = client.get("/api/brand/logo")
    assert (
        served.headers["content-type"] == "image/png"
        and "sandbox" in served.headers["content-security-policy"]
    )
    svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>'
    client.put("/api/settings/appearance/logo", headers=AUTH, content=svg)
    assert client.get("/api/brand/logo").headers["content-type"].startswith("image/svg+xml")
    client.delete("/api/settings/appearance/logo", headers=AUTH)
    assert client.get("/api/brand/logo").status_code == 404

    client.post(
        "/api/users",
        headers=AUTH,
        json={"username": "sam", "password": "member pass", "role": "member"},
    )
    client.post("/api/auth/login", json={"username": "sam", "password": "member pass"})
    assert client.put("/api/settings/appearance", headers=H, json={"name": "x"}).status_code == 403
    assert client.put("/api/account/theme", headers=H, json={"accent": "mono"}).status_code == 200


def test_deleting_a_person_forgets_their_theme(client):
    setup_admin(client)
    r = client.post(
        "/api/users",
        headers=AUTH,
        json={"username": "sam", "password": "member pass", "role": "member"},
    )
    uid = r.json()["id"]
    client.app.state.appearance.set_own(uid, {"mode": "light"})
    client.delete(f"/api/users/{uid}", headers=AUTH)
    assert client.app.state.appearance.own(uid) == {}


def test_theme_lists_apps_that_could_be_added(client, github):
    github.manifests["Amy-WorkspAIce/ai-platform"] = {
        **github.manifests["Amy-WorkspAIce/ai-platform"],
        "create": {
            "path": "/api/create",
            "kinds": [{"kind": "chat", "label": "Chat", "icon": "comment"}],
        },
    }
    assert "catalog" not in client.get("/api/theme").json()
    setup_admin(client)
    client.put("/api/settings/github", headers=H, json={"token": FakeGitHub.TOKEN})
    client.get("/api/catalog?refresh=true", headers=H)
    got = client.get("/api/theme").json()
    assert got["admin"] is True and got["create"] == {}
    private = {m["id"] for repo, m in github.manifests.items()
               if any(r["full_name"] == repo and r["private"] for r in github.repos)}  # fmt: skip
    assert private and set(got["catalog"]) == {"ai-platform", *private}
    assert got["catalog"]["ai-platform"]["create"] == [
        {"kind": "chat", "label": "Chat", "icon": "comment"}
    ]
    assert got["install_url"].endswith("/?install=")
    client.post("/api/auth/logout")
    anonymous = client.get("/api/theme").json()
    assert list(anonymous["catalog"]) == ["ai-platform"] and anonymous["admin"] is False
