"""Sign-in, first-run setup, and user management."""

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.auth import COOKIE, User, current_user, require_admin, set_session_cookie

public = APIRouter(prefix="/api/auth")
users = APIRouter(prefix="/api/users", dependencies=[Depends(require_admin)])


def _accounts(request: Request):
    return request.app.state.accounts


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@public.get("/status")
async def auth_status(request: Request) -> dict:
    """Whether the hub still needs its first admin, and who's signed in (if anyone)."""
    accounts = _accounts(request)
    token = request.cookies.get(COOKIE)
    user = accounts.session_user(token) if token else None
    home = request.app.state.apps.home()
    return {
        "setup_required": not accounts.any(),
        "user": user.public() if user else None,
        "home": {"port": home.host_port, "https_port": home.https_host_port} if home else None,
    }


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


@users.get("")
async def list_users(request: Request) -> list[dict]:
    return _accounts(request).list()


class NewUser(BaseModel):
    username: str = Field(min_length=1, max_length=32)
    password: str = Field(min_length=1, max_length=200)
    role: str = "member"


@users.post("", status_code=201)
async def create_user(request: Request, body: NewUser) -> dict:
    try:
        return _accounts(request).create(body.username, body.password, body.role)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


class UserEdit(BaseModel):
    role: str | None = None
    password: str | None = Field(default=None, max_length=200)


@users.patch("/{user_id}")
async def edit_user(request: Request, user_id: str, body: UserEdit) -> dict:
    try:
        return _accounts(request).update(user_id, role=body.role, password=body.password)
    except KeyError:
        raise HTTPException(404, "No such user") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@users.delete("/{user_id}", status_code=204)
async def delete_user(request: Request, user_id: str) -> None:
    user = _accounts(request).get(user_id)
    if user is None:
        raise HTTPException(404, "No such user")
    try:
        _accounts(request).delete(user_id)
        request.app.state.appearance.forget(user_id)
    except KeyError:
        raise HTTPException(404, "No such user") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    request.app.state.apps.tell_apps_account_deleted(user_id, user["username"])
