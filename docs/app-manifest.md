# Making an app installable from the hub

An app shows up in the hub when its GitHub repo:

1. is in the `Amy-WorkspAIce` org (`AMY_GITHUB_ORG`),
2. has the topic **`amy-workspaice-app`** (`AMY_APP_TOPIC`), and
3. has an **`amy-app.json`** manifest at the root of its default branch.

Public repos are visible to every hub. Private repos appear only in hubs whose GitHub token
can read them, and their images (on GHCR) are pulled with that token, so the token must be a
**classic** token with `repo` and `read:packages` (fine-grained tokens can't pull from GHCR).

For development, drop manifests into `<hub data>/apps.d/*.json`; they show up as local apps.

## amy-app.json

```json
{
  "schema": 1,
  "id": "tavern",
  "name": "Tavern",
  "description": "AI-directed roleplay with a cast of character agents.",
  "image": "ghcr.io/amy-workspaice/tavern",
  "variants": [{ "id": "default", "name": "Default", "tag": "latest" }],
  "port": 8490,
  "health": "/health",
  "data": "/data",
  "settings": [
    { "name": "TAVERN_THEME", "label": "Default theme", "default": "fantasy" }
  ],
  "requires": { "ai": { "url_env": "AMY_AI_URL", "key_env": "AMY_AI_KEY" } },
  "available": true
}
```

| Field | Meaning |
|---|---|
| `schema` | Always `1` for now. |
| `id` | Lowercase slug. Container name `amy-<id>`; hostname `<id>` on the suite network. |
| `image` | Image without tag; each variant supplies the tag. |
| `variants` | Install options (e.g. AI Platform `full` with GPU vs `slim`). `gpu: true` gives the container the NVIDIA GPU (nvidia runtime or device request; falls back to CPU with a warning). |
| `port` | The port the app listens on inside the container. The hub publishes it on a free host port (the same number when available). |
| `https_port` | Optional: a second port where the app serves the same thing over HTTPS (the AI Platform uses `8443`, with a self-signed certificate, because browsers only allow the microphone on secure pages). The hub publishes it on a free host port too, and shows **Open with HTTPS**. Apps that gain it later get a port on the next **Update**. |
| `data` | Container path to persist (a Docker volume `amy-<id>-data`, or `<AMY_APPS_DIR>/<id>` on the host). `null` for stateless apps. |
| `settings` | Environment variables to ask for at install. `secret: true` hides the value in the UI; `variants: ["slim"]` asks only for those variants. |
| `provides` | Services this app offers other apps. `{"ai": {"key_env": "AMY_API_KEY"}}`: the hub generates a key into `AMY_API_KEY`. Docs, Sheets and Slides provide `docs`, `sheets` and `slides` (Tasks uses them to show linked items' real titles). An app that starts providing a service is picked up by its dependents on their next **Update** (update the provider first; **Update all** goes in name order). |
| `requires` | Services this app needs. The hub sets `url_env` to the provider's URL (`http://ai-platform:8484` when installed through the hub, or an external AI Platform from Settings) and `key_env` to its key. Required services must exist before install. When an app that provides a service is installed or updated, the hub connects every installed app that uses it (making their containers again; data is kept, stopped apps stay stopped). `"optional": true` means the app works without it (uninstalling the provider then only warns that extras stop). |
| `key_env` | The env var holding the app's own API key. The hub generates it at install (or on the next **Update**), the **Open** button signs the user in with it (`#amy-key=<key>` in the URL; apps should read it, store it and strip it), and **Copy API key** reveals it. |
| `mcp` | Optional: the path where the app serves MCP (Streamable HTTP), e.g. `/mcp`. Once the app (or the AI Platform) is installed or updated, the hub registers it with the AI Platform as a connector (`PUT /api/connectors/<id>` with the app's URL and its own key), so chat can use the app's tools. It re-registers on every update check and removes it on uninstall. Turning a connector off in the AI Platform lasts. |
| `service_accounts` | Optional: where the app takes service accounts from the hub, e.g. `/api/service-keys/hub`. The hub calls `PUT <path>/<account id>` with `{name, key_hash, grants, sponsor}` (the key's SHA-256 hex; `grants` is whatever the admin set for this app; `sponsor` is the hub person who made or approved the account, or null, so the app can share what the bot makes with them, AMY-183) and `DELETE <path>/<account id>`, with the app's own key. The app then accepts `Authorization: Bearer amy_...` keys whose hash matches and acts as that account. Answer `{"notes": [...]}` to tell the admin about grants it couldn't apply. |
| `grant_items` | Optional: items a service account's grant can name by key, e.g. `{"key": "spaces", "label": "Spaces"}`. The hub's service account form then has a box for them, and the grant holds `{"spaces": ["SBE"], "role": "editor"}`. The app should let a bot create a named item only if its grant names it (AMY-182). Tasks without this field is treated as `projects`. |
| `identity_env` | Optional: an env var the hub fills with a generated secret. Then **Open** signs people in to the app with their own hub account: it passes `#amy-id=<token>` (see `backend/app/identity.py`: base64url JSON `{aud, sub, name, role, iat, exp, jti}` + HMAC-SHA256 with the secret, valid 2 minutes) instead of the app's key, and only admins can copy the key. The app checks the token and starts its own session. When an admin deletes an account, the hub sends each such app `POST /api/auth/hub/account-deleted {"token"}` (same format, `"kind": "account-deleted"`, single use, 5 minutes); `amy_common` 0.10+ serves it (`People.router(on_deleted=...)` or `account_events(identity, fn)`), ends the person's sessions and shares, and lets the app remove what it keeps for them. When an admin changes someone's role or resets their password, the hub sends `POST /api/auth/hub/account-changed {"token"}` (`"kind": "account-changed"`, with the person's `role` in that app and `sign_out`); `amy_common` 0.24+ updates the role of the sessions already open, or ends them on a password reset (AMY-199). The hub also sets `AMY_HUB_URL` for these apps, and they can ask `GET /api/people/directory?q=` there for the people who can use them (AMY-159), with a token signed by their own secret: `{"kind": "app-call", "iss": <app id>, "aud": "hub", "exp"}`, at most 2 minutes. Hub 0.36 (`amy_common` 0.34+, AMY-263, AMY-274): sign-in and access tokens and `account-changed` carry the person's `prefs` (time zone, week start, date format, clock, set once in Home); renaming an account sends `account-renamed` (`new_name`), and removing one may send `hand_to` (the username that gets their things) with `account-deleted`. The result per app is in the history. |
| `files` | Optional: where the app serves the shared files API (`amy_common.files`), e.g. `/api/files`. Home lists the app's files with everyone else's, calling it with a 5-minute **access token** (the same format as the sign-in token plus `"kind": "access"`, valid 5 minutes and more than once). Needs `identity_env`. |
| `search` | Optional: where the app serves the shared search API (`amy_common.search`), e.g. `/api/search`. Home's one search box asks it as the person. Needs `identity_env`. |
| `myday` | Optional: where the app serves its My day cards for Home, e.g. `/api/my-day` (contract in common's README). Needs `identity_env`. |
| `uses` | Optional (hub 0.33+, AMY-252): outside services the app can use once an admin links them in **Settings → Linked services**: `{"immich": {"env": {"url": "AMY_IMMICH_URL"}, "why": "Faces on contacts"}}`. Kinds: `immich` (`url`), `ntfy` (`url`), `steam` (`api_key`), `igdb` (`client_id`, `client_secret`). `env` maps the service's fields to the app's env names; the hub also adds the service's host to `AMY_FETCH_ALLOW_HOSTS`, so the app's safe fetch may reach it. `why` is shown next to the service. |
| `forms` | Optional (hub 0.30+): where the app lists the forms a person can fill in, e.g. `/api/forms/menu`, as `{"app", "forms": [search items]}`. Home shows them in an "Ask for something" card (AMY-224). Needs `identity_env`. |
| `dav` | Optional (hub 0.36+, AMY-268): `{"kind": "caldav" \| "carddav", "path": "/dav/"}`, the phone sync the app serves with `amy_common.dav`. Home makes one password per device for every such app and the hub sends the hashes to each (`POST /api/auth/hub/devices`, `"kind": "devices"`, `devices: [{id, label, hash, created_at}]`); Home's `/.well-known/caldav` and `carddav` point phones at the app. Needs `identity_env`. |
| `notifications` | Optional (hub 0.34+): the app's inbox, `/api/inbox` (`amy_common.notify.Notices.router`). Home shows every app's in one inbox, and read, done and answers go back to the app (AMY-261). New notifications are handed to the hub (`POST /api/notify`) to reach the person's phone. Needs `identity_env`. |
| `links` | Optional (hub 0.35+): links between apps' items, shown both ways (AMY-264). `{"items": ["/d/{id}"], "changed": "/api/links/changed", "share": "/api/links"}`: `items` are the paths the app's items open at, so a pasted link is matched to the item; `changed` is where the hub says an item this app links to changed; `share` is where the hub asks, as the person sharing, which items someone can't open yet and shares them (AMY-272). Apps report the links they hold with `amy_common.links.LinkClient` and serve `links_router`. Needs `identity_env`. |
| `home` | Only the Home app: `{"url_env": "AMY_HUB_URL"}`. The hub puts its own address there and answers `/api/home/*` to this app's key only. That key is never shown or passed to a browser. |
| `acts_for_people` | Only the AI Platform: `{"url_env": "AMY_HUB_URL"}`. The hub puts its own address there and, to this app's key only, hands out 5-minute access tokens at `POST /api/people/tokens` (`{"username", "app_id"}`), so Amy can use another app's tools as the person she's helping. |
| `features` | Optional: parts of the app an admin can turn off in Apps → Customize, e.g. `[{"id": "calendar", "label": "Calendar", "description": "The calendar tab in projects.", "default": true}]` (up to 50; `default` is whether it starts on). The hub returns the choices with the theme, `features` in `GET /api/theme?app=<id>` (`{"calendar": false, …}`), and the app hides what is off (`useFeature(id)` from `@amy-workspaice/suite/theme`). It only hides: the API stays the same. Every installed app can also get **its own frontend** in Customize: the hub mounts a folder (`<apps_dir>/<id>-frontend`, or the volume `amy-<id>-frontend`) read-only at `/app/custom` and sets `AMY_STATIC_DIR` to it, so the app serves the `index.html` and `assets/` put there instead of its own. |
| `available` | `false` lists the app as "Coming soon" (no image published yet). |

Apps should serve `GET /health` and read everything from environment variables. Data written
outside `data` is lost on update, because the hub recreates the container from the new image.
After an update the hub deletes the app's previous image once no container uses it, and it
sweeps any other untagged images of installed apps at startup and before each update check,
so updates don't leave orphan images behind.

Containers run with `unless-stopped`, so Docker restarts apps that crash. Docker doesn't retry
a container whose *start* failed (on a reboot before the GPU driver is ready, say), so the hub
checks every minute and starts those again, backing off from 1 to 30 minutes. Apps someone
stopped stay stopped. The Apps page shows why a stopped app isn't running and since when.
