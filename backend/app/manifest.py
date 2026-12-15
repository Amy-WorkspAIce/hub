"""The app manifest: ``amy-app.json`` at the root of each app's repo.

It tells the hub how to run the app (image, port, data directory, GPU), which settings to
ask for at install, and how to connect it to other apps: an app *provides* a service (the
AI Platform provides ``ai``) or *requires* one, and the hub passes the provider's URL and
key into the requiring app's environment.

Example (the AI Platform)::

    {
      "schema": 1,
      "id": "ai-platform",
      "name": "AI Platform",
      "description": "Local models on your GPU with an OpenAI-compatible API.",
      "image": "ghcr.io/amy-workspaice/ai-platform",
      "variants": [
        {"id": "full", "name": "With Ollama (NVIDIA GPU)", "tag": "latest", "gpu": true},
        {"id": "slim", "name": "Slim (external Ollama)", "tag": "slim"}
      ],
      "port": 8484,
      "data": "/data",
      "provides": {"ai": {"key_env": "AMY_API_KEY"}}
    }
"""

from pydantic import BaseModel, ConfigDict, Field, model_validator

SLUG = r"^[a-z0-9][a-z0-9-]{0,39}$"
ENV_NAME = r"^[A-Z_][A-Z0-9_]{0,63}$"


class Variant(BaseModel):
    id: str = Field(pattern=SLUG)
    name: str
    tag: str = Field(default="latest", pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")
    description: str = ""
    gpu: bool = False


class Setting(BaseModel):
    """An environment variable the user can fill in when installing."""

    name: str = Field(pattern=ENV_NAME)
    label: str
    description: str = ""
    default: str = ""
    secret: bool = False
    required: bool = False
    # Only ask for this with these variants (empty: all).
    variants: list[str] = []


class Provides(BaseModel):
    # The environment variable the app reads its own API key from. The hub generates the
    # key at install and hands it to apps that require this service.
    key_env: str = Field(pattern=ENV_NAME)


class Requires(BaseModel):
    url_env: str = Field(pattern=ENV_NAME)
    key_env: str = Field(pattern=ENV_NAME)
    optional: bool = False


class HomeInfo(BaseModel):
    """Marks the Home app (ADR-0017): the hub puts its own address in ``url_env`` and answers
    the Home API (/api/home) to this app's key only."""

    url_env: str = Field(pattern=ENV_NAME)


class FeatureInfo(BaseModel):
    """A part of the app an admin can turn off (AMY-87), e.g. Tasks' calendar. Apps get the
    choices with the theme (``features`` in GET /api/theme?app=<id>) and hide what's off."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,40}$")
    label: str = Field(max_length=80)
    description: str = Field(default="", max_length=300)
    default: bool = True


class ScopeInfo(BaseModel):
    """One thing a service account can be given in the app (AMY-116), e.g. ``tasks:read``."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*(:[a-z][a-z0-9_-]*)?$", max_length=60)
    label: str = Field(max_length=80)
    description: str = Field(default="", max_length=300)
    write: bool = False


class AppManifest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    schema_version: int = Field(default=1, alias="schema")
    id: str = Field(pattern=SLUG)
    name: str
    description: str = ""
    icon: str | None = None
    image: str = Field(pattern=r"^[a-z0-9][a-z0-9./_-]*$")
    variants: list[Variant] = Field(default_factory=lambda: [Variant(id="default", name="Default")])
    port: int = Field(ge=1, le=65535)
    # The same app over HTTPS, if it serves that too (browsers allow the microphone only on
    # secure pages). Mapped to a host port of its own.
    https_port: int | None = Field(default=None, ge=1, le=65535)
    health: str = "/health"
    data: str | None = "/data"
    settings: list[Setting] = []
    provides: dict[str, Provides] = {}
    requires: dict[str, Requires] = {}
    # The env var holding the app's own API key (for its web UI and API). The hub generates
    # it, so its Open button can sign the user in and other apps can be handed the key.
    key_env: str | None = Field(default=None, pattern=ENV_NAME)
    # Where the app serves MCP (e.g. "/mcp"): the hub registers it with the AI Platform as a
    # connector, so chat can use the app's tools. Calls use the app's own key (key_env).
    mcp: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    # The env var for a secret the hub generates to sign "who is opening this" tokens: Open
    # then signs people in to the app with their own hub account (see app.identity) instead
    # of handing them the app's key.
    identity_env: str | None = Field(default=None, pattern=ENV_NAME)
    # Where the app takes service accounts from the hub (e.g. "/api/service-keys/hub"): the
    # hub PUTs ``<path>/<account id>`` with the account's name, key hash and grants, and
    # DELETEs it when the account is revoked or loses the app. Calls use the app's own key.
    service_accounts: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    # Everything a service account can be given in the app (AMY-116): the hub shows them as
    # checkboxes and pushes the chosen ones as ``grants: {"scopes": [...]}``.
    scopes: list[ScopeInfo] = Field(default_factory=list, max_length=100)
    # Where the app serves the shared files API (amy_common.files, e.g. "/api/files"): Home
    # lists its files with everyone else's.
    files: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    # Set only by the Home app.
    home: HomeInfo | None = None
    # Parts of the app an admin can turn off (AMY-87).
    features: list[FeatureInfo] = Field(default_factory=list, max_length=50)
    # False while an app is listed but has no published image yet.
    available: bool = True

    @model_validator(mode="after")
    def _check(self) -> "AppManifest":
        if self.schema_version != 1:
            raise ValueError(f"unsupported manifest schema {self.schema_version}")
        if not self.variants:
            raise ValueError("at least one variant is required")
        ids = [v.id for v in self.variants]
        if len(ids) != len(set(ids)):
            raise ValueError("variant ids must be unique")
        return self

    def own_key_env(self) -> str | None:
        """Where the app's own key lives: ``key_env``, else the key of a service it provides."""
        if self.key_env:
            return self.key_env
        return next((p.key_env for p in self.provides.values()), None)

    def generated_keys(self) -> set[str]:
        return (
            {p.key_env for p in self.provides.values()}
            | ({self.key_env} if self.key_env else set())
            | ({self.identity_env} if self.identity_env else set())
        )

    def variant(self, variant_id: str | None) -> Variant:
        if variant_id is None:
            return self.variants[0]
        for v in self.variants:
            if v.id == variant_id:
                return v
        raise KeyError(variant_id)
