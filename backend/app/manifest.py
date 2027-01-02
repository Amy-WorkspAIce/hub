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

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SLUG = r"^[a-z0-9][a-z0-9-]{0,39}$"
ENV_NAME = r"^[A-Z_][A-Z0-9_]{0,63}$"
ITEM_PATH = re.compile(r"^/[A-Za-z0-9/_.?=&{}-]{1,100}$")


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
    variants: list[str] = []


class Provides(BaseModel):
    key_env: str = Field(pattern=ENV_NAME)


class Requires(BaseModel):
    url_env: str = Field(pattern=ENV_NAME)
    key_env: str = Field(pattern=ENV_NAME)
    optional: bool = False


class Uses(BaseModel):
    """An outside service the app can use once an admin links it in the Admin Dashboard's
    Linked services (AMY-252), e.g. Immich. ``env`` maps the service's fields to the app's
    environment (``{"url": "AMY_IMMICH_URL"}``); the hub also lets the app reach the service's
    host (``AMY_FETCH_ALLOW_HOSTS``), so nobody edits allow-lists by hand. ``why`` says what the
    app does with it, shown next to the service."""

    env: dict[str, str] = Field(default_factory=dict, max_length=10)
    why: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def _env_names(self) -> "Uses":
        for field, name in self.env.items():
            if not re.match(r"^[a-z_]{1,30}$", field) or not re.match(ENV_NAME, name):
                raise ValueError(f"uses.env {field!r}: {name!r} isn't a field and env name")
        return self


class HomeInfo(BaseModel):
    """Marks the Home app (ADR-0017): the hub puts its own address in ``url_env`` and answers
    the Home API (/api/home) to this app's key only."""

    url_env: str = Field(pattern=ENV_NAME)


class ActsForPeople(BaseModel):
    """The app may call other apps as one of the people using it (the AI Platform, so Amy
    works as the person she's helping). The hub puts its own address in ``url_env`` and gives
    this app's key 5-minute access tokens at ``POST /api/people/tokens``."""

    url_env: str = Field(pattern=ENV_NAME)


class LinksInfo(BaseModel):
    """Links between apps' items (AMY-264). ``items`` are the paths the app's items open at,
    with ``{id}`` for the item (``"/d/{id}"``), so the hub knows a pasted link points here.
    ``changed`` is where the hub tells the app that an item it links to has changed (renamed,
    moved, shared, deleted), so it can refresh what it shows of it. ``share`` is where the app
    answers, as the person sharing, which of its items someone can't see yet and shares them
    (``<share>/can-see``, ``<share>/share``; AMY-272)."""

    items: list[str] = Field(default_factory=list, max_length=10)
    changed: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    share: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")

    @field_validator("items")
    @classmethod
    def _paths(cls, items: list[str]) -> list[str]:
        for item in items:
            if not ITEM_PATH.match(item) or item.count("{id}") != 1:
                raise ValueError("a links item path is like /d/{id}")
        return items


class CreateKind(BaseModel):
    """A kind of thing the app makes from the suite's New menu (AMY-267)."""

    kind: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,30}$")
    label: str = Field(min_length=1, max_length=40)
    icon: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]{0,30}$")


class CreateInfo(BaseModel):
    """Where the app makes new things for Home (``amy_common.create``), and which kinds."""

    path: str = Field(pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    kinds: list[CreateKind] = Field(default_factory=list, max_length=12)


class FeatureInfo(BaseModel):
    """A part of the app an admin can turn off (AMY-87), e.g. Tasks' calendar. Apps get the
    choices with the theme (``features`` in GET /api/theme?app=<id>) and hide what's off."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]{0,40}$")
    label: str = Field(max_length=80)
    description: str = Field(default="", max_length=300)
    default: bool = True


class GrantItems(BaseModel):
    """Items a service account's grant can name by key in this app, like Tasks projects or
    Docs spaces (AMY-182): ``{"key": "spaces", "label": "Spaces"}``. The grant then holds
    ``{"<key>": [KEYS], "role": "viewer" | "editor"}``. ``create_scope`` (AMY-249) is the scope an
    editor grant needs to make a named item that doesn't exist yet, without the admin scope."""

    key: str = Field(pattern=r"^[a-z_]{2,20}$")
    label: str = Field(min_length=1, max_length=40)
    create_scope: str | None = Field(default=None, max_length=60)


class ScopeInfo(BaseModel):
    """One thing a service account can be given in the app (AMY-116), e.g. ``tasks:read``."""

    id: str = Field(pattern=r"^[a-z][a-z0-9_-]*(:[a-z][a-z0-9_-]*)?$", max_length=60)
    label: str = Field(max_length=80)
    description: str = Field(default="", max_length=300)
    write: bool = False
    admin: bool = False

    @property
    def manages(self) -> bool:
        """An admin scope (managing containers, sharing, settings): never given by default."""
        return self.admin or self.id.endswith(":admin")


class DavInfo(BaseModel):
    """Phone sync the app serves (AMY-268): Home sends the person's device passwords to it and
    points ``/.well-known/caldav`` or ``carddav`` at ``path``."""

    kind: Literal["caldav", "carddav"]
    path: str = Field(default="/dav/", pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")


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
    https_port: int | None = Field(default=None, ge=1, le=65535)
    health: str = "/health"
    data: str | None = "/data"
    settings: list[Setting] = []
    provides: dict[str, Provides] = {}
    requires: dict[str, Requires] = {}
    uses: dict[str, Uses] = {}
    key_env: str | None = Field(default=None, pattern=ENV_NAME)
    mcp: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    identity_env: str | None = Field(default=None, pattern=ENV_NAME)
    service_accounts: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    scopes: list[ScopeInfo] = Field(default_factory=list, max_length=100)
    grant_items: GrantItems | None = None
    files: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    search: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    myday: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    forms: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    notifications: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    links: LinksInfo | None = None
    create: CreateInfo | None = None
    mail_replies: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    activity: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    trash: str | None = Field(default=None, pattern=r"^/[A-Za-z0-9/_.-]{0,100}$")
    home: HomeInfo | None = None
    dav: DavInfo | None = None
    acts_for_people: ActsForPeople | None = None
    features: list[FeatureInfo] = Field(default_factory=list, max_length=50)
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
