"""Links between apps' items, shown both ways (AMY-264, ADR-0023).

An app that holds links to other apps' items (a task linking a Docs page, an event linking a
task) reports them here for each of its items: ``PUT /api/links/items/{id}`` with the item's
title, where it opens, who may see it, and its targets, each ``{app, id}`` or a pasted ``url``
that the hub resolves through the target app's manifest (``links.items``: ``"/d/{id}"``). The
item's owner then asks ``GET /api/links/to/{id}?as=<person>`` for what links to one of its
items, and shows it as "Linked from". Nothing else is copied between apps.

When an item changes (renamed, moved, shared, deleted), its app says so
(``POST /api/links/changed/{id}``) and the hub tells each app whose items link to it, at that
app's ``links.changed`` path, so a notes page can follow its event and a task its page.

Sharing follows the links (AMY-272): ``targets_of`` gives what an item links to, and the hub
asks each target's app, as the person sharing, which of them the new person can't see yet and
shares them there when asked (``links_routes``).
"""

import asyncio
import logging
import re
import time
from urllib.parse import urlsplit

import httpx

from app.apps import AppError
from app.identity import event_token

log = logging.getLogger(__name__)

FILE = "links.json"
ITEM_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
TARGETS_MAX = 200
ID_PART = r"([A-Za-z0-9_.-]{1,64})"
EVERYONE = "*"


def _key(app_id: str, item_id: str) -> str:
    return f"{app_id}|{item_id}"


def path_pattern(template: str) -> re.Pattern:
    """``/d/{id}`` as a pattern for a link's path and query."""
    before, _, after = template.partition("{id}")
    return re.compile("^" + re.escape(before) + ID_PART + re.escape(after) + r"(?=$|[/?#&])")


class Links:
    def __init__(self, store, apps, gateway=None, http: httpx.AsyncClient | None = None):
        self.store = store
        self.apps = apps
        self.gateway = gateway
        self.http = http
        self._tasks: set[asyncio.Task] = set()

    def _installed(self) -> dict:
        return self.store.apps()

    def _ports(self, app) -> set[int]:
        ports = {app.host_port, app.manifest.port}
        if app.https_host_port:
            ports.add(app.https_host_port)
        if self.gateway is not None:
            gw = self.gateway.ports().get(app.id)
            if gw:
                ports.add(int(gw))
        return ports

    def resolve(self, url: str, installed: dict | None = None) -> dict | None:
        """The ``{app, id}`` a pasted suite link points at, or None."""
        try:
            parts = urlsplit(url.strip())
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            return None
        if parts.scheme not in ("http", "https"):
            return None
        where = parts.path or "/"
        if parts.query:
            where += "?" + parts.query
        for app in (installed or self._installed()).values():
            info = app.manifest.links
            if not info or not info.items or port not in self._ports(app):
                continue
            for template in info.items:
                m = path_pattern(template).match(where)
                if m:
                    return {"app": app.id, "id": m.group(1)}
        return None

    def _clean(self, source_app: str, item_id: str, item: dict, installed: dict) -> dict:
        targets, seen = [], set()
        for t in (item.get("targets") or [])[:TARGETS_MAX]:
            target = None
            if t.get("app") and t.get("id"):
                target = {"app": str(t["app"]), "id": str(t["id"])}
            elif t.get("url"):
                target = self.resolve(str(t["url"]), installed)
            if not target or not ITEM_ID.match(target["id"]):
                continue
            if target["app"] == source_app and target["id"] == item_id:
                continue
            key = _key(target["app"], target["id"])
            if key in seen:
                continue
            seen.add(key)
            target["label"] = str(t.get("label") or "")[:80]
            targets.append(target)
        visible = item.get("visible_to")
        return {
            "app": source_app,
            "id": item_id,
            "title": str(item.get("title") or "")[:200],
            "kind": str(item.get("kind") or "item")[:30],
            "open": str(item.get("open") or "/")[:300],
            "visible_to": None if visible is None else sorted({str(v) for v in visible})[:500],
            "targets": targets,
            "at": time.time(),
        }

    def report(self, source_app: str, item_id: str, item: dict) -> dict:
        """Replace what one item links to. No targets forgets the item."""
        record = self._clean(source_app, item_id, item, self._installed())

        def change(data: dict) -> None:
            sources = data.setdefault("from", {})
            if record["targets"]:
                sources[_key(source_app, item_id)] = record
            else:
                sources.pop(_key(source_app, item_id), None)

        self.store.update(FILE, change)
        return {"targets": record["targets"]}

    def remove(self, source_app: str, item_id: str) -> None:
        self.store.update(
            FILE, lambda d: d.setdefault("from", {}).pop(_key(source_app, item_id), None)
        )

    def report_all(self, source_app: str, items: list[dict]) -> int:
        """Replace every link the app holds (an app sends them all at start, so links made
        while the hub was away, or before this existed, still show)."""
        installed = self._installed()
        records = [
            self._clean(source_app, str(i.get("id")), i, installed)
            for i in items
            if ITEM_ID.match(str(i.get("id") or ""))
        ]

        def change(data: dict) -> None:
            sources = data.setdefault("from", {})
            for key in [k for k, v in sources.items() if v.get("app") == source_app]:
                del sources[key]
            for r in records:
                if r["targets"]:
                    sources[_key(source_app, r["id"])] = r

        self.store.update(FILE, change)
        return sum(1 for r in records if r["targets"])

    def _sources(self) -> list[dict]:
        return list((self.store.read(FILE).get("from") or {}).values())

    @staticmethod
    def _sees(record: dict, person: str | None) -> bool:
        visible = record.get("visible_to")
        if visible is None:
            return True
        if EVERYONE in visible:
            return True
        return bool(person) and person.lower() in {v.lower() for v in visible}

    def to(self, app_id: str, item_id: str, person: str | None) -> list[dict]:
        """What links to one item, as ``person`` may see it: installed apps only."""
        installed = self._installed()
        out = []
        for record in self._sources():
            source = installed.get(record.get("app"))
            if source is None or not self._sees(record, person):
                continue
            for t in record.get("targets") or []:
                if t.get("app") == app_id and t.get("id") == item_id:
                    out.append(
                        {
                            "app": source.id,
                            "app_name": source.manifest.name,
                            "id": record["id"],
                            "title": record.get("title") or record["id"],
                            "kind": record.get("kind") or "item",
                            "open": record.get("open") or "/",
                            "label": t.get("label") or "",
                        }
                    )
                    break
        out.sort(key=lambda r: (r["app_name"].casefold(), r["title"].casefold()))
        return out

    def targets_of(self, app_id: str, item_ids: list[str]) -> list[dict]:
        """What these items of one app link to, each target once."""
        wanted = {_key(app_id, i) for i in item_ids}
        seen, out = set(), []
        for key, record in (self.store.read(FILE).get("from") or {}).items():
            if key not in wanted:
                continue
            for t in record.get("targets") or []:
                k = _key(t["app"], t["id"])
                if k not in seen:
                    seen.add(k)
                    out.append({"app": t["app"], "id": t["id"]})
        return out

    def changed(self, app_id: str, item_id: str, by: str | None = None) -> list[str]:
        """Tell each app whose items link to this one that it changed. Returns those apps."""
        linking: dict[str, list[str]] = {}
        for record in self._sources():
            if any(
                t.get("app") == app_id and t.get("id") == item_id
                for t in record.get("targets") or []
            ):
                linking.setdefault(record["app"], []).append(record["id"])
        installed = self._installed()
        told = []
        for source_app, ids in linking.items():
            app = installed.get(source_app)
            info = app.manifest.links if app else None
            name = app.manifest.identity_env if app else None
            secret = app.env.get(name) if app and name else None
            if not info or not info.changed or not secret:
                continue
            told.append(source_app)
            self._spawn(self._tell(app, secret, info.changed, app_id, item_id, ids, by))
        return told

    async def _tell(
        self,
        app,
        secret: str,
        path: str,
        target_app: str,
        target_id: str,
        ids: list[str],
        by: str | None,
    ) -> None:
        if self.http is None:
            return
        token = event_token(
            secret,
            app.id,
            "link-changed",
            "",
            by or "hub",
            target_app=target_app,
            target_id=target_id,
            items=ids[:200],
        )
        try:
            await self.http.post(
                f"http://{app.id}:{app.manifest.port}{path}", json={"token": token}, timeout=10
            )
        except httpx.HTTPError as exc:
            log.warning("Couldn't tell %s a linked item changed: %s", app.id, exc)

    async def _as_person(self, app, by: dict, path: str, body: dict) -> dict | None:
        if self.http is None:
            return None
        role = (by.get("app_roles") or {}).get(app.id, by.get("role") or "member")
        try:
            token = self.apps.access(app.id, by["id"], by["username"], role)
            resp = await self.http.post(
                f"http://{app.id}:{app.manifest.port}{path}",
                json=body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=10,
            )
            if not resp.is_success:
                return None
            answer = resp.json()
            return answer if isinstance(answer, dict) else None
        except (httpx.HTTPError, ValueError, AppError) as exc:
            log.warning("Couldn't ask %s about linked items: %s", app.id, exc)
            return None

    def _grouped(self, targets: list[dict]) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for t in targets:
            out.setdefault(t["app"], []).append(t["id"])
        return out

    async def share_check(
        self, source_app: str, item_ids: list[str], by: dict, person: str
    ) -> list[dict]:
        """The items these link to that ``person`` can't see yet and ``by`` may share, asked
        of each target app as ``by``."""
        installed = self._installed()
        found = []
        groups = self._grouped(self.targets_of(source_app, item_ids))
        for app_id, ids in groups.items():
            app = installed.get(app_id)
            info = app.manifest.links if app else None
            if not info or not info.share:
                continue
            answer = await self._as_person(
                app, by, f"{info.share}/can-see", {"ids": ids[:TARGETS_MAX], "person": person}
            )
            for item in (answer or {}).get("items") or []:
                if item.get("can_share") and not item.get("person_sees"):
                    found.append(
                        {
                            "app": app.id,
                            "app_name": app.manifest.name,
                            "id": str(item.get("id")),
                            "title": str(item.get("title") or item.get("id"))[:200],
                            "kind": str(item.get("kind") or "item")[:30],
                        }
                    )
        found.sort(key=lambda r: (r["app_name"].casefold(), r["title"].casefold()))
        return found

    async def share(
        self,
        source_app: str,
        item_ids: list[str],
        by: dict,
        person: str,
        role: str,
        chosen: list[dict],
    ) -> dict:
        """Share the chosen linked items with ``person`` as ``by``, in each target's app. Only
        items that these items really link to are shared."""
        linked = {_key(t["app"], t["id"]) for t in self.targets_of(source_app, item_ids)}
        groups = self._grouped(
            [c for c in chosen if _key(c.get("app", ""), c.get("id", "")) in linked]
        )
        installed = self._installed()
        shared, failed = 0, []
        for app_id, ids in groups.items():
            app = installed.get(app_id)
            info = app.manifest.links if app else None
            if not info or not info.share:
                failed.append(app_id)
                continue
            answer = await self._as_person(
                app, by, f"{info.share}/share", {"ids": ids, "person": person, "role": role}
            )
            if answer is None:
                failed.append(app_id)
            else:
                shared += int(answer.get("shared") or 0)
        return {"shared": shared, "failed": failed}

    def _spawn(self, coro) -> None:
        try:
            task = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            return
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
