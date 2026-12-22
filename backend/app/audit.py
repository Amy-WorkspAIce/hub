"""Who changed which account, and how (AMY-156): roles, per-app roles, scopes, keys, people
added and removed. Kept apart from the apps' history, which service accounts with
``history:read`` can see: this one only suite admins read."""

import time

from app.store import Store

FILE = "audit.json"
KEEP = 1000


class Audit:
    def __init__(self, store: Store):
        self.store = store

    def record(self, by: str, target: str, name: str, kind: str, detail: str) -> None:
        entry = {"at": time.time(), "by": by, "target": target, "name": name, "kind": kind,
                 "detail": detail}  # fmt: skip

        def add(data: dict) -> None:
            events = data.setdefault("events", [])
            events.append(entry)
            del events[:-KEEP]

        self.store.update(FILE, add)

    def events(self, target: str | None = None, limit: int = 100) -> list[dict]:
        events = self.store.read(FILE).get("events", [])
        if target is not None:
            events = [e for e in events if e["target"] == target]
        return list(reversed(events[-max(1, min(limit, KEEP)) :]))
