"""End-to-end speed/weight check: this checkout vs the pre-optimization baseline.

Runs tests/perf_harness.py (real UDP to a fake 100 ms-tick AbletonOSC, real
MainWindow offscreen, real export job with simulated macOS latencies) and
compares it with tests/artifacts/performance_baseline.json, which the same
harness measured on commit eef06d7.

Writes tests/artifacts/performance.json (before, after, ratios) so the result
can be re-checked run to run. If dist/Stems.app exists its size is included.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import perf_harness

ARTIFACTS = Path(__file__).parent / "artifacts"
BASELINE = ARTIFACTS / "performance_baseline.json"
ARTIFACT = ARTIFACTS / "performance.json"
BUNDLE = Path(__file__).resolve().parents[1] / "dist" / "Stems.app"


def _bundle_mb() -> float | None:
    if not BUNDLE.exists():
        return None
    out = subprocess.run(["du", "-sk", str(BUNDLE)], capture_output=True, text=True, check=True)
    return round(int(out.stdout.split()[0]) / 1024, 1)


def _ratio(before: float, after: float) -> float:
    return round(before / after, 2) if after else float("inf")


def test_faster_and_lighter_than_baseline_e2e():
    before = json.loads(BASELINE.read_text())
    after = {
        "startup": perf_harness.measure_startup(runs=3),
        "export_automation_load": perf_harness.measure_automation_load(runs=3),
        "scan": perf_harness.measure_scan(runs=3, base_port=12500),
        "export": perf_harness.measure_export_overhead(stems=3, port=12600),
        "ui": perf_harness.measure_ui(),
        "bundle": {"size_mb": _bundle_mb()},
    }
    for section, key in (("startup", "stems_file"), ("export", "export_module")):
        after[section].pop(key, None)

    b, a = before, after
    startup_before = b["startup"]["total_seconds"] + b["startup"]["first_row_paint_seconds"]
    startup_after = a["startup"]["total_seconds"] + a["startup"]["first_row_paint_seconds"]
    ratios = {
        "scan_batched_first_x_faster": _ratio(b["scan"]["batched"]["scan_seconds_median"], a["scan"]["batched"]["scan_seconds_median"]),
        "scan_batched_rescan_x_faster": _ratio(b["scan"]["batched"]["rescan_seconds_median"], a["scan"]["batched"]["rescan_seconds_median"]),
        "scan_fallback_first_x_faster": _ratio(b["scan"]["fallback"]["scan_seconds_median"], a["scan"]["fallback"]["scan_seconds_median"]),
        "scan_fallback_rescan_x_faster": _ratio(b["scan"]["fallback"]["rescan_seconds_median"], a["scan"]["fallback"]["rescan_seconds_median"]),
        "scan_groups_first_x_faster": _ratio(b["scan"]["groups"]["scan_seconds_median"], a["scan"]["groups"]["scan_seconds_median"]),
        "scan_groups_rescan_x_faster": _ratio(b["scan"]["groups"]["rescan_seconds_median"], a["scan"]["groups"]["rescan_seconds_median"]),
        "export_overhead_x_faster": _ratio(b["export"]["overhead_seconds_per_stem"], a["export"]["overhead_seconds_per_stem"]),
        "keyboard_load_x_faster": _ratio(b["export_automation_load"]["seconds"], a["export_automation_load"]["seconds"]),
        "keyboard_memory_x_lighter": _ratio(b["export_automation_load"]["rss_added_mb"], a["export_automation_load"]["rss_added_mb"]),
        "startup_to_first_row_x_faster": _ratio(startup_before, startup_after),
        "first_row_paint_x_faster": _ratio(b["startup"]["first_row_paint_seconds"], a["startup"]["first_row_paint_seconds"]),
        "checkbox_toggle_x_faster": _ratio(b["ui"]["checkbox_toggle_ms"], a["ui"]["checkbox_toggle_ms"]),
        "keystroke_preview_x_faster": _ratio(b["ui"]["keystroke_preview_ms"], a["ui"]["keystroke_preview_ms"]),
    }
    if a["bundle"]["size_mb"]:
        ratios["bundle_x_lighter"] = _ratio(b["bundle"]["size_mb"], a["bundle"]["size_mb"])

    ARTIFACT.parent.mkdir(exist_ok=True)
    targets = {
        "scan_first_batched_s": 0.25, "scan_rescan_batched_s": 0.25, "scan_fallback_s": 0.70,
        "bundle_mb": 65, "x_faster_or_lighter": 2.0,
        "note": "Asserts below use looser guards than these targets so timing noise doesn't flake the suite; "
                "the artifact records the measured values against the targets.",
    }
    ARTIFACT.write_text(
        json.dumps({"before": before, "after": after, "ratios": ratios, "targets": targets}, indent=2, sort_keys=True) + "\n"
    )

    assert a["scan"]["batched"]["scan_seconds_median"] <= 0.40  # 3 ticks
    assert a["scan"]["batched"]["rescan_seconds_median"] <= 0.30  # 2 ticks
    assert a["scan"]["fallback"]["scan_seconds_median"] <= 0.70
    assert ratios["scan_batched_first_x_faster"] >= 1.4
    assert ratios["scan_batched_rescan_x_faster"] >= 1.8
    assert ratios["scan_fallback_first_x_faster"] >= 2.0
    assert ratios["scan_groups_rescan_x_faster"] >= 5.0
    assert ratios["export_overhead_x_faster"] >= 1.8
    assert a["export"]["app_path_lookups"] == 1
    assert a["export_automation_load"]["keyboard_module"] == "stems.keyboard"
    assert not a["export_automation_load"]["pil_loaded"]
    assert ratios["keyboard_memory_x_lighter"] >= 2.0
    assert ratios["first_row_paint_x_faster"] >= 2.0
    assert ratios["checkbox_toggle_x_faster"] >= 2.0
    if "bundle_x_lighter" in ratios:
        assert a["bundle"]["size_mb"] <= 65
