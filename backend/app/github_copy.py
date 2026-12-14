"""A readable copy of the suite's content in a private GitHub repo (AMY-64).

Off by default. When on, after each backup (and on demand) the hub takes the chosen apps'
exports (``GET /api/export``: Markdown, CSV, Office files; never keys or passwords), leaves out
the raw ``database/`` tables, and commits them to the repo as ``<app>/...``, replacing what was
there, so the repo always mirrors the suite and its history shows every change.

It talks to GitHub's Git Data API with a token that only needs Contents read/write on that one
repo, uploads only files that changed, and refuses public repos.
"""

from __future__ import annotations

import base64
import hashlib
import io
import re
import time
import zipfile

import httpx

from app.store import InstalledApp, Store

API = "https://api.github.com"
REPO = re.compile(r"^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$")
MAX_FILE = 50 << 20  # GitHub refuses files over 100 MB and warns over 50 MB
SKIP_FOLDERS = ("database/",)
TIMEOUT = httpx.Timeout(60, read=1800)


class CopyError(Exception):
    pass


def git_sha(data: bytes) -> str:
    """The blob id git gives this content: lets unchanged files skip the upload."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


README = """# Amy-WorkspAIce copy

A readable copy of this suite's content, committed by the hub after each backup
(Settings → Backups → Copy to GitHub). One folder per app: Markdown, CSV and Office
files. It has no keys or passwords and isn't a backup you can restore from; the hub's
backups are. The commit history shows what changed and when.
"""


class GitHubCopy:
    def __init__(self, store: Store, http: httpx.AsyncClient, export_app):
        self.store = store
        self.http = http
        self.export_app = export_app  # async (InstalledApp) -> bytes (the app's export zip)

    def config(self) -> dict:
        c = dict((self.store.settings().get("backups") or {}).get("github") or {})
        c.setdefault("enabled", False)
        c.setdefault("repo", "")
        c.setdefault("apps", [])
        c.setdefault("token", "")
        return c

    def public(self) -> dict:
        c = self.config()
        token = c.pop("token")
        return c | {"token_set": bool(token)}

    def _save(self, c: dict) -> None:
        backups = dict(self.store.settings().get("backups") or {})
        self.store.update_settings(backups=backups | {"github": c})

    def configure(self, enabled: bool, repo: str, apps: list[str], token: str | None) -> dict:
        repo = repo.strip().removeprefix("https://github.com/").removesuffix(".git").strip("/")
        c = self.config()
        if token is not None:
            c["token"] = token.strip()
        if enabled and not REPO.match(repo):
            raise CopyError("Give the repo as owner/name, e.g. alex/amy-copy.")
        if enabled and not c["token"]:
            raise CopyError("Add a token that can write to that repo.")
        c |= {"enabled": enabled, "repo": repo, "apps": sorted(set(apps))}
        self._save(c)
        return self.public()

    async def _gh(self, method: str, path: str, token: str, **kw) -> httpx.Response:
        try:
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                       "X-GitHub-Api-Version": "2022-11-28"}  # fmt: skip
            resp = await self.http.request(
                method, f"{API}{path}", timeout=TIMEOUT, headers=headers, **kw
            )
        except httpx.HTTPError as exc:
            raise CopyError(f"Couldn't reach GitHub: {exc}") from None
        if resp.status_code == 401:
            raise CopyError("GitHub didn't accept the token (expired or revoked?).")
        return resp

    @staticmethod
    def _check(resp: httpx.Response, what: str) -> dict:
        if resp.status_code >= 400:
            try:
                detail = resp.json().get("message", "")
            except ValueError:
                detail = resp.text[:200]
            raise CopyError(f"GitHub refused to {what}: {resp.status_code} {detail}")
        return resp.json()

    async def _files(self, apps: list[InstalledApp]) -> tuple[dict[str, bytes], dict[str, str]]:
        files: dict[str, bytes] = {}
        report: dict[str, str] = {}
        for app in apps:
            try:
                raw = await self.export_app(app)
            except Exception as exc:  # noqa: BLE001 - reported per app
                report[app.id] = str(exc)
                continue
            skipped = 0
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                for info in z.infolist():
                    name = info.filename
                    if info.is_dir() or ".." in name.split("/") or name.startswith(SKIP_FOLDERS):
                        continue
                    if info.file_size > MAX_FILE:
                        skipped += 1
                        continue
                    files[f"{app.id}/{name}"] = z.read(info)
            report[app.id] = "ok" + (f" ({skipped} files over 50 MB left out)" if skipped else "")
        return files, report

    async def copy(self, apps: dict[str, InstalledApp]) -> dict:
        """Commit the chosen apps' exports to the repo. Returns what happened."""
        c = self.config()
        if not c["enabled"]:
            raise CopyError("Copy to GitHub is off.")
        token, repo = c["token"], c["repo"]
        started = time.time()
        try:
            info = await self._gh("GET", f"/repos/{repo}", token)
            if info.status_code == 404:
                raise CopyError(f"No repo {repo}, or the token can't see it.")
            info = self._check(info, "show the repo")
            if not info.get("private"):
                raise CopyError(f"{repo} is public: the copy only goes to a private repo.")
            branch = info.get("default_branch") or "main"
            chosen = [apps[a] for a in c["apps"] if a in apps]
            files, report = await self._files(chosen)
            when = time.strftime("%Y-%m-%d %H:%M")
            files["README.md"] = README.encode()
            result = await self._commit(token, repo, branch, files, f"Copy of the suite, {when}")
            result |= {"ok": True, "apps": report, "files": len(files)}
        except CopyError as exc:
            result = {"ok": False, "error": str(exc)}
        result["at"] = started
        c = self.config() | {"last": result}
        self._save(c)
        return result

    async def _commit(self, token: str, repo: str, branch: str, files: dict[str, bytes],
                      message: str) -> dict:  # fmt: skip
        base = f"/repos/{repo}"
        ref = await self._gh("GET", f"{base}/git/ref/heads/{branch}", token)
        if ref.status_code in (404, 409):  # an empty repo: the Git Data API needs a first commit
            init = {"message": "Start the copy", "branch": branch,
                    "content": base64.b64encode(files["README.md"]).decode()}  # fmt: skip
            self._check(await self._gh("PUT", f"{base}/contents/README.md", token, json=init),
                        "start the repo")  # fmt: skip
            ref = await self._gh("GET", f"{base}/git/ref/heads/{branch}", token)
        head = self._check(ref, "read the branch")["object"]["sha"]
        commit = self._check(await self._gh("GET", f"{base}/git/commits/{head}", token),
                             "read the last commit")  # fmt: skip
        old_tree = commit["tree"]["sha"]
        tree = self._check(
            await self._gh("GET", f"{base}/git/trees/{old_tree}?recursive=1", token), "read files"
        )
        have = {t["path"]: t["sha"] for t in tree.get("tree", []) if t.get("type") == "blob"}
        entries, uploaded = [], 0
        for path, data in sorted(files.items()):
            sha = git_sha(data)
            if have.get(path) != sha:
                blob = {"content": base64.b64encode(data).decode(), "encoding": "base64"}
                sha = self._check(
                    await self._gh("POST", f"{base}/git/blobs", token, json=blob), "upload a file"
                )["sha"]
                uploaded += 1
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": sha})
        new_tree = self._check(
            await self._gh("POST", f"{base}/git/trees", token, json={"tree": entries}),
            "save the files",
        )["sha"]
        if new_tree == old_tree:
            return {"changed": False, "uploaded": 0, "commit": head}
        new = self._check(
            await self._gh("POST", f"{base}/git/commits", token,
                           json={"message": message, "tree": new_tree, "parents": [head]}),
            "commit",
        )["sha"]  # fmt: skip
        self._check(
            await self._gh("PATCH", f"{base}/git/refs/heads/{branch}", token, json={"sha": new}),
            "move the branch",
        )
        return {"changed": True, "uploaded": uploaded, "commit": new}
