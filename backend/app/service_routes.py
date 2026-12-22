"""Service account routes: admins manage accounts and requests; bots request and check theirs.

Admin: ``GET/POST /api/service-accounts``, ``PUT/DELETE /api/service-accounts/{id}``,
``POST /api/service-accounts/{id}/rotate`` and ``/sync``, ``PUT
/api/settings/service-account-requests``, ``POST /api/service-account-requests/{id}/approve``
and ``/deny``.

Bots (no hub sign-in): ``POST /api/service-account-requests`` (when turned on) and ``GET
/api/service-accounts/me`` with their key as the bearer token.
"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

from app.auth import User, require_admin
from app.service_accounts import ServiceAccountError, ServiceAccounts

admin = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])
bots = APIRouter(prefix="/api")
_bearer = HTTPBearer(auto_error=False)

Grants = dict[str, dict]


class NewAccount(BaseModel):
    name: str = Field(max_length=32)
    description: str = Field(default="", max_length=300)
    apps: Grants = {}


class AccountChange(BaseModel):
    description: str | None = Field(default=None, max_length=300)
    apps: Grants | None = None


class Toggle(BaseModel):
    enabled: bool


class Approval(BaseModel):
    apps: Grants | None = None


class AccountRequest(BaseModel):
    name: str = Field(max_length=32)
    description: str = Field(default="", max_length=300)
    apps: Grants = {}
    key: str = Field(max_length=200)


def _sa(request: Request) -> ServiceAccounts:
    return request.app.state.service_accounts


def _fail(exc: ServiceAccountError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


@admin.get("/service-accounts")
async def list_accounts(request: Request) -> dict:
    return _sa(request).list()


@admin.post("/service-accounts/scope-changes/dismiss", status_code=204)
async def dismiss_scope_changes(request: Request) -> Response:
    """Hide the notice about older grants given real scopes (AMY-129)."""
    _sa(request).dismiss_scope_changes()
    return Response(status_code=204)


@admin.post("/service-accounts", status_code=201)
async def create_account(
    request: Request, body: NewAccount, user: User = Depends(require_admin)
) -> dict:
    try:
        key, account = await _sa(request).create(
            body.name, body.description, body.apps, user.username
        )
    except ServiceAccountError as exc:
        raise _fail(exc) from None
    return {"key": key, "account": account}


@admin.get("/service-accounts/{account_id}/history")
async def account_history(request: Request, account_id: str, limit: int = 50) -> dict:
    """Who changed this account, and how (AMY-156)."""
    try:
        return {"events": _sa(request).history(account_id, max(1, min(limit, 200)))}
    except ServiceAccountError as exc:
        raise _fail(exc) from None


@admin.put("/service-accounts/{account_id}")
async def change_account(
    request: Request, account_id: str, body: AccountChange, user: User = Depends(require_admin)
) -> dict:
    try:
        return await _sa(request).update(account_id, body.description, body.apps, user.username)
    except ServiceAccountError as exc:
        raise _fail(exc) from None


@admin.post("/service-accounts/{account_id}/rotate")
async def rotate_account(
    request: Request, account_id: str, user: User = Depends(require_admin)
) -> dict:
    try:
        return {"key": await _sa(request).rotate(account_id, user.username)}
    except ServiceAccountError as exc:
        raise _fail(exc) from None


@admin.post("/service-accounts/{account_id}/sync")
async def sync_account(request: Request, account_id: str) -> dict:
    try:
        return {"sync": await _sa(request).sync(account_id)}
    except ServiceAccountError as exc:
        raise _fail(exc) from None


@admin.delete("/service-accounts/{account_id}", status_code=204)
async def delete_account(
    request: Request, account_id: str, user: User = Depends(require_admin)
) -> None:
    try:
        await _sa(request).delete(account_id, user.username)
    except ServiceAccountError as exc:
        raise _fail(exc) from None


@admin.put("/settings/service-account-requests")
async def toggle_requests(request: Request, body: Toggle) -> dict:
    _sa(request).set_requests_enabled(body.enabled)
    return {"requests_enabled": _sa(request).requests_enabled()}


@admin.post("/service-account-requests/{request_id}/approve")
async def approve_request(
    request: Request, request_id: str, body: Approval, user: User = Depends(require_admin)
) -> dict:
    try:
        return await _sa(request).approve(request_id, user.username, body.apps)
    except ServiceAccountError as exc:
        raise _fail(exc) from None


@admin.post("/service-account-requests/{request_id}/deny")
async def deny_request(
    request: Request, request_id: str, user: User = Depends(require_admin)
) -> dict:
    try:
        return _sa(request).deny(request_id, user.username)
    except ServiceAccountError as exc:
        raise _fail(exc) from None


@bots.post("/service-account-requests", status_code=202)
async def request_account(request: Request, body: AccountRequest) -> dict:
    """Ask for a service account. Send a key you made; poll /api/service-accounts/me with it."""
    client = request.client.host if request.client else "unknown"
    try:
        r = _sa(request).request(body.name, body.description, body.apps, body.key, client)
    except ServiceAccountError as exc:
        raise _fail(exc) from None
    return {"id": r["id"], "status": r["status"], "name": r["name"]}


@bots.get("/service-accounts/me")
async def whoami(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> dict:
    """A service account's own view: pending/denied while requested, then its apps."""
    found = _sa(request).me(credentials.credentials) if credentials else None
    if found is None:
        raise HTTPException(401, "Unknown or revoked key", headers={"WWW-Authenticate": "Bearer"})
    return found
