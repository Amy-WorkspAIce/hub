"""One notification setting per person, for the whole suite (AMY-261, ADR-0023).

Apps keep their own notifications and serve them to Home's inbox (``amy_common.notify``). When
an app has a new one, it hands it to the hub (``POST /api/notify``, signed with its hub secret)
and the hub sends it to the person's phone the way they chose once, in Home: their ntfy topic
(on the ntfy server an admin linked, or any ntfy address), quiet hours, which apps push right
away, wait for the daily digest, or stay in the inbox only, and whether less urgent things
(questions, suggestions) wait for the digest. Nothing is kept here but the setting and what
waits to be sent.

An app's own old ntfy setting comes along with its first notification for a person (``legacy``)
and is taken over if the person set nothing here yet, so nobody types their topic again.
"""

import asyncio
import base64
import datetime as dt
import json
import logging
import re
import time
from urllib.parse import quote, urlsplit

from amy_common.fetch import Allow, FetchError, safe_fetch

from app.webpush import (
    MAX_SUBSCRIPTIONS,
    TTL_SECONDS,
    PushError,
    Vapid,
    clean_subscription,
    encrypt,
)

log = logging.getLogger(__name__)

FILE = "notify.json"
MODES = ("now", "digest", "off")
IMPORTANCE = ("low", "normal", "high")
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
TOPIC = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
QUEUE_MAX = 200
DEFAULTS = {
    "ntfy_server": "ntfy.sh",
    "ntfy_topic": "",
    "ntfy_url": "",
    "ntfy_token": "",
    "browser": True,
    "quiet_from": "",
    "quiet_to": "",
    "apps": {},
    "less_urgent": "digest",
    "digest_time": "08:00",
    "moved_from": "",
    "email_digest": False,
}


class NotifyError(ValueError):
    pass


def header_text(text: str) -> str:
    """ntfy headers are ASCII: anything else goes RFC 2047-encoded, which ntfy decodes."""
    if text.isascii():
        return text
    return "=?UTF-8?B?" + base64.b64encode(text.encode()).decode() + "?="


def in_quiet(prefs: dict, now: dt.datetime) -> bool:
    start, end = prefs.get("quiet_from") or "", prefs.get("quiet_to") or ""
    if not (HHMM.match(start) and HHMM.match(end)) or start == end:
        return False
    at = now.strftime("%H:%M")
    return start <= at < end if start < end else (at >= start or at < end)


class Deliveries:
    def __init__(self, store, accounts, linked, gateway=None, apps=None, http=None):
        self.store = store
        self.accounts = accounts
        self.linked = linked
        self.gateway = gateway
        self.apps = apps
        self.http = http
        self.resolver = None
        self.mail = None
        self.vapid = Vapid(store)

    def _all(self) -> dict:
        return self.store.read(FILE)

    def prefs(self, user_id: str) -> dict:
        saved = (self._all().get("people") or {}).get(user_id) or {}
        return {**DEFAULTS, **saved, "apps": dict(saved.get("apps") or {})}

    def has_prefs(self, user_id: str) -> bool:
        return user_id in (self._all().get("people") or {})

    def linked_server(self) -> str:
        link = self.linked.get("ntfy") or {}
        return str((link.get("values") or link).get("url") or "").rstrip("/")

    def topic_url(self, prefs: dict) -> str:
        """The full ntfy address to post to, or '' when the person hasn't set a topic."""
        topic = prefs.get("ntfy_topic") or ""
        if prefs.get("ntfy_server") == "linked":
            server = self.linked_server()
            return f"{server}/{quote(topic)}" if server and topic else ""
        if prefs.get("ntfy_server") == "custom":
            return prefs.get("ntfy_url") or ""
        return f"https://ntfy.sh/{quote(topic)}" if topic else ""

    def view(self, user_id: str) -> dict:
        p = self.prefs(user_id)
        return {
            "ntfy_server": p["ntfy_server"],
            "ntfy_topic": p["ntfy_topic"],
            "ntfy_url": p["ntfy_url"],
            "ntfy_token_set": bool(p["ntfy_token"]),
            "sends_to": self.topic_url(p),
            "linked_server": self.linked_server() or None,
            "browser": bool(p["browser"]),
            "quiet_from": p["quiet_from"],
            "quiet_to": p["quiet_to"],
            "apps": p["apps"],
            "less_urgent": p["less_urgent"],
            "digest_time": p["digest_time"],
            "moved_from": p["moved_from"] or None,
            "waiting": len((self._all().get("queue") or {}).get(user_id) or []),
            "email_digest": bool(p["email_digest"]),
            "email": self._email(user_id),
            "mail_linked": bool(self.mail and self.mail.linked_ok),
            "push_key": self.push_key(),
            "push": [
                {"id": d["id"], "label": d["label"], "added": d["added"]}
                for d in self.subscriptions(user_id)
            ],
        }

    def _email(self, user_id: str) -> str:
        user = self.accounts.get(user_id) if hasattr(self.accounts, "get") else None
        return (user or {}).get("email") or ""

    def push_key(self) -> str | None:
        try:
            return self.vapid.public_key()
        except Exception:  # noqa: BLE001
            log.exception("The push key couldn't be made")
            return None

    def subscriptions(self, user_id: str) -> list[dict]:
        return list((self._all().get("push") or {}).get(user_id) or [])

    def subscribe(self, user_id: str, sub: dict, label: str = "") -> dict:
        clean = clean_subscription(sub, label)

        def change(data: dict) -> None:
            subs = data.setdefault("push", {}).setdefault(user_id, [])
            subs[:] = [d for d in subs if d["endpoint"] != clean["endpoint"]]
            subs.append(clean)
            del subs[:-MAX_SUBSCRIPTIONS]

        self.store.update(FILE, change)
        return self.view(user_id)

    def unsubscribe(self, user_id: str, sub_id: str = "", endpoint: str = "") -> dict:
        def change(data: dict) -> None:
            subs = (data.get("push") or {}).get(user_id) or []
            subs[:] = [d for d in subs if d["id"] != sub_id and d["endpoint"] != endpoint]

        self.store.update(FILE, change)
        return self.view(user_id)

    def save(self, user_id: str, body: dict) -> dict:
        p = self.prefs(user_id)
        if "ntfy_server" in body:
            if body["ntfy_server"] not in ("ntfy.sh", "linked", "custom"):
                raise NotifyError("Pick ntfy.sh, the linked ntfy server, or your own address.")
            if body["ntfy_server"] == "linked" and not self.linked_server():
                raise NotifyError("No ntfy server is linked in the Admin Dashboard yet.")
            p["ntfy_server"] = body["ntfy_server"]
        if "ntfy_topic" in body:
            topic = str(body["ntfy_topic"] or "").strip()
            if topic and not TOPIC.match(topic):
                raise NotifyError("A topic is letters, digits, - and _ (up to 64).")
            p["ntfy_topic"] = topic
        if "ntfy_url" in body:
            url = str(body["ntfy_url"] or "").strip()
            if url and not url.lower().startswith(("http://", "https://")):
                raise NotifyError(
                    "The ntfy address is the topic's full URL, like https://ntfy.sh/your-topic."
                )
            p["ntfy_url"] = url[:500]
        if "ntfy_token" in body and body["ntfy_token"] is not None:
            p["ntfy_token"] = str(body["ntfy_token"]).strip()[:200]
        for key in ("quiet_from", "quiet_to", "digest_time"):
            if key in body:
                value = str(body[key] or "")
                if value and not HHMM.match(value):
                    raise NotifyError("Times are HH:MM, like 22:00.")
                p[key] = value or ("08:00" if key == "digest_time" else "")
        if "browser" in body:
            p["browser"] = bool(body["browser"])
        if "email_digest" in body:
            p["email_digest"] = bool(body["email_digest"])
        if "less_urgent" in body:
            if body["less_urgent"] not in MODES:
                raise NotifyError("Less urgent things go now, in the digest, or nowhere.")
            p["less_urgent"] = body["less_urgent"]
        if "apps" in body and isinstance(body["apps"], dict):
            for app_id, mode in body["apps"].items():
                if mode not in MODES:
                    raise NotifyError(f"{app_id}: pick now, digest or off.")
                if mode == "now":
                    p["apps"].pop(str(app_id)[:40], None)
                else:
                    p["apps"][str(app_id)[:40]] = mode
        self._put(user_id, p)
        return self.view(user_id)

    def _put(self, user_id: str, prefs: dict) -> None:
        def change(data: dict) -> None:
            data.setdefault("people", {})[user_id] = {
                k: v for k, v in prefs.items() if k in DEFAULTS and v != DEFAULTS[k]
            }

        self.store.update(FILE, change)

    def forget(self, user_id: str) -> None:
        def change(data: dict) -> None:
            (data.get("people") or {}).pop(user_id, None)
            (data.get("queue") or {}).pop(user_id, None)
            (data.get("push") or {}).pop(user_id, None)

        self.store.update(FILE, change)

    def adopt(self, user_id: str, app_id: str, legacy: dict) -> bool:
        """Take over an app's own ntfy setting for someone who set none here yet."""
        url = str(legacy.get("ntfy_url") or "").strip()
        if self.has_prefs(user_id) or not url.lower().startswith(("http://", "https://")):
            return False
        p = self.prefs(user_id)
        if url.startswith("https://ntfy.sh/") and TOPIC.match(url[len("https://ntfy.sh/") :]):
            p.update(ntfy_server="ntfy.sh", ntfy_topic=url[len("https://ntfy.sh/") :])
        else:
            server = self.linked_server()
            rest = url[len(server) + 1 :] if server and url.startswith(server + "/") else ""
            if rest and TOPIC.match(rest):
                p.update(ntfy_server="linked", ntfy_topic=rest)
            else:
                p.update(ntfy_server="custom", ntfy_url=url[:500])
        p["ntfy_token"] = str(legacy.get("ntfy_token") or "")[:200]
        p["moved_from"] = app_id
        self._put(user_id, p)
        return True

    def click(self, app_id: str, link: str) -> str:
        """An address the phone can open: the item through Home over HTTPS, when the
        gateway gives one; else nothing (the notification still says what it is)."""
        if not link or self.gateway is None or self.apps is None:
            return ""
        names, ports = self.gateway.names(), self.gateway.ports()
        home = self.apps.home() if hasattr(self.apps, "home") else None
        port = ports.get(home.id) if home is not None else None
        if not names or not port:
            return ""
        return f"https://{names[-1]}:{port}/open/{quote(app_id)}?path={quote(link)}"

    def _queue(self, user_id: str, item: dict) -> None:
        def change(data: dict) -> None:
            q = data.setdefault("queue", {}).setdefault(user_id, [])
            q.append(item)
            del q[:-QUEUE_MAX]

        self.store.update(FILE, change)

    def mode(self, prefs: dict, app_id: str, importance: str) -> str:
        app_mode = prefs["apps"].get(app_id, "now")
        if app_mode == "off":
            return "off"
        if importance == "low" and prefs["less_urgent"] != "now":
            return prefs["less_urgent"]
        return app_mode

    async def deliver(self, app_id: str, body: dict, now: dt.datetime | None = None) -> dict:
        """What ``POST /api/notify`` does for an app's new notification."""
        now = now or dt.datetime.now()
        user = self.accounts.find(str(body.get("to") or ""))
        if user is None:
            return {"handled": False, "sent": False, "reason": "No such account."}
        uid = user["id"]
        moved = False
        if isinstance(body.get("legacy"), dict):
            moved = self.adopt(uid, app_id, body["legacy"])
        prefs = self.prefs(uid)
        importance = body.get("importance") if body.get("importance") in IMPORTANCE else "normal"
        item = {
            "app": app_id,
            "title": str(body.get("title") or "")[:200] or app_id,
            "body": str(body.get("body") or "")[:1000],
            "link": str(body.get("link") or "")[:500],
            "kind": str(body.get("kind") or "")[:40],
            "at": time.time(),
        }
        mode = self.mode(prefs, app_id, importance)
        if mode == "off":
            return {"handled": True, "sent": False, "reason": "off", "moved": moved}
        by_email = bool(prefs["email_digest"] and self._email(uid))
        pushes = bool(prefs["browser"] and self.subscriptions(uid))
        if not self.topic_url(prefs) and not pushes and not (mode == "digest" and by_email):
            return {"handled": True, "sent": False, "reason": "no topic", "moved": moved}
        if mode == "digest":
            self._queue(uid, {**item, "why": "digest"})
            return {"handled": True, "sent": False, "held": "digest", "moved": moved}
        if importance != "high" and in_quiet(prefs, now):
            self._queue(uid, {**item, "why": "quiet"})
            return {"handled": True, "sent": False, "held": "quiet", "moved": moved}
        sent = await self.send(prefs, item, uid)
        return {"handled": True, "sent": sent, "moved": moved}

    def _app_name(self, app_id: str) -> str:
        if self.apps is None:
            return app_id
        app = self.apps.store.apps().get(app_id) if hasattr(self.apps, "store") else None
        return app.manifest.name if app else app_id

    async def send(self, prefs: dict, item: dict, user_id: str | None = None) -> bool:
        """To the person's phone through ntfy, and to each browser they turned push on in."""
        pushed = await self.push(user_id, item) if user_id and prefs.get("browser") else 0
        url = self.topic_url(prefs)
        if not url:
            return pushed > 0
        headers = {"Title": header_text(item["title"]), "Tags": item.get("app") or "bell"}
        click = self.click(item.get("app") or "", item.get("link") or "")
        if click:
            headers["Click"] = click
        if prefs.get("ntfy_token"):
            headers["Authorization"] = f"Bearer {prefs['ntfy_token']}"
        server = self.linked_server()
        host = urlsplit(server).hostname if server else None
        allow = Allow.parse([host] if host else None)
        try:
            resp = await safe_fetch(
                url,
                http=self.http,
                allow=allow,
                method="POST",
                content=(item.get("body") or item["title"]).encode(),
                headers=headers,
                timeout=15,
                who="The Admin Dashboard",
                max_bytes=64 << 10,
                resolver=self.resolver,
            )
        except FetchError as exc:
            log.warning("Couldn't reach ntfy: %s", exc)
            return pushed > 0
        return resp.ok or pushed > 0

    def _subject(self) -> str:
        sender = (self.mail.values().get("sender") if self.mail else "") or ""
        return f"mailto:{sender}" if "@" in sender else "https://github.com/Amy-WorkspAIce"

    async def push(self, user_id: str, item: dict) -> int:
        """Send to each of the person's browsers; a browser that unsubscribed is forgotten."""
        subs = self.subscriptions(user_id)
        if not subs:
            return 0
        app_id = item.get("app") or ""
        link = item.get("link") or ""
        payload = json.dumps({
            "title": item["title"],
            "body": item.get("body") or "",
            "app": app_id,
            "url": f"/open/{quote(app_id)}?path={quote(link)}" if app_id and link else "/",
            "tag": f"{app_id}:{item.get('kind') or ''}:{int(item.get('at') or time.time())}",
        }).encode()  # fmt: skip
        sent, gone = 0, []
        for sub in subs:
            try:
                body = encrypt(payload, sub["p256dh"], sub["auth"])
                headers = {
                    "TTL": str(TTL_SECONDS),
                    "Content-Encoding": "aes128gcm",
                    "Content-Type": "application/octet-stream",
                    "Urgency": "high" if item.get("importance") == "high" else "normal",
                    "Authorization": self.vapid.header(sub["endpoint"], self._subject()),
                }
                resp = await safe_fetch(
                    sub["endpoint"], http=self.http, method="POST", content=body,
                    headers=headers, timeout=15, who="The Admin Dashboard",
                    max_bytes=16 << 10, resolver=self.resolver,
                )  # fmt: skip
            except (FetchError, PushError) as exc:
                log.warning("Couldn't push to a browser: %s", exc)
                continue
            if resp.status in (404, 410):
                gone.append(sub["id"])
            elif resp.ok:
                sent += 1
        for sub_id in gone:
            self.unsubscribe(user_id, sub_id)
        return sent

    async def test(self, user_id: str) -> dict:
        prefs = self.prefs(user_id)
        if not self.topic_url(prefs):
            raise NotifyError("Pick an ntfy topic first.")
        ok = await self.send(
            prefs,
            {
                "app": "home",
                "title": "Amy-WorkspAIce",
                "body": "Notifications reach this phone.",
                "link": "",
            },
            user_id,
        )
        if not ok:
            raise NotifyError("ntfy didn't take it. Check the topic, the address and the token.")
        return {"ok": True}

    def _summary(self, items: list[dict], why: str) -> dict:
        if len(items) == 1:
            return items[0]
        counts: dict[str, int] = {}
        for i in items:
            counts[i["app"]] = counts.get(i["app"], 0) + 1
        title = f"{len(items)} notifications" + (
            " while it was quiet" if why == "quiet" else ": your daily digest"
        )
        lines = [f"{self._app_name(a)}: {n}" for a, n in sorted(counts.items())]
        lines += [f"· {i['title']}" for i in items[-8:]]
        return {"app": "home", "title": title, "body": "\n".join(lines), "link": ""}

    async def flush(self, now: dt.datetime | None = None) -> int:
        """Send what waited: the quiet-hours pile once they end, the digest at its time."""
        now = now or dt.datetime.now()
        data = self._all()
        queue = data.get("queue") or {}
        sent = 0
        for uid, items in list(queue.items()):
            if not items:
                continue
            prefs = self.prefs(uid)
            ready = []
            if not in_quiet(prefs, now):
                ready += [i for i in items if i.get("why") == "quiet"]
            last = (data.get("digests") or {}).get(uid)
            due = now.strftime("%H:%M") >= prefs["digest_time"] and last != now.date().isoformat()
            if due:
                ready += [i for i in items if i.get("why") == "digest"]
            if not ready:
                continue
            for why in ("quiet", "digest"):
                group = [i for i in ready if i.get("why") == why]
                if group:
                    sent += await self.send(prefs, self._summary(group, why), uid)
                if group and why == "digest" and prefs["email_digest"]:
                    sent += await self.email_digest(uid, group)
            gone = {id(i) for i in ready}
            left = [i for i in items if id(i) not in gone]

            def change(d: dict, uid=uid, left=left, due=due) -> None:
                d.setdefault("queue", {})[uid] = left
                if due:
                    d.setdefault("digests", {})[uid] = now.date().isoformat()

            self.store.update(FILE, change)
        return sent

    async def email_digest(self, user_id: str, items: list[dict]) -> bool:
        """The daily digest as one email, every item with a link to open it."""
        email = self._email(user_id)
        if not email or self.mail is None or not self.mail.linked_ok:
            return False
        home = self.mail.home_url()
        lines = []
        for i in items:
            line = f"- {self._app_name(i['app'])}: {i['title']}"
            if i.get("body"):
                line += f"\n  {i['body'][:300]}"
            if home and i.get("link"):
                line += f"\n  {home}/open/{quote(i['app'])}?path={quote(i['link'])}"
            lines.append(line)
        where = f": {home}" if home else ""
        settings = f"\n\nChange what comes here in Home, Notifications{where}."
        text = "Your daily digest from Amy-WorkspAIce:\n\n" + "\n".join(lines) + settings
        n = len(items)
        result = await self.mail.send_self(email, f"Your digest: {n} notification"
                                           f"{'s' if n != 1 else ''}", text)  # fmt: skip
        return bool(result["sent"])

    async def run(self) -> None:
        while True:
            try:
                await self.flush()
            except Exception:  # noqa: BLE001
                log.exception("Sending waiting notifications failed")
            await asyncio.sleep(60)
