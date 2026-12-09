# AGENTS.md

## Commands
- Install runtime deps with `python3 -m pip install -r requirements.txt`.
- Install editable dev deps with `python3 -m pip install -e ".[dev]"`.
- Run the UI directly with `python3 run_ui.py`.
- Run all tests with `python3 -m pytest`.
- Run a focused test file with `python3 -m pytest tests/test_export.py`.
- Run a single test with `python3 -m pytest tests/test_export.py -k retries`.
- Build the macOS app bundle with `./build_app.sh`; this runs `PyInstaller` against `Stems.spec` and produces `dist/Stems.app`.

## Architecture
- This is a single Python package repo, not a monorepo. Core code lives under `stems/`; tests live under `tests/`.
- GUI entrypoint is `run_ui.py`, which calls `stems.ui.app:main`; packaged app builds from that same file via `Stems.spec`.
- CLI entrypoint is `stems.cli:main` (`c4milo-stems` in `pyproject.toml`).
- The main UI is `stems/ui/main_window.py`; scanning and export run in `QThread` workers from `stems/ui/worker.py`.
- Scan flow is `AppState.scan_current_set()` -> Ableton OSC track query -> bus detection -> project lookup.
- Export flow is `execute_export_job()` in `stems/export.py`; it runs preflight checks, solos tracks one at a time, then automates Ableton's export/save dialogs.

## Repo-Specific Behavior
- Stem detection is intentionally name-based: `stems/detection.py` only treats ALL-CAPS bus names as stems and excludes `PRINT`, `MIXBUS`, `REF`, and `MASTER`.
- Project detection is macOS-specific: `stems/project.py` reads Ableton's front window title via `osascript`, tries `mdfind` for `<song>.als`, then falls back to `find` under common user folders.
- Export automation is also macOS-specific: `stems/export.py` and `stems/automation.py` depend on `osascript`, `open`, and `stems/keyboard.py` (native CoreGraphics keystrokes via `ctypes`, replacing `pyautogui`) controlling Ableton's UI. `ExportAutomation(pyautogui_module=...)` still accepts any object with `FAILSAFE`, `PAUSE`, `hotkey()`, `press()` for tests.
- `Stems.spec` bundles only QtCore/QtGui/QtWidgets/QtDBus/QtSvg and the cocoa, macstyle and SVG plugins. If you start using another Qt module or image format, add it to `KEEP_QT`/`KEEP_PY_MODULES`/`KEEP_QT_PLUGINS` there.
- Preflight requires all of the following to work: Ableton Live running, AbletonOSC reachable, the project saved on disk, and macOS Accessibility permission for UI scripting.
- User preferences are persisted at `~/.stems_ableton/preferences.json`.
- "Launch at login" writes `~/Library/LaunchAgents/com.c4milo.stems.plist`.

## Verification Notes
- There is no repo-configured lint, formatter, or typecheck command. The only verified automated check in repo config is `pytest`.
- The current test suite has no E2E coverage. Remaining checks focus on isolated failure paths and contracts that are hard for E2E to cover reliably, using fakes for Ableton/GUI integrations.
- Packaged-app smoke check (no window shown, no prompts): `STEMS_SMOKE_TEST=1 dist/Stems.app/Contents/MacOS/stems-bin` prints one `STEMS_SMOKE {...}` JSON line.
- Speed/weight benchmark: `python3 -m tests.perf_harness`; `tests/test_performance_e2e.py` compares against `tests/artifacts/performance_baseline.json` and writes `tests/artifacts/performance.json`.
- `build/` and `dist/` are generated PyInstaller outputs. Do not hand-edit them; change sources or `Stems.spec` and rebuild instead.

## Testing Rules
- Never write unit tests after you write code.
- Highly prefer E2E tests as the sole testing mechanism. Use them to verify complex features work. At the end of E2E tests, produce a verifiable and repeatable artifact.
- If you must test a system in isolation, first write down all the ways it could fail, then write the code.
