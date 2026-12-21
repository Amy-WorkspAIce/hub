# Notes for AI coding assistants

This is the **Hub** of Amy-WorkspAIce: the one container users install. It discovers apps on
GitHub, installs them as containers through the Docker Engine API, and wires them together.

- Backend: Python/FastAPI in `backend/app` (`catalog.py` discovery, `docker.py` Engine API
  client over the socket, `apps.py` install/wiring/lifecycle, `store.py` state, `routes.py`
  HTTP API). Frontend: React/Vite/TS in `frontend/src`.
- The app manifest format is documented in `docs/app-manifest.md`; keep `manifest.py` and the
  doc in sync, and stay backwards compatible within `schema: 1`.
- Apps talk to each other only through their APIs (e.g. the AI Platform's `/v1`), using the
  URL/key the hub passes in. Don't add app-specific logic to the hub; extend the manifest.
- Auth: `auth.py` (accounts, scrypt passwords, sessions, `current_user`/`require_admin`) and
  `auth_routes.py`. Routes on `routes.router` are for any signed-in user; `routes.admin` is admin-only.
  Keep the CSRF header check for cookie-signed changes.
- Never return secret values (tokens, generated keys) from the API; `_public_app` masks them.
- Tests use fakes for Docker and GitHub (`backend/tests/fakes.py`); new Docker calls need a
  fake endpoint. Checks: `ruff check . && ruff format --check . && pytest` in `backend/`;
  `npm run build` in `frontend/`.
- Brand: follow https://github.com/Amy-WorkspAIce/brand. `frontend/src/brand/` and
  `frontend/public/brand/` are vendored copies (see `frontend/src/brand/README.md`); style with
  brand tokens, no emoji in the UI (`src/icons.tsx`). Name: `Amy-WorkspAIce`.
- License is AGPL-3.0; only add dependencies with compatible licenses.
- **No comments in code** (ADR-0018). Explain with clear names, and Python docstrings or JSDoc
  on declarations. A workaround, to-do or known limit goes on a card in the AMY backlog, never
  in a comment. Linter directives (`# noqa`, `# type: ignore`, `// @ts-expect-error`) are fine.
  CI enforces it: `python scripts/no_comments.py` (Python, YAML, TOML, shell, Dockerfiles) and
  `node ../scripts/no-comments.mjs` from `frontend/` (TS, JS, CSS, HTML).
- Scripts print UTF-8 (AMY-186): every Python script's entry point calls `utf8_output()` first, which reconfigures stdout and stderr to UTF-8 with `errors="replace"` (copy it from `scripts/no_comments.py`), so non-ASCII text can't crash on a Windows console or a pipe. Node scripts already write UTF-8.
