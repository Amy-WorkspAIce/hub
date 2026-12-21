"""Print a gateway Caddyfile like the hub makes, for CI to check with the real Caddy."""

import sys
from types import SimpleNamespace

from app.gateway import Gateway


def utf8_output() -> None:
    """Print UTF-8 whatever the console's code page, so non-ASCII text can't crash (AMY-186)."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


utf8_output()

apps = SimpleNamespace(hub_name="amy-hub", started_hooks=[])
store = SimpleNamespace(
    get_app=lambda i: SimpleNamespace(id=i, manifest=SimpleNamespace(port={"tasks": 8530}[i]))
)
settings = SimpleNamespace(container_prefix="amy-", tailscale_socket="/x", network="amy-suite")
gw = Gateway(settings, None, store, apps)
print(
    gw.caddyfile(
        {"hub": 9480, "tasks": 9530},
        ["192.168.50.132", "tower.local", "fe80::1"],
        "tower.tail1234.ts.net",
    ),
    end="",
)
