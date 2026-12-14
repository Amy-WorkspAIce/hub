"""Appearance: how the suite looks, for everyone and for each person.

Admins set the suite's defaults (dark/light/system, color scheme, contrast, font), its name and
logo, and custom CSS for the whole suite or one app. Each person can pick their own theme in
their account; what they leave alone follows the defaults.

Apps read the result from ``GET /api/theme`` (see ``routes.theme``): one ready-made CSS string
on top of the brand tokens every app already ships, plus the mode to set as ``data-theme``.
The CSS is built here so every app looks the same without each one knowing the palettes.

Custom CSS is trusted: only admins can write it, and it can restyle anything in any app.
"""

import re
import time
from pathlib import Path

MODES = ("dark", "light", "system")
CONTRASTS = ("normal", "high")
FONTS = ("brand", "system")
DEFAULT = {"mode": "dark", "accent": "neon", "contrast": "normal", "font": "brand"}
MAX_CSS = 50_000
MAX_NAME = 40
MAX_LOGO = 1_000_000
LOGO_TYPES = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "svg": "image/svg+xml"}

# Color schemes: the primary action color ("magenta" in the tokens) and Amy's color ("cyan"),
# each with the text color that sits on it, for dark and light grounds. Every pair is checked
# for contrast in the tests (text on color 4.5:1, Amy's color as link text on the page 4.5:1,
# the primary color against the page 3:1).
ACCENTS: dict[str, dict] = {
    "neon": {
        "label": "Neon (Amy-WorkspAIce)",
        "dark": ("#FF2E97", "#12061F", "#22E4FF", "#04121A"),
        "light": ("#C2006A", "#FFFFFF", "#006A80", "#FFFFFF"),
    },
    "ocean": {
        "label": "Ocean",
        "dark": ("#4D9BFF", "#030C1A", "#2EE6C5", "#03140F"),
        "light": ("#0B57D0", "#FFFFFF", "#00695C", "#FFFFFF"),
    },
    "forest": {
        "label": "Forest",
        "dark": ("#4ADE80", "#03140A", "#FFD23F", "#1A1200"),
        "light": ("#15803D", "#FFFFFF", "#8C5B00", "#FFFFFF"),
    },
    "ember": {
        "label": "Ember",
        "dark": ("#FF7A3D", "#1F0A00", "#FFD23F", "#1A1200"),
        "light": ("#B83A00", "#FFFFFF", "#8C5B00", "#FFFFFF"),
    },
    "violet": {
        "label": "Violet",
        "dark": ("#B07CFF", "#12061F", "#22E4FF", "#04121A"),
        "light": ("#6D28D9", "#FFFFFF", "#006A80", "#FFFFFF"),
    },
    "mono": {
        "label": "Monochrome",
        "dark": ("#F5F0FF", "#12061F", "#B9ABDB", "#12061F"),
        "light": ("#170C2B", "#FFFFFF", "#4E3F70", "#FFFFFF"),
    },
}

# Stronger text and lines, for people who find the muted purples hard to read.
HIGH_CONTRAST = {
    "dark": {
        "--ink-muted": "#E4DCF7",
        "--ink-faint": "#C9BCEB",
        "--line": "#6E5BA3",
        "--line-strong": "#B9ABDB",
    },
    "light": {
        "--ink-muted": "#2A1C4A",
        "--ink-faint": "#3B2A63",
        "--line": "#8F7DB5",
        "--line-strong": "#4E3F70",
    },
}
SYSTEM_FONTS = (
    '--font-sans: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; '
    '--font-display: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;'
)
APP_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")


def choices() -> dict:
    """What a theme can be, for pickers: ids, labels and swatches."""
    return {
        "modes": list(MODES),
        "accents": [
            {"id": k, "label": v["label"], "dark": v["dark"][::2], "light": v["light"][::2]}
            for k, v in ACCENTS.items()
        ],
        "contrasts": list(CONTRASTS),
        "fonts": list(FONTS),
    }


def clean_theme(theme: dict, partial: bool) -> dict:
    """Keep known keys with allowed values. ``partial``: a person's own choices, where a
    missing key (or None) means "follow the suite default"."""
    allowed = {"mode": MODES, "accent": tuple(ACCENTS), "contrast": CONTRASTS, "font": FONTS}
    out = {}
    for key, values in allowed.items():
        value = theme.get(key)
        if value is None:
            if not partial:
                out[key] = DEFAULT[key]
            continue
        if value not in values:
            raise ValueError(f"Unknown {key} '{value}'. Use one of: {', '.join(values)}.")
        out[key] = value
    return out


def _block(selector: str, props: dict[str, str]) -> str:
    return selector + " { " + " ".join(f"{k}: {v};" for k, v in props.items()) + " }"


def _accent_props(colors: tuple[str, str, str, str]) -> dict[str, str]:
    primary, on_primary, assistant, on_assistant = colors
    return {
        "--magenta": primary,
        "--on-magenta": on_primary,
        "--cyan": assistant,
        "--on-cyan": on_assistant,
    }


def _for_modes(dark: dict, light: dict) -> list[str]:
    """Rules for the dark default, the light theme, and "system" on a light OS (the same
    selectors the brand tokens use, so these win by coming later)."""
    out = []
    if dark:
        out.append(_block(":root", dark))
    if light:
        out.append(_block(':root[data-theme="light"]', light))
        out.append(
            "@media (prefers-color-scheme: light) { "
            + _block(":root:not([data-theme])", light)
            + " }"
        )
    return out


def build_css(theme: dict, custom: list[str]) -> str:
    rules: list[str] = []
    if theme["accent"] != "neon":
        spec = ACCENTS[theme["accent"]]
        rules += _for_modes(_accent_props(spec["dark"]), _accent_props(spec["light"]))
        # Tints and glows follow the colors instead of the brand's fixed values.
        rules.append(
            _block(
                ":root, :root[data-theme]",
                {
                    "--magenta-soft": "color-mix(in srgb, var(--magenta) 18%, var(--night-000))",
                    "--cyan-soft": "color-mix(in srgb, var(--cyan) 18%, var(--night-000))",
                    "--focus-ring": "0 0 0 2px var(--night-000), 0 0 0 4px var(--cyan)",
                    "--glow-cyan": "0 0 0 1px var(--cyan), "
                    "0 0 18px color-mix(in srgb, var(--cyan) 35%, transparent)",
                    "--glow-magenta": "0 0 0 1px var(--magenta), "
                    "0 0 18px color-mix(in srgb, var(--magenta) 35%, transparent)",
                },
            )
        )
    if theme["contrast"] == "high":
        rules += _for_modes(HIGH_CONTRAST["dark"], HIGH_CONTRAST["light"])
    if theme["font"] == "system":
        rules.append(":root { " + SYSTEM_FONTS + " }")
    for css in custom:
        if css.strip():
            rules.append(css.strip())
    return "\n".join(rules)


class Appearance:
    """Stored in ``appearance.json`` (suite) and ``themes.json`` (people), logo beside them."""

    def __init__(self, store, data_dir: Path):
        self.store = store
        self.logo_dir = data_dir / "branding"

    # ------------------------------------------------------------- suite

    def settings(self) -> dict:
        s = self.store.read("appearance.json")
        return {
            "default": clean_theme(s.get("default", {}), partial=False),
            "name": s.get("name"),
            "logo": self.logo() is not None,
            "logo_version": s.get("logo_version", 0),
            "css": s.get("css", {}),
        }

    def update(
        self,
        default: dict | None = None,
        name: str | None = None,
        css: dict[str, str] | None = None,
        clear_name: bool = False,
    ) -> dict:
        changes: dict = {}
        if default is not None:
            changes["default"] = clean_theme(default, partial=False)
        if clear_name:
            changes["name"] = None
        elif name is not None:
            name = " ".join(name.split())
            if len(name) > MAX_NAME:
                raise ValueError(f"Keep the name to {MAX_NAME} characters.")
            changes["name"] = name or None
        if css is not None:
            for key, value in css.items():
                if key != "*" and not APP_ID.match(key):
                    raise ValueError(f"Unknown app '{key}'.")
                if len(value) > MAX_CSS:
                    raise ValueError(f"Custom CSS is limited to {MAX_CSS // 1000} kB per app.")
            changes["css"] = {k: v for k, v in css.items() if v.strip()}
        self.store.update("appearance.json", lambda d: d.update(changes))
        return self.settings()

    # ------------------------------------------------------------- logo

    def logo(self) -> tuple[Path, str] | None:
        for ext, mime in LOGO_TYPES.items():
            path = self.logo_dir / f"logo.{ext}"
            if path.is_file():
                return path, mime
        return None

    def save_logo(self, data: bytes) -> None:
        if len(data) > MAX_LOGO:
            raise ValueError("Logos are limited to 1 MB.")
        ext = _sniff(data)
        if ext is None:
            raise ValueError("Use a PNG, JPEG, WebP or SVG image.")
        self.clear_logo()
        self.logo_dir.mkdir(parents=True, exist_ok=True)
        (self.logo_dir / f"logo.{ext}").write_bytes(data)
        self.store.update("appearance.json", lambda d: d.update(logo_version=int(time.time())))

    def clear_logo(self) -> None:
        for ext in LOGO_TYPES:
            (self.logo_dir / f"logo.{ext}").unlink(missing_ok=True)

    # ------------------------------------------------------------- people

    def own(self, user_id: str) -> dict:
        return self.store.read("themes.json").get(user_id, {})

    def set_own(self, user_id: str, theme: dict) -> dict:
        cleaned = clean_theme(theme, partial=True)
        self.store.update("themes.json", lambda d: d.__setitem__(user_id, cleaned))
        return cleaned

    def forget(self, user_id: str) -> None:
        self.store.update("themes.json", lambda d: d.pop(user_id, None))

    # ------------------------------------------------------------- what apps get

    def resolve(self, user_id: str | None) -> dict:
        theme = dict(self.settings()["default"])
        if user_id:
            theme.update(self.own(user_id))
        return theme

    def for_app(self, user_id: str | None, app_id: str | None) -> dict:
        s = self.settings()
        theme = self.resolve(user_id)
        custom = [s["css"].get("*", "")]
        if app_id and APP_ID.match(app_id):
            custom.append(s["css"].get(app_id, ""))
        return {"theme": theme, "css": build_css(theme, custom), "name": s["name"],
                "logo_version": s["logo_version"] if s["logo"] else None}  # fmt: skip


def _sniff(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    head = data[:1000].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head):
        return "svg"
    return None
