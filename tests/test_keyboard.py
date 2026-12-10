"""Isolated checks for the native macOS keyboard driver (stems/keyboard.py).

Written before the driver, per AGENTS.md. Ways it could fail:

1. Wrong key codes: Cmd+Shift+R or Return/Escape land as other keys, so
   Ableton never opens Export or a dialog is confirmed/cancelled wrongly.
2. Wrong event order: modifiers released before the main key, or not
   released at all, leaving Cmd/Shift "stuck" for the user afterwards.
3. Events posted to the wrong tap, or not posted at all.
4. Created CGEvents never released (memory leak over a long export).
5. Fail-safe ignored: mouse parked in a screen corner must stop automation
   before any key is sent, just like pyautogui did.
6. Fail-safe raised as an ExportAutomationError, which the export retry loop
   would swallow instead of stopping the job.
7. FAILSAFE = False must still send keys (pyautogui parity).
8. PAUSE must apply once after each public call, like pyautogui.
9. Unknown key names silently ignored, so a typo sends nothing.
10. ctypes signatures wrong on arm64 (pointer truncation -> crash). Checked
    against the real CoreGraphics without posting anything.
11. Driver importing Quartz/AppKit/PIL/pyautogui, defeating the slimming.
12. Fail-safe firing on a second monitor: a point left/right of or
    above/below the main display is not a corner of it.
13. A failed mouse-position read treated as a corner, aborting the export.

No test here posts a real keyboard event.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

from stems.errors import ExportAutomationError
from stems.keyboard import FailSafeException, KEY_CODES, MacKeyboard


class FakeQuartz:
    """Records what the driver would post; never touches the real system."""

    def __init__(self, mouse=(500.0, 400.0), screen=(1440, 900)):
        self.mouse = mouse
        self.screen = screen
        self.posted: list[tuple[int, int, bool]] = []
        self.created = 0
        self.released = 0

    def create_key_event(self, key_code: int, down: bool):
        self.created += 1
        return ("event", key_code, down)

    def post(self, tap: int, event) -> None:
        _tag, key_code, down = event
        self.posted.append((tap, key_code, down))

    def release(self, _event) -> None:
        self.released += 1

    def mouse_location(self):
        return self.mouse

    def screen_size(self):
        return self.screen


def _keyboard(fake: FakeQuartz) -> tuple[MacKeyboard, list[float]]:
    sleeps: list[float] = []
    return MacKeyboard(backend=fake, sleep=sleeps.append), sleeps


def test_hotkey_presses_in_order_and_releases_in_reverse():
    fake = FakeQuartz()
    keys, _ = _keyboard(fake)
    keys.hotkey("command", "shift", "r")
    cmd, shift, r = KEY_CODES["command"], KEY_CODES["shift"], KEY_CODES["r"]
    assert [(code, down) for _tap, code, down in fake.posted] == [
        (cmd, True), (shift, True), (r, True), (r, False), (shift, False), (cmd, False),
    ]


def test_key_codes_match_macos_virtual_keys():
    assert KEY_CODES["command"] == 0x37
    assert KEY_CODES["shift"] == 0x38
    assert KEY_CODES["r"] == 0x0F
    assert KEY_CODES["return"] == 0x24
    assert KEY_CODES["enter"] == 0x24
    assert KEY_CODES["escape"] == 0x35


def test_press_posts_down_then_up_to_hid_tap_and_releases_events():
    fake = FakeQuartz()
    keys, _ = _keyboard(fake)
    keys.press("return")
    assert fake.posted == [(0, 0x24, True), (0, 0x24, False)]  # kCGHIDEventTap == 0
    assert fake.created == fake.released == 2


@pytest.mark.parametrize("corner", [(0, 0), (0, 899), (1439, 0), (1439, 899), (1439.6, 899.9)])
def test_failsafe_corner_stops_before_any_key(corner):
    fake = FakeQuartz(mouse=corner)
    keys, _ = _keyboard(fake)
    keys.FAILSAFE = True
    with pytest.raises(FailSafeException):
        keys.hotkey("command", "shift", "r")
    with pytest.raises(FailSafeException):
        keys.press("escape")
    assert fake.posted == []


def test_failsafe_is_not_a_retryable_export_error():
    assert not issubclass(FailSafeException, ExportAutomationError)


def test_failsafe_off_still_sends_keys_from_a_corner():
    fake = FakeQuartz(mouse=(0, 0))
    keys, _ = _keyboard(fake)
    keys.FAILSAFE = False
    keys.press("escape")
    assert len(fake.posted) == 2


def test_pause_applies_once_after_each_call():
    fake = FakeQuartz()
    keys, sleeps = _keyboard(fake)
    keys.PAUSE = 0.05
    keys.press("escape")
    assert sleeps[-1] == 0.05
    assert sleeps.count(0.05) == 1


def test_unknown_key_raises_instead_of_sending_nothing():
    fake = FakeQuartz()
    keys, _ = _keyboard(fake)
    with pytest.raises(ValueError):
        keys.press("not-a-key")
    with pytest.raises(ValueError):
        keys.hotkey("command", "nope")
    assert fake.posted == []


@pytest.mark.skipif(sys.platform != "darwin", reason="CoreGraphics is macOS only")
def test_real_coregraphics_bindings_create_events_without_posting():
    from stems.keyboard import CoreGraphicsBackend

    backend = CoreGraphicsBackend()
    event = backend.create_key_event(KEY_CODES["r"], True)
    assert event  # non-null CGEventRef
    assert backend.event_key_code(event) == KEY_CODES["r"]
    backend.release(event)
    x, y = backend.mouse_location()
    width, height = backend.screen_size()
    assert width > 0 and height > 0
    assert isinstance(x, float) and isinstance(y, float)


def test_driver_import_stays_light():
    code = (
        "import sys, stems.keyboard as k; k.MacKeyboard();"
        "bad=[m for m in ('pyautogui','PIL','numpy','Quartz','AppKit','objc','tkinter') if m in sys.modules];"
        "print(','.join(bad))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


@pytest.mark.parametrize(
    "point",
    [(-1.0, -1.0), (-500.0, 0.0), (-1.0, 450.0), (1440.0, 0.0), (2000.0, 899.0), (0.0, -300.0), (700.0, 900.0)],
)
def test_failsafe_ignores_points_off_the_main_display(point):
    # Second monitors sit at negative or beyond-width coordinates; (-1, -1)
    # is also what a failed position read returns.
    fake = FakeQuartz(mouse=point)
    keys, _ = _keyboard(fake)
    keys.FAILSAFE = True
    keys.hotkey("command", "shift", "r")
    assert len(fake.posted) == 6
