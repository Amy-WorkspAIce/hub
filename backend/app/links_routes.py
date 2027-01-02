"""Routes for links between apps' items (AMY-264) and sharing that follows them (AMY-272).
Only installed apps that take hub accounts call these, each about its own items."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, Field

from app.home import calling_app
from app.links import Links

router = APIRouter(prefix="/api/links")
ItemId = Path(pattern=r"^[A-Za-z0-9_.:-]{1,80}$")


def _links(request: Request) -> Links:
    return request.app.state.links


class TargetIn(BaseModel):
    app: str | None = Field(default=None, max_length=40)
    id: str | None = Field(default=None, max_length=80)
    url: str | None = Field(default=None, max_length=1000)
    label: str | None = Field(default=None, max_length=80)


class ItemIn(BaseModel):
    title: str = Field(default="", max_length=300)
    kind: str = Field(default="item", max_length=30)
    open: str = Field(default="/", max_length=300)
    visible_to: list[str] | None = Field(default=None, max_length=500)
    targets: list[TargetIn] = Field(default_factory=list, max_length=200)


class FullItemIn(ItemIn):
    id: str = Field(pattern=r"^[A-Za-z0-9_.:-]{1,80}$")


class AllIn(BaseModel):
    items: list[FullItemIn] = Field(default_factory=list, max_length=20000)


@router.put("/items/{item_id}")
async def report(
    request: Request, body: ItemIn, item_id: str = ItemId, app_id: str = Depends(calling_app)
) -> dict:
    """What one of the calling app's items links to, replacing what it linked to before.
    Returns the targets as the hub understood them (pasted links resolved to items)."""
    return _links(request).report(app_id, item_id, body.model_dump())


@router.delete("/items/{item_id}", status_code=204)
async def forget(
    request: Request, item_id: str = ItemId, app_id: str = Depends(calling_app)
) -> None:
    """The item is gone: nothing links from it any more."""
    _links(request).remove(app_id, item_id)


@router.put("/all")
async def report_all(request: Request, body: AllIn, app_id: str = Depends(calling_app)) -> dict:
    """Every link the calling app holds, replacing all it reported before."""
    return {"items": _links(request).report_all(app_id, [i.model_dump() for i in body.items])}


@router.get("/to/{item_id}")
async def linked_from(
    request: Request,
    item_id: str = ItemId,
    person: str = Query(default="", alias="as", max_length=64),
    app_id: str = Depends(calling_app),
) -> dict:
    """What links to one of the calling app's items, as the person named in ``as`` may see it."""
    return {"linked_from": _links(request).to(app_id, item_id, person or None)}


@router.post("/changed/{item_id}")
async def changed(
    request: Request, item_id: str = ItemId, by: str = "", app_id: str = Depends(calling_app)
) -> dict:
    """One of the calling app's items changed: the apps linking to it are told."""
    return {"told": _links(request).changed(app_id, item_id, by or None)}


class ShareCheckIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)
    by: str = Field(min_length=1, max_length=64)
    person: str = Field(min_length=1, max_length=64)


class ChosenIn(BaseModel):
    app: str = Field(max_length=40)
    id: str = Field(max_length=80)


class ShareIn(ShareCheckIn):
    role: Literal["viewer", "editor"] = "viewer"
    items: list[ChosenIn] = Field(min_length=1, max_length=500)


def _person(request: Request, username: str) -> dict:
    user = request.app.state.accounts.find(username)
    if user is None:
        raise HTTPException(404, f"There's no account called {username}.")
    return user


@router.post("/share-check")
async def share_check(
    request: Request, body: ShareCheckIn, app_id: str = Depends(calling_app)
) -> dict:
    """Other apps' items that these items link to, which ``person`` can't open yet and ``by``
    (the person sharing) may share: offered as "Also share 3 linked pages?"."""
    by = _person(request, body.by)
    _person(request, body.person)
    found = await _links(request).share_check(app_id, body.ids, by, body.person)
    return {"items": found}


@router.post("/share")
async def share(request: Request, body: ShareIn, app_id: str = Depends(calling_app)) -> dict:
    """Share the chosen linked items with ``person``, as ``by``, in the apps they belong to."""
    by = _person(request, body.by)
    _person(request, body.person)
    return await _links(request).share(
        app_id, body.ids, by, body.person, body.role, [c.model_dump() for c in body.items]
    )
