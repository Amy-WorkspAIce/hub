# Hub API

The hub's web page uses this API, and scripts can too. Two ways in:

- **The hub API key** (printed in the logs on first start, saved to `/data/secrets/api_key`) as
  `Authorization: Bearer <key>`. It counts as an admin. Use it for scripts.
- **A signed-in account**: the browser keeps an HttpOnly session cookie. Changes made with the
  cookie (anything but GET) must send the header `X-Amy-Hub: 1`, which other sites can't add.

**Members** can see and open apps; everything else needs an **admin** (or the key). Interactive
docs (OpenAPI) are at `/docs` on a running hub.

## Accounts

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/auth/status` | anyone | Whether the hub still needs its first admin, and who's signed in. |
| GET | `/api/auth/home-address` | anyone, any origin | `{"port", "https_port"}` of Home, or null: for apps that link "open this in its app" through Home (`/open/<app>?path=`). |
| POST | `/api/auth/setup` | anyone | `{api_key, username, password}`: create the first admin (needs the hub key once). |
| POST | `/api/auth/login` | anyone | `{username, password}`: sign in (sets the cookie). Failed attempts are rate limited. |
| POST | `/api/auth/logout` | anyone | Sign out. |
| PUT | `/api/auth/password` | signed in | `{current, new}`: change your password. |
| GET/POST | `/api/users` | admin | List accounts; create one (`{username, password, role: admin\|member}`). |
| PATCH/DELETE | `/api/users/{id}` | admin | Change `role` or `password`; delete (the last admin can't be removed). |

## Apps

| Method | Path | Who | |
|---|---|---|---|
| GET | `/health` | anyone | `{status, version}`. |
| GET | `/api/system` | member | Hub version, Docker and GPU status. |
| GET | `/api/catalog` | admin | Apps you can install, found in the GitHub org (`?refresh=true` re-reads it). Each has `installed` (also true while its install is running, worked out on every request) and `installing`. |
| GET | `/api/apps` | member | Installed apps: state, ports, update available, `has_key`, `accounts`, settings (secrets masked). |
| POST | `/api/apps` | admin | `{id, variant?, settings?, host_port?}`: install (202; follow progress in `/api/apps`). |
| POST | `/api/apps/check-updates` | admin | Check every app for a newer image. |
| POST | `/api/apps/update-all` | admin | Update every app with an update available: each app restarts as soon as its own download is done (3 downloads and 3 restarts at a time, shared with single updates and installs); a download with no progress for 10 minutes or over 3 hours fails, and that app stays on its old version. Returns the ids `queued`. A job's `phase` is e.g. `Downloading …`, `Waiting to download (after ai-platform 24%)`, `Downloaded, waiting to restart (after tavern restarting)`, `Restarting`, `Updated`. |
| POST | `/api/apps/{id}/{action}` | admin | `start` (recreates the container if it's missing), `stop`, `restart` or `update` (keeps data and settings). |
| DELETE | `/api/apps/{id}` | admin | Uninstall (`?delete_data=true` also deletes its volume). |
| GET | `/api/apps/{id}/logs` | admin | The container's recent logs (`?tail=`). |
| GET | `/api/apps/{id}/history` | admin | What happened to the app: stopped (and why), missing, repaired (also when it was already running again), update failed, re-connected (the AI Platform had lost the app's connection and the hub added it back; needs AI Platform 0.37+)... (`/api/apps/history` for all apps). |
| GET | `/api/apps/{id}/sign-in` | member | What **Open** passes to the app: `{identity, port}`, a two-minute single-use token naming you, for apps that take hub accounts; else `{key, port}`. |
| GET | `/api/apps/{id}/credentials` | member/admin | `{key, port}`: the app's own API key, for scripts. For apps that take hub accounts, admins only. |

## Settings

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/settings` | admin | GitHub token status, connected AI Platform, defaults. |
| PUT/DELETE | `/api/settings/github` | admin | `{token}`: a GitHub token (only needed for private apps or higher rate limits). |
| PUT/DELETE | `/api/settings/ai` | admin | `{url, key}`: connect an AI Platform the hub didn't install. |

Themes, the suite name and logo, and custom CSS (`/api/theme`, `/api/account/theme`,
`/api/settings/appearance`) are described in [customization.md](customization.md#api).

## Linked services

Outside services an admin links once for every app that uses them (AMY-252): Immich, a
self-hosted ntfy, the Steam Web API and IGDB. Admins only; service accounts never reach these.

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/linked-services` | admin | `{services: [{id, label, about, docs, linked, updated_at, all_apps, fields: [{id, label, secret, url, help, value, set}], apps: [{id, name, why, allowed}]}]}`. Secrets come back as `value: ""` with `set`. |
| PUT | `/api/linked-services/{id}` | admin | `{values, apps}`: link or change it. A secret left empty keeps the saved one; `apps: null` lets every app that uses it, or a list of app ids. Addresses are cleaned; `localhost` and loopback addresses are refused (400) with the address to use instead. Remakes the containers of the apps that use it: `{services, restarted}`. |
| DELETE | `/api/linked-services/{id}` | admin | Unlink it; the apps that used it restart without it. |
| POST | `/api/linked-services/{id}/test` | admin | `{values}`: try it from the hub (Immich `/api/server/ping`, ntfy `/v1/health`, Steam and Twitch with the key): `{ok, message}`. Empty secrets use the saved ones. |

An app declares what it uses in its manifest (`uses`, see [app-manifest.md](app-manifest.md)).
When its container is made, it gets the values in the env names it asked for, and the service's
host is added to its `AMY_FETCH_ALLOW_HOSTS`. Values an app was set up with before (e.g. Games'
`AMY_STEAM_API_KEY`) move into Linked services at hub start or on the app's next update.

## Notifications

One setting per person for the whole suite (AMY-261, ADR-0023). Apps keep their own
notifications and serve them to Home's inbox (`amy_common.notify`, manifest `notifications`);
the hub only sends new ones to the person's phone, the way they chose in Home.

| Method | Path | Who | |
|---|---|---|---|
| POST | `/api/notify` | an app, with a token signed by its hub secret (`app-call`) | `{to, kind, title, body, link, importance: low \| normal \| high, group, legacy?: {ntfy_url, ntfy_token}}`. Sends it now, holds it for the end of quiet hours (not `high`) or the daily digest (apps set to digest, and `low` unless the person wants those now), or drops it (app turned off). `legacy` is the app's own old ntfy setting for the person: taken over if they set none here yet. `{handled, sent, held?: "quiet" \| "digest", reason?, moved}`; `handled: false` when no account has that username. |
| GET | `/api/home/notify/{user_id}` | Home | `{ntfy_server: "ntfy.sh" \| "linked" \| "custom", ntfy_topic, ntfy_url, ntfy_token_set, sends_to, linked_server, browser, quiet_from, quiet_to, apps: {app: "digest" \| "off"}, less_urgent, digest_time, moved_from, waiting}` |
| PUT | `/api/home/notify/{user_id}` | Home | Any of those fields (and `ntfy_token`); 400 with what's wrong. |
| POST | `/api/home/notify/{user_id}/test` | Home | Sends a test push. |

Pushes open the item through Home when the HTTPS gateway gives an address. Removing an account
forgets its setting.

## HTTPS gateway

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/gateway` | admin | `{enabled, lan_names, tailscale_name, ports: {hub, <app id>: port}, state, error, warning, hub_reachable}` |
| PUT | `/api/gateway` | admin | `{enabled, lan_names, tailscale_name}`: turn it on or off and set the addresses with certificates (400 for bad names). Recreates the gateway when something changed. |
| POST | `/api/gateway/restart` | admin | Recreate the gateway container. |
| GET | `/api/gateway/ca.crt` | anyone | The local CA's root certificate (PEM), once made; 404 before. |

`GET /api/apps` includes `gateway: {hub_port, names}` (null when off) and each app's
`gateway_port`.

## Backups

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/backups` | admin | `{enabled, hour, keep, folder, in_data_volume, free_bytes, running, backups: [{id, at, ok, size, files, apps: {id: {ok, size, error}}}]}` |
| PUT | `/api/backups` | admin | `{enabled, hour (0-23), keep (1-365)}` |
| POST | `/api/backups/run` | admin | Start a backup now (202; 409 when one is running). |
| GET | `/api/backups/{id}/{app}.tar.gz` | admin | Download one app's (or `hub`) archive. |
| POST | `/api/backups/{id}/restore/{app}` | admin | Restore an app (it restarts), or `hub` (applied when the hub restarts: `restart_hub: true`). |
| DELETE | `/api/backups/{id}` | admin | Delete a backup. |
| PUT | `/api/backups/github` | admin | Copy to GitHub: `{enabled, repo: "owner/name", apps: [ids], token?}` (token omitted keeps the saved one; never returned). |
| POST | `/api/backups/github/run` | admin | Copy now (202); the result shows in `GET /api/backups` as `github.last`. |
| GET | `/api/backups/export` | admin | Every app's export in one zip, a folder per app, plus `export.json`. |

Every app (amy-common 0.2) serves `GET /api/backup`, `POST /api/backup/restore` and
`GET /api/export` under its own key only.

## Service accounts

Named accounts for bots, agents and scripts: one `amy_...` key for every app they may use. The
hub stores only the key's SHA-256 and pushes the account to each app whose manifest has
`service_accounts` (`PUT <app><path>/<id>` `{name, key_hash, grants}` with the app's own key;
`DELETE` when revoked). `grants` are per app; Tasks takes `{"projects": ["AMY"], "role":
"editor"}` (leave it `{}` to choose projects in Tasks). Accounts are pushed again when an app
starts or updates, and on every update check.

The hub itself is an "app" too (id `hub`, grants `{}`): such an account's key may GET
`/api/system`, `/api/apps` (without settings; each running app's `version` included),
`/api/apps/history`, `/api/apps/{id}/history` and `/api/apps/{id}/logs` (keys and tokens shown
as `[hidden]`). Anything else answers 401/403. The AI Platform takes `{}` (read status, models,
providers, connectors) or `{"chats": true}` (also conversations and memory), read-only.

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/service-accounts` | admin | `{accounts, requests, apps, requests_enabled}`. Accounts carry each app's sync state. Never keys or hashes. |
| POST | `/api/service-accounts` | admin | `{name, description?, apps: {<app id>: grants}}`: returns `{key, account}`; the key is shown once. |
| PUT/DELETE | `/api/service-accounts/{id}` | admin | `{description?, apps?}` (apps it loses are removed from them); revoke it everywhere. |
| POST | `/api/service-accounts/{id}/rotate` | admin | `{key}`: a new key; the old one stops working. |
| POST | `/api/service-accounts/{id}/sync` | admin | Push it to its apps again. |
| PUT | `/api/settings/service-account-requests` | admin | `{enabled}`: take requests (off by default). |
| POST | `/api/service-account-requests/{id}/approve` | admin | Create the account it asked for (`{apps}` to change what it gets). |
| POST | `/api/service-account-requests/{id}/deny` | admin | |
| POST | `/api/service-account-requests` | anyone (when on) | `{name, description?, apps, key}`. Make the key yourself (`amy_` + `secrets.token_urlsafe(32)`) and keep it: the hub stores only its hash, so there's nothing to collect later. Rate limited; 20 pending at most; expires after 14 days. |
| GET | `/api/service-accounts/me` | the account's key | `{status: pending\|denied\|expired, name}` while requested; then `{status: "active", name, apps: [{id, name, port, grants, sync}]}`. 401 for unknown or revoked keys. |

## Signing in to apps

Apps whose manifest has `identity_env` get a secret from the hub. Open passes them
`#amy-id=<token>`: base64url JSON `{v, aud, sub, name, role, iat, exp, jti}`, a dot, and the
base64url HMAC-SHA256 of that payload text with the secret. Apps check the signature, that `aud`
is their id and that it hasn't expired, accept each `jti` once, and start a session of their own.
See [app-manifest.md](app-manifest.md) and `backend/app/identity.py`.

## Links between apps

Links shown both ways (AMY-264) and sharing that follows them (AMY-272). The item holding a link
reports it; the linked item's app asks what links to it. Every call is from an app, with a token
signed by its hub secret (`app-call`), about its own items (`amy_common.links`).

| Method | Path | |
|---|---|---|
| PUT | `/api/links/items/{id}` | `{title, kind, open, visible_to: [usernames] \| null, targets: [{app, id} \| {url}, label?]}`: what the item links to now. Pasted addresses are matched to items by the target app's manifest `links.items`. `{targets}` as understood. No targets forgets the item. |
| DELETE | `/api/links/items/{id}` | The item is gone. |
| PUT | `/api/links/all` | `{items: [{id, ...}]}`: every item the app holds links for, replacing what it reported before. |
| GET | `/api/links/to/{id}?as=<username>` | `{linked_from: [{app, app_name, id, title, kind, open, label}]}`: installed apps' items linking here that the person may see. |
| POST | `/api/links/changed/{id}?by=` | The item changed: each app linking to it is told at its manifest `links.changed` path (`{token}`, event `link-changed` with `target_app`, `target_id`, `items`). `{told: [app ids]}`. |
| POST | `/api/links/share-check` | `{ids, by, person}`: items in other apps these items link to that `person` can't open yet and `by` may share, asked of each app as `by` (`<links.share>/can-see`). `{items: [{app, app_name, id, title, kind}]}`. |
| POST | `/api/links/share` | `{ids, by, person, role, items: [{app, id}]}`: shares the chosen items as `by` (`<links.share>/share`), only those these items really link to. `{shared, failed: [app ids]}`. |
