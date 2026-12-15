"""Appearance API: the theme apps read, each person's own theme, and the suite's settings."""

from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

from app import appearance
from app.auth import COOKIE, User, current_user, require_admin

public = APIRouter(prefix="/api")
mine = APIRouter(prefix="/api/account", dependencies=[Depends(current_user)])
admin = APIRouter(prefix="/api/settings/appearance", dependencies=[Depends(require_admin)])


def _appearance(request: Request) -> appearance.Appearance:
    return request.app.state.appearance


def _signed_in(request: Request) -> User | None:
    """The person whose browser asks, if it carries a hub session; never an error."""
    token = request.cookies.get(COOKIE)
    return request.app.state.accounts.session_user(token) if token else None


def _same_machine(request: Request) -> str | None:
    """Apps run on the hub's machine on other ports, so their pages are other origins with the
    same host name. Only those may read the theme with the person's hub cookie."""
    origin = request.headers.get("origin")
    if not origin:
        return None
    parts = urlsplit(origin)
    host = urlsplit(f"//{request.headers.get('host', '')}").hostname
    if parts.scheme in ("http", "https") and parts.hostname and parts.hostname == host:
        return origin
    return None


@public.get("/theme")
async def theme(request: Request, app: str | None = None) -> JSONResponse:
    """The theme for whoever asks (their own choices over the suite defaults; just the
    defaults when they aren't signed in to the hub), as CSS ready to add to the page."""
    user = _signed_in(request)
    look = _appearance(request).for_app(user.id if user else None, app)
    base = str(request.base_url).rstrip("/")
    body = {
        "theme": look["theme"],
        "css": look["css"],
        "brand": {
            "name": look["name"],
            "logo": f"{base}/api/brand/logo?v={look['logo_version']}"
            if look["logo_version"] is not None
            else None,
        },
        "account_url": f"{base}/account",
        "signed_in": user is not None,
        # Parts the admin turned on or off for this app (AMY-87); apps hide what's off.
        "features": request.app.state.apps.feature_map(app),
    }
    headers = {"Cache-Control": "no-store", "Vary": "Origin, Cookie"}
    if origin := _same_machine(request):
        headers["Access-Control-Allow-Origin"] = origin
        headers["Access-Control-Allow-Credentials"] = "true"
    return JSONResponse(body, headers=headers)


@public.get("/brand/logo")
async def logo(request: Request) -> FileResponse:
    found = _appearance(request).logo()
    if found is None:
        raise HTTPException(404, "No logo")
    path, mime = found
    # An SVG opened on its own could run scripts on the hub's origin: sandbox it.
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
        "Cache-Control": "public, max-age=86400",
    }
    return FileResponse(path, media_type=mime, headers=headers)


@public.get("/appearance/choices")
async def choices() -> dict:
    return appearance.choices()


# ------------------------------------------------------------------ your own


class ThemeBody(BaseModel):
    mode: str | None = None
    accent: str | None = None
    contrast: str | None = None
    font: str | None = None


@mine.get("/theme")
async def own_theme(request: Request, user: User = Depends(current_user)) -> dict:
    a = _appearance(request)
    return {"own": a.own(user.id), "default": a.settings()["default"]}


@mine.put("/theme")
async def set_own_theme(
    request: Request, body: ThemeBody, user: User = Depends(current_user)
) -> dict:
    if user.id == "api-key":
        raise HTTPException(400, "The API key isn't a person; sign in to choose a theme.")
    a = _appearance(request)
    try:
        own = a.set_own(user.id, body.model_dump())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"own": own, "default": a.settings()["default"]}


# ------------------------------------------------------------------ the suite (admins)


class SuiteBody(BaseModel):
    default: ThemeBody | None = None
    name: str | None = None
    clear_name: bool = False
    css: dict[str, str] | None = None


@admin.get("")
async def get_appearance(request: Request) -> dict:
    return _appearance(request).settings()


@admin.put("")
async def save_appearance(request: Request, body: SuiteBody) -> dict:
    try:
        return _appearance(request).update(
            default=body.default.model_dump() if body.default else None,
            name=body.name,
            css=body.css,
            clear_name=body.clear_name,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@admin.put("/logo")
async def upload_logo(request: Request) -> dict:
    """The image is the request body (any content type; it's checked by its bytes)."""
    data = await request.body()
    try:
        _appearance(request).save_logo(data)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return _appearance(request).settings()


@admin.delete("/logo")
async def delete_logo(request: Request) -> dict:
    _appearance(request).clear_logo()
    return _appearance(request).settings()
