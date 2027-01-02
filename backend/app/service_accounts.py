"""Service accounts: named accounts for bots, agents and scripts, managed in one place.

A service account has one key (``amy_...``) and a list of apps it may use. The hub stores
only the key's SHA-256 hash and pushes the account to each app that takes service accounts
(manifest ``service_accounts``): ``PUT <app><path>/<account id>`` with its name, the key hash
and optional grants for that app (Tasks: ``{"projects": ["AMY"], "role": "editor"}``). The app
then accepts the key and credits what the account does to its name. What exactly it may
touch inside an app (which projects, which documents) stays the app's business.

**Scopes** (AMY-116): each app lists what an account can be given (manifest ``scopes``, like
``tasks:read``), and the account's grants for the app hold the chosen ones
(``{"scopes": [...]}``). The app refuses everything else, naming the scope it would need.

**The hub itself** is one of the "apps" an account can have (id ``hub``), with scopes of its own
(app.scopes): status, logs (anything like a key blanked out), history, the catalog, settings,
and managing apps. People, keys, backups and service accounts are never among them.

**Presets** (AMY-156): a grant can name ``"preset": "read" | "write" | "admin"`` instead of a
hand-picked list. The hub works out its scopes from what the app declares, and again after
every app update, so an Admin account gets scopes a newer version adds. Grants without a preset
keep exactly the scopes they list. Every change to an account goes in the audit log.

**Requests** (off by default, Settings): a bot can ask for an account itself. It makes its
own key, sends it once with the name and apps it wants, and polls ``GET
/api/service-accounts/me`` with that key as its bearer token. The hub keeps only the hash, so
the key never appears on the admin page and there is nothing to collect: once an admin
approves, the key it already has starts working.
"""

import asyncio
import hashlib
import logging
import re
import secrets
import time
import uuid

import httpx

from app.apps import AppManager
from app.scopes import PRESETS, hub_declared, preset_scopes
from app.store import InstalledApp, Store

log = logging.getLogger(__name__)

FILE = "service-accounts.json"
KEY_PREFIX = "amy_"
MIN_KEY = len(KEY_PREFIX) + 32
KEY = re.compile(r"^amy_[A-Za-z0-9_-]+$")
NAME = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")
RESERVED = {"me", "you", "everyone", "all", "admin", "hub", "api", "amy"}
MAX_PENDING = 20
REQUEST_DAYS = 14
MAX_REQUESTS = 5
REQUEST_WINDOW = 600
ROLE_APPS = ("tasks", "docs")
AI_OLD = {
    False: ["status:read", "models:read", "providers:read", "connectors:read"],
    True: ["status:read", "models:read", "providers:read", "connectors:read", "chats:read",
           "memory:read"],
}  # fmt: skip


HUB = "hub"
HUB_VIEW = {
    "id": HUB,
    "name": "Admin Dashboard",
    "port": None,
    "installed": True,
    "supported": True,
}


class ServiceAccountError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _granted(app_id: str, grants: dict | None) -> list[str]:
    """The scopes an account has in an app: only what its grant lists (AMY-129)."""
    if app_id == HUB:
        from app.scopes import hub_scopes

        return hub_scopes(grants)
    return list((grants or {}).get("scopes") or [])


def least_privilege(app_id: str, grants: dict, app: InstalledApp | None) -> list[str] | None:
    """Scopes for a grant that names none (AMY-129): a viewer reads, an editor reads and
    writes, and admin scopes are never included. None if the app's scopes aren't known."""
    if app_id == HUB:
        from app.scopes import OLD_HUB

        return list(OLD_HUB)
    if app is None or not app.manifest.scopes:
        return None
    scopes = app.manifest.scopes
    if grants.get("role") == "editor":
        return [s.id for s in scopes if not s.manages]
    return [s.id for s in scopes if not s.write]


def older_scopes(app_id: str, grants: dict, app: InstalledApp | None) -> tuple[list, list] | None:
    """For a grant from before scopes: (the scopes it gets, the admin scopes it could use
    before but no longer gets). It keeps what it could do, minus admin rights (AMY-129).
    None if the app's scopes aren't known yet (it's migrated once the app is installed)."""
    from app.scopes import OLD_HUB

    if app_id == HUB:
        return list(OLD_HUB), []
    if app is None or not app.manifest.scopes:
        return None
    ids = [s.id for s in app.manifest.scopes]
    admin = [s.id for s in app.manifest.scopes if s.manages]
    if app_id == "ai-platform":
        before = AI_OLD[bool(grants.get("chats"))]
    elif app_id in ROLE_APPS and grants.get("role") == "editor":
        before = ids
    else:
        before = [s.id for s in app.manifest.scopes if not s.write]
    given = [s for s in before if s in ids and s not in admin]
    return given, [s for s in before if s in admin]


def declared(app_id: str, app: InstalledApp | None) -> list[tuple[str, bool, bool]] | None:
    """An app's scopes as ``(id, write, admin)``, or None if it declares none."""
    if app_id == HUB:
        return hub_declared()
    if app is None or not app.manifest.scopes:
        return None
    return [(s.id, s.write, s.manages) for s in app.manifest.scopes]


def grant_items(app_id: str, app: InstalledApp | None) -> dict | None:
    """What a grant can name by key in this app (older Tasks manifests: projects)."""
    if app is not None and app.manifest.grant_items is not None:
        return app.manifest.grant_items.model_dump()
    return {"key": "projects", "label": "Projects"} if app_id == "tasks" else None


def key_hash(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


class ServiceAccounts:
    def __init__(self, store: Store, apps: AppManager, people=None, audit=None):
        self.store = store
        self.apps = apps
        self.people = people
        self.audit = audit
        self._recent: dict[str, list[float]] = {}
        apps.started_hooks.append(self.sync_app)

    def _data(self) -> dict:
        data = self.store.read(FILE)
        data.setdefault("accounts", {})
        data.setdefault("requests", {})
        return data

    def _note(self, by: str, account: dict, kind: str, detail: str) -> None:
        if self.audit is not None:
            self.audit.record(by, f"service:{account['id']}", account["name"], kind, detail)

    def history(self, account_id: str, limit: int = 50) -> list[dict]:
        self._account(account_id)
        return self.audit.events(f"service:{account_id}", limit) if self.audit else []

    def _app_name(self, app_id: str) -> str:
        if app_id == HUB:
            return HUB_VIEW["name"]
        app = self.store.get_app(app_id)
        return app.manifest.name if app else app_id

    def grant_text(self, app_id: str, grants: dict | None) -> str:
        """One app's grant in words, for the audit log: "Tasks: Admin" or the scopes."""
        g = grants or {}
        what = PRESETS.get(g.get("preset") or "") or ", ".join(g.get("scopes") or []) or "nothing"
        named = [v for k, v in g.items() if isinstance(v, list) and k != "scopes" and v]
        items = f"; {', '.join(named[0])} ({g.get('role') or 'viewer'})" if named else ""
        return f"{self._app_name(app_id)}: {what}{items}"

    def _changes(self, before: dict, after: dict) -> list[str]:
        out = []
        for app_id in sorted({*before, *after}):
            if app_id not in after:
                out.append(f"Removed {self._app_name(app_id)}")
            elif app_id not in before:
                out.append(f"Added {self.grant_text(app_id, after[app_id])}")
            elif before[app_id] != after[app_id]:
                old = self.grant_text(app_id, before[app_id]).split(": ", 1)[1]
                out.append(f"{self.grant_text(app_id, after[app_id])} (was {old})")
        return out

    def requests_enabled(self) -> bool:
        return bool(self.store.settings().get("service_account_requests"))

    def set_requests_enabled(self, enabled: bool) -> None:
        self.store.update_settings(service_account_requests=enabled or None)

    def supported_apps(self) -> dict[str, InstalledApp]:
        return {i: a for i, a in self.store.apps().items() if a.manifest.service_accounts}

    def _app_view(self, app_ids) -> list[dict]:
        installed = self.store.apps()
        out = []
        for app_id in app_ids:
            if app_id == HUB:
                from app.scopes import SCOPES

                out.append(HUB_VIEW | {"scopes": SCOPES.manifest()})
                continue
            app = installed.get(app_id)
            out.append(
                {
                    "id": app_id,
                    "name": app.manifest.name if app else app_id,
                    "port": app.host_port if app else None,
                    "installed": app is not None,
                    "supported": bool(app and app.manifest.service_accounts),
                    "scopes": [s.model_dump() | {"admin": s.manages} for s in app.manifest.scopes]
                    if app
                    else [],
                    "items": grant_items(app_id, app),
                }
            )
        return out

    def _public_account(self, a: dict) -> dict:
        out = {k: v for k, v in a.items() if k != "key_hash"}
        out["apps"] = [
            v | {"grants": a["apps"].get(v["id"]) or {}, "sync": a.get("sync", {}).get(v["id"])}
            for v in self._app_view(a["apps"])
        ]
        return out

    def _public_request(self, r: dict) -> dict:
        out = {k: v for k, v in r.items() if k != "key_hash"}
        out["apps"] = [
            v | {"grants": r["apps"].get(v["id"]) or {}} for v in self._app_view(r["apps"])
        ]
        return out

    def list(self) -> dict:
        data = self._data()
        now = time.time()
        accounts = sorted(data["accounts"].values(), key=lambda a: a["name"].lower())
        requests = sorted(
            (
                r
                for r in data["requests"].values()
                if r["status"] == "pending" or now - (r.get("decided_at") or 0) < 7 * 86400
            ),
            key=lambda r: -r["created_at"],
        )
        return {
            "accounts": [self._public_account(a) for a in accounts],
            "requests": [self._public_request(r) for r in requests],
            "apps": self._app_view([HUB, *self.supported_apps()]),
            "requests_enabled": self.requests_enabled(),
            "scope_changes": self.scope_changes(),
        }

    def _account(self, account_id: str) -> dict:
        a = self._data()["accounts"].get(account_id)
        if a is None:
            raise ServiceAccountError("No such service account.", 404)
        return a

    def _check_name(self, name: str, data: dict, ignore_request: str | None = None) -> str:
        name = (name or "").strip().lstrip("@")
        if not NAME.match(name) or name.lower() in RESERVED:
            raise ServiceAccountError(
                "Name it with 2 to 32 letters, digits, dots, dashes or underscores "
                "(not a reserved word such as me, admin or amy)."
            )
        lower = name.lower()
        if any(a["name"].lower() == lower for a in data["accounts"].values()):
            raise ServiceAccountError(f"There is already a service account called {name}.", 409)
        if any(
            r["name"].lower() == lower and r["status"] == "pending" and r["id"] != ignore_request
            for r in data["requests"].values()
        ):
            raise ServiceAccountError(f"{name} has already been requested.", 409)
        users = self.store.read("users.json").values()
        if any(u["username"].lower() == lower for u in users):
            raise ServiceAccountError(f"{name} is a person's account here; pick another name.", 409)
        return name

    def _check_apps(self, apps: dict[str, dict]) -> dict[str, dict]:
        supported = self.supported_apps()
        unknown = [a for a in apps if a not in supported and a != HUB]
        if unknown:
            raise ServiceAccountError(
                "These apps don't take service accounts (or aren't installed): "
                + ", ".join(unknown)
            )
        out = {}
        for a, g in apps.items():
            g = dict(g or {})
            if g.get("preset") is not None:
                if g["preset"] not in PRESETS:
                    raise ServiceAccountError(f"A preset is one of {', '.join(PRESETS)}.")
                found = declared(a, supported.get(a))
                if found is None:
                    raise ServiceAccountError(
                        f"This version of {a} has no scopes, so a preset means nothing there: "
                        "update it first."
                    )
                g["scopes"] = preset_scopes(g["preset"], found)
            elif "scopes" in g:
                g.pop("preset", None)
                if not isinstance(g["scopes"], list) or len(g["scopes"]) > 100:
                    raise ServiceAccountError('Scopes are a list, like ["tasks:read"].')
                g["scopes"] = sorted({str(s)[:60] for s in g["scopes"]})
            else:
                given = least_privilege(a, g, supported.get(a))
                if given is None:
                    raise ServiceAccountError(
                        f"This version of {a} has no scopes, so an account may do nothing there: "
                        "update it first."
                    )
                g["scopes"] = sorted(given)
            out[a] = g
        return out

    @staticmethod
    def _key_in_use(data: dict, h: str) -> bool:
        return any(a["key_hash"] == h for a in data["accounts"].values()) or any(
            r["key_hash"] == h and r["status"] != "denied" for r in data["requests"].values()
        )

    async def create(
        self, name: str, description: str, apps: dict[str, dict], by: str
    ) -> tuple[str, dict]:
        """A new account. Returns (its key, shown once; the account)."""
        key = new_key()
        account = self._add_account(name, description, apps, key_hash(key), by, "admin")
        apps_text = "; ".join(self.grant_text(a, g) for a, g in account["apps"].items())
        self._note(by, account, "added", f"Made with {apps_text or 'no apps'}")
        await self.sync(account["id"])
        return key, self._public_account(self._account(account["id"]))

    def _add_account(
        self,
        name: str,
        description: str,
        apps: dict,
        h: str,
        by: str,
        source: str,
        request_id: str | None = None,
    ) -> dict:
        apps = self._check_apps(apps)
        result: dict = {}

        def apply(data: dict) -> None:
            data.setdefault("accounts", {})
            data.setdefault("requests", {})
            clean = self._check_name(name, data, ignore_request=request_id)
            account_id = uuid.uuid4().hex[:12]
            result["account"] = data["accounts"][account_id] = {
                "id": account_id,
                "name": clean,
                "description": (description or "").strip()[:300],
                "apps": apps,
                "key_hash": h,
                "created_by": by,
                "created_at": time.time(),
                "source": source,
                "sync": {},
            }

        self.store.update(FILE, apply)
        return result["account"]

    async def update(
        self,
        account_id: str,
        description: str | None,
        apps: dict[str, dict] | None,
        by: str = "API key",
    ) -> dict:
        before = self._account(account_id)
        removed: list[str] = []
        if apps is not None:
            apps = self._check_apps(apps)
            removed = [a for a in before["apps"] if a not in apps]

        def apply(data: dict) -> None:
            a = data["accounts"][account_id]
            if description is not None:
                a["description"] = description.strip()[:300]
            if apps is not None:
                a["apps"] = apps
                for gone in removed:
                    a.get("sync", {}).pop(gone, None)

        self.store.update(FILE, apply)
        if apps is not None:
            for line in self._changes(before["apps"], apps):
                self._note(by, before, "scopes", line)
        for app_id in removed:
            await self._remove_from(app_id, account_id)
        await self.sync(account_id)
        return self._public_account(self._account(account_id))

    async def rotate(self, account_id: str, by: str = "API key") -> str:
        """A new key for the account; the old one stops working once each app has the new one."""
        self._note(by, self._account(account_id), "key", "New key; the old one stopped working")
        key = new_key()

        def apply(data: dict) -> None:
            data["accounts"][account_id]["key_hash"] = key_hash(key)

        self.store.update(FILE, apply)
        await self.sync(account_id)
        return key

    async def delete(self, account_id: str, by: str = "API key") -> None:
        account = self._account(account_id)
        self._note(by, account, "removed", "Revoked")
        for app_id in account["apps"]:
            await self._remove_from(app_id, account_id)
        self.store.update(FILE, lambda d: d.get("accounts", {}).pop(account_id, None))

    def request(
        self, name: str, description: str, apps: dict[str, dict], key: str, client: str
    ) -> dict:
        if not self.requests_enabled():
            raise ServiceAccountError(
                "This hub doesn't take service account requests. An admin can turn them on in "
                "Settings, or create the account for you.",
                403,
            )
        now = time.time()
        recent = [t for t in self._recent.get(client, []) if now - t < REQUEST_WINDOW]
        if len(recent) >= MAX_REQUESTS:
            raise ServiceAccountError("Too many requests; try again in a few minutes.", 429)
        self._recent[client] = [*recent, now]
        if not KEY.match(key or "") or len(key) < MIN_KEY:
            raise ServiceAccountError(
                f"Make the key yourself: '{KEY_PREFIX}' then at least 32 random URL-safe "
                "characters (e.g. secrets.token_urlsafe(32)). Keep it: the hub only stores "
                "its hash."
            )
        apps = self._check_apps(apps)
        h = key_hash(key)
        result: dict = {}

        def apply(data: dict) -> None:
            data.setdefault("accounts", {})
            data.setdefault("requests", {})
            for rid in [
                rid
                for rid, r in data["requests"].items()
                if r["status"] == "pending" and now - r["created_at"] > REQUEST_DAYS * 86400
            ]:
                data["requests"][rid].update(status="expired", decided_at=now)
            if sum(r["status"] == "pending" for r in data["requests"].values()) >= MAX_PENDING:
                raise ServiceAccountError("Too many requests are waiting for an admin.", 429)
            if self._key_in_use(data, h):
                raise ServiceAccountError("That key is already in use; make a new one.", 409)
            clean = self._check_name(name, data)
            rid = uuid.uuid4().hex[:12]
            result["r"] = data["requests"][rid] = {
                "id": rid,
                "name": clean,
                "description": (description or "").strip()[:300],
                "apps": apps,
                "key_hash": h,
                "client": client,
                "created_at": now,
                "status": "pending",
                "decided_by": None,
                "decided_at": None,
                "account_id": None,
            }

        self.store.update(FILE, apply)
        return self._public_request(result["r"])

    def _pending(self, request_id: str) -> dict:
        r = self._data()["requests"].get(request_id)
        if r is None:
            raise ServiceAccountError("No such request.", 404)
        if r["status"] != "pending":
            raise ServiceAccountError(f"That request was already {r['status']}.", 409)
        return r

    async def approve(self, request_id: str, by: str, apps: dict[str, dict] | None = None) -> dict:
        """Create the account the request asked for (with ``apps`` instead, if given)."""
        r = self._pending(request_id)
        account = self._add_account(
            r["name"],
            r["description"],
            r["apps"] if apps is None else apps,
            r["key_hash"],
            by,
            "request",
            request_id=request_id,
        )

        def apply(data: dict) -> None:
            data["requests"][request_id].update(
                status="approved", decided_by=by, decided_at=time.time(), account_id=account["id"]
            )

        self.store.update(FILE, apply)
        apps_text = "; ".join(self.grant_text(a, g) for a, g in account["apps"].items())
        self._note(by, account, "added", f"Request approved with {apps_text or 'no apps'}")
        await self.sync(account["id"])
        return self._public_account(self._account(account["id"]))

    def deny(self, request_id: str, by: str) -> dict:
        self._pending(request_id)

        def apply(data: dict) -> None:
            data["requests"][request_id].update(
                status="denied", decided_by=by, decided_at=time.time()
            )

        data = self.store.update(FILE, apply)
        return self._public_request(data["requests"][request_id])

    def hub_account(self, key: str) -> dict | None:
        """The account behind ``key`` if it was given the hub, else None."""
        if not key.startswith(KEY_PREFIX):
            return None
        h = key_hash(key)
        for a in self._data()["accounts"].values():
            if secrets.compare_digest(a["key_hash"], h):
                return a if HUB in a["apps"] else None
        return None

    def me(self, key: str) -> dict | None:
        """What a key is: an account (with its apps), a request (and its status), or None."""
        if not key.startswith(KEY_PREFIX):
            return None
        h = key_hash(key)
        data = self._data()
        account = next((a for a in data["accounts"].values() if a["key_hash"] == h), None)
        if account:
            view = self._public_account(account)
            return {
                "status": "active",
                "name": view["name"],
                "description": view["description"],
                "apps": [
                    {k: v for k, v in a.items() if k in ("id", "name", "port", "grants", "sync")}
                    | {"scopes": _granted(a["id"], a["grants"])}
                    for a in view["apps"]
                ],
            }
        mine = [r for r in data["requests"].values() if r["key_hash"] == h]
        if not mine:
            return None
        r = max(mine, key=lambda x: x["created_at"])
        if r["status"] == "approved":
            return None
        return {"status": r["status"], "name": r["name"], "requested_at": r["created_at"]}

    def _target(self, app_id: str) -> tuple[InstalledApp, str, str] | None:
        app = self.store.get_app(app_id)
        if app is None or not app.manifest.service_accounts:
            return None
        key_env = app.manifest.own_key_env()
        key = app.env.get(key_env, "") if key_env else ""
        base = f"http://{app.id}:{app.manifest.port}{app.manifest.service_accounts}"
        return app, base, key

    async def _push(self, app_id: str, account: dict) -> dict:
        if app_id == HUB:
            from app.scopes import SCOPES

            wanted = (account["apps"].get(HUB) or {}).get("scopes")
            unknown = SCOPES.known(wanted)[1] if wanted is not None else []
            granted = ", ".join(_granted(HUB, account["apps"].get(HUB))) or "nothing"
            notes = [f"The Admin Dashboard has no scope {s}" for s in unknown] + [
                f"Admin Dashboard: {granted}."
            ]
            return {"ok": True, "error": None, "at": time.time(), "notes": notes}
        target = self._target(app_id)
        if target is None:
            why = "Not installed, or doesn't take service accounts"
            return {"ok": False, "error": why, "at": time.time()}
        _, base, key = target
        body = {
            "name": account["name"],
            "key_hash": account["key_hash"],
            "grants": {
                k: v for k, v in (account["apps"].get(app_id) or {}).items() if k != "preset"
            },
            "sponsor": self.sponsor(account),
        }
        try:
            resp = await self.apps.http.put(
                f"{base}/{account['id']}",
                json=body,
                headers={"Authorization": f"Bearer {key}"},
                timeout=20,
            )
        except httpx.HTTPError as exc:
            return {"ok": False, "error": f"Couldn't reach the app: {exc}", "at": time.time()}
        if resp.status_code >= 400:
            detail = resp.text[:200]
            try:
                detail = resp.json().get("detail", detail)
            except ValueError:
                pass
            return {"ok": False, "error": f"{resp.status_code}: {detail}", "at": time.time()}
        info = {}
        try:
            info = resp.json()
        except ValueError:
            pass
        return {"ok": True, "error": None, "at": time.time(), "notes": info.get("notes") or []}

    def rename_sponsor(self, old: str, new: str) -> None:
        """An admin was renamed (AMY-274): the service accounts they made keep them as sponsor,
        and the apps hear the new name with the next push."""
        moved = []

        def apply(d: dict) -> None:
            for account in (d.get("accounts") or {}).values():
                if (account.get("created_by") or "").lower() == old.lower():
                    account["created_by"] = new
                    moved.append(account["id"])

        self.store.update(FILE, apply)
        for account_id in moved:
            self.apps._spawn(self.sync(account_id))

    def sponsor(self, account: dict) -> str | None:
        """The person the account works for (AMY-183): the admin who made or approved it,
        if that was a person (not the API key)."""
        by = account.get("created_by") or ""
        found = self.people.find(by) if self.people is not None and by else None
        return found["username"] if found else None

    async def _remove_from(self, app_id: str, account_id: str) -> None:
        if app_id == HUB:
            return
        target = self._target(app_id)
        if target is None:
            return
        _, base, key = target
        try:
            await self.apps.http.delete(
                f"{base}/{account_id}", headers={"Authorization": f"Bearer {key}"}, timeout=20
            )
        except httpx.HTTPError as exc:
            log.warning("Couldn't remove service account %s from %s: %s", account_id, app_id, exc)

    def scope_older_grants(self) -> "list[dict]":
        """Once: give every grant from before scopes real ones (AMY-129), least privilege:
        what it could do before, minus admin scopes. Each change goes in the hub's history
        and in the notice on Service accounts. Returns the changes."""
        installed = self.store.apps()
        changes: list[dict] = []

        def apply(data: dict) -> None:
            for a in data.get("accounts", {}).values():
                for app_id, grants in a["apps"].items():
                    if grants is None or "scopes" in grants:
                        continue
                    found = older_scopes(app_id, grants, installed.get(app_id))
                    if found is None:
                        continue
                    given, withheld = found
                    grants["scopes"] = sorted(given)
                    app = installed.get(app_id)
                    changes.append({
                        "at": time.time(), "account": a["id"], "name": a["name"], "app": app_id,
                        "app_name": HUB_VIEW["name"] if app_id == HUB
                        else (app.manifest.name if app else app_id),
                        "given": sorted(given), "withheld": withheld,
                    })  # fmt: skip
            if changes:
                data.setdefault("scope_changes", []).extend(changes)

        self.store.update(FILE, apply)
        for c in changes:
            lost = f"; no longer: {', '.join(c['withheld'])}" if c["withheld"] else ""
            self.apps.record(
                HUB,
                "service account scopes",
                f"{c['name']} in {c['app_name']} was given real scopes (AMY-129): "
                f"{', '.join(c['given']) or 'nothing'}{lost}",
            )
        return changes

    def refresh_presets(self) -> "list[dict]":
        """Work out preset grants again from what each app declares now (AMY-156), so an Admin
        account gets the scopes a newer app version adds. Each change goes in the audit log."""
        installed = self.store.apps()
        changes: list[dict] = []

        def apply(data: dict) -> None:
            for a in data.get("accounts", {}).values():
                for app_id, g in a["apps"].items():
                    if not g or g.get("preset") not in PRESETS:
                        continue
                    found = declared(app_id, installed.get(app_id))
                    if found is None:
                        continue
                    new, old = preset_scopes(g["preset"], found), g.get("scopes") or []
                    if new != old:
                        g["scopes"] = new
                        changes.append({"account": a, "app": app_id, "preset": g["preset"],
                                        "added": sorted(set(new) - set(old)),
                                        "gone": sorted(set(old) - set(new))})  # fmt: skip

        self.store.update(FILE, apply)
        for c in changes:
            parts = [f"now also {', '.join(c['added'])}"] if c["added"] else []
            parts += [f"no longer {', '.join(c['gone'])}"] if c["gone"] else []
            self._note(
                "app update", c["account"], "scopes",
                f"{self._app_name(c['app'])} ({PRESETS[c['preset']]}): {'; '.join(parts)}",
            )  # fmt: skip
        return changes

    def scope_changes(self) -> "list[dict]":
        """Grants given real scopes (AMY-129) that the admin hasn't dismissed yet."""
        data = self._data()
        seen = data.get("scope_changes_seen") or 0
        return [c for c in data.get("scope_changes", []) if c["at"] > seen]

    def dismiss_scope_changes(self) -> None:
        def apply(data: dict) -> None:
            data["scope_changes_seen"] = time.time()

        self.store.update(FILE, apply)

    async def sync(self, account_id: str, only: str | None = None) -> dict:
        """Push the account to its apps (or just ``only``) and record how that went."""
        self.scope_older_grants()
        self.refresh_presets()
        account = self._account(account_id)
        results = {}
        for app_id in account["apps"]:
            if only is None or app_id == only:
                results[app_id] = await self._push(app_id, account)

        def apply(data: dict) -> None:
            a = data["accounts"].get(account_id)
            if a is not None:
                a.setdefault("sync", {}).update(results)

        self.store.update(FILE, apply)
        return results

    async def sync_app(self, app: InstalledApp) -> None:
        """After an app starts: push every account that may use it."""
        if not app.manifest.service_accounts:
            return
        for attempt in range(self.apps.CONNECT_TRIES):
            if attempt:
                await asyncio.sleep(self.apps.CONNECT_WAIT)
            ok = True
            for account in list(self._data()["accounts"].values()):
                if app.id in account["apps"]:
                    result = await self.sync(account["id"], only=app.id)
                    ok = ok and all(r["ok"] for r in result.values())
            if ok:
                return

    async def sync_all(self) -> None:
        for account_id in list(self._data()["accounts"]):
            await self.sync(account_id)
