"""Load and validate MathSnap settings from config.json."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULTS: dict[str, Any] = {
    "appName": "MathSnap",
    "host": "127.0.0.1",
    "developmentPort": 3000,
    "productionPort": 54827,
    "platform": "auto",  # auto = the OS MathSnap is running on
    "hotkeyMac": "<cmd>+<alt>+a",
    "hotkeyWindows": "<ctrl>+<alt>+a",
    "captureDisplay": "main",
    "captureMode": "region",
    "claudeExecutable": "claude",
    "claudeModel": None,
    "claudeTimeoutSeconds": 90,
    "claudeMaxTurns": 4,
    "retainScreenshotMinutes": 30,
    "clientStaleSeconds": 45,
    "enableNotifications": True,
    "enableFrontendDevReload": True,
}

# Keys that would let the app open or focus a browser are rejected outright.
FORBIDDEN_KEYS = {"openBrowser", "autoOpenBrowser", "launchBrowser", "focusBrowser", "openBrowserOnStart"}
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}


class ConfigError(ValueError):
    pass


def current_platform() -> str:
    return "windows" if sys.platform == "win32" else "macos"


def default_data_dir() -> Path:
    override = os.environ.get("MATHSNAP_DATA_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "MathSnap"
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "MathSnap"
    return Path.home() / ".local" / "share" / "mathsnap"


@dataclass
class Settings:
    appName: str
    host: str
    developmentPort: int
    productionPort: int
    platform: str
    hotkeyMac: str
    hotkeyWindows: str
    captureDisplay: str
    captureMode: str
    claudeExecutable: str
    claudeModel: str | None
    claudeTimeoutSeconds: int
    claudeMaxTurns: int
    retainScreenshotMinutes: int
    clientStaleSeconds: int
    enableNotifications: bool
    enableFrontendDevReload: bool
    mode: str = "development"  # "development" | "production"
    portOverride: int | None = None
    dataDir: Path = field(default_factory=default_data_dir)

    @property
    def port(self) -> int:
        if self.portOverride is not None:
            return self.portOverride
        return self.developmentPort if self.mode == "development" else self.productionPort

    @property
    def dev(self) -> bool:
        return self.mode == "development"

    @property
    def url(self) -> str:
        # Dev uses the friendly localhost name; production uses the literal IP.
        host = "localhost" if self.dev else self.host
        return f"http://{host}:{self.port}"

    @property
    def hotkey(self) -> str:
        return self.hotkeyWindows if self.platform == "windows" else self.hotkeyMac

    @property
    def capturesDir(self) -> Path:
        return self.dataDir / "captures"

    @property
    def logsDir(self) -> Path:
        return self.dataDir / "logs"


def _check_port(name: str, value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not (1024 <= value <= 65535):
        raise ConfigError(f"{name} must be an integer between 1024 and 65535 (got {value!r})")
    return value


def _check_positive(name: str, value: Any, maximum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not (1 <= value <= maximum):
        raise ConfigError(f"{name} must be an integer between 1 and {maximum} (got {value!r})")
    return value


def parse_config(raw: dict[str, Any], mode: str = "development", port_override: int | None = None,
                 data_dir: Path | None = None) -> Settings:
    if not isinstance(raw, dict):
        raise ConfigError("config.json must contain a JSON object")
    bad = FORBIDDEN_KEYS.intersection(raw)
    if bad:
        raise ConfigError(f"MathSnap never opens a browser; remove {sorted(bad)} from config.json")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ConfigError(f"Unknown config keys: {sorted(unknown)}")
    if mode not in ("development", "production"):
        raise ConfigError(f"mode must be development or production (got {mode!r})")

    merged = {**DEFAULTS, **raw}
    if merged["host"] not in ALLOWED_HOSTS:
        raise ConfigError("host must be 127.0.0.1 or localhost; MathSnap only listens locally")
    merged["host"] = "127.0.0.1"  # always bind the loopback IP
    _check_port("developmentPort", merged["developmentPort"])
    _check_port("productionPort", merged["productionPort"])
    if port_override is not None:
        _check_port("port", port_override)
    if merged["platform"] not in ("auto", "macos", "windows"):
        raise ConfigError("platform must be 'auto', 'macos' or 'windows'")
    if merged["platform"] == "auto":
        merged["platform"] = current_platform()
    if merged["captureDisplay"] != "main":
        raise ConfigError("captureDisplay only supports 'main' in this version")
    if merged["captureMode"] not in ("region", "fullscreen"):
        raise ConfigError("captureMode must be 'region' or 'fullscreen'")
    for key in ("hotkeyMac", "hotkeyWindows", "claudeExecutable", "appName"):
        if not isinstance(merged[key], str) or not merged[key].strip():
            raise ConfigError(f"{key} must be a non-empty string")
    if merged["claudeModel"] is not None and not isinstance(merged["claudeModel"], str):
        raise ConfigError("claudeModel must be a string or null")
    _check_positive("claudeTimeoutSeconds", merged["claudeTimeoutSeconds"], 600)
    _check_positive("claudeMaxTurns", merged["claudeMaxTurns"], 20)
    _check_positive("retainScreenshotMinutes", merged["retainScreenshotMinutes"], 24 * 60)
    _check_positive("clientStaleSeconds", merged["clientStaleSeconds"], 600)
    for key in ("enableNotifications", "enableFrontendDevReload"):
        if not isinstance(merged[key], bool):
            raise ConfigError(f"{key} must be true or false")

    settings = Settings(**merged, mode=mode, portOverride=port_override)
    if data_dir is not None:
        settings.dataDir = Path(data_dir)
    return settings


def load_config(path: Path | None = None, **kwargs: Any) -> Settings:
    path = path or PROJECT_ROOT / "config.json"
    raw: dict[str, Any] = {}
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{path.name} is not valid JSON: {exc}") from exc
    return parse_config(raw, **kwargs)


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path
