<img src="https://raw.githubusercontent.com/Amy-WorkspAIce/brand/main/banners/amy-workspaice-banner-github.svg" alt="Amy-WorkspAIce: the digital workspace of the future" width="100%">

# Amy-WorkspAIce Hub (the Admin Dashboard)

Shown as **Admin Dashboard** since v0.15; the repo, image and container are still `hub`.

The one container you install. The hub finds the Amy-WorkspAIce apps, installs the ones you
pick as their own containers, connects them to each other, and keeps them updated.

- **App catalog from GitHub.** Apps are repos in the `Amy-WorkspAIce` org tagged
  `amy-workspaice-app` with an [`amy-app.json` manifest](docs/app-manifest.md). No setup
  needed; a GitHub token in Settings only raises rate limits or adds private apps of your own.
- **One-click installs** with versions (AI Platform with GPU or slim), settings, a free port,
  persistent data, and the NVIDIA GPU passed through when the app needs it.
- **Automatic wiring.** Installing the AI Platform generates its API key; apps that need AI get
  its address and key passed in. Already running an AI Platform? Connect it in Settings.
- **Accounts:** on first start, enter the API key from the logs once to create the admin
  account; after that people sign in with a username and password. Admins add people as
  **admins** (manage apps, settings, users) or **members** (see and open apps). Members who
  sign in here are sent to Home when it's installed and running (v0.25, AMY-76); without Home
  they keep the app list here.
- **Roles per app** (v0.24, AMY-156): the suite role is each person's default in every app;
  **Admin in…** on Users overrides it app by app (a member who is admin in Tasks only, or an
  admin who is a member in one app). The hub puts the role for that app in the tokens it signs
  (Open, Home, Amy acting for someone), so apps need no change. Only suite admins use the Admin
  Dashboard. Invites can carry per-app roles too, and **Your account** lists what you
  administer. Every change to a person or service account (roles, scopes, keys, people added
  or removed) is in an audit log, shown on each account (**History**) and under **Recent
  changes**; it's admin-only, apart from the app history service accounts can read.
- **Update alerts:** the hub checks GitHub's registry for newer images of each installed app
  (on start, every 6 hours, or on demand) and badges the ones with an update. **Update all**
  downloads the new images three at a time while every app keeps running, and each app restarts
  as soon as its own download is done (three restarts at a time); no app waits for a slow one.
  An app that uses a service another app is updating (the AI Platform) restarts right away and
  is connected to the new version when that one is back. A download that gets nothing new for
  10 minutes, or takes over 3 hours, is given up; a restart over 10 minutes fails. An app whose
  download or restart fails stays on its old version and the others carry on. Single updates and
  installs follow the same rules and share the same download and restart slots; a row that's
  waiting says what for, e.g. "Waiting to download (after ai-platform 24%)".
- **Self-healing:** every minute the hub checks its apps. One whose start failed (e.g. the GPU
  wasn't ready at boot) is started; one whose container disappeared (e.g. an update cut short)
  is recreated from its saved settings, with its data intact. A failed update restores the app
  straight away. What happened is kept in each app's **history** (Logs & history).
- **Tracing problems** (v0.20): the hub follows Docker's events for its apps, so the history
  says when a container was stopped, crashed, ran out of memory or was removed, and whether
  the hub did it (an update, repair, stop or removal, with the reason) or something else on
  the server did (a cleanup or backup job). Watchdog errors go in the history too, and the
  hub's own log is kept in `<data>/logs/hub.log` across restarts: `GET /api/hub/logs`
  (logs:read) and `GET /api/hub/history` (history:read) for admins and bots.
- **Sign in once:** Open signs you in to apps with your own hub account (apps that support it,
  like Tasks), so each person sees their own things; older apps get the key the hub generated.
- **Home for everyone, the Admin Dashboard for admins** (v0.15, ADR-0017): install the
  **Home** app and people sign in, sign up and open their apps there. The accounts stay here.
  Home calls `/api/home/*` with its own key, which never leaves the server. Under **Users →
  Signing up**, choose who can make an account: nobody, people with an **invite link** (the
  default; each works once and expires), or anyone who can reach Home. Members who land on
  the sign-in page here get a link to Home.
- **Customize each app** (v0.16, AMY-87): **Apps → Customize** turns parts of an app off
  for everyone (Tasks' calendar, notes, activity or AI help; Sheets' charts; …), as the app
  declares them in `features`; apps pick it up with the theme, no restart. It hides them; the
  API stays the same. **Your own frontend** mounts a folder (or volume) for the app and points
  `AMY_STATIC_DIR` at it, so it serves the pages you build instead of its own.
- **Access tokens:** apps that take hub accounts also accept a 5-minute token the hub signs
  for Home, so Home lists files and tasks exactly as the person would see them.
- **Manage everything:** open, copy an app's API
  key, start/stop, restart, update (data and settings are kept), logs, uninstall (keep or
  delete data).

> **Status: early development (v0.8).** Apps: AI Platform, Docs, Sheets, Slides, Tasks and the
> rest of the suite, plus any app that ships an `amy-app.json`.

## Install

### Unraid

Add the template from `deploy/unraid/amy-hub.xml` (Docker → Add Container → Template URL:
`https://raw.githubusercontent.com/Amy-WorkspAIce/hub/main/deploy/unraid/amy-hub.xml`).
Set **Apps data folder** (default `/mnt/user/appdata/amy`). Then open the WebUI and enter the
API key from the container log.

### Docker

```bash
docker run -d --name amy-hub -p 8480:8480 \
  -v amy-hub-data:/data \
  -v /var/run/docker.sock:/var/run/docker.sock \
  ghcr.io/amy-workspaice/hub:latest
docker logs amy-hub   # shows the API key on first start
```

Or use `deploy/docker/docker-compose.yml`.

Open `http://<host>:8480`: the first visit asks for that API key once and creates your admin
account.

## Security

The hub talks to Docker through its socket, which is root-level access to the host's Docker
(the same as Portainer or Umbrel). Its API needs the hub API key, secrets live in
`/data/secrets` with owner-only permissions, and secret values (tokens) are only revealed to
admins and members who open an app. Passwords are scrypt-hashed; sessions are HttpOnly
cookies (stored hashed), cookie-signed changes need a custom header (no cross-site requests),
and failed sign-ins are rate limited. The API key remains for scripts (bearer token, admin).

Apps that take hub accounts (their manifest has `identity_env`, e.g. Tasks v0.4) get a secret
from the hub; **Open** passes them a two-minute, single-use token naming you, signed with it, so
each person sees only their own and shared things there and the app's key stays with admins.
Older apps still get their key on Open (members then have that app's full access). See
`backend/app/identity.py` for the token format.

## Service accounts

**Service accounts** (admins) are for bots, AI agents and scripts: a name, one `amy_...` key,
and the apps it may use (Tasks from v0.7). The hub sends each app the name and a hash of the
key, never the key, so what the account does is credited to it; what it can touch inside an
app (Tasks: which projects) is set per app. Rotate or revoke from one page. With **requests**
turned on, an agent can ask for an account itself: it makes its own key and sends it once, the
hub stores only the hash, and the key starts working when an admin approves.

**Scopes** (v0.14): each app lists everything an account can be given (its manifest's
`scopes`, like `tasks:read` or `models:write`), and the account form shows them per app as a
checklist, grouped into reads and changes, with presets (*Read everything*, *Read and write*,
*Custom*). Tasks keeps its project picker alongside. The chosen scopes go to the app as
`grants: {"scopes": [...]}`; the app refuses the rest, naming the scope it would need, and
reports scopes it doesn't know in the sync notes. Making or showing keys, tokens, users,
backups and service accounts is never grantable, in any app. Requests can ask for scopes
(`amy.py request --app tasks:AMY:editor:tasks:read,tasks:write`), and an admin can **Review** a
request, trim what it asks for, and approve. `GET /api/service-accounts/me` lists the scopes
each app gave the key.

**Every grant has real scopes, least privilege** (v0.23, AMY-129): an account may only do what
its scopes list. Grants from before scopes were given real ones once, on start: what they could
do before, minus admin scopes (`projects:admin`, `spaces:admin`); each change is in the hub's
history (`GET /api/hub/history`, "service account scopes") and in a notice on Service accounts
listing who lost which admin scope, until an admin dismisses it. A new grant without scopes
gets its role's least privilege (viewer reads, editor reads and writes), never admin; *Read and
write* leaves admin scopes out too, and they're listed apart, to tick on purpose.

**Presets follow app updates** (v0.24, AMY-156): a grant can be a preset instead of a list:
`{"preset": "read" | "write" | "admin"}` (*Read everything*, *Read and write*, *Admin*). The hub
works its scopes out from what the app declares, and again after each update, so an *Admin*
account gets the scopes a newer version adds (recorded in its history). *Custom* keeps exactly
what's ticked. **Admin in every app…** sets *Admin* everywhere at once, Admin Dashboard
included (install, update, start, stop, settings), but never people, keys, backups or service
accounts, and apps installed later aren't added by themselves. Existing grants keep their exact
scopes: nothing is widened on update.

**Bots work for someone** (v0.22, AMY-182/183): the admin who makes or approves an account is
its **sponsor**, and the hub sends that to each app. Apps share what the bot creates with its
sponsor as editor (the install's owner if there is none), so nothing a bot makes is hidden
from the person it works for. An app's manifest can say which items a grant names by key
(`grant_items`: Tasks projects, Docs spaces), and the form shows a box for them per app; a bot
may create a named item that doesn't exist yet only if its grant names it
(`amy.py request --app docs:SBE:editor`). Since AMY-249 that needs no admin right: an editor
grant with the app's `create_scope` (`grant_items.create_scope`: Tasks' "Change tasks", Docs'
"Change pages") may make exactly the items it names, and the form says, next to the names,
whether it can and what it still lacks. A viewer grant can't make them.

The **hub** is one of the apps an account can be given, with scopes of its own: status, logs
(anything that looks like a key blanked out), history, the catalog and settings to read, and
managing apps or appearance to change. Accounts from before scopes keep what they could do:
read status, history and logs here, and the reads the AI Platform allowed.

## Linked services

**Settings → Linked services** (v0.33, AMY-252) links services outside the suite once for every
app that uses them, instead of inside each app: **Immich** (Directory's faces and photos), a
self-hosted **ntfy** (Tasks, Calendar and Games alerts), the **Steam Web API** and **IGDB**
(Games). Each has a **Test** button, tried from the hub, and a choice of which apps may use it.
The hub passes the address or key to those apps and lets their safe fetch reach the address, so
nobody edits `AMY_FETCH_ALLOW_HOSTS` by hand. Changing one restarts the apps that use it.

Type the address the apps reach the service at, such as `http://192.168.1.10:2283`, never
`localhost`: inside each container that means the container itself, not your server.

## HTTPS

**Settings → HTTPS** (v0.11) serves the hub and every app over HTTPS, each on its own port (the
app's port + 1000, e.g. Tasks 8530 → 9530), so browsers allow the microphone and notifications.
The hub runs a small gateway container (`amy-gateway`, Caddy) for it; apps don't change. Give it
the addresses you open the suite by:

- a **Tailscale name** (`tower.tail1234.ts.net`): real certificates from Tailscale, trusted by
  every device on your tailnet. Needs Tailscale on the server (Unraid: the Tailscale plugin) with
  MagicDNS and HTTPS certificates turned on in the Tailscale admin console;
- **LAN addresses** (IP or host name): certificates from the gateway's own authority. Download
  its certificate from the same page and install it once per device (steps are shown there).

Open then uses HTTPS automatically. See ADR-0015 in the strategy repo for why it works this way.

## Backups

**Settings → Backups** (v0.12) backs up every app and the hub itself, daily at the hour you
choose or on demand, keeping the newest few. Each app packs its own data (databases copied
safely while running, files, keys); AI models are left out and download again. Restore puts
one app back as it was, keeping what it had since aside (`.restore-previous` in its data
folder), and restarts it. **Export everything** downloads every app's content in open formats
(Markdown, CSV, Word, Excel, PowerPoint, JSON), with no keys or passwords.

Backups go to `<data>/backups` unless `AMY_BACKUP_DIR` says otherwise. Point that at a folder
on another disk (map an Unraid share into the hub), or download backups now and then: a
backup on the same disk doesn't survive losing that disk.

**Copy to GitHub** (v0.13, optional, off by default) commits the chosen apps' exports to a
private GitHub repo after each backup: a readable off-site copy with history, no keys or
passwords, and no raw database tables. It needs a fine-grained token with only
*Contents: Read and write* on that one repo; public repos are refused. Only changed files
are uploaded. Apps need v0.4 (Docs), v0.3
(Sheets, Slides), v0.14 (Tasks) or v0.20 (AI Platform) or newer; any other app that serves the
backup export is copied too.

## Themes and customization

Each person picks a theme once in their hub account (dark, light or match system; six color
schemes, all contrast-checked; high contrast; the brand font or their device's) and every app
follows it. Admins set the defaults, the suite's name and logo, and custom CSS for every app
or one. You can also serve your own frontend for any app. See
[docs/customization.md](docs/customization.md).

## API

The web page is built on the hub's HTTP API, open to scripts with the hub API key: see
[docs/api.md](docs/api.md). Apps describe themselves to the hub with a manifest:
[docs/app-manifest.md](docs/app-manifest.md).

## Configuration

| Variable | Default | |
|---|---|---|
| `AMY_API_KEY` | generated | Hub API key. |
| `AMY_APPS_DIR` | (volumes) | Host folder for app data; each app gets `<dir>/<id>`. Empty: Docker volumes `amy-<id>-data`. |
| `AMY_GITHUB_TOKEN` | | Classic token (`repo`, `read:packages`) for private apps. Can be set in Settings instead. |
| `AMY_GITHUB_ORG` / `AMY_APP_TOPIC` | `Amy-WorkspAIce` / `amy-workspaice-app` | Where apps are discovered. |
| `AMY_DOCKER_HOST` | `unix:///var/run/docker.sock` | Or `tcp://host:2375`. |
| `AMY_UPDATE_CHECK_HOURS` | `6` | How often to check for app updates; `0` turns automatic checks off. |
| `AMY_NETWORK` | `amy-suite` | Docker network the apps share. The hub joins it at start so it can reach them. |
| `AMY_HUB_CONTAINER` | (hostname, else `amy-hub`) | The hub's own container, for joining that network. |
| `PUID` / `PGID` | | Passed to apps that drop root (Unraid: 99/100). |
| `TZ` | | Your time zone (Unraid sets it). Passed to every app, so due dates and reminders follow your clock. |

## Development

```bash
cd backend && pip install -e ".[dev]" && ruff check . && pytest
cd frontend && npm install && npm run dev   # proxies /api to the backend on :8480
```

The tests run the full install/wire/update/uninstall flow against in-memory fakes of the
Docker API and GitHub (`backend/tests/fakes.py`).

## License

[AGPL-3.0](LICENSE).
