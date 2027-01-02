"""Home's side of accounts (ADR-0017).

Home is where people sign in, sign up and open their apps; the hub keeps the accounts. Home
calls the routes under /api/home over the suite network with its own key (the key of the
installed app whose manifest has ``home``), and nothing else can call them.

Signup is the admin's choice (``signup`` in the settings):
- ``off``: only admins add people;
- ``invite`` (the default): an admin makes a link that works once, expires, and names the
  role;
- ``open``: anyone who can reach Home signs up as a member.

Invite codes are shown once and stored hashed.
"""

import hashlib
import hmac
import secrets
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.apps import AppError
from app.auth import MIN_PASSWORD, ROLES, Accounts, User, require_admin, verify_password
from app.auth_routes import known_apps
from app.docker import DockerError
from app.identity import read_app_call
from app.mail import invite_link
from app.store import Store

MODES = ("off", "invite", "open")
INVITE_DAYS = 7
SIGNUPS_PER_WINDOW = 5

_bearer = HTTPBearer(auto_error=False)


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


class Signup:
    def __init__(self, store: Store):
        self.store = store

    def mode(self) -> str:
        mode = self.store.settings().get("signup")
        return mode if mode in MODES else "invite"

    def set_mode(self, mode: str) -> str:
        if mode not in MODES:
            raise ValueError(f"Signup is one of {', '.join(MODES)}.")
        self.store.update_settings(signup=mode)
        return mode

    def invites(self) -> list[dict]:
        now = time.time()
        out = [
            {k: v for k, v in i.items() if k != "hash"}
            | {
                "status": "used"
                if i.get("used_by")
                else "expired"
                if i["expires_at"] < now
                else "open"
            }  # fmt: skip
            for i in self.store.read("invites.json").values()
        ]
        return sorted(out, key=lambda i: -i["created_at"])

    def create_invite(
        self, role: str, days: int, by: str, note: str = "", app_roles: dict | None = None
    ) -> tuple[dict, str]:
        if role not in ROLES:
            raise ValueError("Unknown role")
        overrides = Accounts.clean_app_roles(app_roles, role)
        code = secrets.token_urlsafe(18)
        now = time.time()
        invite = {"id": uuid.uuid4().hex[:12], "hash": _hash(code), "role": role,
                  "app_roles": overrides, "note": note.strip()[:100], "created_by": by,
                  "created_at": now,
                  "expires_at": now + max(1, min(days, 30)) * 86400, "used_by": None,
                  "used_at": None}  # fmt: skip
        self.store.update("invites.json", lambda d: d.__setitem__(invite["id"], invite))
        return {k: v for k, v in invite.items() if k != "hash"} | {"status": "open"}, code

    def delete_invite(self, invite_id: str) -> None:
        def apply(d: dict) -> None:
            if d.pop(invite_id, None) is None:
                raise KeyError(invite_id)

        self.store.update("invites.json", apply)

    def find_invite(self, code: str) -> dict | None:
        """An invite that can still be used."""
        want = _hash(code)
        for i in self.store.read("invites.json").values():
            if hmac.compare_digest(i["hash"], want):
                if i.get("used_by") or i["expires_at"] < time.time():
                    return None
                return i
        return None

    def use_invite(self, invite_id: str, username: str) -> None:
        def apply(d: dict) -> None:
            i = d.get(invite_id)
            if i is None or i.get("used_by"):
                raise ValueError("That invite link was just used. Ask for a new one.")
            i["used_by"], i["used_at"] = username, time.time()

        self.store.update("invites.json", apply)


def home_app(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> None:
    """Only the installed Home app, with its own key."""
    if credentials is None or not request.app.state.apps.is_home_key(credentials.credentials):
        raise HTTPException(401, "Only the Home app can call this.")


def acting_app(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> str:
    """Only an installed app whose manifest has ``acts_for_people``, with its own key."""
    app = request.app.state.apps.acting_app(credentials.credentials) if credentials else None
    if app is None:
        raise HTTPException(401, "Only apps that act for people can call this.")
    return app.id


home = APIRouter(prefix="/api/home", dependencies=[Depends(home_app)])
people = APIRouter(prefix="/api/people")
admin = APIRouter(prefix="/api/signup", dependencies=[Depends(require_admin)])


def _user(request: Request, user_id: str) -> dict:
    user = request.app.state.accounts.get(user_id)
    if user is None:
        raise HTTPException(404, "That account no longer exists.")
    return {k: user[k] for k in ("id", "username", "role")}


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)
    client: str = Field(default="", max_length=100)


@home.post("/login")
async def home_login(request: Request, body: LoginIn) -> dict:
    accounts = request.app.state.accounts
    client = f"home:{body.client}"
    if accounts.throttled(client):
        raise HTTPException(429, "Too many failed sign-ins. Wait a few minutes and try again.")
    user = accounts.authenticate(body.username, body.password)
    if user is None:
        accounts.failed(client)
        raise HTTPException(401, "Wrong username or password.")
    return {"user": {k: user[k] for k in ("id", "username", "role")}}


@home.get("/signup")
async def home_signup_info(request: Request, invite: str = "") -> dict:
    """Whether people can sign up, and what an invite link gives."""
    signup: Signup = request.app.state.signup
    mode = signup.mode()
    found = signup.find_invite(invite) if invite and mode != "off" else None
    return {"mode": mode, "invite": {"role": found["role"]} if found else None,
            "invite_valid": bool(found) if invite else None,
            "min_password": MIN_PASSWORD}  # fmt: skip


class SignupIn(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=200)
    invite: str = Field(default="", max_length=100)
    client: str = Field(default="", max_length=100)


@home.post("/signup", status_code=201)
async def home_signup(request: Request, body: SignupIn) -> dict:
    accounts = request.app.state.accounts
    signup: Signup = request.app.state.signup
    client = f"signup:{body.client}"
    if accounts.throttled(client):
        raise HTTPException(429, "Too many tries from here. Wait a few minutes and try again.")
    mode = signup.mode()
    invite = signup.find_invite(body.invite) if body.invite else None
    if mode == "off":
        raise HTTPException(403, "Signing up is off. Ask an admin to add you.")
    if body.invite and invite is None:
        accounts.failed(client)
        raise HTTPException(400, "That invite link has expired or was used. Ask for a new one.")
    if mode == "invite" and invite is None:
        raise HTTPException(403, "You need an invite link to sign up. Ask an admin for one.")
    role = invite["role"] if invite else "member"
    accounts.failed(client)
    try:
        if invite:
            signup.use_invite(invite["id"], body.username.strip())
        user = accounts.create(
            body.username, body.password, role, invite.get("app_roles") if invite else None
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    over = ", ".join(f"{k}: {v}" for k, v in sorted((user.get("app_roles") or {}).items()))
    request.app.state.audit.record(
        f"invite from {invite['created_by']}" if invite else "open sign-up",
        user["id"], user["username"], "added",
        f"Signed up in Home as {role}" + (f" ({over})" if over else ""),
    )  # fmt: skip
    return {"user": {k: user[k] for k in ("id", "username", "role")}}


@home.get("/users/{user_id}")
async def home_user(request: Request, user_id: str) -> dict:
    """Is this person still here, and with which role (Home checks now and then)."""
    return {"user": _user(request, user_id)}


class PasswordIn(BaseModel):
    current: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=1, max_length=200)


@home.put("/users/{user_id}/password")
async def home_password(request: Request, user_id: str, body: PasswordIn) -> dict:
    accounts = request.app.state.accounts
    user = accounts.get(user_id)
    if user is None:
        raise HTTPException(404, "That account no longer exists.")
    if not verify_password(body.current, user["password"]):
        accounts.failed(f"home:{user_id}")
        raise HTTPException(400, "Your current password isn't right.")
    try:
        accounts.update(user_id, password=body.new)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"ok": True}


@home.get("/apps")
async def home_apps(request: Request, user_id: str) -> dict:
    """The apps this person can open, with where to find them."""
    me = _user(request, user_id)
    manager = request.app.state.apps
    try:
        states = await manager.status()
    except DockerError:
        states = {}
    gateway = request.app.state.gateway
    ports = gateway.ports()
    apps = []
    for a in request.app.state.store.apps().values():
        m = a.manifest
        if m.home:
            continue
        state = states.get(a.id) or {}
        apps.append({
            "id": a.id, "name": m.name, "description": m.description, "icon": m.icon,
            "running": state.get("state") == "running",
            "port": a.host_port, "https_port": a.https_host_port,
            "gateway_port": ports.get(a.id),
            "internal_url": f"http://{a.id}:{m.port}",
            "accounts": manager.uses_identity(a.id),
            "files": m.files if manager.uses_identity(a.id) else None,
            "search": m.search if manager.uses_identity(a.id) else None,
            "myday": m.myday if manager.uses_identity(a.id) else None,
            "forms": m.forms if manager.uses_identity(a.id) else None,
            "notifications": m.notifications if manager.uses_identity(a.id) else None,
            "dav": m.dav.model_dump() if m.dav and manager.uses_identity(a.id) else None,
            "create": m.create.model_dump() if m.create and manager.uses_identity(a.id) else None,
            "activity": m.activity if manager.uses_identity(a.id) else None,
            "trash": m.trash if manager.uses_identity(a.id) else None,
        })  # fmt: skip
    return {
        "user": me,
        "apps": sorted(apps, key=lambda x: x["name"].lower()),
        "gateway": {"hub_port": ports.get("hub"), "names": gateway.names()} if ports else None,
        "hub_port": request.app.state.settings.public_port,
    }


class TokenIn(BaseModel):
    user_id: str = Field(max_length=64)
    app_id: str = Field(max_length=64)
    kind: str = Field(pattern="^(open|access)$")


@home.post("/tokens")
async def home_token(request: Request, body: TokenIn) -> dict:
    """``open``: what the Open button passes the app (a sign-in token, or the key of an older
    app). ``access``: a 5-minute token for calling the app's API as the person."""
    me = _user(request, body.user_id)
    manager = request.app.state.apps
    role = request.app.state.accounts.role_in(request.app.state.accounts.get(me["id"]), body.app_id)
    try:
        if body.kind == "open":
            return manager.sign_in(body.app_id, me["id"], me["username"], role)
        return {"access": manager.access(body.app_id, me["id"], me["username"], role)}
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc


class PersonTokenIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    app_id: str = Field(max_length=64)


@people.post("/tokens")
async def person_token(
    request: Request, body: PersonTokenIn, caller: str = Depends(acting_app)
) -> dict:
    """A 5-minute token for calling another app's API as this person (the AI Platform, when
    Amy uses that app's tools for someone)."""
    user = request.app.state.accounts.find(body.username)
    if user is None:
        raise HTTPException(404, "There's no account with that name.")
    if body.app_id == caller:
        raise HTTPException(400, "An app doesn't need a token for itself.")
    try:
        role = request.app.state.accounts.role_in(user, body.app_id)
        token = request.app.state.apps.access(body.app_id, user["id"], user["username"], role)
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"access": token, "expires_in": 300}


def calling_app(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> str:
    """An installed app that takes hub accounts, with a token signed by its hub secret."""
    apps = request.app.state.apps
    app_id = read_app_call(credentials.credentials, apps.identity_secret) if credentials else None
    if app_id is None:
        raise HTTPException(401, "Only apps that take hub accounts can call this.")
    return app_id


DIRECTORY_MAX = 50


@people.get("/directory")
async def people_directory(
    request: Request,
    q: str = "",
    limit: int = 20,
    bots: bool = False,
    caller: str = Depends(calling_app),
) -> dict:
    """Accounts that can use the calling app, for name boxes that suggest as you type
    (AMY-159): ``[{username, role: "admin" | "member" | "bot"}]``, matching ``q`` anywhere in
    the username, case-insensitive, names starting with ``q`` first. Bots only with
    ``bots=true``, and only those given access to that app."""
    needle = q.strip().lstrip("@").lower()[:64]
    limit = max(1, min(limit, DIRECTORY_MAX))
    found = [
        {"username": u["username"], "role": Accounts.role_in(u, caller)}
        for u in request.app.state.accounts.list()
    ]
    if bots:
        for a in request.app.state.service_accounts.list()["accounts"]:
            if any(v.get("id") == caller for v in a.get("apps") or []):
                found.append({"username": a["name"], "role": "bot"})
    hits = [p for p in found if needle in p["username"].lower()]
    hits.sort(key=lambda p: (not p["username"].lower().startswith(needle), p["username"].lower()))
    return {"people": hits[:limit], "total": len(hits)}


def _home_info(request: Request) -> dict | None:
    app = request.app.state.apps.home()
    if app is None:
        return None
    return {"port": app.host_port, "https_port": app.https_host_port,
            "gateway_port": request.app.state.gateway.ports().get(app.id)}  # fmt: skip


@admin.get("")
async def signup_settings(request: Request) -> dict:
    signup: Signup = request.app.state.signup
    return {"mode": signup.mode(), "invites": signup.invites(), "home": _home_info(request)}


class ModeIn(BaseModel):
    mode: str


@admin.put("")
async def set_signup(request: Request, body: ModeIn) -> dict:
    try:
        request.app.state.signup.set_mode(body.mode)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return await signup_settings(request)


class InviteIn(BaseModel):
    role: str = "member"
    days: int = Field(default=INVITE_DAYS, ge=1, le=30)
    note: str = Field(default="", max_length=100)
    app_roles: dict[str, str] | None = None
    email: str = Field(default="", max_length=254)


@admin.post("/invites", status_code=201)
async def create_invite(
    request: Request, body: InviteIn, user: User = Depends(require_admin)
) -> dict:
    """A link someone opens in Home to sign up. The code is shown only now."""
    known_apps(request, body.app_roles)
    try:
        invite, code = request.app.state.signup.create_invite(
            body.role, body.days, user.username, body.note, body.app_roles
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    emailed = await _email_invite(request, body.email, code, user.username, body.days)
    return {"invite": invite, "code": code, "home": _home_info(request), **emailed}


async def _email_invite(request: Request, email: str, code: str, by: str, days: int) -> dict:
    """Send the invite link by email when an address was given and email is linked."""
    email = email.strip()
    if not email:
        return {}
    mail = request.app.state.mail
    home_url = mail.home_url()
    if not mail.linked_ok or not home_url:
        return {"emailed": False,
                "email_reason": "Email isn't linked (or Home's address isn't known), so copy "
                "the link and send it yourself."}  # fmt: skip
    text = (
        f"{by} invited you to Amy-WorkspAIce.\n\nOpen this link to pick a username and a "
        f"password:\n\n{invite_link(home_url, code)}\n\nThe link works once, for {days} "
        f"day{'s' if days != 1 else ''}."
    )
    sent = await mail.send_self(email, f"{by} invited you to Amy-WorkspAIce", text)
    return {"emailed": sent["sent"], "email_reason": sent["reason"]}


@admin.delete("/invites/{invite_id}", status_code=204)
async def delete_invite(request: Request, invite_id: str) -> None:
    try:
        request.app.state.signup.delete_invite(invite_id)
    except KeyError:
        raise HTTPException(404, "No such invite") from None
