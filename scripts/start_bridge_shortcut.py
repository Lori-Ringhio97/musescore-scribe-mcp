#!/usr/bin/env python3
"""Trigger the MuseScore bridge plugin through its keyboard shortcut on X11.

MuseScore 4 cannot start a plugin from the command line, so an automated GUI run
needs the plugin's menu entry activated once per MuseScore session. Assigning a
keyboard shortcut to the plugin (Plugins > Manage plugins > select the bridge >
Edit shortcut) makes that a single key press, and this script sends it.

The key is delivered with the X11 XTEST extension, which reaches MuseScore both
on X11 and under XWayland - MuseScore reports ``Gui platform: xcb`` in both
cases. Nothing here is required at run time by the server or the plugin; it
exists so the GUI acceptance suite can be re-run without manual clicking.

Usage:

    python scripts/start_bridge_shortcut.py --keys ctrl+alt+shift+b
    python scripts/start_bridge_shortcut.py --keys ctrl+alt+shift+b --wait 8765
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import socket
import sys
import time
from collections.abc import Iterable

# X11 constants used below; libX11 exposes them only through its headers.
ANY_PROPERTY_TYPE = 0
XA_WINDOW = 33
CLIENT_MESSAGE = 33
SUBSTRUCTURE_MASK = (1 << 19) | (1 << 20)  # SubstructureNotify | SubstructureRedirect
REVERT_TO_PARENT = 2
CURRENT_TIME = 0
MUSESCORE_WM_CLASS = "mscore"


_ERROR_HANDLER_TYPE = ctypes.CFUNCTYPE(
    ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p
)


def _ignore_x_error(_display: int, _event: int) -> int:
    """Non-fatal X error handler: a stale window id must not abort the process."""
    return 0


class _XClientMessageData(ctypes.Union):
    _fields_ = [
        ("b", ctypes.c_char * 20),
        ("s", ctypes.c_short * 10),
        ("l", ctypes.c_long * 5),
    ]


class _XClientMessageEvent(ctypes.Structure):
    _fields_ = [
        ("type", ctypes.c_int),
        ("serial", ctypes.c_ulong),
        ("send_event", ctypes.c_int),
        ("display", ctypes.c_void_p),
        ("window", ctypes.c_ulong),
        ("message_type", ctypes.c_ulong),
        ("format", ctypes.c_int),
        ("data", _XClientMessageData),
    ]


class XEvent(ctypes.Union):
    _fields_ = [
        ("type", ctypes.c_int),
        ("xclient", _XClientMessageEvent),
        ("pad", ctypes.c_long * 24),
    ]


MODIFIER_KEYSYMS = {
    "ctrl": "Control_L",
    "control": "Control_L",
    "alt": "Alt_L",
    "shift": "Shift_L",
    "meta": "Super_L",
    "super": "Super_L",
}


class X11:
    """Minimal XTEST binding: enough to focus a window and send a chord."""

    def __init__(self, display: str | None = None) -> None:
        x11_name = ctypes.util.find_library("X11")
        xtst_name = ctypes.util.find_library("Xtst")
        if not x11_name or not xtst_name:
            raise SystemExit(
                "libX11 and libXtst are required to send a key press; install "
                "them or run the plugin from the Plugins menu instead."
            )
        self.x11 = ctypes.cdll.LoadLibrary(x11_name)
        self.xtst = ctypes.cdll.LoadLibrary(xtst_name)
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XStringToKeysym.restype = ctypes.c_ulong
        self.x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        self.x11.XInternAtom.restype = ctypes.c_ulong
        self.x11.XDefaultRootWindow.restype = ctypes.c_ulong
        # Xlib's default error handler calls exit() on a protocol error, and a
        # window id can go stale between finding it and using it - MuseScore
        # recreates windows while it starts up. Swallow those errors instead of
        # letting them kill the caller.
        self._error_handler = _ERROR_HANDLER_TYPE(_ignore_x_error)
        self.x11.XSetErrorHandler(self._error_handler)
        self.display = self.x11.XOpenDisplay(
            ctypes.c_char_p(display.encode()) if display else None
        )
        if not self.display:
            raise SystemExit(
                "Could not open the X display. Set DISPLAY, or start the plugin "
                "from the Plugins menu."
            )

    def keycode(self, name: str) -> int:
        keysym = self.x11.XStringToKeysym(name.encode())
        if keysym == 0:
            raise SystemExit(f"Unknown key name: {name}")
        code = self.x11.XKeysymToKeycode(ctypes.c_void_p(self.display), ctypes.c_ulong(keysym))
        if code == 0:
            raise SystemExit(f"The keyboard layout has no key for {name}")
        return int(code)

    def press(self, code: int, down: bool) -> None:
        self.xtst.XTestFakeKeyEvent(
            ctypes.c_void_p(self.display), ctypes.c_uint(code), ctypes.c_int(int(down)), 0
        )

    def flush(self) -> None:
        self.x11.XFlush(ctypes.c_void_p(self.display))

    def send_chord(self, modifiers: Iterable[str], key: str, *, hold: float = 0.05) -> None:
        modifier_codes = [self.keycode(MODIFIER_KEYSYMS[item]) for item in modifiers]
        key_code = self.keycode(key)
        for code in modifier_codes:
            self.press(code, True)
        self.press(key_code, True)
        self.flush()
        time.sleep(hold)
        self.press(key_code, False)
        for code in reversed(modifier_codes):
            self.press(code, False)
        self.flush()

    # -- window discovery and activation ---------------------------------
    def _atom(self, name: str) -> int:
        return int(self.x11.XInternAtom(ctypes.c_void_p(self.display), name.encode(), False))

    def _property(self, window: int, name: str, kind: int, count: int = 4096):
        actual_type = ctypes.c_ulong()
        actual_format = ctypes.c_int()
        items = ctypes.c_ulong()
        remaining = ctypes.c_ulong()
        data = ctypes.POINTER(ctypes.c_ubyte)()
        status = self.x11.XGetWindowProperty(
            ctypes.c_void_p(self.display),
            ctypes.c_ulong(window),
            ctypes.c_ulong(self._atom(name)),
            0,
            count,
            False,
            ctypes.c_ulong(kind),
            ctypes.byref(actual_type),
            ctypes.byref(actual_format),
            ctypes.byref(items),
            ctypes.byref(remaining),
            ctypes.byref(data),
        )
        if status != 0 or not data:
            return None, 0
        return data, items.value

    def _strings(self, window: int, name: str) -> list[str]:
        data, count = self._property(window, name, ANY_PROPERTY_TYPE)
        if not data:
            return []
        raw = bytes(bytearray(data[index] for index in range(count)))
        self.x11.XFree(data)
        return [item for item in raw.decode("utf-8", "replace").split("\x00") if item]

    def find_window(self, wm_class: str) -> int | None:
        """Return the first managed top-level window with this WM_CLASS."""
        root = self.x11.XDefaultRootWindow(ctypes.c_void_p(self.display))
        data, count = self._property(root, "_NET_CLIENT_LIST", XA_WINDOW)
        if not data:
            return None
        windows = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))
        found = None
        for index in range(count):
            window = int(windows[index])
            classes = [item.lower() for item in self._strings(window, "WM_CLASS")]
            if any(wm_class.lower() in item for item in classes):
                found = window
                break
        self.x11.XFree(data)
        return found

    def activate(self, window: int) -> None:
        """Raise and focus a window through the window manager, then directly.

        _NET_ACTIVE_WINDOW is the cooperative route and is what a click would
        do; XSetInputFocus is the fallback for a window manager that ignores
        it, or for no window manager at all.
        """
        event = XEvent()
        event.xclient.type = CLIENT_MESSAGE
        event.xclient.serial = 0
        event.xclient.send_event = 1
        event.xclient.message_type = self._atom("_NET_ACTIVE_WINDOW")
        event.xclient.window = window
        event.xclient.format = 32
        event.xclient.data.l[0] = 2  # source: pager
        event.xclient.data.l[1] = 0
        event.xclient.data.l[2] = 0
        root = self.x11.XDefaultRootWindow(ctypes.c_void_p(self.display))
        self.x11.XSendEvent(
            ctypes.c_void_p(self.display),
            ctypes.c_ulong(root),
            False,
            ctypes.c_long(SUBSTRUCTURE_MASK),
            ctypes.byref(event),
        )
        self.x11.XRaiseWindow(ctypes.c_void_p(self.display), ctypes.c_ulong(window))
        self.x11.XSetInputFocus(
            ctypes.c_void_p(self.display), ctypes.c_ulong(window), REVERT_TO_PARENT, CURRENT_TIME
        )
        self.flush()

    def close(self) -> None:
        if self.display:
            self.x11.XCloseDisplay(ctypes.c_void_p(self.display))
            self.display = None


def parse_keys(value: str) -> tuple[list[str], str]:
    parts = [item.strip().lower() for item in value.split("+") if item.strip()]
    if not parts:
        raise SystemExit("--keys must name at least one key")
    modifiers = [item for item in parts[:-1]]
    unknown = [item for item in modifiers if item not in MODIFIER_KEYSYMS]
    if unknown:
        raise SystemExit(f"Unknown modifier(s): {', '.join(unknown)}")
    # A single character is already its own keysym name ("b"), and a longer name
    # is used verbatim so "F5" and "period" work too.
    return modifiers, parts[-1]


def port_open(port: int, host: str = "127.0.0.1", timeout: float = 0.4) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(timeout)
        return probe.connect_ex((host, port)) == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--keys",
        default="ctrl+alt+shift+b",
        help="the shortcut assigned to the plugin, e.g. ctrl+alt+shift+b",
    )
    parser.add_argument(
        "--wait",
        type=int,
        default=8765,
        help="wait for this TCP port to start listening after the key press (0 to skip)",
    )
    parser.add_argument("--timeout", type=float, default=40.0)
    parser.add_argument("--repeat", type=int, default=3, help="key-press attempts")
    parser.add_argument(
        "--wm-class",
        default=MUSESCORE_WM_CLASS,
        help="WM_CLASS substring of the window to focus before the key press",
    )
    parser.add_argument("--no-activate", action="store_true")
    parser.add_argument("--display", default=None)
    args = parser.parse_args()

    if args.wait and port_open(args.wait):
        print(f"port {args.wait} is already listening; the bridge is running")
        return 0

    modifiers, key = parse_keys(args.keys)
    x11 = X11(args.display)
    try:
        window = None
        if not args.no_activate:
            window = x11.find_window(args.wm_class)
            if window is None:
                print(
                    f"no mapped window matches WM_CLASS {args.wm_class!r}; is "
                    "MuseScore running with a score open?",
                    file=sys.stderr,
                )
                return 2

        deadline = time.monotonic() + args.timeout
        per_attempt = args.timeout / max(1, args.repeat)
        for attempt in range(1, args.repeat + 1):
            if window is not None:
                x11.activate(window)
                time.sleep(0.6)  # give the window manager time to move focus
            print(f"sending {args.keys} (attempt {attempt}/{args.repeat})", file=sys.stderr)
            x11.send_chord(modifiers, key)
            if not args.wait:
                return 0
            attempt_deadline = min(deadline, time.monotonic() + per_attempt)
            while time.monotonic() < attempt_deadline:
                if port_open(args.wait):
                    print(f"bridge is listening on port {args.wait}")
                    return 0
                time.sleep(0.5)
            if time.monotonic() >= deadline:
                break
    finally:
        x11.close()

    print(
        f"port {args.wait} did not open. Check that {args.keys} is assigned to the "
        "bridge plugin (Plugins > Manage plugins > select the bridge > Edit "
        "shortcut) and read the MuseScore log for MCPBRIDGE lines.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
