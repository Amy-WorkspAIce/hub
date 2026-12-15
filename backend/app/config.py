"""Runtime configuration, read from environment variables prefixed with ``AMY_``."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AMY_", env_file=".env", extra="ignore")

    # Where the hub keeps its state (installed apps, settings, secrets). Map to a volume.
    data_dir: Path = Path("/data")
    # Where backups go (Settings > Backups). Empty: <data_dir>/backups. Better on another
    # disk: map a folder (e.g. an Unraid share) into the hub and point this at it.
    backup_dir: Path | None = None

    # API key for the hub's /api. Auto-generated into data_dir if unset.
    api_key: str | None = None

    # Directory holding the built frontend. Served at / when present.
    static_dir: Path = Path("/app/static")

    # Docker Engine API: a unix socket (mount /var/run/docker.sock) or tcp://host:port.
    docker_host: str = "unix:///var/run/docker.sock"

    # App discovery: repos in this GitHub org tagged with this topic, each with an
    # amy-app.json manifest. Private repos appear when the GitHub token can see them.
    github_org: str = "Amy-WorkspAIce"
    app_topic: str = "amy-workspaice-app"
    # Normally set on the Settings page; this takes precedence when set.
    github_token: str | None = None
    catalog_ttl_minutes: float = 30
    # How often to check for app updates (0 turns automatic checks off).
    update_check_hours: float = 6

    # The Docker network the suite's containers share, and their name prefix.
    network: str = "amy-suite"
    container_prefix: str = "amy-"
    # The hub's own container, which joins the suite network so it can reach the apps (e.g.
    # to connect them to the AI Platform). Empty: found from the hostname, else "amy-hub".
    hub_container: str = ""
    # The hub's port on the host, for links back to it (Home's "Admin Dashboard" link).
    public_port: int = 8480

    # Where the server's Tailscale socket is, for the HTTPS gateway's Tailscale certificates.
    tailscale_socket: str = "/var/run/tailscale/tailscaled.sock"

    # Host directory for app data, e.g. /mnt/user/appdata/amy on Unraid: each app gets
    # <apps_dir>/<app id>. Empty: Docker named volumes (amy-<app id>-data).
    apps_dir: str = ""

    # Passed on to apps that drop root (Unraid uses 99/100).
    puid: int | None = Field(default=None, validation_alias="PUID")
    pgid: int | None = Field(default=None, validation_alias="PGID")
    # The host time zone (Unraid passes TZ to containers). Apps get it too, so "today" and
    # reminders match the user's clock.
    tz: str | None = Field(default=None, validation_alias="TZ")


@lru_cache
def get_settings() -> Settings:
    return Settings()
