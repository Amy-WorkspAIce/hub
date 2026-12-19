# Themes and customization

Self-hosted means you can make the suite look like yours. There are four levels, from a click
to a whole new frontend.

## 1. Themes: per person, with suite defaults

Each person picks their theme once, under **Your account → Appearance** in the hub, and every
app follows it:

| Setting | Choices |
|---|---|
| Mode | Dark, Light, Match system |
| Colors | Neon (the Amy-WorkspAIce colors), Ocean, Forest, Ember, Violet, Monochrome |
| Contrast | Normal, High (stronger text and lines) |
| Font | Amy-WorkspAIce (Chakra Petch), or your device's own font |

Anything left on **Suite default** follows what admins set under **Settings → Appearance**.
Every color scheme is checked for contrast in the hub's tests: button text 4.5:1, links and
Amy's color against the page 4.5:1, the primary color against the page 3:1. High contrast
raises muted text to 7:1.

**How apps get it.** When you **Open** an app from the hub, its address carries the hub's
address (`#amy-hub=<origin>`). The app remembers it and asks `GET /api/theme?app=<id>` on the
hub on every load and whenever its tab comes back into view, with your hub cookie (the hub
answers with CORS only to pages on the same host name, that is, apps on the same machine). The
answer is cached, so the next load paints in your theme straight away. An app the hub has never
opened, or one run without a hub, keeps its own dark/light setting.

Apps served over HTTPS can't fetch from a hub on plain HTTP. With **Settings → HTTPS** on, Open
hands apps the hub's HTTPS address, so they follow your theme over HTTPS too (cookies are shared
across ports of the same host, so you're already signed in there). Otherwise apps on HTTPS (such
as the AI Platform's own port 8443) keep the theme they cached over HTTP.

## 2. Name, logo and custom CSS (admins)

Under **Settings → Appearance**:

- **Name**: replaces the Amy-WorkspAIce logo at the top of the hub and every app, as text.
- **Logo**: a PNG, JPEG, WebP or SVG up to 1 MB, shown instead (about 180 × 28 shows best).
  SVGs are served with a sandboxing Content-Security-Policy, so a script inside one can't run.
- **Custom CSS**, for every app or for one: added after the app's own styles, so it can change
  anything. Prefer the design tokens; class names can change between versions:

```css
/* Every app: your brand colors and fonts */
:root { --magenta: #0f62fe; --on-magenta: #fff; --font-sans: "IBM Plex Sans", sans-serif; }
:root[data-theme="light"] { --magenta: #0043ce; }
@media (prefers-color-scheme: light) { :root:not([data-theme]) { --magenta: #0043ce; } }
```

The tokens are listed in [Amy-WorkspAIce/brand](https://github.com/Amy-WorkspAIce/brand)
(`tokens/tokens.json`): `--night-000…300` (backgrounds), `--ink`, `--ink-muted`, `--ink-faint`
(text), `--line`, `--magenta` (primary actions), `--cyan` (Amy, links), `--danger`,
`--success`, `--font-sans`, `--font-display`, `--space-*`, `--radius-*`. Custom CSS is trusted
(only admins can save it) and is not checked for contrast: check your colors in light and dark.

## 3. Layout and features

Not yet: choosing which sections and features each app shows is on the roadmap.

## 4. Your own frontend

Every app's web page is a client of that app's documented HTTP API (see each app's
`docs/api.md`). To serve your own page instead,
build it to a folder with an `index.html` and point the app at it with `AMY_STATIC_DIR`
(the app serves `index.html` for every path that isn't `/api`, `/mcp` or a file in the
folder). For apps run with plain Docker:

```sh
docker run ... -v /path/to/my-ui:/my-ui:ro -e AMY_STATIC_DIR=/my-ui ghcr.io/amy-workspaice/tasks
```

The hub can't set this for apps it installs yet. To follow the suite theme in your own page,
read `GET <hub>/api/theme?app=<id>` (with `credentials: "include"`): `theme.mode` goes on
`<html data-theme>` (no attribute for `system`), and `css` goes in a `<style>` after your own.
`@amy-workspaice/suite/theme` (the npm package in [amy-common](https://github.com/Amy-WorkspAIce/common)) does exactly this; apps install it from a tagged release.

## API

| Method | Path | Who | |
|---|---|---|---|
| GET | `/api/theme?app=<id>` | anyone | `{theme, css, brand: {name, logo}, account_url, signed_in}`: the asker's theme (the suite defaults when not signed in). CORS for pages on the hub's host name. |
| GET | `/api/brand/logo` | anyone | The suite logo, if one is set. |
| GET | `/api/appearance/choices` | anyone | Modes, color schemes (with swatches), contrasts, fonts. |
| GET/PUT | `/api/account/theme` | signed in | Your own picks: `{mode?, accent?, contrast?, font?}`; a missing key follows the suite. |
| GET/PUT | `/api/settings/appearance` | admin | `{default, name, clear_name, css: {"*": "...", "<app id>": "..."}}`. |
| PUT/DELETE | `/api/settings/appearance/logo` | admin | The image is the request body. |
