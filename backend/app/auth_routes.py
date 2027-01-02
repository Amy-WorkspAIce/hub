"""Sign-in, first-run setup, and user management."""

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth import COOKIE, ROLES, User, current_user, require_admin, set_session_cookie
from app.docker import DockerError

public = APIRouter(prefix="/api/auth")
users = APIRouter(prefix="/api/users", dependencies=[Depends(require_admin)])


def _accounts(request: Request):
    return request.app.state.accounts


def account_apps(request: Request) -> list[dict]:
    """Installed apps that sign people in with their hub account: where a per-app role means
    something (Home is the suite itself, so it follows the suite role)."""
    manager = request.app.state.apps
    out = []
    for a in request.app.state.store.apps().values():
        if a.manifest.home or not manager.uses_identity(a.id):
            continue
        out.append({"id": a.id, "name": a.manifest.name})
    return sorted(out, key=lambda x: x["name"].lower())


def admin_in(request: Request, record: dict) -> list[dict]:
    """The apps this person can administer."""
    roles = request.app.state.accounts.role_in
    return [a for a in account_apps(request) if roles(record, a["id"]) == "admin"]


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@public.get("/status")
async def auth_status(request: Request) -> dict:
    """Whether the hub still needs its first admin, and who's signed in (if anyone)."""
    accounts = _accounts(request)
    token = request.cookies.get(COOKIE)
    user = accounts.session_user(token) if token else None
    home = request.app.state.apps.home()
    record = accounts.get(user.id) if user else None
    return {
        "setup_required": not accounts.any(),
        "user": user.public() | {"admin_in": admin_in(request, record)} if record else None,
        "home": {
            "port": home.host_port,
            "https_port": home.https_host_port,
            "running": await _running(request, home.id),
        }
        if home
        else None,  # fmt: skip
    }


async def _running(request: Request, app_id: str) -> bool:
    try:
        states = await request.app.state.apps.status()
    except DockerError:
        return False
    return (states.get(app_id) or {}).get("state") == "running"


@public.get("/home-address")
async def home_address(request: Request) -> JSONResponse:
    """Where Home is (its ports), for apps that link to "open this in its app" through Home.
    Public and readable from any origin: it holds nothing but port numbers."""
    home = request.app.state.apps.home()
    body = {"port": home.host_port, "https_port": home.https_host_port} if home else None
    return JSONResponse(body, headers={"Access-Control-Allow-Origin": "*"})


class SetupRequest(BaseModel):
    api_key: str = Field(min_length=1, max_length=500)
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=200)


@public.post("/setup")
async def setup(request: Request, response: Response, body: SetupRequest) -> dict:
    """Create the first admin. Needs the hub API key, which only the server's owner can read."""
    accounts = _accounts(request)
    if accounts.any():
        raise HTTPException(409, "The hub is already set up. Sign in instead.")
    client = _client(request)
    if accounts.throttled(client):
        raise HTTPException(429, "Too many attempts. Wait a few minutes and try again.")
    if not hmac.compare_digest(body.api_key.strip().encode(), request.app.state.api_key.encode()):
        accounts.failed(client)
        raise HTTPException(
            401,
            "That isn't the hub's API key. It's in the container log and /data/secrets/api_key.",
        )
    try:
        user = accounts.create(body.username, body.password, "admin")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    set_session_cookie(response, request, accounts.start_session(user["id"]))
    return {"user": {k: user[k] for k in ("id", "username", "role")}}


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


@public.post("/login")
async def login(request: Request, response: Response, body: LoginRequest) -> dict:
    accounts = _accounts(request)
    client = _client(request)
    if accounts.throttled(client):
        raise HTTPException(429, "Too many failed sign-ins. Wait a few minutes and try again.")
    user = accounts.authenticate(body.username, body.password)
    if user is None:
        accounts.failed(client)
        raise HTTPException(401, "Wrong username or password.")
    set_session_cookie(response, request, accounts.start_session(user["id"]))
    return {"user": {k: user[k] for k in ("id", "username", "role")}}


@public.post("/logout")
async def logout(request: Request, response: Response) -> dict:
    token = request.cookies.get(COOKIE)
    if token:
        _accounts(request).end_session(token)
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


class PasswordChange(BaseModel):
    current: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=1, max_length=200)


@public.put("/password")
async def change_password(
    request: Request, response: Response, body: PasswordChange, user: User = Depends(current_user)
) -> dict:
    accounts = _accounts(request)
    record = accounts.get(user.id)
    if record is None:
        raise HTTPException(400, "Only accounts have passwords.")
    if accounts.authenticate(record["username"], body.current) is None:
        raise HTTPException(400, "Your current password is wrong.")
    try:
        accounts.update(user.id, password=body.new)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    set_session_cookie(response, request, accounts.start_session(user.id))
    return {"ok": True}


def _audit(request: Request):
    return request.app.state.audit


def _role_line(request: Request, record: dict) -> str:
    names = {a["id"]: a["name"] for a in account_apps(request)}
    over = record.get("app_roles") or {}
    parts = [f"{names.get(k, k)}: {v}" for k, v in sorted(over.items())]
    return f"{record['role']} in the suite" + (f" ({', '.join(parts)})" if parts else "")


def known_apps(request: Request, app_roles: dict | None) -> None:
    if app_roles is None:
        return
    known = {a["id"] for a in account_apps(request)}
    unknown = [a for a in app_roles if a not in known]
    if unknown:
        raise HTTPException(400, f"These apps don't take hub accounts: {', '.join(unknown)}")


@users.get("")
async def list_users(request: Request) -> list[dict]:
    return _accounts(request).list()


@users.get("/apps")
async def user_apps(request: Request) -> dict:
    """The apps a person can have a role in (they sign in with their hub account)."""
    return {"apps": account_apps(request), "roles": list(ROLES)}


@users.get("/changes")
async def user_changes(request: Request, limit: int = 50) -> dict:
    """Recent changes to people and service accounts: who changed what, when."""
    return {"events": _audit(request).events(limit=limit)}


@users.get("/{user_id}/history")
async def user_history(request: Request, user_id: str, limit: int = 50) -> dict:
    if _accounts(request).get(user_id) is None:
        raise HTTPException(404, "No such user")
    return {"events": _audit(request).events(user_id, limit)}


class NewUser(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=200)
    role: str = "member"
    app_roles: dict[str, str] | None = None


@users.post("", status_code=201)
async def create_user(
    request: Request, body: NewUser, actor: User = Depends(require_admin)
) -> dict:
    known_apps(request, body.app_roles)
    try:
        made = _accounts(request).create(body.username, body.password, body.role, body.app_roles)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _audit(request).record(
        actor.username, made["id"], made["username"], "added", _role_line(request, made)
    )
    return made


class UserEdit(BaseModel):
    username: str | None = Field(default=None, min_length=1, max_length=32)
    role: str | None = None
    password: str | None = Field(default=None, max_length=200)
    app_roles: dict[str, str] | None = None
    email: str | None = Field(default=None, max_length=254)


@users.patch("/{user_id}")
async def edit_user(
    request: Request, user_id: str, body: UserEdit, actor: User = Depends(require_admin)
) -> dict:
    accounts = _accounts(request)
    before = accounts.get(user_id)
    if before is None:
        raise HTTPException(404, "No such user")
    known_apps(request, body.app_roles)
    if body.username is not None and body.username.strip() != before["username"]:
        try:
            renamed = accounts.rename(user_id, body.username)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        _audit(request).record(actor.username, user_id, renamed["username"], "renamed",
                               f"{before['username']} → {renamed['username']}")  # fmt: skip
        request.app.state.service_accounts.rename_sponsor(before["username"], renamed["username"])
        request.app.state.apps.tell_apps_account_renamed(
            user_id, before["username"], renamed["username"]
        )
        before = {**before, "username": renamed["username"]}
    try:
        after = accounts.update(
            user_id, role=body.role, password=body.password, app_roles=body.app_roles
        )
        if body.email is not None:
            after = accounts.set_email(user_id, body.email)
    except KeyError:
        raise HTTPException(404, "No such user") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    audit = _audit(request)
    was, now = _role_line(request, before), _role_line(request, after)
    if was != now:
        audit.record(actor.username, user_id, after["username"], "role", f"{was} → {now}")
    if body.password is not None:
        audit.record(actor.username, user_id, after["username"], "password", "Password reset")
    if was != now or body.password is not None:
        request.app.state.apps.tell_apps_account_changed(
            {**after, "id": user_id}, sign_out=body.password is not None
        )
    return after


@users.delete("/{user_id}", status_code=204)
async def delete_user(
    request: Request, user_id: str, hand_to: str = "", actor: User = Depends(require_admin)
) -> None:
    """Remove an account. ``hand_to`` (an account's id) gives what the person had in every app
    to that account instead of deleting it (AMY-274)."""
    user = _accounts(request).get(user_id)
    if user is None:
        raise HTTPException(404, "No such user")
    heir = None
    if hand_to:
        heir = _accounts(request).get(hand_to)
        if heir is None or heir["id"] == user_id:
            raise HTTPException(400, "Pick another account to give their things to.")
    try:
        _accounts(request).delete(user_id)
        request.app.state.appearance.forget(user_id)
        request.app.state.deliveries.forget(user_id)
    except KeyError:
        raise HTTPException(404, "No such user") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    request.app.state.preferences.forget(user_id)
    request.app.state.devices.forget(user_id)
    detail = f"Account removed; their things went to {heir['username']}" if heir else (
        "Account removed")  # fmt: skip
    _audit(request).record(actor.username, user_id, user["username"], "removed", detail)
    request.app.state.apps.tell_apps_account_deleted(
        user_id, user["username"], heir["username"] if heir else None
    )
