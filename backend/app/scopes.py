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
        ("* /api/signup*", NEVER),
        ("* /api/backups*", NEVER),
        ("* /api/gateway/ca.crt", PUBLIC),
        ("* /api/gateway*", NEVER),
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


def hub_scopes(grants: dict | None) -> list[str]:
    """What an account may do in the hub: only the scopes its grant lists (AMY-129)."""
    return [s for s in (grants or {}).get("scopes") or [] if s in SCOPES.scopes]
