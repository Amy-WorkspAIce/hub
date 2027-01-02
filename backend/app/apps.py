"""Installing and running apps as containers, and wiring them together.

Each app runs as ``<prefix><id>`` (e.g. ``amy-ai-platform``) on the shared suite network,
where other apps reach it by its id as hostname (``http://ai-platform:8484``). Installing
an app that *provides* a service generates its API key; installing one that *requires* it
gets the provider's URL and key in its environment. Nothing to copy between apps.
"""

import asyncio
import contextlib
import hmac
import logging
import secrets
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.config import Settings
from app.docker import Docker, DockerError
from app.identity import access_token, event_token, sign_in_token
from app.linked import KINDS, Linked
from app.manifest import AppManifest
from app.registry import RegistryError, remote_digest
from app.store import InstalledApp, Store

HUB_URL_ENV = "AMY_HUB_URL"

log = logging.getLogger(__name__)


def stop_reason(state: dict) -> str:
    """Why a container isn't running, from ``docker inspect``'s State."""
    if state.get("Error"):
        return f"Couldn't start: {state['Error']}"
    if state.get("OOMKilled"):
        return "Ran out of memory"
    if state.get("Status") == "created":
        return "Never started"
    code = state.get("ExitCode")
    if code in (None, 0, 143):
        return "Stopped"
    if code == 137:
        return "Killed (exit code 137: out of memory, or stopped forcefully)"
    return f"Exited with code {code}"


DEFAULT_ICON = "https://raw.githubusercontent.com/Amy-WorkspAIce/brand/main/logos/amy-workspaice-app-icon-512.png"
FRONTEND_DIR = "/app/custom"
LABEL = "amy.hub.app"


def _span(seconds: float) -> str:
    if seconds >= 3600:
        hours = round(seconds / 3600)
        return f"{hours} hour{'s' if hours != 1 else ''}"
    minutes = max(1, round(seconds / 60))
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def new_key() -> str:
    return "amy-" + secrets.token_urlsafe(32)


def free_from(port: int, used: set[int]) -> int:
    """The first port at or after ``port`` that nothing uses."""
    while port in used:
        port += 1
    return port


class AppError(Exception):
    """A problem the user can fix (shown as a 400)."""


@dataclass
class Job:
    app_id: str
    action: str
    phase: str = "Starting"
    completed: int = 0
    total: int = 0
    done: bool = False
    error: str | None = None
    warning: str | None = None
    started_at: float = field(default_factory=time.time)
    waiting: Callable[[], str] | None = field(default=None, repr=False)

    def shown_phase(self) -> str:
        return self.phase + (self.waiting() if self.waiting else "")


@dataclass
class ServiceEndpoint:
    url: str
    key: str
    source: str


class AppManager:
    CONNECT_TRIES = 8
    CONNECT_WAIT = 15.0

    def __init__(
        self,
        settings: Settings,
        docker: Docker,
        store: Store,
        http: httpx.AsyncClient | None = None,
    ):
        self.settings = settings
        self.docker = docker
        self.store = store
        self.http = http
        self.started_hooks: list = []
        self.prefs_of = lambda user_id: {}
        self.devices_of = lambda user_id: []
        self.device_people = lambda: []
        self.jobs: dict[str, Job] = {}
        self._tasks: set[asyncio.Task] = set()
        self.updates: dict[str, dict] = {}
        self.linked: set[str] = set()
        self.outside = Linked(store)
        self.revivals: dict[str, tuple[int, float]] = {}
        self.updates_checked_at: float = 0
        self.seen: dict[str, str] = {}
        self.expected: dict[str, tuple[float, str]] = {}
        self.last_kill: dict[str, float] = {}
        self.watch_errors: dict[str, str] = {}
        self.removing: set[str] = set()
        self.hub_name: str | None = None
        self._slots = {
            "download": asyncio.Semaphore(self.DOWNLOADS_AT_ONCE),
            "restart": asyncio.Semaphore(self.RESTARTS_AT_ONCE),
        }
        self._busy: dict[str, dict[str, Job]] = {"download": {}, "restart": {}}

    HISTORY_KEEP = 300

    def record(self, app_id: str, kind: str, detail: str) -> None:
        """Note something that happened to an app (stopped, went missing, was repaired...),
        kept in ``history.json`` so problems can be traced after the fact."""
        entry = {"at": time.time(), "app": app_id, "kind": kind, "detail": detail}
        log.info("%s: %s (%s)", app_id, kind, detail)

        def add(data: dict) -> None:
            events = data.setdefault("events", [])
            events.append(entry)
            del events[: -self.HISTORY_KEEP]

        self.store.update("history.json", add)

    def expect(self, app_id: str, why: str) -> None:
        """The hub is about to stop, recreate or remove an app's container: Docker's events
        for it in the next few minutes are the hub's own doing (see ``on_docker_event``)."""
        self.expected[app_id] = (time.time(), why)

    EXPECT_FOR = 300

    def _by_hub(self, app_id: str, at: float) -> str | None:
        when, why = self.expected.get(app_id, (0.0, ""))
        return why if -2 <= at - when < self.EXPECT_FOR else None

    def on_docker_event(self, event: dict) -> None:
        """Note in the history what Docker did to an app's container, so a container that
        disappears can be traced: removed by the hub (and why) or by something else on the
        server (a cleanup or backup job, another tool), and when."""
        attrs = (event.get("Actor") or {}).get("Attributes") or {}
        app_id = attrs.get(LABEL)
        if not app_id:
            return
        action = (event.get("Action") or event.get("status") or "").split(":")[0]
        nano = event.get("timeNano")
        at = int(nano) / 1e9 if nano else float(event.get("time") or time.time())
        hub = self._by_hub(app_id, at)
        clock = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(at)) + "Z"
        if action == "destroy":
            if hub:
                self.record(app_id, "container removed", f"The hub removed it at {clock} ({hub})")
            else:
                self.record(
                    app_id,
                    "removed outside the hub",
                    f"Its container was removed at {clock} by something other than the hub "
                    "(no update, repair or removal was running here). Look for a cleanup, "
                    "backup or update job on the server that runs at that time.",
                )
        elif action == "kill" and not hub:
            self.last_kill[app_id] = at
            self.record(
                app_id,
                "stopped outside the hub",
                f"Docker sent it {attrs.get('signal') or 'a signal'} at {clock}, asked by "
                "something other than the hub",
            )
        elif action == "die" and not hub and at - self.last_kill.get(app_id, 0) > 60:
            self.record(
                app_id, "crashed", f"Its process ended by itself at {clock} with code "
                f"{attrs.get('exitCode', '?')}"
            )  # fmt: skip
        elif action == "oom":
            self.record(app_id, "out of memory", f"Docker reported it ran out of memory at {clock}")

    async def follow_docker_events(self) -> None:
        """Keep reading Docker's events for app containers (reconnecting, without missing
        or repeating any) and record them."""
        since = time.time()
        last = 0
        while True:
            try:
                async for ev in self.docker.events(
                    {"type": ["container"], "label": [LABEL],
                     "event": ["destroy", "kill", "die", "oom"]}, since,
                ):  # fmt: skip
                    nano = int(ev.get("timeNano") or 0)
                    if nano and nano <= last:
                        continue
                    last = nano or last
                    since = float(ev.get("time") or since)
                    try:
                        self.on_docker_event(ev)
                    except Exception:  # noqa: BLE001
                        log.exception("Couldn't record a Docker event")
            except DockerError as exc:
                log.warning("Docker's event stream stopped: %s", exc)
            await asyncio.sleep(10)

    def history(self, app_id: str | None = None, limit: int = 50) -> list[dict]:
        events = self.store.read("history.json").get("events", [])
        if app_id:
            events = [e for e in events if e.get("app") == app_id]
        return list(reversed(events[-limit:]))

    def container(self, app_id: str) -> str:
        return f"{self.settings.container_prefix}{app_id}"

    def service(
        self, name: str, apps: dict[str, InstalledApp] | None = None
    ) -> ServiceEndpoint | None:
        """Where a service (e.g. "ai") is: an installed app that provides it, else an
        external one configured in Settings."""
        for app in (apps if apps is not None else self.store.apps()).values():
            provided = app.manifest.provides.get(name)
            if provided and app.env.get(provided.key_env):
                return ServiceEndpoint(
                    url=f"http://{app.id}:{app.manifest.port}",
                    key=app.env[provided.key_env],
                    source=app.id,
                )
        external = self.store.settings().get("services", {}).get(name)
        if external and external.get("url") and external.get("key"):
            return ServiceEndpoint(url=external["url"], key=external["key"], source="external")
        return None

    async def join_suite_network(self) -> bool:
        """Put the hub's own container on the suite network, so it can reach apps by name
        (http://ai-platform:8484). Templates start the hub on the default bridge network.
        True if it joined now; False if it already was on it or isn't running in Docker."""
        if not Path("/.dockerenv").exists() and not self.settings.hub_container:
            return False
        await self.docker.ensure_network(self.settings.network)
        names = [self.settings.hub_container] if self.settings.hub_container else []
        names += [socket.gethostname(), "amy-hub"]
        for name in names:
            info = await self.docker.inspect(name) if name else None
            if info is not None:
                self.hub_name = (info.get("Name") or name).lstrip("/")
                joined = await self.docker.join_network(self.settings.network, name)
                if joined:
                    log.info("Joined the %s network to reach the apps", self.settings.network)
                return joined
        log.warning(
            "Couldn't find the hub's own container to join %s; set AMY_HUB_CONTAINER",
            self.settings.network,
        )
        return False

    def _mcp_apps(self, only: str | None = None) -> list[InstalledApp]:
        return [
            a
            for a in self.store.apps().values()
            if a.manifest.mcp and (only is None or a.id == only)
        ]

    async def connect_apps(self, only: str | None = None) -> bool:
        """Register apps that serve MCP with the AI Platform, so chat can use their tools.
        Turning one off in the AI Platform lasts: only its URL, name and key are sent. Returns
        False if the AI Platform couldn't be reached."""
        ai = self.service("ai")
        apps = self._mcp_apps(only)
        if ai is None or self.http is None or not apps:
            return True
        for app in apps:
            key_env = app.manifest.own_key_env()
            body = {
                "name": app.manifest.name,
                "url": f"http://{app.id}:{app.manifest.port}{app.manifest.mcp}",
                "api_key": app.env.get(key_env, "") if key_env else "",
                "source": "hub",
            }
            try:
                resp = await self.http.put(
                    f"{ai.url}/api/connectors/{app.id}",
                    json=body,
                    headers={"Authorization": f"Bearer {ai.key}"},
                    timeout=30,
                )
            except httpx.HTTPError as exc:
                log.warning("Couldn't reach the AI Platform to connect %s: %s", app.id, exc)
                return False
            if resp.status_code >= 400:
                log.warning("The AI Platform didn't take %s: %s", app.id, resp.text[:200])
                continue
            self._note_linked(app.id, resp)
        return True

    def _note_linked(self, app_id: str, resp: httpx.Response) -> None:
        """Remember that the AI Platform has this app. If it says it had to add an app this hub
        had already connected since it started, the AI Platform lost it: warn and record it
        (AMY-127). AI Platforms older than 0.37 don't say, so nothing is recorded for them."""
        try:
            created = bool(resp.json().get("created"))
        except (ValueError, AttributeError):
            created = False
        if created and app_id in self.linked:
            log.warning("The AI Platform had lost %s; connected it again", app_id)
            self.record(
                app_id,
                "re-connected",
                "The AI Platform had lost this app's connection; the hub connected it again",
            )
        self.linked.add(app_id)

    def _connect_soon(self, app: InstalledApp) -> None:
        """After an app (re)starts: connect it, or everything if it's the AI Platform. Also
        runs the ``started_hooks`` (e.g. pushing service accounts to it)."""
        for hook in self.started_hooks:
            self._spawn(hook(app))
        if "ai" in app.manifest.provides:
            only = None
        elif app.manifest.mcp:
            only = app.id
        else:
            return

        async def run() -> None:
            for attempt in range(self.CONNECT_TRIES):
                if attempt:
                    await asyncio.sleep(self.CONNECT_WAIT)
                if await self.connect_apps(only):
                    return

        self._spawn(run())

    async def _disconnect(self, app: InstalledApp) -> None:
        self.linked.discard(app.id)
        ai = self.service("ai")
        if not app.manifest.mcp or ai is None or self.http is None:
            return
        try:
            await self.http.delete(
                f"{ai.url}/api/connectors/{app.id}",
                headers={"Authorization": f"Bearer {ai.key}"},
                timeout=15,
            )
        except httpx.HTTPError as exc:
            log.info("Couldn't remove %s from the AI Platform: %s", app.id, exc)

    async def used_ports(self) -> set[int]:
        ports = set()
        for c in await self.docker.containers():
            for p in c.get("Ports") or []:
                if p.get("PublicPort"):
                    ports.add(int(p["PublicPort"]))
        return ports

    async def suggest_port(self, manifest: AppManifest, used: set[int] | None = None) -> int:
        used = used if used is not None else await self.used_ports()
        return free_from(manifest.port, used)

    async def gpu_mode(self) -> str | None:
        """How to give containers the GPU: the nvidia runtime (Unraid's Nvidia plugin) or
        a device request (nvidia-container-toolkit, Docker Desktop). None if unknown."""
        try:
            info = await self.docker.info()
        except DockerError:
            return None
        if "nvidia" in (info.get("Runtimes") or {}):
            return "runtime"
        return "device-request"

    async def install(
        self,
        manifest: AppManifest,
        variant_id: str | None,
        values: dict[str, str],
        host_port: int | None,
    ) -> Job:
        if not manifest.available:
            raise AppError(f"{manifest.name} isn't available to install yet")
        if self.store.get_app(manifest.id):
            raise AppError(f"{manifest.name} is already installed")
        if manifest.id in self.jobs and not self.jobs[manifest.id].done:
            raise AppError(f"{manifest.name} is already being installed")
        try:
            variant = manifest.variant(variant_id)
        except KeyError:
            raise AppError(f"Unknown variant '{variant_id}'") from None

        env: dict[str, str] = {}
        for s in manifest.settings:
            if s.variants and variant.id not in s.variants:
                continue
            value = (values.get(s.name) or s.default or "").strip()
            if s.required and not value:
                raise AppError(f"{s.label} is required")
            if value:
                env[s.name] = value
        for name in manifest.generated_keys():
            env[name] = new_key()
        for name, req in manifest.requires.items():
            endpoint = self.service(name)
            if endpoint is None:
                if req.optional:
                    continue
                raise AppError(
                    f"{manifest.name} needs the {name.upper()} service. Install the app that "
                    "provides it first, or connect an existing one in Settings."
                )
            env[req.url_env], env[req.key_env] = endpoint.url, endpoint.key
        if self.settings.puid is not None:
            env["PUID"] = str(self.settings.puid)
        if self.settings.pgid is not None:
            env["PGID"] = str(self.settings.pgid)

        used = await self.used_ports()
        port = host_port or await self.suggest_port(manifest, used)
        if port in used:
            raise AppError(f"Port {port} is already used by another container")

        app = InstalledApp(
            id=manifest.id, manifest=manifest, variant=variant.id, host_port=port, env=env,
            gpu=variant.gpu,
        )  # fmt: skip
        if manifest.https_port:
            app.https_host_port = free_from(manifest.https_port, used | {port})
        self.adopt_linked({app.id: app})
        job = Job(manifest.id, "install")
        self.jobs[manifest.id] = job
        self._spawn(self._install(app, job))
        return job

    async def _install(self, app: InstalledApp, job: Job) -> None:
        try:
            async with self._slot("download", app.id, job):
                await self._pull(app, job)
            job.phase = "Creating container"
            await self.docker.ensure_network(self.settings.network)
            await self._create(app, job)
            self.store.save_app(app)
            job.phase = "Starting"
            await self.docker.start(self.container(app.id))
            await self._wire_dependents(app, job)
            job.phase = "Installed"
            self._connect_soon(app)
        except (DockerError, AppError) as exc:
            job.error = str(exc)
            self.expect(app.id, "its install failed")
            await self._remove_container(self.container(app.id))
        finally:
            job.done = True

    PULL_STALL = 600.0
    PULL_LIMIT = 3 * 3600.0
    PULL_CHECK = 5.0
    RESTART_LIMIT = 600.0

    async def _pull(self, app: InstalledApp, job: Job) -> None:
        """Download the app's image. It's given up if nothing new arrives for ``PULL_STALL``
        seconds, or it takes longer than ``PULL_LIMIT``; the app keeps its old image."""
        variant = app.manifest.variant(app.variant)
        job.phase = f"Downloading {app.manifest.image}:{variant.tag}"
        started = time.monotonic()
        moved = [started, -1]

        def progress(status: str, completed: int, total: int) -> None:
            job.completed, job.total = completed, total
            if completed != moved[1]:
                moved[:] = [time.monotonic(), completed]

        pull = asyncio.ensure_future(
            self.docker.pull(app.manifest.image, variant.tag, self._registry_auth(app), progress)
        )
        try:
            while not pull.done():
                await asyncio.wait({pull}, timeout=self.PULL_CHECK)
                if pull.done():
                    break
                now = time.monotonic()
                if now - moved[0] > self.PULL_STALL:
                    raise AppError(
                        f"The download stalled: nothing new arrived for {_span(self.PULL_STALL)}"
                    )
                if now - started > self.PULL_LIMIT:
                    raise AppError(f"The download took longer than {_span(self.PULL_LIMIT)}")
            pull.result()
        finally:
            if not pull.done():
                pull.cancel()
                await asyncio.gather(pull, return_exceptions=True)

    @contextlib.asynccontextmanager
    async def _slot(self, kind: str, app_id: str, job: Job):
        """Take one of the few download or restart slots. While it waits, the row says what
        it's waiting for (and how far those downloads are)."""
        slots = self._slots[kind]
        if slots.locked():
            waits = (
                "Waiting to download" if kind == "download" else "Downloaded, waiting to restart"
            )
            job.phase = waits
            job.waiting = lambda: self._behind(kind)
        async with slots:
            job.waiting = None
            self._busy[kind][app_id] = job
            try:
                yield
            finally:
                self._busy[kind].pop(app_id, None)

    def _behind(self, kind: str) -> str:
        busy = self._busy[kind]
        if not busy:
            return ""
        if kind == "download":
            names = [
                f"{a} {round(j.completed * 100 / j.total)}%" if j.total else a
                for a, j in busy.items()
            ]
            return f" (after {', '.join(names)})"
        return f" (after {', '.join(busy)} restarting)"

    def _registry_auth(self, app: InstalledApp) -> dict | None:
        """GHCR credentials from the GitHub token, so private apps' images can be pulled."""
        if not app.manifest.image.startswith("ghcr.io/"):
            return None
        s = self.store.settings()
        token = self.settings.github_token or s.get("github_token")
        if not token:
            return None
        return {
            "username": s.get("github_user") or "amy-hub",
            "password": token,
            "serveraddress": "ghcr.io",
        }

    CREATE_WAIT = 30.0
    CREATE_POLL = 0.5

    async def _create(self, app: InstalledApp, job: Job, keep_running: bool = False) -> bool:
        """Make the app's container from its saved settings, removing any old one first. Used
        by install, update, repair and re-wiring alike. If Docker still has the name (the old
        container is still being removed, or something else just made it again), wait for it
        to go, removing it again, and retry for up to ``CREATE_WAIT`` seconds (AMY-125). With
        ``keep_running`` (repairs), a running container that came back meanwhile is kept:
        returns False then, True when a new container was made."""
        name = self.container(app.id)
        self.expect(app.id, f"making its container again: {job.action}")
        await self._remove_container(name)
        mode = await self.gpu_mode() if app.gpu else None
        deadline = time.monotonic() + self.CREATE_WAIT
        while True:
            try:
                await self._create_container(app, job, name, mode)
                return True
            except DockerError as exc:
                if exc.status != 409 or time.monotonic() >= deadline:
                    raise
            info = await self.docker.inspect(name)
            if keep_running and info and (info.get("State") or {}).get("Running"):
                return False
            await self._remove_container(name)
            await asyncio.sleep(self.CREATE_POLL)

    async def _remove_container(self, name: str) -> None:
        """Force-remove a container; one that Docker is already removing counts as removed."""
        try:
            await self.docker.remove(name)
        except DockerError as exc:
            if exc.status != 409:
                raise

    async def _create_container(
        self, app: InstalledApp, job: Job, name: str, mode: str | None
    ) -> None:
        try:
            await self.docker.create(name, self.container_config(app, mode))
        except DockerError as exc:
            if (
                not mode
                or "device driver" not in str(exc).lower()
                and "runtime" not in str(exc).lower()
            ):
                raise
            await self.docker.create(name, self.container_config(app, None))
            job.warning = f"No usable GPU found ({exc}); installed without GPU access."

    def _env(self, app: InstalledApp) -> dict[str, str]:
        """The app's environment, plus the hub's time zone unless the app sets its own."""
        env = app.env
        if app.own_frontend:
            env = {**env, "AMY_STATIC_DIR": FRONTEND_DIR}
        hub_url = f"http://{self.hub_name or 'amy-hub'}:8480"
        if app.manifest.home:
            env = {**env, app.manifest.home.url_env: hub_url}
        if app.manifest.acts_for_people:
            env = {**env, app.manifest.acts_for_people.url_env: hub_url}
        if app.manifest.identity_env and HUB_URL_ENV not in env:
            env = {**env, HUB_URL_ENV: hub_url}
        if app.manifest.uses:
            env = {**env, **self.outside.env_for(app.manifest, app.id, env)}
        if self.settings.tz and "TZ" not in env:
            return {"TZ": self.settings.tz, **env}
        return env

    def container_config(self, app: InstalledApp, gpu_mode: str | None) -> dict:
        m = app.manifest
        variant = m.variant(app.variant)
        port = f"{m.port}/tcp"
        bindings = {port: [{"HostPort": str(app.host_port)}]}
        if m.https_port and app.https_host_port:
            bindings[f"{m.https_port}/tcp"] = [{"HostPort": str(app.https_host_port)}]
        host: dict = {
            "PortBindings": bindings,
            "RestartPolicy": {"Name": "unless-stopped"},
            "NetworkMode": self.settings.network,
        }
        if m.data:
            if self.settings.apps_dir:
                host["Binds"] = [f"{self.settings.apps_dir.rstrip('/')}/{app.id}:{m.data}"]
            else:
                host["Mounts"] = [
                    {"Type": "volume", "Source": self.volume(app.id), "Target": m.data}
                ]
        if app.own_frontend:
            where = self.frontend_location(app.id)
            if self.settings.apps_dir:
                host.setdefault("Binds", []).append(f"{where}:{FRONTEND_DIR}:ro")
            else:
                host.setdefault("Mounts", []).append(
                    {"Type": "volume", "Source": where, "Target": FRONTEND_DIR, "ReadOnly": True}
                )
        if gpu_mode == "runtime":
            host["Runtime"] = "nvidia"
        elif gpu_mode == "device-request":
            host["DeviceRequests"] = [{"Driver": "", "Count": -1, "Capabilities": [["gpu"]]}]
        return {
            "Image": f"{m.image}:{variant.tag}",
            "Env": [f"{k}={v}" for k, v in sorted(self._env(app).items())],
            "ExposedPorts": {p: {} for p in bindings},
            "Labels": {
                LABEL: app.id,
                "amy.hub.variant": variant.id,
                "net.unraid.docker.icon": m.icon or DEFAULT_ICON,
                "net.unraid.docker.webui": f"http://[IP]:[PORT:{app.host_port}]/",
            },
            "HostConfig": host,
            "NetworkingConfig": {"EndpointsConfig": {self.settings.network: {"Aliases": [app.id]}}},
        }

    def volume(self, app_id: str) -> str:
        return f"{self.settings.container_prefix}{app_id}-data"

    def frontend_location(self, app_id: str) -> str:
        """Where an app's own frontend lives: a folder under the apps folder, or a volume."""
        if self.settings.apps_dir:
            return f"{self.settings.apps_dir.rstrip('/')}/{app_id}-frontend"
        return f"{self.settings.container_prefix}{app_id}-frontend"

    def feature_map(self, app_id: str | None) -> dict[str, bool]:
        """Feature id -> on, for the app's theme. Empty for apps that aren't installed."""
        app = self.store.get_app(app_id) if app_id else None
        if app is None:
            return {}
        return {f.id: app.features.get(f.id, f.default) for f in app.manifest.features}

    def port_map(self) -> dict[str, dict]:
        """App id -> its ports, so one app's page can link into another (AMY-197)."""
        return {
            a.id: {"port": a.host_port, "https_port": a.https_host_port}
            for a in self.store.apps().values()
        }

    def create_map(self) -> dict[str, dict]:
        """App id -> its name and what it makes from the New menu (AMY-267), for apps that sign
        people in (the New menu makes things as the person)."""
        return {
            a.id: {"name": a.manifest.name,
                   "kinds": [k.model_dump() for k in a.manifest.create.kinds]}
            for a in self.store.apps().values()
            if a.manifest.create and a.manifest.create.kinds and self.uses_identity(a.id)
        }  # fmt: skip

    def customization(self, app_id: str) -> dict:
        app = self._get(app_id)
        return {
            "features": [
                {**f.model_dump(), "on": app.features.get(f.id, f.default)}
                for f in app.manifest.features
            ],
            "own_frontend": app.own_frontend,
            "frontend_location": self.frontend_location(app_id),
            "frontend_kind": "folder" if self.settings.apps_dir else "volume",
        }

    async def customize(self, app_id: str, features: dict[str, bool] | None = None,
                        own_frontend: bool | None = None) -> dict:  # fmt: skip
        """Turn parts on or off (apps pick it up with the theme, no restart), and switch the
        app's own frontend folder on or off (that recreates the container)."""
        app = self._get(app_id)
        if features is not None:
            known = {f.id for f in app.manifest.features}
            unknown = sorted(set(features) - known)
            if unknown:
                raise AppError(f"{app.manifest.name} has no part called {', '.join(unknown)}.")
            app.features = {**app.features, **features}
            off = sorted(k for k, v in features.items() if not v)
            self.record(app_id, "customized", "Turned off: " + (", ".join(off) or "nothing"))
        recreate = own_frontend is not None and own_frontend != app.own_frontend
        if own_frontend is not None:
            app.own_frontend = own_frontend
        self.store.save_app(app)
        if recreate:
            await self.recreate(app, "Own frontend " + ("on" if own_frontend else "off"))
        return self.customization(app_id)

    def _get(self, app_id: str) -> InstalledApp:
        app = self.store.get_app(app_id)
        if app is None:
            raise AppError("That app isn't installed")
        return app

    async def start(self, app_id: str) -> None:
        app = self._get(app_id)
        if await self.docker.inspect(self.container(app_id)) is None:
            await self.recreate(app, "Started while its container was missing")
            return
        await self.docker.start(self.container(app_id))
        self._connect_soon(app)

    async def recreate(self, app: InstalledApp, why: str) -> None:
        """Make an installed app's container again from its saved settings (its data lives
        in its volume, so nothing is lost), downloading the image first if it's gone."""
        job = Job(app.id, "repair")
        try:
            await self.docker.ensure_network(self.settings.network)
            self.expect(app.id, f"repair: {why}")
            try:
                made = await self._create(app, job, keep_running=True)
            except DockerError as exc:
                if exc.status != 404:
                    raise
                await self._pull(app, job)
                made = await self._create(app, job, keep_running=True)
            if made:
                await self.docker.start(self.container(app.id))
        except (DockerError, AppError) as exc:
            self.record(app.id, "repair failed", f"{why}; couldn't recreate it: {exc}")
            raise
        detail = "recreated its container" if made else "it was already running again"
        self.record(app.id, "repaired", f"{why}; {detail}")
        self._connect_soon(app)

    async def stop(self, app_id: str) -> None:
        self._get(app_id)
        self.expect(app_id, "stopped from the hub")
        await self.docker.stop(self.container(app_id))

    async def restart(self, app_id: str) -> None:
        app = self._get(app_id)
        self.expect(app_id, "restarted from the hub")
        await self.docker.restart(self.container(app_id))
        self._connect_soon(app)

    async def update(self, app_id: str, manifest: AppManifest | None = None) -> Job:
        """Pull the latest image and recreate the container with the same settings and data.
        A newer manifest (from the catalog) is adopted, keeping existing keys and values."""
        app, job = await self._prepare_update(app_id, manifest)

        self._spawn(self._run_update(app, job))
        return job

    async def _run_update(self, app: InstalledApp, job: Job) -> bool:
        """Download, then restart as soon as a restart slot is free. Apps don't wait for
        each other: one that uses a service another app is updating restarts against the
        running version and is connected again when that one is back."""
        try:
            async with self._slot("download", app.id, job):
                ok = await self._download(app, job)
            if not ok:
                return False
            async with self._slot("restart", app.id, job):
                return await self._swap(app, job)
        except Exception as exc:  # noqa: BLE001
            log.exception("Updating %s failed", app.id)
            job.error = job.error or str(exc)
            return False
        finally:
            job.done = True

    async def _prepare_update(
        self, app_id: str, manifest: AppManifest | None, job: Job | None = None
    ) -> tuple[InstalledApp, Job]:
        app = self._get(app_id)
        if manifest is not None:
            if app.variant not in {v.id for v in manifest.variants}:
                manifest = None
            else:
                app.manifest = manifest
        self.adopt_linked({app.id: app})
        if app.manifest.https_port and not app.https_host_port:
            used = await self.used_ports()
            app.https_host_port = free_from(app.manifest.https_port, used | {app.host_port})
        elif not app.manifest.https_port:
            app.https_host_port = None
        for name in app.manifest.generated_keys():
            app.env.setdefault(name, new_key())
        job = job or Job(app_id, "update")
        self.jobs[app_id] = job
        return app, job

    def _connect_to_providers(self, app: InstalledApp) -> None:
        others = {k: v for k, v in self.store.apps().items() if k != app.id}
        for name, req in app.manifest.requires.items():
            endpoint = self.service(name, others)
            if endpoint is not None:
                app.env[req.url_env], app.env[req.key_env] = endpoint.url, endpoint.key

    async def _download(self, app: InstalledApp, job: Job) -> bool:
        """The first half of an update: fetch the new image while the app keeps running."""
        try:
            await self._pull(app, job)
            job.phase = "Downloaded"
            job.completed = job.total
            return True
        except (DockerError, AppError) as exc:
            job.error = str(exc)
            self.record(app.id, "update failed", f"Couldn't download the new image: {exc}")
            return False

    async def _swap(self, app: InstalledApp, job: Job) -> bool:
        """The second half of an update: make the container again from the new image. If that
        fails part-way, the app is put back so it keeps running."""
        try:
            self._connect_to_providers(app)
            job.phase = "Restarting"
            try:
                async with asyncio.timeout(self.RESTART_LIMIT):
                    await self.docker.ensure_network(self.settings.network)
                    self.expect(app.id, "update")
                    await self._create(app, job)
                    self.store.save_app(app)
                    await self.docker.start(self.container(app.id))
            except TimeoutError:
                raise AppError(f"Restarting took longer than {_span(self.RESTART_LIMIT)}") from None
            await self._wire_dependents(app, job)
            job.phase = "Updated"
            self.record(app.id, "updated", f"Updated to the latest {app.manifest.image} image")
            self._connect_soon(app)
            await self.prune_images()
            self.updates[app.id] = {"available": False, "checked_at": time.time(), "error": None}
            return True
        except (DockerError, AppError) as exc:
            job.error = str(exc)
            self.record(app.id, "update failed", str(exc))
            if await self._missing(app.id):
                try:
                    await self.recreate(app, "Its update failed part-way")
                    job.warning = "The update failed; the app was restored and is running."
                except (DockerError, AppError):
                    pass
            return False

    async def wire_dependents(self, provider: InstalledApp) -> list[str]:
        """Connect installed apps to the services ``provider`` offers, when they use one and
        aren't connected to it yet (it was installed after them, or an update added it).
        Their containers are made again with the new settings; data is kept, and an app that
        was stopped stays stopped. Returns the ids of the apps that were connected."""
        connected = []
        for app in list(self.store.apps().values()):
            if app.id == provider.id or app.id in self.removing:
                continue
            if app.id in self.jobs and not self.jobs[app.id].done:
                continue
            others = {k: v for k, v in self.store.apps().items() if k != app.id}
            changes: dict[str, str] = {}
            names = []
            for name, req in app.manifest.requires.items():
                if name not in provider.manifest.provides:
                    continue
                endpoint = self.service(name, others)
                if endpoint is None:
                    continue
                if (app.env.get(req.url_env), app.env.get(req.key_env)) != (
                    endpoint.url,
                    endpoint.key,
                ):
                    changes[req.url_env], changes[req.key_env] = endpoint.url, endpoint.key
                    names.append(name)
            if not changes:
                continue
            try:
                info = await self.docker.inspect(self.container(app.id))
                running = bool(info and (info.get("State") or {}).get("Running"))
                app.env = {**app.env, **changes}
                self.store.save_app(app)
                if info is not None:
                    await self._create(app, Job(app.id, "connect"))
                    if running:
                        await self.docker.start(self.container(app.id))
                        self._connect_soon(app)
            except (DockerError, AppError) as exc:
                self.record(
                    app.id,
                    "connect failed",
                    f"Couldn't connect it to {provider.manifest.name}: {exc}",
                )
                continue
            self.record(
                app.id,
                "connected",
                f"Connected to {', '.join(names)} from {provider.manifest.name}",
            )
            connected.append(app.id)
        return connected

    def adopt_linked(self, apps: dict[str, InstalledApp] | None = None) -> None:
        """Move outside-service settings apps were set up with into Linked services (AMY-252):
        all installed apps (saved here), or the one being installed or updated (which its
        install or update saves)."""
        stored = apps is None
        apps = self.store.apps() if apps is None else apps
        for kind_id, app_id in self.outside.adopt(apps):
            if stored:
                self.store.save_app(apps[app_id])
            self.record(app_id, "linked", f"Its {kind_id} settings moved to Linked services")

    async def relink(self, kind_id: str) -> list[str]:
        """After a linked service changed (AMY-252): make the containers of the apps that use
        it again, so they get the new address or key. Data is kept, and an app that was stopped
        stays stopped. Returns the ids of the apps that were restarted."""
        done = []
        for app in list(self.store.apps().values()):
            if kind_id not in app.manifest.uses or app.id in self.removing:
                continue
            kind = KINDS.get(kind_id)
            if not app.manifest.uses[kind_id].env and not (kind and kind.url_field):
                continue
            if app.id in self.jobs and not self.jobs[app.id].done:
                continue
            try:
                info = await self.docker.inspect(self.container(app.id))
                if info is None:
                    continue
                running = bool((info.get("State") or {}).get("Running"))
                await self._create(app, Job(app.id, "link"))
                if running:
                    await self.docker.start(self.container(app.id))
                    self._connect_soon(app)
            except (DockerError, AppError) as exc:
                self.record(app.id, "link failed", f"Couldn't pass on {kind_id}: {exc}")
                continue
            self.record(app.id, "linked", f"Got the {kind_id} linked service's new settings")
            done.append(app.id)
        return done

    async def _wire_dependents(self, provider: InstalledApp, job: Job) -> None:
        if not provider.manifest.provides:
            return
        job.phase = "Connecting other apps"
        try:
            await self.wire_dependents(provider)
        except Exception:  # noqa: BLE001
            log.exception("Couldn't connect other apps to %s", provider.id)

    async def _missing(self, app_id: str) -> bool:
        try:
            return await self.docker.inspect(self.container(app_id)) is None
        except DockerError:
            return False

    DOWNLOADS_AT_ONCE = 3
    RESTARTS_AT_ONCE = 3

    async def update_all(self, manifests: dict[str, AppManifest | None]) -> list[str]:
        """Update several apps together. Each app restarts as soon as its own new image is
        downloaded (a few downloads and restarts at a time), while the rest keep running. An
        app whose download or restart fails, or whose download stalls, stays on its old version;
        the others carry on. Apps that use a service connect to its new version once it's back.
        Returns the app ids queued."""
        queued = [a for a in manifests if not (self.jobs.get(a) and not self.jobs[a].done)]
        prepared: dict[str, tuple[InstalledApp, Job]] = {}
        for app_id in list(queued):
            waiting = Job(app_id, "update", phase="Waiting to download")
            try:
                prepared[app_id] = await self._prepare_update(app_id, manifests[app_id], waiting)
            except (DockerError, AppError) as exc:
                self.jobs[app_id] = Job(app_id, "update", done=True, error=str(exc))
        if len(prepared) > 1:
            self.record("hub", "update all", f"Updating {', '.join(prepared)}")

        async def run() -> None:
            ids = list(prepared)
            await asyncio.gather(*(self._run_update(*prepared[a]) for a in ids))
            for a in ids:
                app, job = prepared[a]
                if app.manifest.provides and not job.error:
                    try:
                        await self.wire_dependents(app)
                    except Exception:  # noqa: BLE001
                        log.exception("Couldn't connect other apps to %s", a)
            failed = [a for a in ids if prepared[a][1].error]
            if len(ids) > 1:
                done = [a for a in ids if a not in failed]
                detail = f"Updated {', '.join(done) or 'nothing'}"
                if failed:
                    detail += f"; failed: {', '.join(failed)}"
                self.record("hub", "update all finished", detail)

        self._spawn(run())
        return list(prepared)

    async def uninstall(self, app_id: str, delete_data: bool = False) -> list[str]:
        """Remove the container (and optionally its data). Returns notes for the user."""
        app = self._get(app_id)
        notes = []
        others = [a for a in self.store.apps().values() if a.id != app_id]
        needs = [
            a.manifest.name
            for a in others
            if any(
                not req.optional
                for r, req in a.manifest.requires.items()
                if r in app.manifest.provides
            )
        ]
        uses = [a.manifest.name for a in others if a.manifest.name not in needs and any(
            r in app.manifest.provides for r in a.manifest.requires)]  # fmt: skip
        if needs:
            notes.append(
                f"{', '.join(needs)} used {app.manifest.name} and won't work until you "
                "install it again or connect another one in Settings."
            )
        if uses:
            notes.append(
                f"{', '.join(uses)} used {app.manifest.name} for extras; they keep working "
                "without it."
            )
        self.removing.add(app_id)
        try:
            await self._disconnect(app)
            self.expect(app_id, "the app was removed in the hub")
            await self.docker.remove(self.container(app_id))
            if delete_data and app.manifest.data:
                if self.settings.apps_dir:
                    notes.append(
                        f"Data in {self.settings.apps_dir.rstrip('/')}/{app_id} was kept; "
                        "delete it on the host if you no longer need it."
                    )
                else:
                    await self.docker.remove_volume(self.volume(app_id))
            if delete_data and app.own_frontend and not self.settings.apps_dir:
                await self.docker.remove_volume(self.frontend_location(app_id))
            self.store.remove_app(app_id)
        finally:
            self.removing.discard(app_id)
            self.seen.pop(app_id, None)
        self.jobs.pop(app_id, None)
        return notes

    async def prune_images(self) -> int:
        """Delete old images of installed apps: the untagged ones an update leaves behind
        (Unraid lists them as orphans), when no container uses them. Returns how many."""
        repos = {a.manifest.image for a in self.store.apps().values()}
        try:
            used = {c.get("ImageID") for c in await self.docker.containers()}
            removed = 0
            for image in await self.docker.images(dangling=True):
                image_repos = {d.split("@", 1)[0] for d in image.get("RepoDigests") or []}
                if image["Id"] not in used and image_repos & repos:
                    removed += await self.docker.remove_image(image["Id"])
        except DockerError as exc:
            log.warning("Couldn't clean up old images: %s", exc)
            return 0
        if removed:
            log.info("Removed %d old app image(s)", removed)
        return removed

    CHECKS_AT_ONCE = 6

    async def check_updates(self, client) -> dict[str, dict]:
        """For each installed app: is a newer image published for its tag than the one running?"""
        s = self.store.settings()
        token = self.settings.github_token or s.get("github_token")
        running: dict[str, str] = {}
        try:
            for c in await self.docker.containers(label=LABEL):
                app_id = (c.get("Labels") or {}).get(LABEL)
                if app_id and c.get("ImageID"):
                    running[app_id] = c["ImageID"]
        except DockerError:
            return self.updates
        lookups = asyncio.Semaphore(self.CHECKS_AT_ONCE)

        async def check(app: InstalledApp) -> dict:
            entry: dict = {"available": None, "checked_at": time.time(), "error": None}
            try:
                tag = app.manifest.variant(app.variant).tag
                async with lookups:
                    latest = await remote_digest(
                        client, app.manifest.image, tag, s.get("github_user"), token
                    )
                image = await self.docker.image(running[app.id]) if app.id in running else None
                local = {d.split("@", 1)[-1] for d in (image or {}).get("RepoDigests") or []}
                entry["available"] = bool(local) and latest not in local
            except (RegistryError, DockerError, KeyError) as exc:
                entry["error"] = str(exc)
            return entry

        apps = list(self.store.apps().values())
        entries = await asyncio.gather(*(check(a) for a in apps))
        results = {a.id: e for a, e in zip(apps, entries, strict=True)}
        self.updates = results
        self.updates_checked_at = time.time()
        return results

    async def status(self) -> dict[str, dict]:
        """Live container state per installed app id, with why it stopped when it isn't
        running."""
        states = {}
        for c in await self.docker.containers(label=LABEL):
            app_id = (c.get("Labels") or {}).get(LABEL)
            if app_id:
                states[app_id] = {"state": c.get("State"), "status": c.get("Status")}
                if c.get("State") in ("exited", "created", "dead"):
                    info = await self.docker.inspect(self.container(app_id))
                    state = (info or {}).get("State") or {}
                    states[app_id]["reason"] = stop_reason(state)
                    finished = state.get("FinishedAt") or ""
                    states[app_id]["stopped_at"] = None if finished.startswith("0001") else finished
        return states

    async def watch(self) -> list[str]:
        """Start apps that failed to start. Docker's restart policy brings back apps that
        crash, but not one whose start failed (e.g. the GPU driver wasn't ready yet when the
        server booted). Apps someone stopped stay stopped. Returns the apps started."""
        started = []
        now = time.time()
        for app_id in self.store.apps():
            try:
                if await self._watch_one(app_id, now):
                    started.append(app_id)
                self.watch_errors.pop(app_id, None)
            except Exception as exc:  # noqa: BLE001
                log.exception("Watching %s failed", app_id)
                text = f"{exc.__class__.__name__}: {exc}"
                if self.watch_errors.get(app_id) != text:
                    self.watch_errors[app_id] = text
                    self.record(app_id, "watchdog error", f"Checking it failed: {text}")
        return started

    async def _watch_one(self, app_id: str, now: float) -> bool:
        """One app's turn in ``watch``. Returns whether it was started."""
        job = self.jobs.get(app_id)
        if (job and not job.done) or app_id in self.removing:
            return False
        info = await self.docker.inspect(self.container(app_id))
        state = (info or {}).get("State") or {}
        running = bool(state.get("Running") or state.get("Status") == "running")
        now_seen = "running" if running else ("missing" if not info else state.get("Status", "?"))
        before = self.seen.get(app_id)
        self.seen[app_id] = now_seen
        if running:
            self.revivals.pop(app_id, None)
            if before and before != "running":
                self.record(app_id, "running", f"Running again (was {before})")
            return False
        if now_seen != before:
            if not info:
                self.record(app_id, "missing", "Its container was gone")
            else:
                when = state.get("FinishedAt") or ""
                self.record(
                    app_id,
                    "stopped",
                    stop_reason(state) + ("" if when.startswith("0001") else f" at {when[:19]}Z"),
                )
        needs_start = bool(state.get("Error") or state.get("Status") == "created")
        if info and not needs_start:
            return False
        attempts, next_at = self.revivals.get(app_id, (0, 0.0))
        if now < next_at:
            return False
        self.revivals[app_id] = (attempts + 1, now + min(60 * 2**attempts, 1800))
        try:
            if not info:
                await self.recreate(self.store.apps()[app_id], "Its container was missing")
            else:
                log.warning("Starting %s, which failed to start: %s", app_id, stop_reason(state))
                await self.docker.start(self.container(app_id))
                self.record(app_id, "started", f"Started it after: {stop_reason(state)}")
            return True
        except (DockerError, AppError) as exc:
            log.warning("Couldn't start %s: %s", app_id, exc)
        return False

    async def logs(self, app_id: str, tail: int = 200) -> str:
        self._get(app_id)
        return await self.docker.logs(self.container(app_id), tail)

    def credentials(self, app_id: str) -> dict:
        """The app's own API key, for signing in to its web UI (the hub's Open button)."""
        app = self._get(app_id)
        if app.manifest.home:
            raise AppError("Home's key stays in its container. Open Home and sign in there.")
        name = app.manifest.own_key_env()
        key = app.env.get(name) if name else None
        if not key:
            raise AppError(
                f"{app.manifest.name} doesn't use a hub-managed key. Update it, or see its logs."
            )
        return {"key": key, "port": app.host_port}

    def uses_identity(self, app_id: str) -> bool:
        app = self._get(app_id)
        name = app.manifest.identity_env
        return bool(name and app.env.get(name))

    def sign_in(self, app_id: str, user_id: str, username: str, role: str) -> dict:
        """What Open passes to the app: a sign-in token for apps that take hub accounts,
        else the app's key (older apps)."""
        app = self._get(app_id)
        if app.manifest.home:
            return {"port": app.host_port}
        name = app.manifest.identity_env
        secret = app.env.get(name) if name else None
        if secret:
            token = sign_in_token(secret, app.id, user_id, username, role,
                                  prefs=self.prefs_of(user_id))  # fmt: skip
            return {"identity": token, "port": app.host_port}
        return self.credentials(app_id)

    def home(self) -> InstalledApp | None:
        """The installed Home app, if any."""
        return next((a for a in self.store.apps().values() if a.manifest.home), None)

    def is_home_key(self, token: str) -> bool:
        home = self.home()
        name = home.manifest.own_key_env() if home else None
        key = home.env.get(name) if home and name else None
        return bool(key) and hmac.compare_digest(token.encode(), key.encode())

    def acting_app(self, token: str) -> InstalledApp | None:
        """The installed app that may act for people (``acts_for_people``) whose key this is."""
        for app in self.store.apps().values():
            name = app.manifest.own_key_env() if app.manifest.acts_for_people else None
            key = app.env.get(name) if name else None
            if key and hmac.compare_digest(token.encode(), key.encode()):
                return app
        return None

    def access(self, app_id: str, user_id: str, username: str, role: str) -> str:
        """A 5-minute token for calling the app's API as this person (ADR-0017)."""
        app = self._get(app_id)
        name = app.manifest.identity_env
        secret = app.env.get(name) if name else None
        if not secret:
            raise AppError(f"{app.manifest.name} doesn't take hub accounts yet. Update it.")
        return access_token(secret, app.id, user_id, username, role, prefs=self.prefs_of(user_id))

    def identity_secret(self, app_id: str) -> str | None:
        """The hub secret of an installed app that takes hub accounts."""
        app = self.store.apps().get(app_id)
        name = app.manifest.identity_env if app else None
        return (app.env.get(name) or None) if app and name else None

    async def _account_event(self, kind: str, label: str, user_id: str, username: str,
                             extra=lambda app: {}, only=lambda app: True,
                             quiet: bool = False) -> dict[str, str]:  # fmt: skip
        """Send one account event to every installed app that takes hub accounts
        (``POST /api/auth/hub/<kind>``), or those ``only`` picks. Returns {app id: what
        happened}; ``quiet`` records only failures in the history."""
        results: dict[str, str] = {}
        for app in self.store.apps().values():
            if not only(app):
                continue
            name = app.manifest.identity_env
            secret = app.env.get(name) if name else None
            if not secret or self.http is None:
                continue
            token = event_token(secret, app.id, kind, user_id, username, **extra(app))
            url = f"http://{app.id}:{app.manifest.port}/api/auth/hub/{kind}"
            try:
                resp = await self.http.post(url, json={"token": token}, timeout=15)
                if resp.status_code == 404:
                    results[app.id] = "doesn't take account events yet (update it)"
                elif resp.status_code >= 400:
                    results[app.id] = f"answered {resp.status_code}: {resp.text[:150]}"
                else:
                    results[app.id] = "done"
            except httpx.HTTPError as exc:
                results[app.id] = f"couldn't be reached ({exc.__class__.__name__})"
            if not quiet or results[app.id] != "done":
                self.record(app.id, label, f"{username}: {results[app.id]}")
        return results

    async def account_deleted(self, user_id: str, username: str,
                              hand_to: str | None = None) -> dict[str, str]:  # fmt: skip
        """Tell every installed app that takes hub accounts that this account is gone, so it
        signs the person out and removes what it keeps for them (``account-deleted`` event,
        ``POST /api/auth/hub/account-deleted``), or, with ``hand_to`` (a username), gives it
        to that person (AMY-274). Returns {app id: what happened}."""
        extra = (lambda app: {"hand_to": hand_to}) if hand_to else (lambda app: {})
        label = f"account removed, things given to {hand_to}" if hand_to else "account removed"
        return await self._account_event("account-deleted", label, user_id, username, extra)

    async def account_renamed(self, user_id: str, old: str, new: str) -> dict[str, str]:
        """Tell every app an account was renamed (``account-renamed``, AMY-274): sessions,
        shares and what the person has there follow the new name."""
        return await self._account_event("account-renamed", f"account renamed to {new}",
                                         user_id, old, lambda app: {"new_name": new})  # fmt: skip

    async def send_devices(self, user_id: str, username: str,
                           apps: list[InstalledApp] | None = None) -> dict[str, str]:  # fmt: skip
        """The person's phone-sync devices (AMY-268) to every app with ``dav`` (or ``apps``):
        only the hashes, which replace what Home sent those apps before."""
        devices = [{k: d[k] for k in ("id", "label", "hash", "created_at")}
                   for d in self.devices_of(user_id)]  # fmt: skip
        ids = {a.id for a in apps} if apps is not None else None
        return await self._account_event(
            "devices", "phone sync devices", user_id, username,
            lambda app: {"devices": devices},
            only=lambda app: app.manifest.dav is not None and (ids is None or app.id in ids),
            quiet=True,
        )  # fmt: skip

    def tell_apps_devices(self, user_id: str, username: str) -> None:
        self._spawn(self.send_devices(user_id, username))

    async def devices_to_started(self, app: InstalledApp) -> None:
        """A started app with phone sync gets everyone's devices (it may be new, or restored
        from a backup older than a device)."""
        if app.manifest.dav is None:
            return
        for user_id, username in self.device_people():
            await self.send_devices(user_id, username, [app])

    def tell_apps_account_renamed(self, user_id: str, old: str, new: str) -> None:
        self._spawn(self.account_renamed(user_id, old, new))

    async def account_changed(self, user: dict, sign_out: bool = False,
                              quiet: bool = False) -> dict[str, str]:  # fmt: skip
        """Tell every installed app that takes hub accounts the person's role there now
        (``account-changed``, AMY-199), so sessions already open run with it from the next
        request. ``sign_out`` (a password reset) ends their sessions in the apps too."""
        roles = user.get("app_roles") or {}
        return await self._account_event(
            "account-changed", "account changed", user["id"], user["username"],
            lambda app: {"role": roles.get(app.id, user["role"]), "sign_out": sign_out,
                         "prefs": self.prefs_of(user["id"])},
            quiet=quiet,
        )  # fmt: skip

    def tell_apps_account_deleted(self, user_id: str, username: str,
                                  hand_to: str | None = None) -> None:  # fmt: skip
        """``account_deleted`` in the background, so deleting an account doesn't wait on apps."""
        self._spawn(self.account_deleted(user_id, username, hand_to))

    def tell_apps_account_changed(self, user: dict, sign_out: bool = False,
                                  quiet: bool = False) -> None:  # fmt: skip
        """``account_changed`` in the background."""
        self._spawn(self.account_changed(user, sign_out, quiet))

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
