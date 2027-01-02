"""Application entrypoint: ``uvicorn app.main:create_app --factory``."""

import asyncio
import contextlib
import logging
import logging.handlers
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from amy_common.backup import apply_pending_restore
from fastapi import FastAPI, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import (
    __version__,
    appearance_routes,
    auth_routes,
    backup_routes,
    gateway_routes,
    home,
    linked_routes,
    links_routes,
    mail_routes,
    notify_routes,
    personal_routes,
    routes,
    service_routes,
)
from app.appearance import Appearance
from app.apps import AppManager
from app.audit import Audit
from app.auth import Accounts
from app.backups import Backups
from app.catalog import Discovery
from app.config import Settings, get_settings
from app.docker import Docker
from app.gateway import Gateway
from app.home import Signup
from app.links import Links
from app.mail import HubMail, PasswordResets
from app.notify import Deliveries
from app.personal import Devices, Preferences
from app.security import load_or_create_api_key
from app.service_accounts import ServiceAccounts
from app.store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def create_app(
    settings: Settings | None = None,
    docker: Docker | None = None,
    http: httpx.AsyncClient | None = None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        checker = (
            asyncio.create_task(_check_updates_regularly(app))
            if settings.update_check_hours > 0
            else None
        )
        log_file = _log_to_file(settings.data_dir)
        app.state.apps.record("hub", "started", f"The hub {__version__} started")
        watcher = asyncio.create_task(_watch_apps(app))
        follower = asyncio.create_task(app.state.apps.follow_docker_events())
        joiner = asyncio.create_task(_join_network(app))
        backer = asyncio.create_task(_back_up_daily(app))
        courier = asyncio.create_task(app.state.deliveries.run())
        postman = asyncio.create_task(app.state.mail.run())
        yield
        for task in (checker, watcher, follower, joiner, backer, courier, postman):
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
        await app.state.docker.close()
        await app.state.http.aclose()
        if log_file:
            logging.getLogger().removeHandler(log_file)
            log_file.close()

    restored = apply_pending_restore(settings.data_dir, exclude=["backups"])
    if restored:
        logging.getLogger(__name__).info("Restored the hub's data from a backup")
    app = FastAPI(title="Amy-WorkspAIce Hub", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.api_key = load_or_create_api_key(settings)
    app.state.http = http or httpx.AsyncClient(timeout=30)
    app.state.docker = docker or Docker(settings.docker_host)
    app.state.store = Store(settings.data_dir)
    app.state.accounts = Accounts(app.state.store)
    app.state.audit = Audit(app.state.store)
    app.state.appearance = Appearance(app.state.store, settings.data_dir)
    app.state.apps = AppManager(settings, app.state.docker, app.state.store, app.state.http)
    app.state.preferences = Preferences(app.state.store)
    app.state.devices = Devices(app.state.store)
    app.state.apps.prefs_of = app.state.preferences.resolve
    app.state.apps.devices_of = app.state.devices.of
    app.state.apps.device_people = lambda: [
        (uid, u["username"])
        for uid in app.state.devices.people()
        if (u := app.state.accounts.get(uid)) is not None
    ]
    app.state.apps.started_hooks.append(app.state.apps.devices_to_started)
    app.state.apps.adopt_linked()
    app.state.linked_fixed = app.state.apps.outside.repair()
    app.state.service_accounts = ServiceAccounts(
        app.state.store, app.state.apps, app.state.accounts, app.state.audit
    )
    app.state.service_accounts.scope_older_grants()
    app.state.signup = Signup(app.state.store)
    app.state.deliveries = Deliveries(
        app.state.store,
        app.state.accounts,
        app.state.apps.outside,
        None,
        app.state.apps,
        app.state.http,
    )
    app.state.gateway = Gateway(settings, app.state.docker, app.state.store, app.state.apps)
    app.state.deliveries.gateway = app.state.gateway
    app.state.links = Links(app.state.store, app.state.apps, app.state.gateway, app.state.http)
    app.state.mail = HubMail(app.state.store, app.state.apps.outside, app.state.apps,
                             app.state.accounts, app.state.gateway, app.state.http)  # fmt: skip
    app.state.resets = PasswordResets(app.state.store)
    app.state.deliveries.mail = app.state.mail
    app.state.backups = Backups(settings, app.state.store, app.state.apps)
    app.state.discovery = Discovery(
        app.state.http,
        settings.github_org,
        settings.app_topic,
        settings.data_dir,
        token=lambda: settings.github_token or app.state.store.settings().get("github_token"),
        ttl_seconds=settings.catalog_ttl_minutes * 60,
    )

    app.add_middleware(GZipMiddleware, minimum_size=2048)
    app.include_router(routes.public)
    app.include_router(service_routes.bots)
    app.include_router(service_routes.admin)
    app.include_router(gateway_routes.public)
    app.include_router(gateway_routes.admin)
    app.include_router(linked_routes.admin)
    app.include_router(backup_routes.admin)
    app.include_router(routes.status)
    app.include_router(routes.router)
    app.include_router(routes.admin)
    app.include_router(auth_routes.public)
    app.include_router(home.home)
    app.include_router(home.people)
    app.include_router(notify_routes.apps)
    app.include_router(links_routes.router)
    app.include_router(notify_routes.home)
    app.include_router(personal_routes.home)
    app.include_router(mail_routes.apps)
    app.include_router(mail_routes.home)
    app.include_router(home.admin)
    app.include_router(auth_routes.users)
    app.include_router(appearance_routes.public)
    app.include_router(appearance_routes.mine)
    app.include_router(appearance_routes.admin)
    _mount_frontend(app, settings)
    return app


async def _join_network(app: FastAPI) -> None:
    """Join the suite network, connect the apps to the AI Platform (which needs it), and give
    apps any linked address that was cleaned at start (AMY-258)."""
    try:
        if await app.state.apps.join_suite_network():
            await app.state.apps.connect_apps()
        for kind_id in getattr(app.state, "linked_fixed", []):
            await app.state.apps.relink(kind_id)
        app.state.linked_fixed = []
        if app.state.gateway.config()["enabled"]:
            await app.state.gateway.apply()
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).exception("Couldn't join the suite network")


async def _back_up_daily(app: FastAPI) -> None:
    """Every few minutes, start the daily backup once it's due (Settings > Backups)."""
    await asyncio.sleep(60)
    while True:
        try:
            backups = app.state.backups
            if backups.due() and not (backups.running and not backups.running.done()):
                backups.start()
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception("Backup check failed")
        await asyncio.sleep(300)


async def _check_updates_regularly(app: FastAPI) -> None:
    """Look for app updates shortly after start, then every few hours."""
    await asyncio.sleep(20)
    while True:
        try:
            await app.state.apps.prune_images()
            await app.state.apps.check_updates(app.state.http)
            await app.state.apps.connect_apps()
            await app.state.service_accounts.sync_all()
        except Exception:  # noqa: BLE001
            logging.getLogger(__name__).exception("Update check failed")
        await asyncio.sleep(app.state.settings.update_check_hours * 3600)


LOG_NAME = "hub.log"


def _log_to_file(data_dir: Path) -> logging.Handler | None:
    """Keep the hub's own log in ``<data>/logs/hub.log`` (two 1 MB files), so it survives
    restarts and admins and bots with logs:read can read it (``GET /api/hub/logs``)."""
    try:
        folder = Path(data_dir) / "logs"
        folder.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            folder / LOG_NAME, maxBytes=1 << 20, backupCount=1, encoding="utf-8"
        )
    except OSError:
        logging.getLogger(__name__).exception("Can't keep the hub's log in a file")
        return None
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    return handler


def hub_log(data_dir: Path, tail: int) -> str:
    """The last ``tail`` lines of the hub's own log."""
    folder = Path(data_dir) / "logs"
    lines: list[str] = []
    for name in (f"{LOG_NAME}.1", LOG_NAME):
        path = folder / name
        if path.exists():
            lines += path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-tail:])


async def _watch_apps(app: FastAPI) -> None:
    """Every minute, start apps that failed to start (see AppManager.watch). A failure is
    written to the history too (once per different error), not only the log."""
    await asyncio.sleep(30)
    last = ""
    while True:
        try:
            await app.state.apps.watch()
            last = ""
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).exception("App watchdog failed")
            text = f"{exc.__class__.__name__}: {exc}"
            if text != last:
                last = text
                app.state.apps.record("hub", "watchdog failed", text)
        await asyncio.sleep(60)


def _mount_frontend(app: FastAPI, settings: Settings) -> None:
    """Serve the built React app, falling back to index.html for client-side routes."""
    static = settings.static_dir
    index = static / "index.html"
    if not index.exists():
        return

    if (static / "assets").is_dir():
        app.mount("/assets", ImmutableStaticFiles(directory=static / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str) -> FileResponse:
        if path.split("/", 1)[0] in ("api", "mcp"):
            raise HTTPException(404, "Not found")
        candidate = (static / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(static.resolve()):
            return FileResponse(candidate, headers=NO_CACHE)
        return FileResponse(index, headers=NO_CACHE)


NO_CACHE = {"Cache-Control": "no-cache"}


class ImmutableStaticFiles(StaticFiles):
    """Vite bundles have content hashes in their names, so they can be cached forever."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response
