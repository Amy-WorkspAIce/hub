"""Backups and exports of the whole suite (see app.backups). Admins only."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from app.auth import require_admin
from app.backups import BackupError, Backups

admin = APIRouter(prefix="/api/backups", dependencies=[Depends(require_admin)])


def _b(request: Request) -> Backups:
    return request.app.state.backups


def _fail(exc: BackupError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


class BackupSettings(BaseModel):
    enabled: bool
    hour: int = 3
    keep: int = 7


@admin.get("")
async def backups(request: Request) -> dict:
    return _b(request).status()


@admin.put("")
async def configure(request: Request, body: BackupSettings) -> dict:
    """Daily backups on or off, at which hour (server time), and how many to keep."""
    try:
        return _b(request).configure(body.enabled, body.hour, body.keep)
    except BackupError as exc:
        raise _fail(exc) from None


@admin.post("/run", status_code=202)
async def run_now(request: Request) -> dict:
    """Start a backup now; GET shows its progress."""
    try:
        return _b(request).start()
    except BackupError as exc:
        raise _fail(exc) from None


@admin.get("/export")
async def export_everything(request: Request) -> FileResponse:
    """Every app's content in open formats, one zip with a folder per app (no secrets)."""
    import time

    path = await _b(request).export_all()
    name = f"amy-workspaice-export-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    cleanup = BackgroundTask(lambda: path.unlink(missing_ok=True))
    return FileResponse(path, media_type="application/zip", filename=name, background=cleanup)


@admin.get("/{set_id}/{name}")
async def download(request: Request, set_id: str, name: str) -> FileResponse:
    try:
        path = _b(request).file(set_id, name)
    except BackupError as exc:
        raise _fail(exc) from None
    return FileResponse(path, media_type="application/gzip", filename=f"{set_id}-{name}")


@admin.post("/{set_id}/restore/{app_id}")
async def restore(request: Request, set_id: str, app_id: str) -> dict:
    """Put an app (or the hub) back as it was in this backup. Its data since then is kept
    aside in the app's data folder (.restore-previous), not deleted."""
    try:
        return await _b(request).restore(set_id, app_id)
    except BackupError as exc:
        raise _fail(exc) from None


@admin.delete("/{set_id}", status_code=204)
async def delete(request: Request, set_id: str) -> None:
    try:
        _b(request).delete(set_id)
    except BackupError as exc:
        raise _fail(exc) from None


class GitHubSettings(BaseModel):
    enabled: bool
    repo: str = ""
    apps: list[str] = []
    token: str | None = None  # None keeps the saved one


@admin.put("/github")
async def configure_github(request: Request, body: GitHubSettings) -> dict:
    """Copy to GitHub: on or off, which private repo, which apps, and the token."""
    from app.github_copy import CopyError

    try:
        _b(request).github.configure(body.enabled, body.repo, body.apps, body.token)
    except CopyError as exc:
        raise HTTPException(400, str(exc)) from None
    return _b(request).status()


@admin.post("/github/run", status_code=202)
async def copy_to_github(request: Request) -> dict:
    try:
        return _b(request).copy_to_github()
    except BackupError as exc:
        raise _fail(exc) from None
