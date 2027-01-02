"""App discovery: the apps you can install, found on GitHub.

Every repo in the org (``AMY_GITHUB_ORG``) tagged with the topic ``AMY_APP_TOPIC`` that has
an ``amy-app.json`` manifest is an app. Without a token only public repos are visible; with
one, private repos the token can read appear too (that's how access to private apps works).
Manifests in ``<data>/apps.d/*.json`` are added as local apps (for development).

Results are cached in memory and on disk, so the catalog still loads when GitHub is down.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

from app.manifest import AppManifest

log = logging.getLogger(__name__)

API = "https://api.github.com"
MANIFEST = "amy-app.json"


class Source(BaseModel):
    kind: str
    repo: str | None = None
    url: str | None = None
    private: bool = False


class CatalogApp(BaseModel):
    manifest: AppManifest
    source: Source


class Catalog(BaseModel):
    apps: list[CatalogApp] = []
    problems: list[str] = []
    fetched_at: float = 0
    token_user: str | None = None
    stale: bool = False


class GitHubError(Exception):
    pass


def headers(token: str | None) -> dict[str, str]:
    h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


async def token_info(client: httpx.AsyncClient, token: str) -> dict:
    """Validate a token: who it belongs to and (for classic tokens) its scopes."""
    try:
        resp = await client.get(f"{API}/user", headers=headers(token), timeout=15)
    except httpx.HTTPError as exc:
        raise GitHubError(f"Can't reach GitHub: {exc}") from exc
    if resp.status_code == 401:
        raise GitHubError("GitHub rejected this token")
    if resp.status_code >= 400:
        raise GitHubError(f"GitHub returned {resp.status_code}")
    scopes = [s.strip() for s in resp.headers.get("x-oauth-scopes", "").split(",") if s.strip()]
    return {
        "username": resp.json().get("login"),
        "scopes": scopes,
        "kind": "classic" if "x-oauth-scopes" in resp.headers else "fine-grained",
    }


class Discovery:
    def __init__(
        self,
        client: httpx.AsyncClient,
        org: str,
        topic: str,
        data_dir: Path,
        token: Callable[[], str | None],
        ttl_seconds: float,
    ):
        self.client = client
        self.org = org
        self.topic = topic
        self.local_dir = data_dir / "apps.d"
        self.cache_file = data_dir / "cache" / "catalog.json"
        self.token = token
        self.ttl = ttl_seconds
        self._cached: Catalog | None = None
        self._cached_token: str | None = None
        self._lock = asyncio.Lock()

    def invalidate(self) -> None:
        self._cached = None

    def known(self) -> Catalog | None:
        """The last catalog seen (in memory, else the saved copy), without asking GitHub: for
        pages that only show what could be added (AMY-262)."""
        if self._cached is not None:
            return self._cached
        saved = self._load()
        if saved is not None:
            saved.apps = [*saved.apps, *self._local()]
        return saved

    async def get(self, refresh: bool = False) -> Catalog:
        token = self.token()
        async with self._lock:
            fresh = (
                self._cached is not None
                and self._cached_token == token
                and time.time() - self._cached.fetched_at < self.ttl
            )
            if fresh and not refresh:
                return self._cached
            try:
                catalog = await self._fetch(token)
                self._save(catalog)
            except GitHubError as exc:
                log.warning("App discovery failed: %s", exc)
                catalog = self._load() or Catalog()
                catalog.stale = True
                catalog.problems = [*catalog.problems, f"Couldn't refresh from GitHub: {exc}"]
            catalog.apps = [*catalog.apps, *self._local()]
            self._cached, self._cached_token = catalog, token
            return catalog

    async def _fetch(self, token: str | None) -> Catalog:
        repos = await self._repos(token)
        tagged = [r for r in repos if self.topic in r.get("topics", []) and not r.get("archived")]
        results = await asyncio.gather(*(self._manifest(r, token) for r in tagged))
        catalog = Catalog(fetched_at=time.time())
        for repo, result in zip(tagged, results, strict=True):
            if isinstance(result, str):
                catalog.problems.append(f"{repo['full_name']}: {result}")
            else:
                catalog.apps.append(
                    CatalogApp(
                        manifest=result,
                        source=Source(
                            kind="github",
                            repo=repo["full_name"],
                            url=repo.get("html_url"),
                            private=bool(repo.get("private")),
                        ),
                    )
                )
        catalog.apps.sort(key=lambda a: a.manifest.name.lower())
        return catalog

    async def _repos(self, token: str | None) -> list[dict]:
        repos: list[dict] = []
        url: str | None = f"{API}/orgs/{self.org}/repos"
        params: dict | None = {"type": "all", "per_page": 100}
        while url:
            try:
                resp = await self.client.get(url, params=params, headers=headers(token), timeout=20)
            except httpx.HTTPError as exc:
                raise GitHubError(str(exc)) from exc
            if resp.status_code == 401:
                raise GitHubError("the saved GitHub token was rejected")
            if resp.status_code == 403 and resp.headers.get("x-ratelimit-remaining") == "0":
                raise GitHubError("GitHub rate limit reached (a token raises the limit)")
            if resp.status_code >= 400:
                raise GitHubError(f"GitHub returned {resp.status_code} listing {self.org}")
            repos.extend(resp.json())
            url, params = resp.links.get("next", {}).get("url"), None
        return repos

    async def _manifest(self, repo: dict, token: str | None) -> AppManifest | str:
        url = f"{API}/repos/{repo['full_name']}/contents/{MANIFEST}"
        h = headers(token) | {"Accept": "application/vnd.github.raw+json"}
        try:
            resp = await self.client.get(
                url, params={"ref": repo.get("default_branch", "main")}, headers=h, timeout=20
            )
        except httpx.HTTPError as exc:
            return f"couldn't read {MANIFEST} ({exc})"
        if resp.status_code == 404:
            return f"no {MANIFEST} in the repo"
        if resp.status_code >= 400:
            return f"couldn't read {MANIFEST} (HTTP {resp.status_code})"
        try:
            return AppManifest.model_validate_json(resp.content)
        except ValidationError as exc:
            return f"invalid {MANIFEST}: {exc.errors()[0].get('msg', exc)}"

    def _local(self) -> list[CatalogApp]:
        apps = []
        for path in sorted(self.local_dir.glob("*.json")) if self.local_dir.is_dir() else []:
            try:
                manifest = AppManifest.model_validate_json(path.read_bytes())
            except (OSError, ValidationError) as exc:
                log.warning("Skipping local manifest %s: %s", path.name, exc)
                continue
            apps.append(CatalogApp(manifest=manifest, source=Source(kind="local")))
        return apps

    def _save(self, catalog: Catalog) -> None:
        try:
            self.cache_file.parent.mkdir(parents=True, exist_ok=True)
            self.cache_file.write_text(catalog.model_dump_json(by_alias=True), encoding="utf-8")
        except OSError:
            pass

    def _load(self) -> Catalog | None:
        try:
            return Catalog.model_validate(json.loads(self.cache_file.read_text(encoding="utf-8")))
        except (OSError, ValueError, ValidationError):
            return None
