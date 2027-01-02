"""Each person's preferences and phone-sync devices, for Home's Account pages (AMY-263,
AMY-268). Home calls these with its own key for the signed-in person."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.home import _user, home_app
from app.personal import PersonalError

home = APIRouter(prefix="/api/home", dependencies=[Depends(home_app)])


class PrefsIn(BaseModel):
    time_zone: str | None = Field(default=None, max_length=64)
    week_start: str | None = Field(default=None, max_length=20)
    date_format: str | None = Field(default=None, max_length=20)
    clock: str | None = Field(default=None, max_length=10)


@home.get("/prefs/{user_id}")
async def get_prefs(request: Request, user_id: str) -> dict:
    me = _user(request, user_id)
    p = request.app.state.preferences
    return {"prefs": p.resolve(me["id"]), "own": p.own(me["id"])}


@home.put("/prefs/{user_id}")
async def save_prefs(request: Request, user_id: str, body: PrefsIn) -> dict:
    """Save the person's choices and tell every app, so open apps show the new times from
    their next request."""
    me = _user(request, user_id)
    p = request.app.state.preferences
    try:
        full = p.set_own(me["id"], body.model_dump(exclude_none=True))
    except PersonalError as exc:
        raise HTTPException(400, str(exc)) from exc
    user = request.app.state.accounts.get(me["id"])
    request.app.state.apps.tell_apps_account_changed(user, quiet=True)
    return {"prefs": full, "own": p.own(me["id"])}


def _sync_apps(request: Request) -> list[dict]:
    apps = request.app.state.apps
    return [
        {"id": a.id, "name": a.manifest.name, "kind": a.manifest.dav.kind}
        for a in request.app.state.store.apps().values()
        if a.manifest.dav is not None and apps.uses_identity(a.id)
    ]


@home.get("/devices/{user_id}")
async def list_devices(request: Request, user_id: str) -> dict:
    me = _user(request, user_id)
    return {
        "username": me["username"],
        "devices": request.app.state.devices.listed(me["id"]),
        "apps": _sync_apps(request),
    }


class DeviceIn(BaseModel):
    label: str = Field(default="", max_length=60)


@home.post("/devices/{user_id}")
async def add_device(request: Request, user_id: str, body: DeviceIn) -> dict:
    """A new device: its password is in this answer only."""
    me = _user(request, user_id)
    try:
        device, password = request.app.state.devices.add(me["id"], body.label)
    except PersonalError as exc:
        raise HTTPException(400, str(exc)) from exc
    results = await request.app.state.apps.send_devices(me["id"], me["username"])
    return device | {"password": password, "username": me["username"], "apps": results}


@home.delete("/devices/{user_id}/{device_id}", status_code=204)
async def remove_device(request: Request, user_id: str, device_id: str) -> Response:
    me = _user(request, user_id)
    try:
        request.app.state.devices.remove(me["id"], device_id)
    except KeyError:
        raise HTTPException(404, "No such device.") from None
    await request.app.state.apps.send_devices(me["id"], me["username"])
    return Response(status_code=204)
