"""Repeatable speed/weight measurements for Stems.

Uses only long-standing public interfaces, so the same file can be dropped into
an older checkout to measure a baseline with the same ruler:

    python3 -m tests.perf_harness            # prints JSON for this checkout

Everything Ableton- or macOS-facing is simulated with fixed latencies (see
SIMULATED below). Nothing here posts keystrokes, opens apps or touches the
user's preferences or launch agents.
"""
from __future__ import annotations

import inspect
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Latencies that stand in for the real Mac + Ableton. Same values for every
# checkout, so only the code's own waiting differs between runs.
SIMULATED = {
    "osascript_call_seconds": 0.056,      # one warm `osascript` spawn
    "ableton_activation_seconds": 0.20,   # `open Live.app` until Live is frontmost
    "window_appear_seconds": 0.15,        # Export / Save window shows up
    "save_panel_ui_seconds": 0.25,        # Go-to-folder + typing inside the Save panel
    "save_close_seconds": 0.15,           # Save panel closes after Return
    "osc_tick_seconds": 0.1,              # AbletonOSC answers once per tick
}

_STARTUP_CODE = r"""
import json, os, resource, sys, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
t0 = time.perf_counter()
from PySide6.QtWidgets import QApplication
app = QApplication([])
t1 = time.perf_counter()
from stems.ui import main_window as mw
t2 = time.perf_counter()

class _Gateway:
    def start_listener(self): pass
    def stop_listener(self): pass

class _Prefs:
    def load(self):
        from stems.preferences import Preferences
        return Preferences()
    def save(self, _p): pass

mw.OSCGateway = _Gateway
mw.PreferencesStore = _Prefs
mw.is_launch_agent_installed = lambda: False
mw.QTimer.singleShot = staticmethod(lambda *_a, **_k: None)
window = mw.MainWindow()
t3 = time.perf_counter()
from stems.models import StemTrack
row = mw.StemTrackRow(StemTrack(index=0, name="DRUMS"), 1)
row.resize(560, 40)
row.grab()  # first paint of a stem row (index digits use the mono font)
t4 = time.perf_counter()
rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(json.dumps({
    "qt_seconds": t1 - t0,
    "main_window_import_seconds": t2 - t1,
    "main_window_build_seconds": t3 - t2,
    "total_seconds": t3 - t0,
    "first_row_paint_seconds": t4 - t3,
    "rss_mb": rss / (1024 * 1024),
    "pyautogui_loaded": "pyautogui" in sys.modules,
    "stems_file": __import__("stems").__file__,
}))
"""

_AUTOMATION_CODE = r"""
import json, resource, sys, time
before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
t0 = time.perf_counter()
from stems.export import ExportAutomation
automation = ExportAutomation()
t1 = time.perf_counter()
after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
print(json.dumps({
    "seconds": t1 - t0,
    "rss_mb": after / (1024 * 1024),
    "rss_added_mb": (after - before) / (1024 * 1024),
    "keyboard_module": type(automation.pyautogui).__module__ if not hasattr(automation.pyautogui, "__name__") else automation.pyautogui.__name__,
    "pil_loaded": "PIL" in sys.modules,
    "numpy_loaded": "numpy" in sys.modules,
}))
"""


def _run_snippet(code: str, cwd: Path) -> dict:
    env = dict(os.environ, PYTHONPATH=str(cwd), PYTHONDONTWRITEBYTECODE="1")
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=cwd, env=env, capture_output=True, text=True, timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr)
    return json.loads(out.stdout.strip().splitlines()[-1])


def _median_runs(code: str, cwd: Path, runs: int) -> dict:
    samples = [_run_snippet(code, cwd) for _ in range(runs)]
    merged: dict = {}
    for key, value in samples[0].items():
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            merged[key] = round(statistics.median(s[key] for s in samples), 4)
        else:
            merged[key] = value
    merged["runs"] = runs
    return merged


def measure_startup(runs: int = 5) -> dict:
    return _median_runs(_STARTUP_CODE, ROOT, runs)


def measure_automation_load(runs: int = 5) -> dict:
    return _median_runs(_AUTOMATION_CODE, ROOT, runs)


def measure_scan(runs: int = 3, base_port: int = 12100) -> dict:
    """First scan (fresh client) and rescan (same client, as on window focus).

    "groups" makes the ALL-CAPS buses group tracks, which real AbletonOSC
    answers with an error that ends its tick (see fake_ableton_osc.py).
    """
    import inspect as _inspect

    from stems.ableton import AbletonClient
    from stems.osc import OSCGateway
    from stems.state import AppState

    from . import fake_ableton_osc
    from .fake_ableton_osc import FakeAbletonOSC, demo_tracks

    has_groups = "groups" in _inspect.signature(demo_tracks).parameters
    results = {}
    scenarios = [("batched", True, False), ("fallback", False, False)]
    if has_groups:
        scenarios.append(("groups", True, True))
    for offset, (label, supported, groups) in enumerate(scenarios):
        first, rescan, messages = [], [], 0
        for run in range(runs):
            port = base_port + offset * 20 + run * 2
            tracks = demo_tracks(40, groups=True) if groups else demo_tracks(40)
            with FakeAbletonOSC(tracks, port=port, reply_port=port + 1, supports_track_data=supported) as fake:
                gateway = OSCGateway(port=port, listen_port=port + 1)
                gateway.start_listener()
                try:
                    state = AppState(AbletonClient(gateway), project_info_getter=lambda: (Path("/tmp"), "Demo"))
                    for bucket in (first, rescan):
                        started = time.monotonic()
                        state.scan_current_set()
                        bucket.append(time.monotonic() - started)
                        if bucket is first:
                            messages = len(fake.received)
                finally:
                    gateway.stop_listener()
        results[label] = {
            "tracks": 40,
            "scan_seconds_median": round(statistics.median(first), 3),
            "scan_seconds_max": round(max(first), 3),
            "rescan_seconds_median": round(statistics.median(rescan), 3),
            "osc_messages": messages,
            "runs": runs,
        }
    del fake_ableton_osc
    return results


class _RecordingKeys:
    FAILSAFE = False
    PAUSE = 0.0

    def __init__(self) -> None:
        self.calls = 0

    def hotkey(self, *_keys) -> None:
        self.calls += 1
        time.sleep(self.PAUSE)

    def press(self, _key) -> None:
        self.calls += 1
        time.sleep(self.PAUSE)


def _applescript_fixed_delays(script: str) -> float:
    """Seconds of `delay N` that always run (outside any repeat loop)."""
    total, depth = 0.0, 0
    for raw in script.splitlines():
        line = raw.strip()
        if line.startswith("repeat"):
            depth += 1
        elif line.startswith("end repeat"):
            depth -= 1
        elif line.startswith("delay ") and depth == 0:
            total += float(line.split()[1])
    return total


def measure_export_overhead(stems: int = 3, port: int = 12200) -> dict:
    """Wall time per stem of everything except Ableton's own rendering."""
    import re

    import stems.export as export_module
    from stems.ableton import AbletonClient
    from stems.export import ExportAutomation, execute_export_job
    from stems.models import ExportJob, StemTrack
    from stems.osc import OSCGateway

    from .fake_ableton_osc import FakeAbletonOSC, demo_tracks

    sim = SIMULATED
    name_re = re.compile(r'set value of text field 1 of w to "(.*?)"')
    folder_re = re.compile(r'set value of text field 1 of s to "(.*?)"')
    counters = {"app_path_lookups": 0, "osascript_calls": 0}

    def app_path_finder():
        counters["app_path_lookups"] += 1
        time.sleep(sim["osascript_call_seconds"])
        return "/Applications/Ableton Live 12 Suite.app"

    def script_runner(script: str, timeout: int = 20) -> str:
        del timeout
        counters["osascript_calls"] += 1
        time.sleep(sim["osascript_call_seconds"])
        if "count of windows" in script:
            return "1"
        folder = Path(folder_re.search(script).group(1))
        name = name_re.search(script).group(1)
        time.sleep(sim["save_panel_ui_seconds"] + _applescript_fixed_delays(script))
        if re.search(r"repeat[^\n]*\n(?:(?!end repeat).)*Replace", script, re.S):
            time.sleep(sim["save_close_seconds"])  # script polls until the panel closes
        (folder / f"{name}.wav").write_bytes(b"audio")  # Ableton renders instantly here
        return "ok"

    def window_waiter(_name, timeout=8.0):
        del timeout
        time.sleep(sim["window_appear_seconds"])
        return True

    kwargs = dict(
        pyautogui_module=_RecordingKeys(),
        runner=lambda *_a, **_k: None,
        script_runner=script_runner,
        app_path_finder=app_path_finder,
        window_waiter=window_waiter,
    )
    params = inspect.signature(ExportAutomation).parameters
    if "activation_waiter" in params:
        def activation_waiter(timeout: float = 1.5) -> bool:
            del timeout
            time.sleep(sim["ableton_activation_seconds"])
            return True
        kwargs["activation_waiter"] = activation_waiter
    automation = ExportAutomation(**kwargs)

    tracks = demo_tracks(16)
    with tempfile.TemporaryDirectory() as tmp, FakeAbletonOSC(tracks, port=port, reply_port=port + 1) as fake:
        gateway = OSCGateway(port=port, listen_port=port + 1)
        gateway.start_listener()
        try:
            client = AbletonClient(gateway)
            stem_tracks = [StemTrack(index=i, name=f"BUS {i}") for i in range(0, 16, 16 // stems)][:stems]
            job = ExportJob(
                song_name="Song", project_folder=Path(tmp), stems_dir=Path(tmp) / "Stems", tracks=stem_tracks,
            )
            (Path(tmp) / "Song.als").write_bytes(b"")
            started = time.monotonic()
            result = execute_export_job(job, client, automation)
            elapsed = time.monotonic() - started
        finally:
            gateway.stop_listener()
        solo_reads = sum(1 for a in fake.received if a == "/live/track/get/solo")
    assert [item.status for item in result.items] == ["success"] * stems, result.items
    keys = automation.pyautogui
    return {
        "stems": stems,
        "total_seconds": round(elapsed, 3),
        "overhead_seconds_per_stem": round(elapsed / stems, 3),
        "app_path_lookups": counters["app_path_lookups"],
        "osascript_calls": counters["osascript_calls"],
        "key_actions": keys.calls,
        "key_pause_seconds": keys.PAUSE,
        "solo_reads": solo_reads,
        "simulated": SIMULATED,
        "uses_activation_check": "activation_waiter" in params,
        "export_module": export_module.__file__,
    }


def measure_ui(iterations: int = 200) -> dict:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from stems.models import ProjectContext, StemTrack
    from stems.preferences import Preferences
    from stems.state import AppState
    from stems.ui import main_window as mw

    app = QApplication.instance() or QApplication([])

    class _Gateway:
        def start_listener(self): pass
        def stop_listener(self): pass

    class _Prefs:
        def load(self): return Preferences()
        def save(self, _p): pass

    saved = (mw.OSCGateway, mw.PreferencesStore, mw.is_launch_agent_installed, mw.QTimer.singleShot)
    mw.OSCGateway, mw.PreferencesStore = _Gateway, _Prefs
    mw.is_launch_agent_installed = lambda: False
    mw.QTimer.singleShot = staticmethod(lambda *_a, **_k: None)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            project_dir = Path(tmp) / "Song Project"
            project_dir.mkdir()
            for i in range(30):
                (project_dir / f"Old Stems {i}").mkdir()
                (project_dir / f"Samples {i}").mkdir()
            window = mw.MainWindow()
            state = AppState(object())
            project = ProjectContext(song_name="Song", project_folder=project_dir, bpm=120)
            tracks = [StemTrack(index=i, name=f"BUS {i}", color=0x336699 + i) for i in range(12)]
            state.project, state.detected_tracks = project, tracks
            window._handle_scan_success(state, project)
            window.resize(620, 760)
            window.show()
            app.processEvents()

            started = time.perf_counter()
            for i in range(iterations):
                window.key_input.setText(f"C{i % 7} Major")
                app.processEvents()
            keystroke_ms = (time.perf_counter() - started) / iterations * 1000

            row = window.track_list.itemWidget(window.track_list.item(0))
            started = time.perf_counter()
            for _ in range(iterations):
                row.checkbox.toggle()  # same folder, only the selection changes
                app.processEvents()
            toggle_ms = (time.perf_counter() - started) / iterations * 1000

            row.set_animating(True)
            started = time.perf_counter()
            for _ in range(iterations):
                row.repaint()
            row_paint_ms = (time.perf_counter() - started) / iterations * 1000
            row.set_animating(False)

            ruler = window.export_range_ruler
            ruler.resize(560, 48)
            started = time.perf_counter()
            for _ in range(iterations):
                ruler.repaint()
            ruler_paint_ms = (time.perf_counter() - started) / iterations * 1000
            window.hide()
            window.deleteLater()
            app.processEvents()
    finally:
        mw.OSCGateway, mw.PreferencesStore, mw.is_launch_agent_installed, mw.QTimer.singleShot = saved
    return {
        "keystroke_preview_ms": round(keystroke_ms, 3),
        "checkbox_toggle_ms": round(toggle_ms, 3),
        "stem_row_paint_ms": round(row_paint_ms, 4),
        "range_ruler_paint_ms": round(ruler_paint_ms, 4),
        "iterations": iterations,
    }


def measure_all() -> dict:
    return {
        "startup": measure_startup(),
        "export_automation_load": measure_automation_load(),
        "scan": measure_scan(),
        "export": measure_export_overhead(),
        "ui": measure_ui(),
    }


if __name__ == "__main__":
    print(json.dumps(measure_all(), indent=2, sort_keys=True))
