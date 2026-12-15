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
        # People, keys, tokens, backups and the network: never for a service account.
        ("* /api/service-accounts/me", ANY),
        ("* /api/service-account*", NEVER),
        ("* /api/settings/service-account-requests", NEVER),
        ("* /api/users*", NEVER),
        ("* /api/home/*", NEVER),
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
        # What a service account can be given
        ("GET /api/system", "status:read"),
        ("GET /api/apps", "status:read"),
        ("GET /api/apps/history", "history:read"),
        ("GET /api/apps/*/history", "history:read"),
        ("GET /api/apps/*/logs", "logs:read"),
        ("GET /api/catalog", "catalog:read"),
        ("* /api/apps*", "apps:write"),
        ("GET /api/settings*", "settings:read"),
        ("* /api/settings/appearance*", "settings:write"),
    ],
)

# Hub grants from before scopes ({}): what a service account could read then (AMY-115).
OLD_HUB = ["history:read", "logs:read", "status:read"]


def hub_scopes(grants: dict | None) -> list[str]:
    grants = grants or {}
    if "scopes" in grants:
        return [s for s in grants.get("scopes") or [] if s in SCOPES.scopes]
    return list(OLD_HUB)
