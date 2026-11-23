import json
import sys

import pytest

from app.config import ConfigError, load_config, parse_config


def test_defaults_dev_and_prod_ports():
    dev = parse_config({}, mode="development")
    prod = parse_config({}, mode="production")
    assert (dev.port, dev.url) == (3000, "http://localhost:3000")
    assert (prod.port, prod.url) == (54827, "http://127.0.0.1:54827")
    assert dev.host == prod.host == "127.0.0.1"


def test_port_override_and_custom_ports():
    s = parse_config({"productionPort": 50000}, mode="production")
    assert s.port == 50000
    assert parse_config({}, mode="development", port_override=4000).port == 4000


def test_capture_mode():
    assert parse_config({}).captureMode == "region"
    assert parse_config({"captureMode": "fullscreen"}).captureMode == "fullscreen"
    with pytest.raises(ConfigError):
        parse_config({"captureMode": "window"})


def test_repo_config_file_loads():
    s = load_config(mode="development")
    assert s.port == 3000
    if sys.platform == "win32":
        assert s.platform == "windows" and s.hotkey == "<ctrl>+<alt>+a"
    else:
        assert s.platform == "macos" and s.hotkey == "<cmd>+<alt>+a"


def test_platform_auto_and_explicit():
    assert parse_config({"platform": "macos"}).hotkey == "<cmd>+<alt>+a"
    assert parse_config({"platform": "windows"}).hotkey == "<ctrl>+<alt>+a"
    expected = "windows" if sys.platform == "win32" else "macos"
    assert parse_config({}).platform == parse_config({"platform": "auto"}).platform == expected
    assert parse_config({"platform": "windows", "hotkeyWindows": "<ctrl>+<shift>+m"}).hotkey == "<ctrl>+<shift>+m"


@pytest.mark.parametrize("raw", [
    {"developmentPort": 80},
    {"productionPort": "54827"},
    {"productionPort": True},
    {"host": "0.0.0.0"},
    {"claudeTimeoutSeconds": 0},
    {"retainScreenshotMinutes": -5},
    {"platform": "linux"},
    {"captureDisplay": "all"},
    {"hotkeyMac": ""},
    {"enableNotifications": "yes"},
    {"surprise": 1},
])
def test_invalid_values_rejected(raw):
    with pytest.raises(ConfigError):
        parse_config(raw)


@pytest.mark.parametrize("key", ["openBrowser", "autoOpenBrowser", "launchBrowser", "focusBrowser"])
def test_browser_opening_cannot_be_configured(key):
    with pytest.raises(ConfigError, match="never opens a browser"):
        parse_config({key: True})


def test_invalid_json_file(tmp_path):
    p = tmp_path / "config.json"
    p.write_text("{not json")
    with pytest.raises(ConfigError):
        load_config(p)


def test_missing_file_uses_defaults(tmp_path):
    assert load_config(tmp_path / "nope.json").productionPort == 54827


def test_data_dir_is_outside_repo(tmp_path):
    from app.config import PROJECT_ROOT, default_data_dir
    assert PROJECT_ROOT not in default_data_dir().parents
