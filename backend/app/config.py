"""Runtime configuration, read from environment variables prefixed with ``AMY_``."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AMY_", env_file=".env", extra="ignore")

    data_dir: Path = Path("/data")
    backup_dir: Path | None = None

    api_key: str | None = None

    static_dir: Path = Path("/app/static")

    docker_host: str = "unix:///var/run/docker.sock"

    github_org: str = "Amy-WorkspAIce"
    app_topic: str = "amy-workspaice-app"
    github_token: str | None = None
    catalog_ttl_minutes: float = 30
    update_check_hours: float = 6

    network: str = "amy-suite"
    container_prefix: str = "amy-"
    hub_container: str = ""
    public_port: int = 8480

    tailscale_socket: str = "/var/run/tailscale/tailscaled.sock"

    apps_dir: str = ""

    puid: int | None = Field(default=None, validation_alias="PUID")
    pgid: int | None = Field(default=None, validation_alias="PGID")
    tz: str | None = Field(default=None, validation_alias="TZ")


@lru_cache
def get_settings() -> Settings:
    return Settings()
