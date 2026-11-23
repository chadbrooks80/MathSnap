import pytest

from app.hotkeys import Debouncer, HotkeyError, HotkeyMatcher, feed, make_key_namer, parse_hotkey
from platforms.macos import MAC_VK_TO_CHAR


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make(spec="<cmd>+<alt>+a", interval=1.0):
    clock = Clock()
    fired = []
    m = HotkeyMatcher(parse_hotkey(spec), lambda: fired.append(clock.t), Debouncer(interval, clock))
    return m, fired, clock


PRESS_COMBO = [("press", "cmd"), ("press", "alt"), ("press", "a"), ("release", "a"), ("release", "alt"),
               ("release", "cmd")]


def test_parse_and_label():
    hk = parse_hotkey("<cmd>+<alt>+a")
    assert hk.modifiers == {"cmd", "alt"} and hk.key == "a"
    assert hk.label("macos") == "⌘⌥A"
    assert parse_hotkey("<ctrl>+<alt>+a").label("windows") == "Ctrl+Alt+A"


@pytest.mark.parametrize("bad", ["a", "<cmd>", "<cmd>+<hyper>+a", "<cmd>+ab", "<cmd>+a+b", "<shift>+a"])
def test_parse_rejects(bad):
    with pytest.raises(HotkeyError):
        parse_hotkey(bad)


def test_fires_exactly_once_per_press():
    m, fired, _ = make()
    feed(m, PRESS_COMBO)
    assert len(fired) == 1


def test_order_of_modifiers_does_not_matter():
    m, fired, _ = make()
    feed(m, [("press", "alt"), ("press", "cmd"), ("press", "a")])
    assert len(fired) == 1


def test_auto_repeat_does_not_refire():
    m, fired, clock = make()
    feed(m, [("press", "cmd"), ("press", "alt")] + [("press", "a")] * 20)
    clock.t += 5
    feed(m, [("press", "a")] * 5)
    assert len(fired) == 1


def test_requires_exact_modifiers():
    m, fired, _ = make()
    feed(m, [("press", "a"), ("release", "a")])  # no modifiers
    feed(m, [("press", "cmd"), ("press", "a"), ("release", "a"), ("release", "cmd")])  # cmd only
    feed(m, [("press", "cmd"), ("press", "alt"), ("press", "shift"), ("press", "a")])  # extra shift
    assert fired == []


def test_other_keys_ignored():
    m, fired, _ = make()
    feed(m, [("press", "cmd"), ("press", "alt"), ("press", "s"), ("press", None)])
    assert fired == []


def test_debounce_blocks_rapid_second_press():
    m, fired, clock = make(interval=1.0)
    feed(m, PRESS_COMBO)
    clock.t += 0.3
    feed(m, PRESS_COMBO)
    assert len(fired) == 1
    clock.t += 1.0
    feed(m, PRESS_COMBO)
    assert len(fired) == 2


def test_handler_exception_does_not_break_listener():
    hk = parse_hotkey("<cmd>+<alt>+a")
    m = HotkeyMatcher(hk, lambda: 1 / 0, Debouncer(0))
    feed(m, PRESS_COMBO)  # must not raise


def test_mac_option_a_maps_by_keycode():
    """On macOS, Option+A types 'å'; matching must use the physical key code."""
    from pynput.keyboard import Key, KeyCode

    name = make_key_namer(MAC_VK_TO_CHAR)
    assert name(KeyCode(vk=0x00, char="å")) == "a"
    assert name(Key.cmd) == name(Key.cmd_r) == "cmd"
    assert name(Key.alt) == name(Key.alt_r) == "alt"
    assert name(KeyCode(vk=0x01, char="ß")) == "s"
    assert name(Key.space) is None


def test_only_one_listener_per_process(monkeypatch):
    from app import hotkeys

    monkeypatch.setattr(hotkeys.HotkeyListener, "_instances", 1)
    with pytest.raises(RuntimeError, match="already running"):
        hotkeys.HotkeyListener(parse_hotkey("<cmd>+<alt>+a"), lambda: None, MAC_VK_TO_CHAR).start()
