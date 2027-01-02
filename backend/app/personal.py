"""What the hub keeps for each person besides their account: preferences and phone-sync devices.

**Preferences** (AMY-263): time zone, first day of the week, date format and 12- or 24-hour
clock, set once in Home. Every app gets them in its sign-in and access tokens and in an
``account-changed`` event when they change; browsers read them with the theme.

**Devices** (AMY-268): one app password per phone or computer, made in Home, that works for
every app with phone sync (manifest ``dav``: Calendar's calendars, Directory's contacts). Only
its hash is kept; the hub sends the hashes to those apps (``devices`` event), which check the
passwords themselves so phones keep syncing while the hub is down. Removing a device in Home
stops it everywhere.
"""

import time
import uuid

from amy_common import prefs
from amy_common.dav import new_password, password_hash

MAX_DEVICES = 20


class PersonalError(ValueError):
    """Shown to the person (HTTP 400)."""


class Preferences:
    """``prefs.json``: {user id: the choices they made}; what they leave alone is the default."""

    def __init__(self, store):
        self.store = store

    def own(self, user_id: str) -> dict:
        return prefs.clean(self.store.read("prefs.json").get(user_id), partial=True)

    def resolve(self, user_id: str | None) -> dict:
        full = prefs.clean(self.own(user_id) if user_id else None)
        full["server_time_zone"] = prefs.server_zone()
        return full

    def set_own(self, user_id: str, raw: dict) -> dict:
        zone = raw.get("time_zone")
        if isinstance(zone, str) and zone and not prefs.valid_zone(zone):
            raise PersonalError(f"'{zone}' isn't a time zone. Pick one from the list.")
        merged = {**self.own(user_id), **prefs.clean(raw, partial=True)}
        self.store.update("prefs.json", lambda d: d.__setitem__(user_id, merged))
        return self.resolve(user_id)

    def forget(self, user_id: str) -> None:
        self.store.update("prefs.json", lambda d: d.pop(user_id, None))


class Devices:
    """``devices.json``: {user id: [{id, label, hash, created_at}]}."""

    def __init__(self, store):
        self.store = store

    def of(self, user_id: str) -> list[dict]:
        return list(self.store.read("devices.json").get(user_id, []))

    def listed(self, user_id: str) -> list[dict]:
        return [{k: v for k, v in d.items() if k != "hash"} for d in self.of(user_id)]

    def add(self, user_id: str, label: str) -> tuple[dict, str]:
        label = " ".join((label or "").split())[:60] or "Phone"
        if len(self.of(user_id)) >= MAX_DEVICES:
            raise PersonalError(f"You have {MAX_DEVICES} devices. Remove one you don't use first.")
        password = new_password()
        device = {"id": uuid.uuid4().hex[:12], "label": label, "hash": password_hash(password),
                  "created_at": time.time()}  # fmt: skip
        self.store.update(
            "devices.json", lambda d: d.__setitem__(user_id, [*d.get(user_id, []), device])
        )
        return {k: v for k, v in device.items() if k != "hash"}, password

    def remove(self, user_id: str, device_id: str) -> None:
        if not any(d["id"] == device_id for d in self.of(user_id)):
            raise KeyError(device_id)
        self.store.update(
            "devices.json",
            lambda d: d.__setitem__(
                user_id, [x for x in d.get(user_id, []) if x["id"] != device_id]
            ),
        )

    def forget(self, user_id: str) -> None:
        self.store.update("devices.json", lambda d: d.pop(user_id, None))

    def people(self) -> list[str]:
        return list(self.store.read("devices.json"))
