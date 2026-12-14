"""Backups of the whole suite (AMY-63).

A backup is a folder ``<backup_dir>/<YYYYMMDD-HHMMSS>/`` holding one ``<app>.tar.gz`` per
installed app (from the app's ``GET /api/backup``, under its own key), ``hub.tar.gz`` (the
hub's own data: installed apps, their keys and settings, accounts) and ``backup.json`` (what
worked). Backups run every day at the chosen hour when turned on, or on demand, and the newest
``keep`` are kept.

Restoring sends an app's archive to its ``POST /api/backup/restore`` and restarts it; the hub's
own is staged and applied when the hub next starts (see main.create_app).

"Export everything" puts each app's ``GET /api/export`` into one zip, a folder per app: open
formats and no secrets, for moving to other tools or keeping a readable copy.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

import httpx
from amy_common.backup import snapshot, stage_restore

from app.apps import AppManager
from app.config import Settings
from app.github_copy import CopyError, GitHubCopy
from app.store import InstalledApp, Store

log = logging.getLogger(__name__)

SET_ID = re.compile(r"^\d{8}-\d{6}$")
FILE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}\.tar\.gz$")
HUB = "hub"
TIMEOUT = httpx.Timeout(30, read=1800)  # big data dirs take a while to pack


class BackupError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class Backups:
    def __init__(self, settings: Settings, store: Store, apps: AppManager):
        self.settings = settings
        self.store = store
        self.apps = apps
        self.running: asyncio.Task | None = None
        self.progress: dict | None = None
        self.github = GitHubCopy(store, apps.http, self.export_app)

    # ---- settings ----

    @property
    def root(self) -> Path:
        return Path(self.settings.backup_dir or self.settings.data_dir / "backups")

    def config(self) -> dict:
        c = dict(self.store.settings().get("backups") or {})
        c.setdefault("enabled", False)
        c.setdefault("hour", 3)
        c.setdefault("keep", 7)
        return c

    def configure(self, enabled: bool, hour: int, keep: int) -> dict:
        if not 0 <= hour <= 23:
            raise BackupError("The hour is 0 to 23.")
        if not 1 <= keep <= 365:
            raise BackupError("Keep 1 to 365 backups.")
        c = self.config() | {"enabled": enabled, "hour": hour, "keep": keep}
        self.store.update_settings(backups=c)
        return self.status()

    # ---- listing ----

    def sets(self) -> list[dict]:
        out = []
        if not self.root.is_dir():
            return out
        for d in sorted(self.root.iterdir(), reverse=True):
            if not (d.is_dir() and SET_ID.match(d.name)):
                continue
            try:
                meta = json.loads((d / "backup.json").read_text())
            except (OSError, ValueError):
                meta = {"at": d.stat().st_mtime, "apps": {}, "unfinished": True}
            files = {f.name: f.stat().st_size for f in d.glob("*.tar.gz")}
            out.append({"id": d.name, **meta, "size": sum(files.values()), "files": files})
        return out

    def status(self) -> dict:
        free = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self.root).free
        except OSError:
            pass
        return {
            **self.config(),
            "folder": str(self.root),
            "in_data_volume": self.root.is_relative_to(self.settings.data_dir),
            "free_bytes": free,
            "running": self.progress,
            "backups": self.sets(),
            "github": self.github.public(),
        }

    def file(self, set_id: str, name: str) -> Path:
        if not SET_ID.match(set_id) or not FILE.match(name):
            raise BackupError("No such backup.", 404)
        path = self.root / set_id / name
        if not path.is_file():
            raise BackupError("No such backup.", 404)
        return path

    def delete(self, set_id: str) -> None:
        if not SET_ID.match(set_id) or not (self.root / set_id).is_dir():
            raise BackupError("No such backup.", 404)
        shutil.rmtree(self.root / set_id)

    # ---- making one ----

    def _target(self, app: InstalledApp) -> tuple[str, str] | None:
        key_env = app.manifest.own_key_env()
        key = app.env.get(key_env, "") if key_env else ""
        if not key:
            return None
        return f"http://{app.id}:{app.manifest.port}", key

    def start(self) -> dict:
        """Start a backup in the background (one at a time)."""
        if self.running and not self.running.done():
            raise BackupError("A backup is already running.", 409)
        self.running = asyncio.create_task(self.run())
        return self.status()

    async def run(self) -> dict:
        set_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        folder = self.root / set_id
        folder.mkdir(parents=True, exist_ok=True)
        apps = sorted(self.store.apps().values(), key=lambda a: a.id)
        meta: dict = {"at": time.time(), "hub_version": _hub_version(), "apps": {}}
        self.progress = {"id": set_id, "done": 0, "total": len(apps) + 1, "current": HUB}
        try:
            meta["apps"][HUB] = await self._hub(folder)
            for app in apps:
                self.progress |= {"done": self.progress["done"] + 1, "current": app.id}
                meta["apps"][app.id] = await self._app(app, folder)
        finally:
            meta["finished_at"] = time.time()
            meta["ok"] = all(r.get("ok") for r in meta["apps"].values())
            (folder / "backup.json").write_text(json.dumps(meta, indent=2))
            self.progress = None
            self.store.update_settings(backups=self.config() | {"last_run": meta["at"]})
            self.prune()
        log.info("Backup %s: %s", set_id, "ok" if meta["ok"] else "with errors")
        if self.github.config()["enabled"]:
            self.progress = {"id": set_id, "done": len(apps) + 1, "total": len(apps) + 1,
                             "current": "github"}  # fmt: skip
            try:
                result = await self.github.copy(self.store.apps())
                if not result["ok"]:
                    log.warning("GitHub copy failed: %s", result["error"])
            finally:
                self.progress = None
        return meta

    def copy_to_github(self) -> dict:
        """Copy to GitHub now, without a backup."""
        if self.running and not self.running.done():
            raise BackupError("A backup or copy is already running.", 409)
        if not self.github.config()["enabled"]:
            raise BackupError("Turn on Copy to GitHub first.")

        async def go():
            self.progress = {"id": "", "done": 0, "total": 1, "current": "github"}
            try:
                await self.github.copy(self.store.apps())
            finally:
                self.progress = None

        self.running = asyncio.create_task(go())
        return self.status()

    async def _hub(self, folder: Path) -> dict:
        exclude = [self.root.relative_to(self.settings.data_dir).as_posix()] if (
            self.root.is_relative_to(self.settings.data_dir)
        ) else []  # fmt: skip
        try:
            tmp = await asyncio.to_thread(
                snapshot, self.settings.data_dir, HUB, _hub_version(), exclude
            )
            shutil.move(tmp, folder / "hub.tar.gz")
            size = (folder / "hub.tar.gz").stat().st_size
            return {"ok": True, "version": _hub_version(), "size": size}
        except Exception as exc:  # noqa: BLE001 - recorded in the backup's report
            log.exception("Hub backup failed")
            return {"ok": False, "error": str(exc)}

    async def _app(self, app: InstalledApp, folder: Path) -> dict:
        target = self._target(app)
        if target is None:
            return {"ok": False, "error": "The hub doesn't have this app's key."}
        base, key = target
        path = folder / f"{app.id}.tar.gz"
        try:
            async with self.apps.http.stream(
                "GET", f"{base}/api/backup", headers={"Authorization": f"Bearer {key}"},
                timeout=TIMEOUT,
            ) as resp:  # fmt: skip
                if resp.status_code == 404:
                    path.unlink(missing_ok=True)
                    return {"ok": False, "error": "This version can't make backups yet: update it."}
                if resp.status_code >= 400:
                    await resp.aread()
                    return {"ok": False, "error": f"{resp.status_code}: {resp.text[:200]}"}
                with path.open("wb") as f:
                    async for chunk in resp.aiter_bytes():
                        f.write(chunk)
        except httpx.HTTPError as exc:
            path.unlink(missing_ok=True)
            return {"ok": False, "error": f"Couldn't reach it: {exc}"}
        return {"ok": True, "size": path.stat().st_size}

    def prune(self) -> None:
        keep = self.config()["keep"]
        for old in self.sets()[keep:]:
            shutil.rmtree(self.root / old["id"], ignore_errors=True)

    def due(self, now: dt.datetime | None = None) -> bool:
        c = self.config()
        if not c["enabled"]:
            return False
        now = now or dt.datetime.now()
        last = c.get("last_run") or 0
        today_at = now.replace(hour=c["hour"], minute=0, second=0, microsecond=0)
        return now >= today_at and last < today_at.timestamp()

    # ---- restoring ----

    async def restore(self, set_id: str, app_id: str) -> dict:
        """Restore one app (or the hub) from a backup."""
        path = self.file(set_id, f"{app_id}.tar.gz")
        if app_id == HUB:
            try:
                meta = await asyncio.to_thread(stage_restore, self.settings.data_dir, path, HUB)
            except ValueError as exc:
                raise BackupError(str(exc)) from None
            return {"ok": True, "restart_hub": True, "backup": meta}
        app = self.store.get_app(app_id)
        if app is None:
            raise BackupError("That app isn't installed: install it first, then restore.", 409)
        target = self._target(app)
        if target is None:
            raise BackupError("The hub doesn't have this app's key.", 409)
        base, key = target

        async def body():
            with path.open("rb") as f:
                while chunk := f.read(1 << 20):
                    yield chunk

        try:
            resp = await self.apps.http.post(
                f"{base}/api/backup/restore", content=body(),
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/gzip"},
                timeout=TIMEOUT,
            )  # fmt: skip
        except httpx.HTTPError as exc:
            raise BackupError(f"Couldn't reach {app.manifest.name}: {exc}", 502) from None
        if resp.status_code >= 400:
            detail = resp.text[:300]
            try:
                detail = resp.json().get("detail", detail)
            except ValueError:
                pass
            raise BackupError(f"{app.manifest.name} refused it: {detail}", 502)
        await self.apps.restart(app_id)
        self.apps.record(app_id, "restored", f"restored from the backup of {set_id}")
        return {"ok": True, "backup": resp.json().get("backup")}

    # ---- export ----

    async def export_app(self, app: InstalledApp) -> bytes:
        """One app's export zip (raises CopyError with a readable reason)."""
        target = self._target(app)
        if target is None:
            raise CopyError("the hub doesn't have its key")
        base, key = target
        try:
            resp = await self.apps.http.get(
                f"{base}/api/export", headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT
            )
        except httpx.HTTPError as exc:
            raise CopyError(f"couldn't reach it: {exc}") from None
        if resp.status_code == 404:
            raise CopyError("this version can't export yet: update it")
        if resp.status_code >= 400:
            raise CopyError(f"{resp.status_code}: {resp.text[:200]}")
        return resp.content

    async def export_all(self) -> Path:
        """Every app's export in one zip, a folder per app."""
        fd, name = tempfile.mkstemp(prefix="amy-export-", suffix=".zip")
        os.close(fd)
        out = Path(name)
        report = {}
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for app in sorted(self.store.apps().values(), key=lambda a: a.id):
                target = self._target(app)
                if target is None:
                    report[app.id] = "no key"
                    continue
                base, key = target
                with tempfile.TemporaryFile() as tmp:
                    try:
                        async with self.apps.http.stream(
                            "GET", f"{base}/api/export",
                            headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT,
                        ) as resp:  # fmt: skip
                            if resp.status_code >= 400:
                                await resp.aread()
                                report[app.id] = (
                                    "this version can't export yet: update it"
                                    if resp.status_code == 404
                                    else f"{resp.status_code}: {resp.text[:200]}"
                                )
                                continue
                            async for chunk in resp.aiter_bytes():
                                tmp.write(chunk)
                    except httpx.HTTPError as exc:
                        report[app.id] = f"couldn't reach it: {exc}"
                        continue
                    tmp.seek(0)
                    try:
                        with zipfile.ZipFile(tmp) as inner:
                            for info in inner.infolist():
                                if info.is_dir() or ".." in info.filename.split("/"):
                                    continue
                                z.writestr(f"{app.id}/{info.filename}", inner.read(info))
                        report[app.id] = "ok"
                    except zipfile.BadZipFile:
                        report[app.id] = "the app sent something that isn't a zip"
            z.writestr("export.json", json.dumps({"at": time.time(), "apps": report}, indent=2))
        return out


def _hub_version() -> str:
    from app import __version__

    return __version__
