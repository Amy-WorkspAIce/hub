"""The hub's HTTP API. Everything under /api needs the hub's API key."""

import asyncio
import re
import time

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import __version__
from app.apps import AppError, AppManager, Job
from app.auth import API_USER, User, current_user, require_admin, status_admin, status_user
from app.catalog import Catalog, Discovery, GitHubError, token_info
from app.docker import DockerError
from app.store import InstalledApp, Store

public = APIRouter()
router = APIRouter(prefix="/api", dependencies=[Depends(current_user)])
admin = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])
status = APIRouter(prefix="/api")

SECRET = re.compile(
    r"(amy[-_][kK]?-?[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    r"|hf_[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{16,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9._-]{10,}"
    r"|(?i:(?:key|token|secret|password)[\"']?\s*[:=]\s*)[^\s\"',]{8,})"
)


def redact(text: str) -> str:
    return SECRET.sub("[hidden]", text)


@public.get("/health")
async def health() -> dict:
    return {"status": "ok", "version": __version__}


def _manager(request: Request) -> AppManager:
    return request.app.state.apps


def _store(request: Request) -> Store:
    return request.app.state.store


def _discovery(request: Request) -> Discovery:
    return request.app.state.discovery


def _job(job: Job | None) -> dict | None:
    if job is None:
        return None
    return {
        "action": job.action,
        "phase": job.shown_phase(),
        "completed": job.completed,
        "total": job.total,
        "done": job.done,
        "error": job.error,
        "warning": job.warning,
    }


@status.get("/system", dependencies=[Depends(status_user)])
async def system(request: Request) -> dict:
    docker = request.app.state.docker
    try:
        version = await docker.version()
        docker_status = {"ok": True, "version": version.get("Version")}
    except DockerError as exc:
        docker_status = {"ok": False, "error": str(exc)}
    settings = request.app.state.settings
    return {
        "version": __version__,
        "docker": docker_status,
        "gpu_mode": await _manager(request).gpu_mode() if docker_status["ok"] else None,
        "github": {"org": settings.github_org, "topic": settings.app_topic},
        "apps_dir": settings.apps_dir or None,
    }


@admin.get("/catalog")
async def catalog(request: Request, refresh: bool = False) -> dict:
    cat: Catalog = await _discovery(request).get(refresh)
    installed = _store(request).apps()
    manager = _manager(request)
    try:
        used = await manager.used_ports()
    except DockerError:
        used = set()
    installing = {a for a, job in manager.jobs.items() if job.action == "install" and not job.done}
    apps = []
    for entry in cat.apps:
        m = entry.manifest
        apps.append(
            {
                "manifest": m.model_dump(mode="json", by_alias=True),
                "source": entry.source.model_dump(),
                "installed": m.id in installed or m.id in installing,
                "installing": m.id in installing and m.id not in installed,
                "suggested_port": await manager.suggest_port(m, used),
                "missing_services": [
                    name
                    for name, req in m.requires.items()
                    if not req.optional and manager.service(name, installed) is None
                ],
            }
        )
    s = _store(request).settings()
    return {
        "apps": apps,
        "problems": cat.problems,
        "stale": cat.stale,
        "fetched_at": cat.fetched_at,
        "token_set": bool(request.app.state.settings.github_token or s.get("github_token")),
    }


async def _find(request: Request, app_id: str):
    cat = await _discovery(request).get()
    for entry in cat.apps:
        if entry.manifest.id == app_id:
            return entry.manifest
    return None


def _public_app(
    app: InstalledApp, state: dict | None, job: Job | None, update: dict | None = None
) -> dict:
    m = app.manifest
    secret_names = {s.name for s in m.settings if s.secret}
    secret_names |= m.generated_keys()
    secret_names |= {r.key_env for r in m.requires.values()}
    return {
        "id": app.id,
        "name": m.name,
        "description": m.description,
        "variant": app.variant,
        "variants": [v.model_dump() for v in m.variants],
        "image": m.image,
        "host_port": app.host_port,
        "https_host_port": app.https_host_port,
        "gpu": app.gpu,
        "provides": list(m.provides),
        "has_key": bool(m.own_key_env() and app.env.get(m.own_key_env() or "")),
        "accounts": bool(m.identity_env and app.env.get(m.identity_env)),
        "requires": list(m.requires),
        "settings": {
            k: ("••••••" if k in secret_names else v)
            for k, v in app.env.items()
            if k not in ("PUID", "PGID")
        },
        "state": (state or {}).get("state", "missing"),
        "status": (state or {}).get("status", "Container not found"),
        "stop_reason": (state or {}).get("reason"),
        "stopped_at": (state or {}).get("stopped_at"),
        "job": _job(job),
        "update_available": bool(update and update.get("available")),
        "installed_at": app.installed_at,
        "updated_at": app.updated_at,
    }


_VERSIONS: dict[str, tuple[float, str | None]] = {}
VERSION_TTL = 30


async def _versions(manager: AppManager, installed: dict[str, InstalledApp], states: dict) -> dict:
    """The version each running app reports on its health check (cached briefly)."""
    if manager.http is None:
        return {}
    now = time.time()

    async def one(app: InstalledApp) -> str | None:
        cached = _VERSIONS.get(app.id)
        if cached and now - cached[0] < VERSION_TTL:
            return cached[1]
        version = None
        try:
            url = f"http://{app.id}:{app.manifest.port}{app.manifest.health or '/health'}"
            r = await manager.http.get(url, timeout=2)
            body = r.json() if r.status_code == 200 else {}
            version = (
                str(body.get("version"))[:40]
                if isinstance(body, dict) and body.get("version")
                else None
            )
        except (httpx.HTTPError, ValueError):
            version = None
        _VERSIONS[app.id] = (now, version)
        return version

    running = [a for a in installed.values() if (states.get(a.id) or {}).get("state") == "running"]
    found = await asyncio.gather(*(one(a) for a in running))
    return {a.id: v for a, v in zip(running, found, strict=True)}


@status.get("/apps")
async def list_apps(request: Request, user: User = Depends(status_user)) -> dict:
    manager = _manager(request)
    try:
        states = await manager.status()
        docker_error = None
    except DockerError as exc:
        states, docker_error = {}, str(exc)
    installed = _store(request).apps()
    apps = [
        _public_app(a, states.get(a.id), manager.jobs.get(a.id), manager.updates.get(a.id))
        for a in installed.values()
    ]
    pending = [
        {"id": app_id, "job": _job(job)}
        for app_id, job in manager.jobs.items()
        if app_id not in installed and (not job.done or job.error)
    ]
    versions = await _versions(manager, installed, states)
    for a in apps:
        a["version"] = versions.get(a["id"])
    if user.role == "service":
        for a in apps:
            a.pop("settings", None)
    gateway = request.app.state.gateway
    ports = gateway.ports()
    for a in apps:
        a["gateway_port"] = ports.get(a["id"])
    ai = manager.service("ai", installed)
    return {
        "gateway": {"hub_port": ports.get("hub"), "names": gateway.names()} if ports else None,
        "apps": apps,
        "pending": pending,
        "docker_error": docker_error,
        "updates_checked_at": manager.updates_checked_at or None,
        "services": {"ai": {"url": ai.url, "source": ai.source} if ai else None},
    }


class InstallRequest(BaseModel):
    id: str
    variant: str | None = None
    settings: dict[str, str] = {}
    host_port: int | None = Field(default=None, ge=1, le=65535)


@admin.post("/apps", status_code=202)
async def install(request: Request, body: InstallRequest) -> dict:
    manifest = await _find(request, body.id)
    if manifest is None:
        raise HTTPException(404, "No app with that id in the catalog")
    try:
        job = await _manager(request).install(manifest, body.variant, body.settings, body.host_port)
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc
    except DockerError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"job": _job(job)}


@admin.post("/apps/check-updates")
async def check_updates(request: Request) -> dict:
    results = await _manager(request).check_updates(request.app.state.http)
    return {"updates": results}


@admin.post("/apps/update-all")
async def update_all(request: Request) -> dict:
    """Update every app with an update available: downloads in parallel, then restarts."""
    manager = _manager(request)
    ids = [
        a for a, u in manager.updates.items() if u.get("available") and a in _store(request).apps()
    ]
    manifests = {a: await _find(request, a) for a in ids}
    return {"queued": await manager.update_all(manifests)}


@status.get("/apps/history", dependencies=[Depends(status_admin)])
async def all_history(request: Request, limit: int = 100) -> dict:
    return {"events": _manager(request).history(None, min(limit, 300))}


@status.get("/apps/{app_id}/history", dependencies=[Depends(status_admin)])
async def app_history(request: Request, app_id: str, limit: int = 50) -> dict:
    return {"events": _manager(request).history(app_id, min(limit, 300))}


@admin.post("/apps/{app_id}/{action}")
async def app_action(request: Request, app_id: str, action: str) -> dict:
    manager = _manager(request)
    try:
        if action == "start":
            await manager.start(app_id)
        elif action == "stop":
            await manager.stop(app_id)
        elif action == "restart":
            await manager.restart(app_id)
        elif action == "update":
            job = await manager.update(app_id, await _find(request, app_id))
            return {"job": _job(job)}
        else:
            raise HTTPException(404, "Unknown action")
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc
    except DockerError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"ok": True}


class Customize(BaseModel):
    features: dict[str, bool] | None = None
    own_frontend: bool | None = None


@admin.get("/apps/{app_id}/customize")
async def get_customization(request: Request, app_id: str) -> dict:
    """The parts an admin can turn off, and the app's own frontend folder (AMY-87)."""
    try:
        return _manager(request).customization(app_id)
    except AppError as exc:
        raise HTTPException(404, str(exc)) from exc


@admin.put("/apps/{app_id}/customize")
async def customize(request: Request, app_id: str, body: Customize) -> dict:
    try:
        return await _manager(request).customize(app_id, body.features, body.own_frontend)
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc
    except DockerError as exc:
        raise HTTPException(502, str(exc)) from exc


@admin.delete("/apps/{app_id}")
async def uninstall(request: Request, app_id: str, delete_data: bool = False) -> dict:
    try:
        notes = await _manager(request).uninstall(app_id, delete_data)
        await request.app.state.gateway.forget(app_id)
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc
    except DockerError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"notes": notes}


@router.get("/apps/{app_id}/credentials")
async def credentials(request: Request, app_id: str, user: User = Depends(current_user)) -> dict:
    """The app's API key (the hub generated it): for scripts, and Open in older apps. Apps that
    sign people in with their hub account keep their key to admins."""
    manager = _manager(request)
    try:
        if not user.is_admin and manager.uses_identity(app_id):
            raise HTTPException(403, "Only admins can copy this app's key; Open signs you in.")
        return manager.credentials(app_id)
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/apps/{app_id}/sign-in")
async def sign_in(request: Request, app_id: str, user: User = Depends(current_user)) -> dict:
    """What Open passes to the app: a short-lived token naming you (apps with accounts), or
    the app's key (older apps)."""
    manager = _manager(request)
    try:
        if user.id == API_USER.id and manager.uses_identity(app_id):
            raise HTTPException(
                400, "The API key isn't an account: sign in to the hub to open apps."
            )
        record = request.app.state.accounts.get(user.id)
        role = request.app.state.accounts.role_in(record, app_id) if record else user.role
        return manager.sign_in(app_id, user.id, user.username, role)
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc


@status.get("/hub/logs")
async def hub_logs(request: Request, tail: int = 500, user: User = Depends(status_admin)) -> dict:
    """The hub's own log (newest last): what it did, and errors from its background jobs."""
    from app.main import hub_log

    text = hub_log(request.app.state.settings.data_dir, max(1, min(tail, 5000)))
    return {"logs": redact(text) if user.role == "service" else text}


@status.get("/hub/history")
async def hub_history(
    request: Request, limit: int = 100, user: User = Depends(status_admin)
) -> dict:
    """The hub's own events: when it started, and its watchdog failing."""
    return {"events": _manager(request).history("hub", max(1, min(limit, 300)))}


@status.get("/apps/{app_id}/logs")
async def logs(
    request: Request, app_id: str, tail: int = 200, user: User = Depends(status_admin)
) -> dict:
    try:
        text = await _manager(request).logs(app_id, max(1, min(tail, 2000)))
    except AppError as exc:
        raise HTTPException(400, str(exc)) from exc
    except DockerError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"logs": redact(text) if user.role == "service" else text}


@admin.get("/settings")
async def get_settings(request: Request) -> dict:
    s = _store(request).settings()
    env_token = bool(request.app.state.settings.github_token)
    external = s.get("services", {}).get("ai")
    return {
        "github": {
            "token_set": env_token or bool(s.get("github_token")),
            "source": "env" if env_token else ("settings" if s.get("github_token") else None),
            "username": s.get("github_user"),
            "scopes": s.get("github_scopes", []),
            "kind": s.get("github_kind"),
        },
        "external_ai": {"url": external["url"]} if external else None,
        "version": __version__,
    }


class TokenRequest(BaseModel):
    token: str = Field(min_length=10, max_length=500)


@admin.put("/settings/github")
async def save_github(request: Request, body: TokenRequest) -> dict:
    try:
        info = await token_info(request.app.state.http, body.token.strip())
    except GitHubError as exc:
        raise HTTPException(400, str(exc)) from exc
    _store(request).update_settings(
        github_token=body.token.strip(),
        github_user=info["username"],
        github_scopes=info["scopes"],
        github_kind=info["kind"],
    )
    _discovery(request).invalidate()
    return await get_settings(request)


@admin.delete("/settings/github")
async def delete_github(request: Request) -> dict:
    _store(request).update_settings(
        github_token=None, github_user=None, github_scopes=None, github_kind=None
    )
    _discovery(request).invalidate()
    return await get_settings(request)


class ServiceRequest(BaseModel):
    url: str = Field(pattern=r"^https?://", max_length=500)
    key: str = Field(min_length=4, max_length=500)


@admin.put("/settings/ai")
async def save_external_ai(request: Request, body: ServiceRequest) -> dict:
    """Connect an AI Platform the hub didn't install (e.g. one already running)."""
    url = body.url.rstrip("/")
    try:
        resp = await request.app.state.http.get(
            f"{url}/v1/models", headers={"Authorization": f"Bearer {body.key}"}, timeout=15
        )
    except httpx.HTTPError as exc:
        raise HTTPException(400, f"Couldn't reach {url}: {exc}") from exc
    if resp.status_code == 401:
        raise HTTPException(400, "That AI Platform rejected the API key")
    if resp.status_code >= 400:
        raise HTTPException(
            400, f"{url} doesn't look like an AI Platform (HTTP {resp.status_code})"
        )
    store = _store(request)
    services = store.settings().get("services", {})
    services["ai"] = {"url": url, "key": body.key}
    store.update_settings(services=services)
    return await get_settings(request)


@admin.delete("/settings/ai")
async def delete_external_ai(request: Request) -> dict:
    store = _store(request)
    services = store.settings().get("services", {})
    services.pop("ai", None)
    store.update_settings(services=services)
    return await get_settings(request)
