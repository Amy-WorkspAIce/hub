"""Linked services API (AMY-252, see app.linked): admins only."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.apps import AppManager
from app.auth import current_user, require_admin
from app.linked import KINDS, LinkedError

admin = APIRouter(prefix="/api/linked-services", dependencies=[Depends(require_admin)])


def _manager(request: Request) -> AppManager:
    return request.app.state.apps


def _server(request: Request) -> str | None:
    """The server's address as the admin's browser reaches the hub: what to suggest instead
    of localhost."""
    return request.url.hostname


class LinkIn(BaseModel):
    values: dict[str, str] = Field(default_factory=dict, max_length=10)
    apps: list[str] | None = Field(default=None, max_length=100)


def _kind(kind_id: str) -> None:
    if kind_id not in KINDS:
        raise HTTPException(404, f"There's no linked service called {kind_id}.")


@admin.get("")
async def linked_services(request: Request) -> dict:
    m = _manager(request)
    return {"services": m.outside.view(m.store.apps())}


@admin.put("/{kind_id}")
async def link_service(request: Request, kind_id: str, body: LinkIn,
                       user=Depends(current_user)) -> dict:  # fmt: skip
    """Link (or change) a service, then restart the apps that use it so they pick it up."""
    _kind(kind_id)
    m = _manager(request)
    try:
        m.outside.save(kind_id, body.values, body.apps, _server(request))
    except LinkedError as exc:
        raise HTTPException(400, str(exc)) from None
    m.record("hub", "linked service", f"{user.username} linked {KINDS[kind_id].label}")
    restarted = await m.relink(kind_id)
    return {"services": m.outside.view(m.store.apps()), "restarted": restarted}


@admin.delete("/{kind_id}")
async def unlink_service(request: Request, kind_id: str, user=Depends(current_user)) -> dict:
    _kind(kind_id)
    m = _manager(request)
    restarted: list[str] = []
    if m.outside.remove(kind_id):
        m.record("hub", "linked service", f"{user.username} unlinked {KINDS[kind_id].label}")
        restarted = await m.relink(kind_id)
    return {"services": m.outside.view(m.store.apps()), "restarted": restarted}


@admin.post("/{kind_id}/test")
async def test_service(request: Request, kind_id: str, body: LinkIn) -> dict:
    """Try the service from the hub's side of the network. Secrets left empty use the saved
    ones."""
    _kind(kind_id)
    m = _manager(request)
    return await m.outside.test(request.app.state.http, kind_id, body.values, _server(request))
