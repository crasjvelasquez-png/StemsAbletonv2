"""End-to-end scan test over real UDP against a fake AbletonOSC (100 ms ticks).

Writes tests/artifacts/scan_speed.json so timings can be compared run to run.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from stems.ableton import AbletonClient
from stems.osc import OSCGateway
from stems.state import AppState

from .fake_ableton_osc import FakeAbletonOSC, demo_tracks

ARTIFACT = Path(__file__).parent / "artifacts" / "scan_speed.json"
TRACK_COUNT = 40
# Real AbletonOSC answers once per 100 ms tick. A first scan asks everything
# in three ticks (song info; names + which tracks are groups; clips of
# non-groups), a rescan in two. One question per track would need ~100.
# Limits leave headroom over the measured medians (~0.30 / ~0.20 s).
MAX_SCAN_SECONDS = 0.4
MAX_RESCAN_SECONDS = 0.3
MAX_FALLBACK_SCAN_SECONDS = 0.7


def _scan(port: int, supports_track_data: bool, project_delay: float = 0.0, groups: bool = False, scans: int = 1):
    tracks = demo_tracks(TRACK_COUNT, groups=groups)

    def project_info():
        time.sleep(project_delay)
        return Path("/tmp"), "Demo"

    with FakeAbletonOSC(tracks, port=port, reply_port=port + 1, supports_track_data=supports_track_data) as fake:
        gateway = OSCGateway(port=port, listen_port=port + 1)
        gateway.start_listener()
        try:
            state = AppState(AbletonClient(gateway), project_info_getter=project_info)
            for _ in range(scans):  # same client, like the app rescanning on focus
                started = time.monotonic()
                project, stems = state.scan_current_set()
                elapsed = time.monotonic() - started
        finally:
            gateway.stop_listener()
    return tracks, state, project, stems, elapsed, list(fake.received)


def _record(name: str, elapsed: float, messages: int) -> None:
    ARTIFACT.parent.mkdir(exist_ok=True)
    data = json.loads(ARTIFACT.read_text()) if ARTIFACT.exists() else {}
    data[name] = {"tracks": TRACK_COUNT, "scan_seconds": round(elapsed, 3), "osc_messages": messages}
    ARTIFACT.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def _assert_correct(tracks, state, project, stems):
    expected = [(i, t.name, t.color) for i, t in enumerate(tracks) if t.name.isupper()]
    assert [t["name"] for t in state.all_tracks] == [t.name for t in tracks]
    assert [(s.index, s.name, s.color) for s in stems] == expected
    assert project.song_name == "Demo"
    assert project.bpm == 120
    assert state.export_range is not None
    assert state.export_range.start_beats == 17.0
    assert state.export_range.length_beats == 181.0
    assert (state.export_range.numerator, state.export_range.denominator) == (4, 4)


@pytest.mark.parametrize("supports_track_data", [True, False], ids=["batched", "fallback"])
def test_scan_is_correct_and_fast(supports_track_data):
    port = 11910 if supports_track_data else 11920
    tracks, state, project, stems, elapsed, received = _scan(port, supports_track_data)
    _record("batched" if supports_track_data else "fallback", elapsed, len(received))
    _assert_correct(tracks, state, project, stems)
    limit = MAX_SCAN_SECONDS if supports_track_data else MAX_FALLBACK_SCAN_SECONDS
    assert elapsed < limit, f"scan took {elapsed:.2f}s for {TRACK_COUNT} tracks"


@pytest.mark.parametrize("supports_track_data", [True, False], ids=["batched", "fallback"])
def test_rescan_takes_two_ticks(supports_track_data):
    port = 11970 if supports_track_data else 11980
    tracks, state, project, stems, elapsed, received = _scan(port, supports_track_data, scans=2)
    _record("rescan_batched" if supports_track_data else "rescan_fallback", elapsed, len(received))
    _assert_correct(tracks, state, project, stems)
    assert elapsed < MAX_RESCAN_SECONDS, f"rescan took {elapsed:.2f}s"


@pytest.mark.parametrize("scans", [1, 2], ids=["first", "rescan"])
def test_group_tracks_do_not_stall_the_scan(scans):
    # Real Live 12: asking a group track for clips errors and ends the tick.
    # Seen on a 57-track set with 12 groups: 2.5-2.8 s per scan before.
    port = 11990 + scans * 2
    tracks, state, project, stems, elapsed, received = _scan(port, True, groups=True, scans=scans)
    _record(f"groups_{'first' if scans == 1 else 'rescan'}", elapsed, len(received))
    assert [(s.index, s.name) for s in stems] == [(i, t.name) for i, t in enumerate(tracks) if t.name.isupper()]
    clip_queries = [a for a in received if "arrangement_clips" in a]
    groups = sum(t.is_foldable for t in tracks)
    assert len(clip_queries) == 2 * (len(tracks) - groups) * scans  # never asked of a group
    assert state.export_range is not None and state.export_range.start_beats == 17.0
    assert elapsed < (MAX_SCAN_SECONDS if scans == 1 else MAX_RESCAN_SECONDS)


def test_project_lookup_overlaps_ableton_queries():
    # The project lookup runs alongside the Ableton queries, not after them.
    tracks, state, project, stems, elapsed, received = _scan(11930, True, project_delay=0.2)
    _record("slow_project_lookup", elapsed, len(received))
    _assert_correct(tracks, state, project, stems)
    assert elapsed < MAX_SCAN_SECONDS + 0.05


def test_scan_reports_tracks_before_project_lookup_finishes():
    tracks = demo_tracks(10)
    seen: list[tuple[float, list[str]]] = []
    with FakeAbletonOSC(tracks, port=11940, reply_port=11941):
        gateway = OSCGateway(port=11940, listen_port=11941)
        gateway.start_listener()
        try:
            def project_info():
                time.sleep(1.0)
                return Path("/tmp"), "Demo"

            state = AppState(AbletonClient(gateway), project_info_getter=project_info)
            started = time.monotonic()
            state.scan_current_set(
                on_tracks=lambda stems: seen.append((time.monotonic() - started, [s.name for s in stems]))
            )
        finally:
            gateway.stop_listener()
    assert len(seen) == 1
    at, names = seen[0]
    assert names == ["BUS 0", "BUS 1"]
    assert at < 0.9, f"tracks reported only after {at:.2f}s"


def _run_scan_worker(port: int, live_running: bool, monkeypatch):
    """Drive the real ScanWorker over UDP; returns (outcome, seconds)."""
    from stems.ui import worker as worker_module

    def fake_app_path():
        time.sleep(0.06)  # one osascript call
        return "/Applications/Ableton Live 12 Suite.app" if live_running else None

    monkeypatch.setattr(worker_module, "find_ableton_app_path", fake_app_path)
    gateway = OSCGateway(port=port, listen_port=port + 1)
    gateway.start_listener()
    outcome: list = []
    try:
        state = AppState(AbletonClient(gateway), project_info_getter=lambda: (Path("/tmp"), "Demo"))
        worker = worker_module.ScanWorker(state)
        worker.failed.connect(lambda message: outcome.append(("failed", message)))
        worker.finished.connect(lambda _state, project: outcome.append(("finished", project.song_name)))
        if live_running:
            with FakeAbletonOSC(demo_tracks(TRACK_COUNT), port=port, reply_port=port + 1):
                started = time.monotonic()
                worker.run()
                elapsed = time.monotonic() - started
        else:
            started = time.monotonic()
            worker.run()  # nothing answers on this port
            elapsed = time.monotonic() - started
    finally:
        gateway.stop_listener()
    return outcome, elapsed


def test_scan_worker_checks_live_alongside_scan(monkeypatch):
    # The "is Live running?" osascript overlaps the OSC queries...
    outcome, elapsed = _run_scan_worker(11950, True, monkeypatch)
    _record("scan_worker_live_running", elapsed, 0)
    assert outcome == [("finished", "Demo")]
    assert elapsed < MAX_SCAN_SECONDS + 0.03

    # ...and when Live is closed it still fails fast with the friendly message
    # instead of sitting out the 3 s OSC timeout.
    outcome, elapsed = _run_scan_worker(11960, False, monkeypatch)
    _record("scan_worker_live_closed", elapsed, 0)
    assert len(outcome) == 1 and outcome[0][0] == "failed"
    assert "Open Ableton Live" in outcome[0][1]
    assert elapsed < 0.5
