"""Outgoing email for the suite (AMY-276, ADR-0023, see ``amy_common.mail``).

An admin links one email server in Linked services (``mail``). The hub sends for every app that
declares ``uses.mail`` and may use it (``POST /api/mail``, signed with the app's hub secret), and
for itself: invitations to sign up, password-reset links and the daily notification digest. No
app ever gets the server's password.

When the link also names an IMAP mailbox, the hub reads calendar answers (``METHOD:REPLY``)
that arrive there and hands each to the app that sent the invitation (``mail_replies`` in its
manifest), for the account it was sent for. What was sent with a ``reply_key`` is remembered
here for 180 days (``mail.json``: key, app, account), and nothing else of a message is kept.
"""

import asyncio
import base64
import hashlib
import logging
import secrets
import time
from urllib.parse import quote

from amy_common.mail import (
    MailError,
    SmtpSettings,
    body_hash,
    build,
    clean_addresses,
    fetch_replies,
    reply_uid,
    send_message,
)

from app.identity import event_token

log = logging.getLogger(__name__)

FILE = "mail.json"
KEEP_KEYS_DAYS = 180
PER_HOUR = 120
POLL_SECONDS = 120


class HubMail:
    def __init__(self, store, linked, apps=None, accounts=None, gateway=None, http=None):
        self.store = store
        self.linked = linked
        self.apps = apps
        self.accounts = accounts
        self.gateway = gateway
        self.http = http
        self.sender = send_message
        self.fetcher = fetch_replies
        self._sent: dict[str, list[float]] = {}

    def values(self) -> dict:
        link = self.linked.get("mail") or {}
        return dict(link.get("values") or {})

    def settings(self) -> SmtpSettings | None:
        values = self.values()
        if not values:
            return None
        try:
            return SmtpSettings.from_values(values)
        except MailError:
            return None

    @property
    def linked_ok(self) -> bool:
        return self.settings() is not None

    def allowed(self, app_id: str) -> bool:
        if app_id == "hub":
            return self.linked_ok
        if not self.linked_ok or self.apps is None:
            return False
        app = self.apps.store.apps().get(app_id)
        if app is None or "mail" not in app.manifest.uses:
            return False
        return self.linked.allowed("mail", app_id)

    def status(self, app_id: str) -> dict:
        s = self.settings()
        if s is None:
            return {"linked": False, "allowed": False, "replies": False,
                    "reason": "No email server is linked in the Admin Dashboard."}  # fmt: skip
        if not self.allowed(app_id):
            return {"linked": True, "allowed": False, "replies": False,
                    "reason": "An admin hasn't let this app send email."}  # fmt: skip
        return {"linked": True, "allowed": True, "replies": bool(s.imap_host), "reason": "",
                "address": s.sender}  # fmt: skip

    def home_url(self) -> str:
        """Where people open Home, for links in emails: the address the admin gave with the
        email server, else Home's HTTPS address through the gateway, else ''."""
        given = str(self.values().get("home_url") or "").strip().rstrip("/")
        if given:
            return given
        if self.gateway is None or self.apps is None:
            return ""
        home = self.apps.home() if hasattr(self.apps, "home") else None
        names, ports = self.gateway.names(), self.gateway.ports()
        port = ports.get(home.id) if home is not None else None
        return f"https://{names[-1]}:{port}" if names and port else ""

    def _throttled(self, who: str) -> bool:
        now = time.time()
        recent = [t for t in self._sent.get(who, []) if now - t < 3600]
        self._sent[who] = recent
        if len(recent) >= PER_HOUR:
            return True
        recent.append(now)
        return False

    def _app_name(self, app_id: str) -> str:
        if app_id == "hub" or self.apps is None:
            return "Amy-WorkspAIce"
        app = self.apps.store.apps().get(app_id)
        return app.manifest.name if app else app_id

    async def send(self, app_id: str, body: dict) -> dict:
        """What ``POST /api/mail`` does: ``{"sent": bool, "reason": str}``."""
        s = self.settings()
        state = self.status(app_id)
        if s is None or not state["allowed"]:
            return {"sent": False, "reason": state["reason"]}
        try:
            to = clean_addresses(body.get("to") or [])
        except MailError as exc:
            return {"sent": False, "reason": str(exc)}
        if self._throttled(app_id):
            return {"sent": False, "reason": f"At most {PER_HOUR} emails an hour from one app."}
        who = str(body.get("for_user") or "").strip()[:64]
        name = f"{who} via {self._app_name(app_id)}" if who else self._app_name(app_id)
        calendar = body.get("calendar") or None
        try:
            attachments = [
                {
                    "filename": a.get("filename"),
                    "content_type": a.get("content_type"),
                    "data": base64.b64decode(a.get("data") or ""),
                }
                for a in body.get("attachments") or []
            ]
            msg = build(
                s, to, str(body.get("subject") or ""), str(body.get("text") or ""),
                html=body.get("html") or None, attachments=attachments,
                calendar=(calendar["method"], calendar["ics"]) if calendar else None,
                sender_name=name,
            )  # fmt: skip
            await asyncio.to_thread(self.sender, s, msg)
        except (MailError, ValueError, KeyError, TypeError) as exc:
            log.warning("Email from %s wasn't sent: %s", app_id, exc)
            return {"sent": False, "reason": str(exc)}
        key = str(body.get("reply_key") or "").strip()[:200]
        if key and app_id != "hub":
            self._remember(key, app_id, who)
        if self.apps is not None and hasattr(self.apps, "record"):
            domains = ", ".join(sorted({a.rsplit("@", 1)[-1] for a in to})[:3])
            self.apps.record(app_id, "email", f"{len(to)} to {domains}")
        return {"sent": True, "reason": ""}

    def _remember(self, key: str, app_id: str, who: str) -> None:
        def change(data: dict) -> None:
            keys = data.setdefault("keys", {})
            keys[key] = {"app": app_id, "user": who, "at": time.time()}
            cutoff = time.time() - KEEP_KEYS_DAYS * 86400
            for k in [k for k, v in keys.items() if v.get("at", 0) < cutoff]:
                keys.pop(k, None)

        self.store.update(FILE, change)

    def key(self, key: str) -> dict | None:
        return (self.store.read(FILE).get("keys") or {}).get(key)

    async def send_self(self, to: str, subject: str, text: str) -> dict:
        """The hub's own email (invites, password resets, digests)."""
        return await self.send("hub", {"to": [to], "subject": subject, "text": text})

    async def hand_back(self, ics: str) -> str:
        """Give one calendar answer to the app that sent the invitation."""
        uid = reply_uid(ics)
        found = self.key(uid) if uid else None
        if not found or self.apps is None or self.http is None:
            return "unknown"
        app = self.apps.store.apps().get(found["app"])
        path = getattr(app.manifest, "mail_replies", None) if app else None
        secret = self.apps.identity_secret(found["app"]) if app else None
        if not app or not path or not secret:
            return "app can't take answers"
        user = self.accounts.find(found["user"]) if self.accounts and found["user"] else None
        token = event_token(secret, app.id, "mail-reply", user["id"] if user else "",
                            found["user"] or "amy", key=uid, sha=body_hash(ics))  # fmt: skip
        try:
            resp = await self.http.post(
                f"http://{app.id}:{app.manifest.port}{path}",
                json={"token": token, "key": uid, "ics": ics},
                timeout=15,
            )
        except Exception as exc:  # noqa: BLE001
            return f"couldn't reach {app.id} ({type(exc).__name__})"
        return "done" if resp.status_code < 400 else f"{app.id} answered {resp.status_code}"

    async def poll(self) -> int:
        s = self.settings()
        if s is None or not s.imap_host:
            return 0
        try:
            replies = await asyncio.to_thread(self.fetcher, s)
        except Exception as exc:  # noqa: BLE001
            log.warning("Couldn't read the mailbox for answers: %s", exc)
            return 0
        done = 0
        for ics in replies:
            done += (await self.hand_back(ics)) == "done"
        return done

    async def run(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception:  # noqa: BLE001
                log.exception("Reading calendar answers failed")
            await asyncio.sleep(POLL_SECONDS)


RESET_MINUTES = 60
RESET_FILE = "resets.json"


def reset_link(home: str, code: str) -> str:
    return f"{home}/reset?code={quote(code)}"


def invite_link(home: str, code: str) -> str:
    return f"{home}/signup?invite={quote(code)}"


class PasswordResets:
    """One-hour links to set a new password, sent by email. Codes are kept hashed and work
    once; asking again replaces the earlier link."""

    def __init__(self, store):
        self.store = store

    def create(self, user_id: str) -> str:
        code = secrets.token_urlsafe(24)
        now = time.time()

        def change(data: dict) -> None:
            for h in [h for h, r in data.items() if r["user_id"] == user_id or r["exp"] < now]:
                data.pop(h, None)
            data[_hash(code)] = {"user_id": user_id, "exp": now + RESET_MINUTES * 60}

        self.store.update(RESET_FILE, change)
        return code

    def peek(self, code: str) -> str | None:
        found = self.store.read(RESET_FILE).get(_hash(code or ""))
        return found["user_id"] if found and found["exp"] >= time.time() else None

    def use(self, code: str) -> str | None:
        taken: list[str] = []

        def change(data: dict) -> None:
            found = data.pop(_hash(code or ""), None)
            if found and found["exp"] >= time.time():
                taken.append(found["user_id"])

        self.store.update(RESET_FILE, change)
        return taken[0] if taken else None


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()
