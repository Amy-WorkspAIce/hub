"""Linked services (AMY-252): outside services an admin links once, in the Admin Dashboard, for
every app that uses them (manifest ``uses``), instead of inside each app.

Each kind of service is known to the hub (``KINDS``): its fields, which are secret, and how to
test it. What an admin linked is kept in ``secrets/linked.json``: the values, and which apps may
use it (``apps``, or None for every app that declares it). When an app's container is made, the
hub puts the values in the env names the app's manifest asks for and adds the service's host
to the app's ``AMY_FETCH_ALLOW_HOSTS``, so the app's safe fetch may reach it even when it's
inside the network.

Addresses are typed for the apps' containers, not for the browser: ``localhost`` there is the
container itself, never the server, so it's refused with a plain explanation.
"""

import asyncio
import ipaddress
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from amy_common.mail import MailError, SmtpSettings
from amy_common.mail import check as check_mail

ALLOW_ENV = "AMY_FETCH_ALLOW_HOSTS"
FILE = "linked.json"
TEST_SECONDS = 8


class LinkedError(ValueError):
    pass


@dataclass(frozen=True)
class FieldInfo:
    id: str
    label: str
    secret: bool = False
    url: bool = False
    help: str = ""
    required: bool = True
    choices: tuple[str, ...] = ()
    placeholder: str = ""


@dataclass(frozen=True)
class Kind:
    id: str
    label: str
    about: str
    fields: tuple[FieldInfo, ...]
    example_port: int | None = None
    docs: str = ""

    @property
    def url_field(self) -> str | None:
        return next((f.id for f in self.fields if f.url), None)


KINDS: dict[str, Kind] = {
    k.id: k
    for k in (
        Kind(
            "immich",
            "Immich",
            "Your self-hosted photos. Directory shows the faces Immich knows on people's "
            "contacts. Each person still connects with their own Immich API key, so they only "
            "see their own photos.",
            (
                FieldInfo(
                    "url",
                    "Address",
                    url=True,
                    help="The address the apps' containers reach Immich at, usually the "
                    "server's own address and Immich's port.",
                ),
            ),
            example_port=2283,
            docs="https://immich.app",
        ),
        Kind(
            "ntfy",
            "ntfy server",
            "A self-hosted ntfy for phone notifications. Each person picks their own topic once, "
            "in Home's Notifications, for the whole suite. Not needed for ntfy.sh.",
            (FieldInfo("url", "Address", url=True, help="For example http://<server>:8090."),),
            example_port=80,
            docs="https://ntfy.sh",
        ),
        Kind(
            "mail",
            "Email (SMTP)",
            "One email server for the whole suite: Calendar invitations to people outside it "
            "(with an ICS file, and their answers back when a mailbox is given), invitations to "
            "sign up, password-reset links and the daily notification digest. The Admin "
            "Dashboard sends for every app, so no app holds the password.",
            (
                FieldInfo(
                    "host",
                    "Server",
                    placeholder="smtp.example.com",
                    help="The SMTP server's name or address.",
                ),
                FieldInfo(
                    "security",
                    "Security",
                    choices=("starttls", "ssl", "none"),
                    help="starttls on port 587 is the usual; ssl on 465.",
                ),
                FieldInfo(
                    "port",
                    "Port",
                    required=False,
                    placeholder="587",
                    help="Empty: 587 for starttls, 465 for ssl, 25 for none.",
                ),
                FieldInfo("username", "User name", required=False),
                FieldInfo(
                    "password",
                    "Password",
                    secret=True,
                    required=False,
                    help="Often an app password made in the mail provider's settings.",
                ),
                FieldInfo(
                    "sender",
                    "From address",
                    placeholder="amy@example.com",
                    help="Emails come from this address, named after who sent them.",
                ),
                FieldInfo(
                    "imap_host",
                    "Mailbox for answers (IMAP)",
                    required=False,
                    placeholder="imap.example.com",
                    help="Optional: the server where answers to the From address arrive. "
                    "Calendar reads invitation answers there; other mail is left unread.",
                ),
                FieldInfo("imap_port", "Mailbox port", required=False, placeholder="993"),
                FieldInfo(
                    "home_url",
                    "Home's address for links",
                    required=False,
                    placeholder="https://server.tailnet.ts.net:8541",
                    help="Where people open Home, for the links in invitations and "
                    "password resets. Empty: Home's HTTPS address, when HTTPS is on.",
                ),
            ),
            docs="https://en.wikipedia.org/wiki/Simple_Mail_Transfer_Protocol",
        ),
        Kind(
            "steam",
            "Steam Web API",
            "Lets people connect Games with just their Steam profile address, without making "
            "their own key.",
            (
                FieldInfo(
                    "api_key",
                    "API key",
                    secret=True,
                    help="Get one at https://steamcommunity.com/dev/apikey.",
                ),
            ),
            docs="https://steamcommunity.com/dev/apikey",
        ),
        Kind(
            "igdb",
            "IGDB (Twitch)",
            "Hours-to-finish estimates in Games. Register an app at "
            "https://dev.twitch.tv/console/apps.",
            (
                FieldInfo("client_id", "Client ID"),
                FieldInfo("client_secret", "Client secret", secret=True),
            ),
            docs="https://dev.twitch.tv/console/apps",
        ),
    )
}

LOCAL_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def is_local(host: str) -> bool:
    """Whether ``host`` means "this container" inside Docker: localhost and loopback addresses."""
    h = host.lower().strip("[]").rstrip(".")
    if h in LOCAL_NAMES or h.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified


def local_hint(kind: Kind, server: str | None) -> str:
    """Why localhost can't work, and the address to try instead."""
    port = f":{kind.example_port}" if kind.example_port else ""
    host = server if server and not is_local(server) else "<server's address>"
    where = f"http://{host}{port}"
    return (
        f"localhost means the app's own container here, not your server, so {kind.label} can "
        f"never be reached at it. Use the address you'd open {kind.label} at from another "
        f"computer, such as {where}."
    )


HOST_CHARS = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")


def clean_url(kind: Kind, raw: str, server: str | None) -> str:
    """The address as every app will use it: spaces, trailing dots and slashes gone, scheme and
    host in lower case, a port only if it's a real one. Anything still wrong is refused with
    what to fix, so an app never gets an address it can't parse (AMY-258)."""
    url = raw.strip()
    while url and url[-1] in "./ ":
        url = url[:-1]
    if not url:
        raise LinkedError("Type the address.")
    if any(c.isspace() for c in url):
        raise LinkedError("The address can't have spaces in it.")
    if "://" not in url:
        url = "http://" + url
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise LinkedError("The address starts with http:// or https://.")
    if parts.username or parts.password or "@" in parts.netloc:
        raise LinkedError("Leave the user name and password out of the address.")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise LinkedError("The address needs a server name or IP address after http://.")
    try:
        port = parts.port
    except ValueError:
        port_text = parts.netloc.rsplit(":", 1)[-1] if ":" in parts.netloc else ""
        raise LinkedError(
            f"The port in the address ({port_text or 'after the colon'}) isn't a number from 1 "
            f"to 65535, e.g. {kind.label}'s {kind.example_port or 'port'}."
        ) from None
    if port == 0:
        raise LinkedError("The port in the address must be a number from 1 to 65535.")
    if parts.query or parts.fragment:
        raise LinkedError("Leave anything after ? or # out of the address.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None and not HOST_CHARS.match(host):
        raise LinkedError(f"{host} isn't a server name or IP address.")
    if is_local(host):
        raise LinkedError(local_hint(kind, server))
    shown = f"[{host}]" if ip is not None and ip.version == 6 else host
    netloc = f"{shown}:{port}" if port else shown
    return f"{scheme}://{netloc}{parts.path.rstrip('/')}"


class Linked:
    """What an admin linked, and what each app gets from it."""

    def __init__(self, store) -> None:
        self.store = store

    def _all(self) -> dict:
        return self.store.read(FILE)

    def get(self, kind_id: str) -> dict | None:
        return self._all().get(kind_id)

    def allowed(self, kind_id: str, app_id: str) -> bool:
        link = self.get(kind_id)
        if not link:
            return False
        apps = link.get("apps")
        return apps is None or app_id in apps

    def env_for(self, manifest, app_id: str, current: dict[str, str]) -> dict[str, str]:
        """The env an app gets from linked services: the values its manifest asks for, and the
        hosts it may reach added to ``AMY_FETCH_ALLOW_HOSTS``."""
        out: dict[str, str] = {}
        hosts: list[str] = []
        links = self._all()
        for kind_id, uses in manifest.uses.items():
            link = links.get(kind_id)
            kind = KINDS.get(kind_id)
            if not link or kind is None:
                continue
            apps = link.get("apps")
            if apps is not None and app_id not in apps:
                continue
            values = link.get("values") or {}
            for field_id, env_name in uses.env.items():
                if values.get(field_id):
                    out[env_name] = values[field_id]
            if kind.url_field and values.get(kind.url_field):
                host = host_of(values[kind.url_field])
                if host and host not in hosts:
                    hosts.append(host)
        if hosts:
            have = [h.strip() for h in current.get(ALLOW_ENV, "").split(",") if h.strip()]
            out[ALLOW_ENV] = ",".join(have + [h for h in hosts if h not in have])
        return out

    def view(self, apps: dict) -> list[dict]:
        """Every kind of service, what's linked (secrets as set or not), and the apps that use
        it with whether each may."""
        links = self._all()
        out = []
        for kind in KINDS.values():
            link = links.get(kind.id) or {}
            values = link.get("values") or {}
            users = [
                {
                    "id": a.id,
                    "name": a.manifest.name,
                    "why": a.manifest.uses[kind.id].why,
                    "allowed": link.get("apps") is None or a.id in link.get("apps", []),
                }
                for a in apps.values()
                if kind.id in a.manifest.uses
            ]
            out.append(
                {
                    "id": kind.id,
                    "label": kind.label,
                    "about": kind.about,
                    "docs": kind.docs,
                    "linked": bool(link),
                    "updated_at": link.get("updated_at"),
                    "all_apps": link.get("apps") is None,
                    "fields": [
                        {
                            "id": f.id,
                            "label": f.label,
                            "secret": f.secret,
                            "url": f.url,
                            "help": f.help,
                            "choices": list(f.choices),
                            "placeholder": f.placeholder,
                            "required": f.required,
                            "value": "" if f.secret else values.get(f.id, ""),
                            "set": bool(values.get(f.id)),
                        }
                        for f in kind.fields
                    ],
                    "apps": users,
                }
            )
        return out

    def _kind(self, kind_id: str) -> Kind:
        kind = KINDS.get(kind_id)
        if kind is None:
            raise LinkedError(f"There's no linked service called {kind_id}.")
        return kind

    def checked(self, kind_id: str, values: dict[str, str], server: str | None) -> dict:
        """The values to keep: addresses cleaned, secrets left empty kept as they were."""
        kind = self._kind(kind_id)
        old = (self.get(kind_id) or {}).get("values") or {}
        out: dict[str, str] = {}
        for f in kind.fields:
            v = (values.get(f.id) or "").strip()
            if f.secret and not v:
                v = old.get(f.id, "")
            if f.url and v:
                v = clean_url(kind, v, server)
            if f.choices and v and v.lower() not in f.choices:
                raise LinkedError(f"{f.label} is one of {', '.join(f.choices)}.")
            if f.choices and v:
                v = v.lower()
            if len(v) > 500 or any(c in v for c in "\r\n\0"):
                raise LinkedError(f"{f.label} doesn't look right.")
            if f.required and not v:
                raise LinkedError(f"{kind.label} needs its {f.label.lower()}.")
            if v:
                out[f.id] = v
        return out

    def save(self, kind_id: str, values: dict[str, str], apps: list[str] | None,
             server: str | None) -> dict:  # fmt: skip
        clean = self.checked(kind_id, values, server)

        def change(data: dict) -> None:
            data[kind_id] = {"values": clean, "apps": apps, "updated_at": time.time()}

        self.store.update(FILE, change)
        return self.get(kind_id) or {}

    def repair(self) -> list[str]:
        """Clean addresses saved before they were checked this closely (AMY-258), e.g. one typed
        with a trailing dot. Returns the services whose address changed, so the apps using them
        can be given the fixed one."""
        fixed: list[str] = []

        def change(data: dict) -> None:
            for kind_id, link in data.items():
                kind = KINDS.get(kind_id)
                values = (link or {}).get("values") or {}
                if kind is None or not kind.url_field or not values.get(kind.url_field):
                    continue
                try:
                    clean = clean_url(kind, values[kind.url_field], None)
                except LinkedError:
                    continue
                if clean != values[kind.url_field]:
                    values[kind.url_field] = clean
                    fixed.append(kind_id)

        self.store.update(FILE, change)
        return fixed

    def remove(self, kind_id: str) -> bool:
        self._kind(kind_id)
        gone = []

        def change(data: dict) -> None:
            if data.pop(kind_id, None) is not None:
                gone.append(kind_id)

        self.store.update(FILE, change)
        return bool(gone)

    def adopt(self, apps: dict) -> list[tuple[str, str]]:
        """Move outside-service settings that apps were set up with before Linked services
        (e.g. Games' Steam key) into Linked services, once. The values leave those apps' own
        settings (``env``, which the caller saves); the apps get them back from here, so their
        containers don't change. Returns (service, app id) for each one moved."""
        moved: list[tuple[str, str]] = []
        links = self._all()
        for kind in KINDS.values():
            if kind.id in links:
                continue
            for app in apps.values():
                uses = app.manifest.uses.get(kind.id)
                if uses is None or not uses.env:
                    continue
                values = {f: app.env[e] for f, e in uses.env.items() if app.env.get(e)}
                if not all(values.get(f.id) for f in kind.fields if f.required):
                    continue
                try:
                    values = self.checked(kind.id, values, None)
                except LinkedError:
                    continue

                def change(data: dict, kind_id=kind.id, values=values) -> None:
                    data.setdefault(kind_id, {"values": values, "apps": None,
                                              "updated_at": time.time()})  # fmt: skip

                self.store.update(FILE, change)
                for e in uses.env.values():
                    app.env.pop(e, None)
                moved.append((kind.id, app.id))
                links = self._all()
                break
        return moved

    async def test(self, http: httpx.AsyncClient, kind_id: str, values: dict[str, str],
                   server: str | None) -> dict:  # fmt: skip
        """Try the service from the hub's side of the network: ``{ok, message}``."""
        kind = self._kind(kind_id)
        try:
            v = self.checked(kind_id, values, server)
        except LinkedError as exc:
            return {"ok": False, "message": str(exc)}
        try:
            return await TESTS[kind.id](http, v)
        except httpx.TimeoutException:
            return {"ok": False, "message": f"{kind.label} didn't answer within {TEST_SECONDS} s."}
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            where = v.get(kind.url_field or "", "")
            return {
                "ok": False,
                "message": f"Couldn't reach {kind.label}{f' at {where}' if where else ''} "
                f"({type(exc).__name__}). Check the address and that it's running.",
            }


async def _immich(http: httpx.AsyncClient, v: dict) -> dict:
    resp = await http.get(f"{v['url']}/api/server/ping", timeout=TEST_SECONDS)
    try:
        ok = resp.status_code == 200 and resp.json().get("res") == "pong"
    except ValueError:
        ok = False
    if ok:
        return {"ok": True, "message": "Immich answered."}
    answered = f"That address answered ({resp.status_code}), but not like Immich."
    return {"ok": False, "message": answered}


async def _ntfy(http: httpx.AsyncClient, v: dict) -> dict:
    resp = await http.get(f"{v['url']}/v1/health", timeout=TEST_SECONDS)
    try:
        ok = resp.status_code == 200 and resp.json().get("healthy") is True
    except ValueError:
        ok = False
    if ok:
        return {"ok": True, "message": "ntfy answered."}
    answered = f"That address answered ({resp.status_code}), but not like ntfy."
    return {"ok": False, "message": answered}


async def _steam(http: httpx.AsyncClient, v: dict) -> dict:
    resp = await http.get(
        "https://api.steampowered.com/ISteamWebAPIUtil/GetSupportedAPIList/v1/",
        params={"key": v["api_key"]},
        timeout=TEST_SECONDS,
    )
    if resp.status_code == 200:
        return {"ok": True, "message": "Steam took the key."}
    if resp.status_code in (401, 403):
        return {"ok": False, "message": "Steam didn't accept that key."}
    return {"ok": False, "message": f"Steam answered {resp.status_code}."}


async def _igdb(http: httpx.AsyncClient, v: dict) -> dict:
    resp = await http.post(
        "https://id.twitch.tv/oauth2/token",
        params={
            "client_id": v["client_id"],
            "client_secret": v["client_secret"],
            "grant_type": "client_credentials",
        },
        timeout=TEST_SECONDS,
    )
    if resp.status_code == 200:
        return {"ok": True, "message": "Twitch took the client ID and secret."}
    if resp.status_code in (400, 401, 403):
        return {"ok": False, "message": "Twitch didn't accept that client ID and secret."}
    return {"ok": False, "message": f"Twitch answered {resp.status_code}."}


async def _mail(http: httpx.AsyncClient, v: dict) -> dict:
    try:
        settings = SmtpSettings.from_values(v)
        message = await asyncio.to_thread(check_mail, settings)
    except MailError as exc:
        return {"ok": False, "message": str(exc)}
    return {"ok": True, "message": message}


TESTS = {"immich": _immich, "ntfy": _ntfy, "steam": _steam, "igdb": _igdb, "mail": _mail}
