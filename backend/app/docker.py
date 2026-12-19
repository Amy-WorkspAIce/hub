"""A small async client for the Docker Engine API.

The hub talks to the daemon over its socket (``/var/run/docker.sock`` mounted into the
container) or TCP. Only what the hub needs is here: pull, create/start/stop/remove
containers, networks, volumes and logs.
"""

import base64
import json
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)


class DockerError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class Docker:
    def __init__(self, host: str, transport: httpx.AsyncBaseTransport | None = None):
        url = urlparse(host)
        if transport is None:
            if url.scheme == "unix":
                transport = httpx.AsyncHTTPTransport(uds=url.path)
            elif url.scheme not in ("tcp", "http"):
                raise ValueError(f"Unsupported docker host {host!r} (use unix:// or tcp://)")
        base = f"http://{url.netloc}" if url.scheme in ("tcp", "http") else "http://docker"
        self.client = httpx.AsyncClient(base_url=base, transport=transport, timeout=60)

    async def close(self) -> None:
        await self.client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        try:
            resp = await self.client.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            raise DockerError(f"Can't reach Docker: {exc}") from exc
        if resp.status_code >= 400:
            try:
                message = resp.json().get("message", resp.text)
            except ValueError:
                message = resp.text
            raise DockerError(message, resp.status_code)
        return resp

    async def info(self) -> dict:
        return (await self._request("GET", "/info")).json()

    async def version(self) -> dict:
        return (await self._request("GET", "/version")).json()

    async def pull(
        self,
        image: str,
        tag: str,
        auth: dict | None = None,
        on_progress: Callable[[str, int, int], None] | None = None,
    ) -> None:
        """Pull ``image:tag``, reporting (status, completed bytes, total bytes)."""
        headers = {}
        if auth:
            headers["X-Registry-Auth"] = base64.urlsafe_b64encode(
                json.dumps(auth).encode()
            ).decode()
        layers: dict[str, tuple[int, int]] = {}
        params = {"fromImage": image, "tag": tag}
        try:
            async with self.client.stream(
                "POST", "/images/create", params=params, headers=headers, timeout=None
            ) as resp:
                if resp.status_code >= 400:
                    body = (await resp.aread()).decode(errors="replace")
                    try:
                        body = json.loads(body).get("message", body)
                    except ValueError:
                        pass
                    raise DockerError(_pull_error(body, image), resp.status_code)
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    if "error" in event:
                        raise DockerError(_pull_error(event["error"], image))
                    detail = event.get("progressDetail") or {}
                    if event.get("id") and detail.get("total"):
                        layers[event["id"]] = (detail.get("current", 0), detail["total"])
                    elif event.get("id") and event.get("status") in (
                        "Pull complete",
                        "Already exists",
                    ):
                        done = layers.get(event["id"], (0, 0))[1]
                        layers[event["id"]] = (done, done)
                    if on_progress:
                        on_progress(
                            event.get("status", ""),
                            sum(c for c, _ in layers.values()),
                            sum(t for _, t in layers.values()),
                        )
        except httpx.HTTPError as exc:
            raise DockerError(f"Can't reach Docker: {exc}") from exc

    async def containers(self, label: str | None = None, all: bool = True) -> list[dict]:
        params: dict[str, str] = {"all": "1" if all else "0"}
        if label:
            params["filters"] = json.dumps({"label": [label]})
        return (await self._request("GET", "/containers/json", params=params)).json()

    async def images(self, dangling: bool = False) -> list[dict]:
        params = {"filters": json.dumps({"dangling": ["true"]})} if dangling else {}
        return (await self._request("GET", "/images/json", params=params)).json()

    async def remove_image(self, image_id: str) -> bool:
        """Delete an image; False if it's gone already or still in use."""
        try:
            await self._request("DELETE", f"/images/{image_id}")
        except DockerError as exc:
            if exc.status in (404, 409):
                return False
            raise
        return True

    async def image(self, image_id: str) -> dict | None:
        try:
            return (await self._request("GET", f"/images/{image_id}/json")).json()
        except DockerError as exc:
            if exc.status == 404:
                return None
            raise

    async def inspect(self, name: str) -> dict | None:
        try:
            return (await self._request("GET", f"/containers/{name}/json")).json()
        except DockerError as exc:
            if exc.status == 404:
                return None
            raise

    async def create(self, name: str, config: dict) -> str:
        resp = await self._request("POST", "/containers/create", params={"name": name}, json=config)
        return resp.json()["Id"]

    async def start(self, name: str) -> None:
        await self._request("POST", f"/containers/{name}/start")

    async def stop(self, name: str, timeout: int = 20) -> None:
        try:
            await self._request(
                "POST", f"/containers/{name}/stop", params={"t": timeout}, timeout=timeout + 30
            )
        except DockerError as exc:
            if exc.status != 304:
                raise

    async def events(self, filters: dict, since: float | None = None):
        """Docker's event stream (``GET /events``), one event dict at a time, until the
        daemon closes it. Raises DockerError if Docker can't be reached."""
        params = {"filters": json.dumps(filters)}
        if since:
            params["since"] = str(int(since))
        try:
            async with self.client.stream("GET", "/events", params=params, timeout=None) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    raise DockerError(resp.text[:200], resp.status_code)
                async for line in resp.aiter_lines():
                    if line.strip():
                        try:
                            yield json.loads(line)
                        except ValueError:
                            continue
        except httpx.HTTPError as exc:
            raise DockerError(f"Can't reach Docker: {exc}") from exc

    async def restart(self, name: str) -> None:
        await self._request("POST", f"/containers/{name}/restart", timeout=90)

    async def remove(self, name: str) -> None:
        try:
            await self._request("DELETE", f"/containers/{name}", params={"force": "1"})
        except DockerError as exc:
            if exc.status != 404:
                raise

    async def logs(self, name: str, tail: int = 200) -> str:
        resp = await self._request(
            "GET",
            f"/containers/{name}/logs",
            params={"stdout": "1", "stderr": "1", "tail": str(tail), "timestamps": "0"},
        )
        return demux(resp.content)

    async def read_file(self, name: str, path: str, limit: int = 1 << 20) -> str | None:
        """A small text file from inside a container (None if it isn't there)."""
        import io
        import tarfile

        try:
            resp = await self._request("GET", f"/containers/{name}/archive", params={"path": path})
        except DockerError as exc:
            if exc.status == 404:
                return None
            raise
        with tarfile.open(fileobj=io.BytesIO(resp.content)) as tar:
            member = next((m for m in tar.getmembers() if m.isfile()), None)
            if member is None or member.size > limit:
                return None
            f = tar.extractfile(member)
            return f.read().decode("utf-8", "replace") if f else None

    async def ensure_network(self, name: str) -> None:
        nets = (
            await self._request(
                "GET", "/networks", params={"filters": json.dumps({"name": [name]})}
            )
        ).json()
        if any(n.get("Name") == name for n in nets):
            return
        await self._request("POST", "/networks/create", json={"Name": name, "Driver": "bridge"})

    async def join_network(self, network: str, container: str) -> bool:
        """Connect a container to a network. False if it was already on it (or doesn't exist)."""
        info = await self.inspect(container)
        if info is None:
            return False
        if network in ((info.get("NetworkSettings") or {}).get("Networks") or {}):
            return False
        await self._request("POST", f"/networks/{network}/connect", json={"Container": info["Id"]})
        return True

    async def remove_volume(self, name: str) -> None:
        try:
            await self._request("DELETE", f"/volumes/{name}")
        except DockerError as exc:
            if exc.status != 404:
                raise


def demux(raw: bytes) -> str:
    """Docker multiplexes stdout/stderr in 8-byte-header frames unless the container has a TTY."""
    out = bytearray()
    i = 0
    if len(raw) >= 8 and raw[0] in (0, 1, 2) and raw[1:4] == b"\0\0\0":
        while i + 8 <= len(raw):
            size = int.from_bytes(raw[i + 4 : i + 8], "big")
            out += raw[i + 8 : i + 8 + size]
            i += 8 + size
        return out.decode(errors="replace")
    return raw.decode(errors="replace")


def _pull_error(message: str, image: str) -> str:
    low = message.lower()
    if "denied" in low or "unauthorized" in low or "not found" in low and "manifest" in low:
        return (
            f"Couldn't pull {image}: {message}. If this app is private, add a GitHub token with "
            "access to it (classic token with the read:packages scope) in Settings."
        )
    return f"Couldn't pull {image}: {message}"
