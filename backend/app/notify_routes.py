"""Routes for suite notifications (AMY-261): apps hand new ones over, Home reads and saves each
person's one setting."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.home import _user, calling_app, home_app
from app.notify import Deliveries, NotifyError
from app.webpush import PushError

apps = APIRouter(prefix="/api/notify")
home = APIRouter(prefix="/api/home/notify", dependencies=[Depends(home_app)])


def _d(request: Request) -> Deliveries:
    return request.app.state.deliveries


class Legacy(BaseModel):
    ntfy_url: str = Field(default="", max_length=500)
    ntfy_token: str = Field(default="", max_length=200)


class NoticeIn(BaseModel):
    to: str = Field(min_length=1, max_length=64)
    kind: str = Field(default="", max_length=40)
    title: str = Field(default="", max_length=200)
    body: str | None = Field(default="", max_length=2000)
    link: str | None = Field(default="", max_length=500)
    importance: str | None = "normal"
    group: str | None = Field(default="", max_length=80)
    legacy: Legacy | None = None


@apps.post("")
async def deliver(request: Request, body: NoticeIn, app_id: str = Depends(calling_app)) -> dict:
    """An app's new notification for a person: sent to their phone the way they chose once in
    Home (now, quiet hours, the daily digest, or not at all). ``handled: false`` means the hub
    doesn't know the person, so the app may use its own setting."""
    return await _d(request).deliver(app_id, body.model_dump())


@home.get("/{user_id}")
async def get_prefs(request: Request, user_id: str) -> dict:
    me = _user(request, user_id)
    return _d(request).view(me["id"])


class PrefsIn(BaseModel):
    ntfy_server: str | None = None
    ntfy_topic: str | None = Field(default=None, max_length=64)
    ntfy_url: str | None = Field(default=None, max_length=500)
    ntfy_token: str | None = Field(default=None, max_length=200)
    browser: bool | None = None
    quiet_from: str | None = Field(default=None, max_length=5)
    quiet_to: str | None = Field(default=None, max_length=5)
    less_urgent: str | None = None
    digest_time: str | None = Field(default=None, max_length=5)
    apps: dict[str, str] | None = None
    email_digest: bool | None = None


@home.put("/{user_id}")
async def save_prefs(request: Request, user_id: str, body: PrefsIn) -> dict:
    me = _user(request, user_id)
    try:
        return _d(request).save(me["id"], body.model_dump(exclude_none=True))
    except NotifyError as exc:
        raise HTTPException(400, str(exc)) from exc


@home.post("/{user_id}/test")
async def test(request: Request, user_id: str) -> dict:
    me = _user(request, user_id)
    try:
        return await _d(request).test(me["id"])
    except NotifyError as exc:
        raise HTTPException(400, str(exc)) from exc


class PushKeys(BaseModel):
    p256dh: str = Field(max_length=200)
    auth: str = Field(max_length=100)


class Subscription(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: PushKeys


class PushIn(BaseModel):
    subscription: Subscription
    label: str = Field(default="", max_length=120)


@home.post("/{user_id}/push")
async def push_subscribe(request: Request, user_id: str, body: PushIn) -> dict:
    """Turn on real push in one browser (AMY-282): its subscription, kept with the setting."""
    me = _user(request, user_id)
    try:
        return _d(request).subscribe(me["id"], body.subscription.model_dump(), body.label)
    except PushError as exc:
        raise HTTPException(400, str(exc)) from exc


class PushOut(BaseModel):
    id: str = Field(default="", max_length=20)
    endpoint: str = Field(default="", max_length=1000)


@home.post("/{user_id}/push/remove")
async def push_unsubscribe(request: Request, user_id: str, body: PushOut) -> dict:
    me = _user(request, user_id)
    return _d(request).unsubscribe(me["id"], body.id, body.endpoint)
