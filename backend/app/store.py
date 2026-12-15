"""The hub's persistent state, as small JSON files under ``<data>/secrets`` (owner-only).

- ``settings.json``: GitHub token (+ the account it belongs to) and an external AI Platform.
- ``apps.json``: every installed app: manifest snapshot, variant, port and environment,
  including generated keys. Everything needed to recreate its container on update.
"""

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.manifest import AppManifest


class InstalledApp(BaseModel):
    id: str
    manifest: AppManifest
    variant: str
    host_port: int
    https_host_port: int | None = None
    env: dict[str, str] = {}
    gpu: bool = False
    # Hoster customization (AMY-87): parts turned on or off (feature id -> on), and whether the
    # app serves its frontend from a folder the admin fills (see AppManager.frontend_location).
    features: dict[str, bool] = {}
    own_frontend: bool = False
    installed_at: float = 0
    updated_at: float = 0


class Store:
    def __init__(self, data_dir: Path):
        self.dir = data_dir / "secrets"
        self._lock = threading.Lock()

    # ------------------------------------------------------------- files

    def _read(self, name: str) -> dict[str, Any]:
        path = self.dir / name
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write(self, name: str, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / name
        tmp = path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, path)

    # ------------------------------------------------------------- generic files

    def read(self, name: str) -> dict[str, Any]:
        return self._read(name)

    def update(self, name: str, change) -> dict[str, Any]:
        """Read, change in place (``change(data)``) and write a file, atomically."""
        with self._lock:
            data = self._read(name)
            change(data)
            self._write(name, data)
            return data

    # ------------------------------------------------------------- settings

    def settings(self) -> dict[str, Any]:
        return self._read("settings.json")

    def update_settings(self, **changes: Any) -> dict[str, Any]:
        with self._lock:
            data = self._read("settings.json")
            for k, v in changes.items():
                if v is None:
                    data.pop(k, None)
                else:
                    data[k] = v
            self._write("settings.json", data)
            return data

    # ------------------------------------------------------------- apps

    def apps(self) -> dict[str, InstalledApp]:
        raw = self._read("apps.json")
        return {k: InstalledApp.model_validate(v) for k, v in raw.items()}

    def get_app(self, app_id: str) -> InstalledApp | None:
        return self.apps().get(app_id)

    def save_app(self, app: InstalledApp) -> None:
        with self._lock:
            raw = self._read("apps.json")
            now = time.time()
            app.installed_at = app.installed_at or now
            app.updated_at = now
            raw[app.id] = app.model_dump(mode="json", by_alias=True)
            self._write("apps.json", raw)

    def remove_app(self, app_id: str) -> None:
        with self._lock:
            raw = self._read("apps.json")
            raw.pop(app_id, None)
            self._write("apps.json", raw)
