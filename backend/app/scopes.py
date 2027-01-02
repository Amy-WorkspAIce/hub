"""What the hub's own service accounts may do (AMY-116): every hub API route belongs to a
scope. The hub is one of the "apps" an account can be given; its grants hold ``scopes``."""

from amy_common.scopes import ANY, NEVER, PUBLIC, Scope, ScopeMap

SCOPES = ScopeMap(
    [
        Scope("status:read", "Read status", "Installed apps, versions, running state"),
        Scope("logs:read", "Read logs", "Apps' logs, with anything like a key blanked out"),
        Scope("history:read", "Read history", "What was installed, updated, started, stopped"),
        Scope("catalog:read", "Read the catalog", "Apps that can be installed"),
        Scope("settings:read", "Read settings", "Hub settings and appearance (tokens hidden)"),
        Scope("apps:write", "Manage apps", "Install, update, start, stop, restart, remove"),
        Scope("settings:write", "Change settings", "Appearance"),
    ],
    [
        ("* /api/service-accounts/me", ANY),
        ("* /api/service-account*", NEVER),
        ("* /api/settings/service-account-requests", NEVER),
        ("* /api/users*", NEVER),
        ("* /api/home/*", NEVER),
        ("* /api/people/*", NEVER),
        ("* /api/notify", NEVER),
        ("* /api/links*", NEVER),
        ("* /api/mail", NEVER),
        ("* /api/mail/status", NEVER),
        ("* /api/signup*", NEVER),
        ("* /api/backups*", NEVER),
        ("* /api/gateway/ca.crt", PUBLIC),
        ("* /api/gateway*", NEVER),
        ("* /api/linked-services*", NEVER),
        ("* /api/apps/*/credentials", NEVER),
        ("* /api/apps/*/sign-in", NEVER),
        ("* /api/settings/github", NEVER),
        ("* /api/settings/ai", NEVER),
        ("* /api/auth/password", NEVER),
        ("* /api/account/*", NEVER),
        ("GET /api/scopes", ANY),
        ("* /api/auth/*", PUBLIC),
        ("GET /api/theme", PUBLIC),
        ("GET /api/brand/*", PUBLIC),
        ("GET /api/appearance/*", PUBLIC),
        ("GET /api/system", "status:read"),
        ("GET /api/apps", "status:read"),
        ("GET /api/apps/history", "history:read"),
        ("GET /api/apps/*/history", "history:read"),
        ("GET /api/apps/*/logs", "logs:read"),
        ("GET /api/hub/logs", "logs:read"),
        ("GET /api/hub/history", "history:read"),
        ("GET /api/catalog", "catalog:read"),
        ("* /api/apps*", "apps:write"),
        ("GET /api/settings*", "settings:read"),
        ("* /api/settings/appearance*", "settings:write"),
    ],
)

OLD_HUB = ["history:read", "logs:read", "status:read"]

PRESETS = {"read": "Read everything", "write": "Read and write", "admin": "Admin"}


def preset_scopes(preset: str, declared: list[tuple[str, bool, bool]]) -> list[str]:
    """The scopes a preset means among an app's declared ``(id, write, admin)`` scopes
    (AMY-156): read is every read scope, write adds every change but not admin, admin is all.
    Worked out again whenever the app's scopes change, so a preset follows app updates."""
    if preset == "read":
        return sorted(i for i, write, _ in declared if not write)
    if preset == "write":
        return sorted(i for i, _, admin in declared if not admin)
    return sorted(i for i, _, _ in declared)


def hub_declared() -> list[tuple[str, bool, bool]]:
    return [(s.id, s.write, s.id.endswith(":admin")) for s in SCOPES.scopes.values()]


def hub_scopes(grants: dict | None) -> list[str]:
    """What an account may do in the hub: its preset's scopes, else only the scopes its grant
    lists (AMY-129). Even Admin never reaches people, keys, backups or service accounts."""
    grants = grants or {}
    if grants.get("preset") in PRESETS:
        return preset_scopes(grants["preset"], hub_declared())
    return [s for s in grants.get("scopes") or [] if s in SCOPES.scopes]
