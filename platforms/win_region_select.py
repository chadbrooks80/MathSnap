"""Windows screen-region selector: the counterpart of macOS `screencapture -i -s`.

Run as a child process by platforms/windows.py:

    python -I win_region_select.py --mode region|fullscreen --out C:\\...\\job.png
                                   [--timeout 60] [--parent-pid N]

Region mode freezes the primary display, covers it with a borderless topmost
window and shows a crosshair. The user drags a box around one problem and only
that box is saved. Esc, a right-click, a click without a drag, the timeout, or
the parent process exiting all cancel without writing a file.

Exit codes: 0 = PNG written, 2 = cancelled, 1 = error (message on stderr).
Standalone on purpose: stdlib + Pillow only, no imports from the app.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import time
from ctypes import wintypes

RC_OK, RC_ERROR, RC_CANCELLED = 0, 1, 2
MIN_DRAG = 5           # px; anything smaller is a click, not a selection
DIM = 0.6              # brightness of the frozen screen outside the selection
POLL_MS = 30
DEBUG = os.environ.get("MATHSNAP_OVERLAY_DEBUG") == "1"
_T0 = time.monotonic()


def trace(msg: str) -> None:
    if DEBUG:
        print(f"[{time.monotonic() - _T0:6.2f}] {msg}", file=sys.stderr, flush=True)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.SetFocus.argtypes = [wintypes.HWND]
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
VK_ESCAPE = 0x1B
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0


def make_dpi_aware() -> None:
    """Work in physical pixels so the screenshot and the overlay line up 1:1 on scaled displays."""
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except AttributeError:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        user32.SetProcessDPIAware()


def force_foreground(hwnd: int) -> None:
    """Take keyboard focus so Esc reaches the overlay.

    A background process normally may not steal the foreground. Briefly
    attaching to the foreground window's input queue is the standard way
    around that for a window the user explicitly asked for.
    """
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return
    me = kernel32.GetCurrentThreadId()
    other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = bool(other and other != me and user32.AttachThreadInput(me, other, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(me, other, False)


class ParentWatch:
    def __init__(self, pid: int | None):
        self.handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid) if pid else None

    def gone(self) -> bool:
        return bool(self.handle) and kernel32.WaitForSingleObject(self.handle, 0) == WAIT_OBJECT_0


def select_region(shot, timeout: float, parent: ParentWatch):
    """Show the overlay; return the selected (left, top, right, bottom) in screenshot pixels, or None."""
    import tkinter as tk

    from PIL import ImageEnhance, ImageTk

    width, height = shot.size
    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.geometry(f"{width}x{height}+0+0")
    root.configure(cursor="crosshair", bg="black")

    canvas = tk.Canvas(root, width=width, height=height, highlightthickness=0, bd=0, cursor="crosshair", bg="black")
    canvas.pack(fill="both", expand=True)
    dimmed = ImageTk.PhotoImage(ImageEnhance.Brightness(shot).enhance(DIM))
    canvas.create_image(0, 0, image=dimmed, anchor="nw")
    bright_item = canvas.create_image(0, 0, anchor="nw", state="hidden")
    outline = canvas.create_rectangle(0, 0, 0, 0, outline="#ffffff", width=1, dash=(4, 3), state="hidden")
    size_label = canvas.create_text(0, 0, text="", fill="#ffffff", anchor="nw", state="hidden",
                                    font=("Segoe UI", 10, "bold"))
    hint_bg = canvas.create_rectangle(0, 0, 0, 0, fill="#202020", outline="#606060")
    hint = canvas.create_text(width // 2, 28, fill="#ffffff", font=("Segoe UI", 12),
                              text="Drag a box around one math problem  ·  Esc to cancel")
    x1, y1, x2, y2 = canvas.bbox(hint)
    canvas.coords(hint_bg, x1 - 14, y1 - 8, x2 + 14, y2 + 8)

    state = {"start": None, "box": None, "result": None, "photo": None, "pending": False}

    def finish(result):
        state["result"] = result
        root.quit()

    def cancel(_event=None, why="esc"):
        trace(f"cancel: {why}")
        finish(None)

    def current_box(event):
        sx, sy = state["start"]
        ex = min(max(event.x, 0), width)
        ey = min(max(event.y, 0), height)
        return min(sx, ex), min(sy, ey), max(sx, ex), max(sy, ey)

    def redraw():
        state["pending"] = False
        box = state["box"]
        if not box:
            return
        left, top, right, bottom = box
        if right - left >= 1 and bottom - top >= 1:
            state["photo"] = ImageTk.PhotoImage(shot.crop(box))
            canvas.itemconfigure(bright_item, image=state["photo"], state="normal")
            canvas.coords(bright_item, left, top)
        canvas.coords(outline, left, top, right, bottom)
        canvas.itemconfigure(outline, state="normal")
        canvas.itemconfigure(size_label, text=f"{right - left} × {bottom - top}", state="normal")
        canvas.coords(size_label, right + 6 if right + 90 < width else left - 80, bottom + 4 if bottom + 24 < height else top - 22)

    def on_press(event):
        state["start"] = (event.x, event.y)
        state["box"] = None
        canvas.itemconfigure(hint, state="hidden")
        canvas.itemconfigure(hint_bg, state="hidden")

    def on_drag(event):
        if state["start"] is None:
            return
        state["box"] = current_box(event)
        if not state["pending"]:  # coalesce motion events; cropping a big region every event lags
            state["pending"] = True
            root.after(15, redraw)

    def on_release(event):
        if state["start"] is None:
            return
        left, top, right, bottom = current_box(event)
        if right - left < MIN_DRAG or bottom - top < MIN_DRAG:
            cancel(why="click without drag")  # like Esc, nothing is captured
        else:
            finish((left, top, right, bottom))

    def poll():
        # Esc also works if Windows refused to hand us the keyboard focus.
        if user32.GetAsyncKeyState(VK_ESCAPE) & 0x8000:
            cancel(why="esc (polled)")
            return
        if parent.gone():
            cancel(why="parent exited")
            return
        root.after(POLL_MS, poll)

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)
    canvas.bind("<ButtonPress-3>", lambda e: cancel(why="right click"))
    root.bind("<Escape>", lambda e: cancel(why="esc (key event)"))
    root.after(int(timeout * 1000), lambda: cancel(why="timeout"))
    if DEBUG:
        root.bind_all("<Key>", lambda e: trace(f"key {e.keysym}"), add="+")
        root.bind("<FocusOut>", lambda e: trace("focus out"), add="+")
        root.bind("<FocusIn>", lambda e: trace("focus in"), add="+")

    root.deiconify()
    root.update()
    hwnd = int(root.frame(), 16)
    force_foreground(hwnd)
    root.focus_force()
    canvas.focus_set()
    got_focus = user32.GetForegroundWindow() == hwnd
    print("overlay focus: " + ("ok" if got_focus else "not granted (Esc still works through key polling)"),
          file=sys.stderr, flush=True)
    root.after(POLL_MS, poll)
    root.mainloop()
    root.destroy()
    return state["result"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("region", "fullscreen"), default="region")
    parser.add_argument("--out", required=True)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--parent-pid", type=int)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse exits with 2, which would read as "cancelled"
        return RC_ERROR if exc.code else RC_OK

    make_dpi_aware()
    from PIL import ImageGrab

    shot = ImageGrab.grab()  # primary display, physical pixels
    if shot.mode != "RGB":
        shot = shot.convert("RGB")
    if args.mode == "fullscreen":
        shot.save(args.out, format="PNG")
        return RC_OK

    box = select_region(shot, args.timeout, ParentWatch(args.parent_pid))
    if box is None:
        return RC_CANCELLED
    shot.crop(box).save(args.out, format="PNG")
    return RC_OK


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # report, never hang
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(RC_ERROR)
