from __future__ import annotations

import os
import sys
from pathlib import Path


def _smoke_test(app) -> int:
    """Packaged-app self check (STEMS_SMOKE_TEST=1): build the real window,
    report what Qt loaded, exit. No window is shown, nothing is activated and
    no permission prompt appears."""
    import json

    from PySide6.QtCore import QSize
    from PySide6.QtGui import QIcon, QImageReader

    from .main_window import MainWindow, _resource_path
    from .theme import _CHECK_PATH, _CHEVRON_PATH

    window = MainWindow()
    report = {
        "platform": app.platformName(),
        "style": app.style().name(),
        "image_formats": sorted(bytes(f).decode() for f in QImageReader.supportedImageFormats()),
        "svg_check_icon_ok": not QIcon(_CHECK_PATH).pixmap(QSize(16, 16)).isNull(),
        "svg_chevron_icon_ok": not QIcon(_CHEVRON_PATH).pixmap(QSize(16, 16)).isNull(),
        "app_icon_ok": not QIcon(str(_resource_path("assets", "logo", "stems-tower.png"))).pixmap(QSize(32, 32)).isNull(),
        "export_keyboard": type(__import__("stems.export", fromlist=["ExportAutomation"]).ExportAutomation().pyautogui).__module__,
        "heavy_modules_loaded": [m for m in ("pyautogui", "PIL", "numpy", "tkinter", "objc") if m in sys.modules],
        "main_window": type(window).__name__,
        "track_list": type(window.track_list).__name__,
    }
    # Native keyboard bindings load and build an event (never posted).
    from ..keyboard import KEY_CODES, CoreGraphicsBackend

    backend = CoreGraphicsBackend()
    event = backend.create_key_event(KEY_CODES["r"], True)
    report["keyboard_backend_ok"] = backend.event_key_code(event) == KEY_CODES["r"]
    backend.release(event)
    # Stdlib pieces that lost their OpenSSL backend still work.
    import hashlib
    import tempfile

    report["stdlib_ok"] = bool(hashlib.sha256(b"stems").hexdigest()) and bool(tempfile.gettempdir())
    # Lazily imported pieces must still be in the bundle.
    import plistlib  # noqa: F401  (launch-at-login writer)

    from ..models import ExportJob, StemTrack
    from .main_window import ExportConfirmDialog
    from .preferences_dialog import PreferencesDialog

    prefs_dialog = PreferencesDialog(window.preferences, window)
    job = ExportJob(song_name="Smoke", project_folder=Path("/tmp"), stems_dir=Path("/tmp/Stems"),
                    tracks=[StemTrack(index=0, name="DRUMS")])
    confirm = ExportConfirmDialog(job, range_headline="Bars 1 to 8", range_detail="8 bars",
                                  conflict_count=0, replace_mode="replace", parent=window)
    report["dialogs_ok"] = bool(prefs_dialog.windowTitle() is not None and confirm is not None)
    prefs_dialog.deleteLater()
    confirm.deleteLater()
    window.gateway.stop_listener()
    print("STEMS_SMOKE " + json.dumps(report, sort_keys=True), flush=True)
    return 0


def main() -> int:
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        raise SystemExit("PySide6 is not installed. Run: pip install PySide6") from exc

    app = QApplication.instance() or QApplication(sys.argv)
    if os.environ.get("STEMS_SMOKE_TEST") == "1":
        return _smoke_test(app)

    from .main_window import MainWindow
    from ..permissions import request_accessibility_prompt

    request_accessibility_prompt()
    window = MainWindow()
    window.show()
    window.raise_()
    window.activateWindow()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
