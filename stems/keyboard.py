"""Tiny native macOS keyboard driver (CoreGraphics via ctypes).

Replaces pyautogui for the few keys Stems sends to Ableton. It mirrors
pyautogui's macOS behaviour: the same virtual key codes, the same event order
(keys down in order, up in reverse), posting to the HID event tap with a 10 ms
catch-up pause after each event, a corner-of-screen fail-safe checked before
every call, and a PAUSE after every call.

Dropping pyautogui removes Pillow, numpy, Tk and pyobjc from the app.
"""
from __future__ import annotations

import ctypes
import time

from .errors import StemsError

# macOS virtual key codes (Carbon kVK_*), same values pyautogui uses.
KEY_CODES: dict[str, int] = {
    "command": 0x37,
    "shift": 0x38,
    "option": 0x3A,
    "alt": 0x3A,
    "ctrl": 0x3B,
    "control": 0x3B,
    "return": 0x24,
    "enter": 0x24,
    "escape": 0x35,
    "esc": 0x35,
    "tab": 0x30,
    "space": 0x31,
    "r": 0x0F,
    "g": 0x05,
}

HID_EVENT_TAP = 0  # kCGHIDEventTap
CATCH_UP_SECONDS = 0.01  # pyautogui.DARWIN_CATCH_UP_TIME
_KEYBOARD_EVENT_KEYCODE = 9  # kCGKeyboardEventKeycode

_CORE_GRAPHICS = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
_CORE_FOUNDATION = "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"


class FailSafeException(StemsError):
    """Mouse parked in a screen corner: stop automation (not retried)."""


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class CoreGraphicsBackend:
    """Thin ctypes bindings. Every call has explicit argtypes/restype."""

    def __init__(self) -> None:
        cg = ctypes.CDLL(_CORE_GRAPHICS)
        cf = ctypes.CDLL(_CORE_FOUNDATION)

        cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
        cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
        cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
        cg.CGEventPost.restype = None
        cg.CGEventCreate.argtypes = [ctypes.c_void_p]
        cg.CGEventCreate.restype = ctypes.c_void_p
        cg.CGEventGetLocation.argtypes = [ctypes.c_void_p]
        cg.CGEventGetLocation.restype = _CGPoint
        cg.CGEventGetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        cg.CGEventGetIntegerValueField.restype = ctypes.c_int64
        cg.CGMainDisplayID.argtypes = []
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayPixelsWide.argtypes = [ctypes.c_uint32]
        cg.CGDisplayPixelsWide.restype = ctypes.c_size_t
        cg.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
        cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        cf.CFRelease.restype = None
        self._cg = cg
        self._cf = cf

    def create_key_event(self, key_code: int, down: bool) -> int:
        event = self._cg.CGEventCreateKeyboardEvent(None, key_code, down)
        if not event:
            raise StemsError("macOS refused to create a keyboard event.")
        return event

    def event_key_code(self, event: int) -> int:
        return int(self._cg.CGEventGetIntegerValueField(event, _KEYBOARD_EVENT_KEYCODE))

    def post(self, tap: int, event: int) -> None:
        self._cg.CGEventPost(tap, event)

    def release(self, event: int) -> None:
        self._cf.CFRelease(event)

    def mouse_location(self) -> tuple[float, float]:
        """Global position, origin top-left of the main display (points)."""
        event = self._cg.CGEventCreate(None)
        if not event:
            return (-1.0, -1.0)
        try:
            point = self._cg.CGEventGetLocation(event)
            return (float(point.x), float(point.y))
        finally:
            self._cf.CFRelease(event)

    def screen_size(self) -> tuple[int, int]:
        display = self._cg.CGMainDisplayID()
        return int(self._cg.CGDisplayPixelsWide(display)), int(self._cg.CGDisplayPixelsHigh(display))


class MacKeyboard:
    """pyautogui-compatible subset: FAILSAFE, PAUSE, hotkey(), press()."""

    def __init__(self, backend=None, sleep=time.sleep) -> None:
        self.FAILSAFE = True
        self.PAUSE = 0.1  # pyautogui default; ExportAutomation sets its own.
        self._backend = backend
        self._sleep = sleep

    @property
    def backend(self):
        if self._backend is None:
            self._backend = CoreGraphicsBackend()
        return self._backend

    @staticmethod
    def _codes(keys: tuple[str, ...]) -> list[int]:
        codes = []
        for key in keys:
            code = KEY_CODES.get(str(key).lower())
            if code is None:
                raise ValueError(f"Key {key!r} is not supported.")
            codes.append(code)
        return codes

    def _fail_safe_check(self) -> None:
        if not self.FAILSAFE:
            return
        x, y = self.backend.mouse_location()
        width, height = self.backend.screen_size()
        # Only the main display's four corner pixels count (pyautogui parity).
        # Points on other monitors, and a failed read (-1, -1), are outside it.
        if not (0 <= x < width and 0 <= y < height):
            return
        at_x_edge = x < 1 or x >= width - 1
        at_y_edge = y < 1 or y >= height - 1
        if at_x_edge and at_y_edge:
            raise FailSafeException(
                "Export stopped: the mouse was moved to a screen corner (safety stop)."
            )

    def _post(self, code: int, down: bool) -> None:
        backend = self.backend
        event = backend.create_key_event(code, down)
        try:
            backend.post(HID_EVENT_TAP, event)
        finally:
            backend.release(event)
        self._sleep(CATCH_UP_SECONDS)

    def hotkey(self, *keys: str) -> None:
        codes = self._codes(keys)
        self._fail_safe_check()
        for code in codes:
            self._post(code, True)
        for code in reversed(codes):
            self._post(code, False)
        self._sleep(self.PAUSE)

    def press(self, key: str) -> None:
        (code,) = self._codes((key,))
        self._fail_safe_check()
        self._post(code, True)
        self._post(code, False)
        self._sleep(self.PAUSE)
