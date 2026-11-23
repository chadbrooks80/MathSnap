"""Global shortcut detection with exact-modifier matching and debounce.

pynput's GlobalHotKeys matches on the *typed character*, which breaks on macOS
because Option changes "a" into "å". HotkeyMatcher instead tracks modifier
state itself and identifies the main key by its physical key code.

Windows specifics (see platforms/windows.py):
- AltGr is sent by Windows as a fake Left-Ctrl + Right-Alt, so on AltGr layouts
  typing e.g. "ą" (AltGr+A) would look exactly like Ctrl+Alt+A. Right-Alt is
  therefore reported as the separate modifier "altgr", which never matches and
  blocks the shortcut while held.
- The hook misses key releases while the secure desktop (Ctrl+Alt+Del, Win+L) is
  up, so tracked modifiers can get stuck. A `modifier_state` callback reads the
  real keyboard state at the moment the main key is pressed.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterable

log = logging.getLogger(__name__)

MODIFIER_ALIASES = {
    "cmd": "cmd", "command": "cmd", "super": "cmd", "win": "cmd",
    "alt": "alt", "option": "alt", "opt": "alt",
    "ctrl": "ctrl", "control": "ctrl",
    "shift": "shift",
}
SYMBOLS = {"cmd": "⌘", "alt": "⌥", "ctrl": "⌃", "shift": "⇧"}
WIN_NAMES = {"cmd": "Win", "alt": "Alt", "ctrl": "Ctrl", "shift": "Shift"}
# Every modifier the matcher tracks. "altgr" can never be part of a hotkey; holding it blocks a match.
MODIFIER_NAMES = frozenset(SYMBOLS) | {"altgr"}


class HotkeyError(ValueError):
    pass


@dataclass(frozen=True)
class Hotkey:
    modifiers: frozenset[str]
    key: str

    def label(self, platform: str = "macos") -> str:
        if platform == "macos":  # matches how the spec writes it: ⌘⌥A
            mods = [m for m in ("cmd", "ctrl", "alt", "shift") if m in self.modifiers]
            return "".join(SYMBOLS[m] for m in mods) + self.key.upper()
        mods = [m for m in ("ctrl", "alt", "shift", "cmd") if m in self.modifiers]
        return "+".join([WIN_NAMES[m] for m in mods] + [self.key.upper()])


def parse_hotkey(spec: str) -> Hotkey:
    """Parse '<cmd>+<alt>+a' style strings (pynput syntax)."""
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    mods: set[str] = set()
    key: str | None = None
    for part in parts:
        if part.startswith("<") and part.endswith(">"):
            name = part[1:-1]
            if name not in MODIFIER_ALIASES:
                raise HotkeyError(f"Unknown modifier <{name}> in hotkey {spec!r}")
            mods.add(MODIFIER_ALIASES[name])
        elif len(part) == 1 and part.isalnum():
            if key is not None:
                raise HotkeyError(f"Hotkey {spec!r} has more than one main key")
            key = part
        else:
            raise HotkeyError(f"Unsupported key {part!r} in hotkey {spec!r}")
    if key is None:
        raise HotkeyError(f"Hotkey {spec!r} needs a letter or digit key")
    if not mods:
        raise HotkeyError(f"Hotkey {spec!r} needs at least one modifier")
    if mods == {"shift"}:
        raise HotkeyError("Shift alone is not a safe global modifier")
    return Hotkey(frozenset(mods), key)


class Debouncer:
    def __init__(self, interval: float = 1.0, clock: Callable[[], float] = time.monotonic):
        self.interval = interval
        self._clock = clock
        self._last: float | None = None

    def allow(self) -> bool:
        now = self._clock()
        if self._last is not None and now - self._last < self.interval:
            return False
        self._last = now
        return True


class HotkeyMatcher:
    """Pure state machine fed with normalised key events.

    Events are ('press'|'release', name) where name is a modifier name
    ('cmd', 'alt', 'ctrl', 'shift'), a single character, or None for keys
    we don't care about. Fires once per physical press of the main key while
    exactly the required modifiers are held (auto-repeat does not re-fire).
    """

    def __init__(self, hotkey: Hotkey, on_fire: Callable[[], None], debouncer: Debouncer | None = None,
                 modifier_state: Callable[[], set[str]] | None = None):
        self.hotkey = hotkey
        self.on_fire = on_fire
        self.debouncer = debouncer or Debouncer()
        # Optional: returns the modifiers physically held right now (Windows). Overrides tracked state.
        self.modifier_state = modifier_state
        self._mods: set[str] = set()
        self._main_down = False

    def _held(self) -> set[str]:
        if self.modifier_state is not None:
            try:
                actual = set(self.modifier_state())
            except Exception:
                log.exception("Reading the keyboard state failed")
                return set(self._mods)
            self._mods = actual  # resync, so stuck modifiers clear themselves
            return actual
        return set(self._mods)

    def press(self, name: str | None) -> None:
        if name in MODIFIER_NAMES:
            self._mods.add(name)
            return
        if name == self.hotkey.key:
            if self._main_down:  # key auto-repeat
                return
            self._main_down = True
            if self._held() == set(self.hotkey.modifiers) and self.debouncer.allow():
                try:
                    self.on_fire()
                except Exception:
                    log.exception("Hotkey handler failed")

    def release(self, name: str | None) -> None:
        if name in MODIFIER_NAMES:
            self._mods.discard(name)
        elif name == self.hotkey.key:
            self._main_down = False

    def reset(self) -> None:
        self._mods.clear()
        self._main_down = False


def make_key_namer(vk_table: dict[int, str], distinguish_altgr: bool = False):
    """Return a function mapping pynput key objects to matcher names.

    distinguish_altgr (Windows): Right-Alt is reported as "altgr", not "alt".
    """
    from pynput import keyboard

    modifier_keys = {
        keyboard.Key.cmd: "cmd", keyboard.Key.cmd_r: "cmd", keyboard.Key.cmd_l: "cmd",
        keyboard.Key.alt: "alt", keyboard.Key.alt_r: "alt", keyboard.Key.alt_l: "alt",
        keyboard.Key.ctrl: "ctrl", keyboard.Key.ctrl_r: "ctrl", keyboard.Key.ctrl_l: "ctrl",
        keyboard.Key.shift: "shift", keyboard.Key.shift_r: "shift", keyboard.Key.shift_l: "shift",
    }
    alt_gr = getattr(keyboard.Key, "alt_gr", None)
    if alt_gr is not None:
        modifier_keys[alt_gr] = "alt"
    if distinguish_altgr:
        modifier_keys[keyboard.Key.alt_r] = "altgr"
        if alt_gr is not None:
            modifier_keys[alt_gr] = "altgr"

    def name(key) -> str | None:
        if key in modifier_keys:
            return modifier_keys[key]
        vk = getattr(key, "vk", None)
        if vk is not None and vk in vk_table:
            return vk_table[vk]
        char = getattr(key, "char", None)
        if char and len(char) == 1 and char.isascii():
            return char.lower()
        return None

    return name


class HotkeyListener:
    """Owns exactly one pynput keyboard listener for the whole process."""

    _instances = 0
    _guard = threading.Lock()

    def __init__(self, hotkey: Hotkey, on_fire: Callable[[], None], vk_table: dict[int, str], *,
                 distinguish_altgr: bool = False, modifier_state: Callable[[], set[str]] | None = None):
        self.matcher = HotkeyMatcher(hotkey, on_fire, modifier_state=modifier_state)
        self.vk_table = vk_table
        self.distinguish_altgr = distinguish_altgr
        self._listener = None

    def start(self) -> None:
        from pynput import keyboard

        with HotkeyListener._guard:
            if HotkeyListener._instances:
                raise RuntimeError("A global hotkey listener is already running in this process")
            HotkeyListener._instances += 1
        namer = make_key_namer(self.vk_table, self.distinguish_altgr)
        self._listener = keyboard.Listener(
            on_press=lambda k: self.matcher.press(namer(k)),
            on_release=lambda k: self.matcher.release(namer(k)),
        )
        self._listener.daemon = True
        self._listener.start()
        self._listener.wait()
        trusted = getattr(self._listener, "IS_TRUSTED", None)
        if trusted is False:
            log.warning("macOS has not granted keyboard monitoring to this process. Enable your terminal under "
                        "System Settings → Privacy & Security → Accessibility AND Input Monitoring, then restart.")
        else:
            log.info("Global shortcut listener started")

    @property
    def trusted(self) -> bool | None:
        return getattr(self._listener, "IS_TRUSTED", None) if self._listener else None

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None
            with HotkeyListener._guard:
                HotkeyListener._instances -= 1


def feed(matcher: HotkeyMatcher, events: Iterable[tuple[str, str | None]]) -> None:
    """Test helper: replay ('press'|'release', name) events."""
    for kind, name in events:
        (matcher.press if kind == "press" else matcher.release)(name)
