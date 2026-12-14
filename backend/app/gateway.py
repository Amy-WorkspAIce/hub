"""The HTTPS gateway (AMY-12, ADR-0015): the hub and every app over HTTPS, one port each.

Browsers only allow the microphone, notifications and other features on secure pages, and the
apps serve plain HTTP. When an admin turns the gateway on, the hub runs one more container,
``amy-gateway`` (the official Caddy image), on the suite network. For the hub and each app it
listens on its own HTTPS port (the app's port + 1000 where free, e.g. Tasks 8530 -> 9530) and
passes requests through to the app by name. Apps need no changes, and each stays its own
origin (a page of one app can't read another's storage or keys).

Certificates:

* **Tailscale** (a name ending in ``.ts.net``): Caddy asks the server's Tailscale for a real
  certificate through its socket (``/var/run/tailscale/tailscaled.sock``, mounted read-only
  into the gateway), so devices on the tailnet trust it with no setup. The tailnet needs
  MagicDNS and HTTPS certificates turned on.
* **Local addresses** (the server's IP or LAN name): Caddy's own certificate authority, kept in
  the gateway's volume. Install its root certificate once per device (``/api/gateway/ca.crt``)
  to trust it; until then browsers warn.

The configuration is passed to the container when it's created, and nothing listens for
configuration changes: Caddy's admin endpoint is only on the gateway's own localhost. Changing
the configuration (turning it on, names, an app installed or removed) recreates the container,
which takes a second; certificates stay in its volume.
"""

import ipaddress
import logging
import re
import time

from app.docker import Docker, DockerError

log = logging.getLogger(__name__)

IMAGE, TAG = "caddy", "2"
CA_PATH = "/data/caddy/pki/authorities/local/root.crt"
OFFSET = 1000  # HTTPS port = the app's port + 1000, if free
LABEL_RE = r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
HOSTNAME = re.compile(rf"^(?=.{{1,253}}$){LABEL_RE}(\.{LABEL_RE})*$")
LABEL = "amy.hub.gateway"
ICON = (
    "https://raw.githubusercontent.com/Amy-WorkspAIce/brand/main/logos/"
    "amy-workspaice-app-icon-512.png"
)


class GatewayError(ValueError):
    """Shown to the admin (HTTP 400)."""


def clean_name(name: str) -> str:
    """A LAN address: an IP or a host name (no scheme, port or path)."""
    name = (name or "").strip().lower().rstrip(".")
    if not name:
        raise GatewayError("Give an address, like 192.168.1.10 or tower.local.")
    try:
        return str(ipaddress.ip_address(name.strip("[]")))
    except ValueError:
        pass
    if not HOSTNAME.match(name) or name.isdigit():
        raise GatewayError(f"{name!r} isn't an IP address or host name.")
    return name


def is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return False


def site_name(name: str) -> str:
    return f"[{name}]" if ":" in name else name  # IPv6 in brackets


class Gateway:
    def __init__(self, settings, docker: Docker, store, apps):
        self.settings = settings
        self.docker = docker
        self.store = store
        self.apps = apps
        self.container = f"{settings.container_prefix}gateway"
        self.volume = f"{settings.container_prefix}gateway-data"
        self.socket = settings.tailscale_socket
        self.last_error: str | None = None
        self.warning: str | None = None
        self.applied_at: float = 0
        apps.started_hooks.append(self._app_started)

    # ------------------------------------------------------------- settings

    def config(self) -> dict:
        c = dict(self.store.settings().get("gateway") or {})
        c.setdefault("enabled", False)
        c.setdefault("lan_names", [])
        c.setdefault("tailscale_name", "")
        c.setdefault("ports", {})
        return c

    def _save(self, c: dict) -> None:
        self.store.update_settings(gateway=c)

    def ports(self) -> dict[str, int]:
        """HTTPS port per target ("hub" and app ids), when the gateway is on."""
        c = self.config()
        return dict(c["ports"]) if c["enabled"] else {}

    def names(self) -> list[str]:
        c = self.config()
        return [*c["lan_names"], *([c["tailscale_name"]] if c["tailscale_name"] else [])]

    async def status(self) -> dict:
        c = self.config()
        info = await self._inspect()
        state = ((info or {}).get("State") or {}).get("Status") if info else None
        return {
            "enabled": c["enabled"],
            "lan_names": c["lan_names"],
            "tailscale_name": c["tailscale_name"],
            "ports": c["ports"] if c["enabled"] else {},
            "state": state or ("missing" if c["enabled"] else "off"),
            "error": self.last_error,
            "warning": self.warning,
            "hub_reachable": bool(self.apps.hub_name),
        }

    async def _inspect(self) -> dict | None:
        try:
            return await self.docker.inspect(self.container)
        except DockerError:
            return None

    async def configure(self, enabled: bool, lan_names: list[str], tailscale_name: str) -> dict:
        lan = []
        for n in lan_names:
            n = clean_name(n)
            if n.endswith(".ts.net"):
                raise GatewayError(f"{n} is a Tailscale name: put it in the Tailscale field.")
            if n not in lan:
                lan.append(n)
        ts = (tailscale_name or "").strip().lower().rstrip(".")
        if ts:
            ts = clean_name(ts)
            if not ts.endswith(".ts.net"):
                raise GatewayError(
                    "The Tailscale name ends in .ts.net, like tower.tail1234.ts.net "
                    "(Tailscale admin console > Machines)."
                )
        if enabled and not lan and not ts:
            raise GatewayError("Add at least one address the suite is opened by.")
        c = self.config() | {"enabled": enabled, "lan_names": lan[:10], "tailscale_name": ts}
        self._save(c)
        await self.apply()
        return await self.status()

    # ------------------------------------------------------------- ports

    async def _assign_ports(self, c: dict) -> dict[str, int]:
        """Keep each target's port; give new ones the app's port + 1000 (or the next free)."""
        targets = {"hub": 8480} | {a.id: a.manifest.port for a in self.store.apps().values()}
        mine = set(c["ports"].values())
        used = (await self.apps.used_ports()) - mine
        used |= {a.host_port for a in self.store.apps().values()}
        used |= {a.https_host_port for a in self.store.apps().values() if a.https_host_port}
        ports = {k: v for k, v in c["ports"].items() if k in targets}
        taken = used | set(ports.values())
        for target, base in targets.items():
            if target not in ports:
                port = base + OFFSET
                while port in taken:
                    port += 1
                ports[target] = port
                taken.add(port)
        return ports

    # ------------------------------------------------------------- Caddy

    def caddyfile(self, ports: dict[str, int], lan: list[str], ts: str) -> str:
        default = lan[0] if lan else ts
        out = [
            "{",
            "\tadmin localhost:2019",
            "\tskip_install_trust",
            f"\tdefault_sni {default}",
            "\tpki {",
            "\t\tca local {",
            '\t\t\tname "Amy-WorkspAIce local CA"',
            "\t\t}",
            "\t}",
            "}",
        ]
        for target, port in sorted(ports.items(), key=lambda kv: kv[1]):
            upstream = self._upstream(target)
            if upstream is None:
                continue
            if lan:
                out += [
                    "",
                    ", ".join(f"https://{site_name(n)}:{port}" for n in lan) + " {",
                    "\ttls internal",
                    f"\treverse_proxy {upstream}",
                    "}",
                ]
            if ts:
                out += ["", f"https://{ts}:{port} {{", f"\treverse_proxy {upstream}", "}"]
        return "\n".join(out) + "\n"

    def _upstream(self, target: str) -> str | None:
        if target == "hub":
            return f"{self.apps.hub_name}:8480" if self.apps.hub_name else None
        app = self.store.get_app(target)
        return f"{app.id}:{app.manifest.port}" if app else None

    def container_config(self, ports: dict[str, int], caddyfile: str, tailscale: bool) -> dict:
        bindings = {f"{p}/tcp": [{"HostPort": str(p)}] for p in sorted(ports.values())}
        mounts = [{"Type": "volume", "Source": self.volume, "Target": "/data"}]
        if tailscale:
            mounts.append(
                {"Type": "bind", "Source": self.socket, "Target": self.socket, "ReadOnly": True}
            )
        return {
            "Image": f"{IMAGE}:{TAG}",
            "Cmd": [
                "sh",
                "-c",
                'printf "%s" "$AMY_CADDYFILE" > /etc/caddy/Caddyfile && '
                "exec caddy run --config /etc/caddy/Caddyfile --adapter caddyfile",
            ],
            "Env": [f"AMY_CADDYFILE={caddyfile}"],
            "ExposedPorts": {p: {} for p in bindings},
            "Labels": {
                LABEL: "1",
                "net.unraid.docker.icon": ICON,
            },
            "HostConfig": {
                "PortBindings": bindings,
                "RestartPolicy": {"Name": "unless-stopped"},
                "NetworkMode": self.settings.network,
                "Mounts": mounts,
            },
            "NetworkingConfig": {"EndpointsConfig": {self.settings.network: {}}},
        }

    async def apply(self, force: bool = False) -> None:
        """Make the gateway container match the settings (create, recreate or remove it)."""
        c = self.config()
        self.last_error = None
        try:
            if not c["enabled"]:
                await self.docker.remove(self.container)
                self.warning = None
                return
            ports = await self._assign_ports(c)
            if ports != c["ports"]:
                c["ports"] = ports
                self._save(c)
            ts = c["tailscale_name"]
            caddyfile = self.caddyfile(ports, c["lan_names"], ts)
            info = await self._inspect()
            env = ((info or {}).get("Config") or {}).get("Env") or []
            running = ((info or {}).get("State") or {}).get("Running")
            if info and running and f"AMY_CADDYFILE={caddyfile}" in env and not force:
                return
            await self.docker.ensure_network(self.settings.network)
            if await self.docker.image(f"{IMAGE}:{TAG}") is None:
                await self.docker.pull(IMAGE, TAG)
            await self.docker.remove(self.container)
            self.warning = None
            try:
                await self.docker.create(
                    self.container, self.container_config(ports, caddyfile, bool(ts))
                )
            except DockerError as exc:
                if not ts or "bind source path" not in str(exc).lower():
                    raise
                # Tailscale isn't running on this server: serve the LAN names only.
                self.warning = (
                    f"Tailscale isn't running on this server ({self.socket} not found), so "
                    f"{ts} has no certificate. Install Tailscale on the server (Unraid: the "
                    "Tailscale plugin), or clear the Tailscale name."
                )
                caddyfile = self.caddyfile(ports, c["lan_names"], "")
                await self.docker.create(
                    self.container, self.container_config(ports, caddyfile, False)
                )
            await self.docker.start(self.container)
            self.applied_at = time.time()
            log.info("HTTPS gateway ready on ports %s", sorted(ports.values()))
        except DockerError as exc:
            self.last_error = str(exc)
            log.warning("HTTPS gateway: %s", exc)

    async def _app_started(self, app) -> None:
        """A new app gets its HTTPS port as soon as it's installed."""
        if self.config()["enabled"] and app.id not in self.config()["ports"]:
            await self.apply()

    async def forget(self, app_id: str) -> None:
        """After an app is uninstalled: drop its port."""
        c = self.config()
        if app_id in c["ports"]:
            c["ports"].pop(app_id)
            self._save(c)
            if c["enabled"]:
                await self.apply()

    async def ca_certificate(self) -> str | None:
        """The local CA's root certificate (PEM), once the gateway has made it."""
        if not self.config()["enabled"] or not self.config()["lan_names"]:
            return None
        try:
            return await self.docker.read_file(self.container, CA_PATH)
        except DockerError:
            return None
