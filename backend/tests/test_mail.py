"""Suite email (AMY-276) and browser push (AMY-282) from the hub."""

import asyncio
import base64
import datetime as dt
import json

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.manifest import Uses
from app.webpush import b64u, encrypt, unb64u
from tests.test_auth import H, setup_admin
from tests.test_home import install_home
from tests.test_notify import resolve_public, uid
from tests.test_people_directory import _add, _call_token

MAIL = {
    "host": "smtp.example.com",
    "security": "starttls",
    "username": "amy@example.com",
    "password": "app-pw",
    "sender": "amy@example.com",
    "home_url": "https://home.example.test",
}


class Outbox:
    def __init__(self):
        self.sent: list = []

    def __call__(self, settings, msg):
        self.sent.append(msg)


def setup(client, docker, github, link=True, app_uses=True):
    setup_admin(client)
    env = install_home(client, docker, github)
    home = {"Authorization": f"Bearer {env['AMY_API_KEY']}"}
    mail = client.app.state.mail
    outbox = Outbox()
    mail.sender = outbox
    if link:
        client.app.state.store.update("linked.json", lambda d: d.update(
            {"mail": {"values": MAIL, "apps": None}}))  # fmt: skip
    store = client.app.state.store
    app = store.get_app("notebook")
    if app_uses:
        app.manifest.uses["mail"] = Uses(why="Invitations")
        app.manifest.mail_replies = "/api/mail/replies"
        store.save_app(app)
    secret = client.app.state.apps.identity_secret("notebook")
    calling = {"Authorization": f"Bearer {_call_token(secret, 'notebook')}"}
    return mail, outbox, calling, home


def test_apps_send_through_the_linked_server(client, docker, github):
    mail, outbox, calling, home = setup(client, docker, github)
    assert client.get("/api/mail/status", headers=calling).json() == {
        "linked": True, "allowed": True, "replies": False, "reason": "", "address": "amy@example.com"}  # fmt: skip
    r = client.post("/api/mail", headers=calling, json={
        "to": ["kim@example.com"], "subject": "Lunch", "text": "Hi",
        "calendar": {"method": "REQUEST", "ics": "BEGIN:VCALENDAR\nMETHOD:REQUEST\nEND:VCALENDAR"},
        "reply_key": "e1@amy", "for_user": "alex",
        "attachments": [{"filename": "a.txt", "data": base64.b64encode(b"x").decode()}],
    }).json()  # fmt: skip
    assert r == {"sent": True, "reason": ""}
    msg = outbox.sent[-1]
    assert msg["To"] == "kim@example.com" and "alex via" in msg["From"]
    assert any(p.get_content_type() == "text/calendar" for p in msg.walk())
    assert mail.key("e1@amy")["app"] == "notebook"
    assert client.post("/api/mail", json={"to": ["a@b.co"]}).status_code == 401


def test_an_app_not_allowed_or_not_declaring_mail_cant_send(client, docker, github):
    mail, outbox, calling, home = setup(client, docker, github, app_uses=False)
    s = client.get("/api/mail/status", headers=calling).json()
    assert s["linked"] and not s["allowed"]
    r = client.post("/api/mail", headers=calling, json={"to": ["k@x.org"], "text": "x"}).json()
    assert r["sent"] is False and outbox.sent == []


def test_nothing_linked_says_so(client, docker, github):
    mail, outbox, calling, home = setup(client, docker, github, link=False)
    assert client.get("/api/mail/status", headers=calling).json()["linked"] is False


def test_linking_mail_checks_the_fields(client, docker, github):
    setup(client, docker, github, link=False)
    bad = client.put("/api/linked-services/mail", headers=H,
                     json={"values": {**MAIL, "security": "tls9"}})  # fmt: skip
    assert bad.status_code == 400
    ok = client.put("/api/linked-services/mail", headers=H, json={"values": MAIL})
    assert ok.status_code == 200
    svc = next(s for s in ok.json()["services"] if s["id"] == "mail")
    pw = next(f for f in svc["fields"] if f["id"] == "password")
    assert svc["linked"] and pw["value"] == "" and pw["set"]
    assert next(f for f in svc["fields"] if f["id"] == "security")["choices"] == [
        "starttls", "ssl", "none"]  # fmt: skip
    assert "notebook" not in ok.json()["restarted"]


def test_answers_come_back_to_the_app_that_invited(client, docker, github):
    mail, outbox, calling, home = setup(client, docker, github)
    mail._remember("e1@amy", "notebook", "alex")
    posted: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        posted.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"ok": True})

    mail.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    reply = "BEGIN:VCALENDAR\nMETHOD:REPLY\nBEGIN:VEVENT\nUID:e1@amy\nEND:VEVENT\nEND:VCALENDAR\n"
    mail.fetcher = lambda settings: [reply]
    client.app.state.store.update("linked.json", lambda d: d["mail"]["values"].update(
        {"imap_host": "imap.example.com"}))  # fmt: skip
    assert asyncio.run(mail.poll()) == 1
    url, body = posted[-1]
    assert url == "http://notebook:8484/api/mail/replies" or url.endswith("/api/mail/replies")
    assert body["key"] == "e1@amy" and body["ics"] == reply and body["token"]
    mail.fetcher = lambda settings: [reply.replace("e1@amy", "unknown@x")]
    assert asyncio.run(mail.poll()) == 0


def test_forgot_password_by_email(client, docker, github):
    mail, outbox, calling, home = setup(client, docker, github)
    me = uid(client, "alex")
    assert client.put(f"/api/home/users/{me}/email", headers=home,
                      json={"email": "alex@example.com"}).json()["email"] == "alex@example.com"  # fmt: skip
    assert client.get("/api/home/password-reset", headers=home).json() == {"available": True}
    nobody = client.post("/api/home/password-reset", headers=home, json={"who": "ghost"}).json()
    assert nobody["ok"] and outbox.sent == []
    r = client.post("/api/home/password-reset", headers=home, json={"who": "alex@example.com"})
    assert r.json()["message"] == nobody["message"]
    text = outbox.sent[-1].get_body(("plain",)).get_content()
    link = next(w for w in text.split() if w.startswith("https://home.example.test/reset?code="))
    code = link.split("code=", 1)[1]
    assert client.post("/api/home/password-reset/check", headers=home,
                       json={"code": code}).json() == {"username": "alex"}  # fmt: skip
    short = client.post("/api/home/password-reset/confirm", headers=home,
                        json={"code": code, "password": "x"})  # fmt: skip
    assert short.status_code == 400
    done = client.post("/api/home/password-reset/confirm", headers=home,
                       json={"code": code, "password": "a-new-password-1"})  # fmt: skip
    assert done.json()["user"]["username"] == "alex"
    again = client.post("/api/home/password-reset/confirm", headers=home,
                        json={"code": code, "password": "a-new-password-2"})  # fmt: skip
    assert again.status_code == 400
    login = client.post("/api/home/login", headers=home,
                        json={"username": "alex", "password": "a-new-password-1"})  # fmt: skip
    assert login.status_code == 200


def test_email_is_one_persons_only(client, docker, github):
    setup(client, docker, github)
    _add(client, "kim")
    me, kim = uid(client, "alex"), uid(client, "kim")
    client.patch(f"/api/users/{me}", headers=H, json={"email": "a@example.com"})
    taken = client.patch(f"/api/users/{kim}", headers=H, json={"email": "A@example.com"})
    assert taken.status_code == 400
    assert client.patch(f"/api/users/{kim}", headers=H, json={"email": "nope"}).status_code == 400


def test_invites_go_by_email(client, docker, github):
    mail, outbox, calling, home = setup(client, docker, github)
    r = client.post("/api/signup/invites", headers=H, json={"email": "new@example.com"})
    assert r.status_code == 201 and r.json()["emailed"] is True
    text = outbox.sent[-1].get_body(("plain",)).get_content()
    assert f"https://home.example.test/signup?invite={r.json()['code']}" in text


def test_digest_by_email(client, docker, github):
    mail, outbox, calling, home = setup(client, docker, github)
    d = client.app.state.deliveries
    _add(client, "kim")
    kim = uid(client, "kim")
    client.app.state.accounts.set_email(kim, "kim@example.com")
    d.save(kim, {"email_digest": True, "apps": {"notebook": "digest"}, "digest_time": "08:00"})
    held = asyncio.run(d.deliver("notebook", {"to": "kim", "title": "Story ready", "link": "/s/1"},
                                 now=dt.datetime(2027, 1, 3, 7, 0)))  # fmt: skip
    assert held["held"] == "digest"
    assert asyncio.run(d.flush(dt.datetime(2027, 1, 3, 8, 1))) == 1
    msg = outbox.sent[-1]
    assert (
        msg["To"] == "kim@example.com" and "Story ready" in msg.get_body(("plain",)).get_content()
    )


def _browser():
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.X962,
                                           serialization.PublicFormat.UncompressedPoint)  # fmt: skip
    return key, b64u(public), b64u(b"0123456789abcdef")


def test_payloads_are_encrypted_for_the_browser():
    key, p256dh, auth = _browser()
    body = encrypt(b'{"title":"Hi"}', p256dh, auth)
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    salt, idlen = body[:16], body[20]
    server_public = body[21 : 21 + idlen]
    shared = key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), server_public))  # fmt: skip

    def hkdf(s, ikm, info, n):
        return HKDF(algorithm=hashes.SHA256(), length=n, salt=s, info=info).derive(ikm)

    ikm = hkdf(unb64u(auth), shared, b"WebPush: info\x00" + unb64u(p256dh) + server_public, 32)
    cek = hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, body[21 + idlen :], None)
    assert plain == b'{"title":"Hi"}\x02'


def test_browser_push_goes_with_the_notification(client, docker, github):
    mail, outbox, calling, home = setup(client, docker, github)
    d = client.app.state.deliveries
    d.resolver = resolve_public
    pushed: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        pushed.append(request)
        return httpx.Response(410 if "gone" in str(request.url) else 201)

    d.http = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    me = uid(client, "alex")
    key, p256dh, auth = _browser()
    v = client.get(f"/api/home/notify/{me}", headers=home).json()
    assert v["push_key"] and v["push"] == []
    sub = {"endpoint": "https://push.example.com/abc", "keys": {"p256dh": p256dh, "auth": auth}}
    v = client.post(f"/api/home/notify/{me}/push", headers=home,
                    json={"subscription": sub, "label": "Phone"}).json()  # fmt: skip
    assert [s["label"] for s in v["push"]] == ["Phone"]
    gone = {**sub, "endpoint": "https://push.example.com/gone"}
    client.post(f"/api/home/notify/{me}/push", headers=home, json={"subscription": gone})
    r = client.post("/api/notify", headers=calling, json={"to": "alex", "title": "Invitation",
                                                          "link": "/e/1"}).json()  # fmt: skip
    assert r["sent"] is True
    ok = next(p for p in pushed if p.url.path == "/abc")
    assert ok.headers["content-encoding"] == "aes128gcm"
    assert ok.headers["authorization"].startswith("vapid t=")
    assert [s["label"] for s in d.view(me)["push"]] == ["Phone"]
    v = client.post(f"/api/home/notify/{me}/push/remove", headers=home,
                    json={"endpoint": sub["endpoint"]}).json()  # fmt: skip
    assert v["push"] == []
    bad = client.post(f"/api/home/notify/{me}/push", headers=home,
                      json={"subscription": {**sub, "endpoint": "http://x"}})  # fmt: skip
    assert bad.status_code == 400
