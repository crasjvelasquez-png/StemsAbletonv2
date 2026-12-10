# -*- mode: python ; coding: utf-8 -*-

import re
from pathlib import Path


root = Path(SPECPATH)

datas = [
    (str(root / "assets/ui/chevron-down.svg"), "assets/ui"),
    (str(root / "assets/ui/check.svg"), "assets/ui"),
    (str(root / "assets/logo/stems-tower.png"), "assets/logo"),
]
hiddenimports = [
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
]

# Python packages Stems never imports. pyautogui (replaced by
# stems/keyboard.py) used to drag in Pillow, numpy, Tk and pyobjc.
excludes = [
    "pyautogui", "pymsgbox", "pytweening", "pyscreeze", "mouseinfo", "pygetwindow", "pyrect",
    "PIL", "numpy", "tkinter", "_tkinter", "turtle", "idlelib",
    "objc", "Quartz", "AppKit", "Foundation", "CoreFoundation", "rubicon",
    "yaml", "charset_normalizer", "setuptools", "pkg_resources", "distutils",
    "ssl", "_ssl", "_hashlib",  # no network use; hashlib falls back to built-in hashes
    "unittest", "pydoc", "doctest", "xmlrpc", "lib2to3", "sqlite3", "_sqlite3",
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtPdf",
    "PySide6.QtOpenGL", "PySide6.QtVirtualKeyboard", "PySide6.QtDBus", "PySide6.QtSvg",
]

a = Analysis(
    [str(root / "run_ui.py")],
    pathex=[str(root)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# Qt pieces the app actually loads. QtGui links QtDBus, so it stays; QtSvg
# draws the check/chevron SVG icons.
KEEP_QT = {"QtCore", "QtGui", "QtWidgets", "QtDBus", "QtSvg"}
# Python bindings Stems imports (QtDBus/QtSvg are needed only as Qt libraries).
KEEP_PY_MODULES = {"QtCore", "QtGui", "QtWidgets"}
KEEP_QT_PLUGINS = {
    "platforms/libqcocoa.dylib",
    "styles/libqmacstyle.dylib",
    "iconengines/libqsvgicon.dylib",
    "imageformats/libqsvg.dylib",
}


def _keep(dest):
    path = dest.replace("\\", "/")
    if "PySide6/Qt/translations" in path:
        return False  # English-only UI
    if "PySide6/Qt/plugins/" in path:
        return path.split("PySide6/Qt/plugins/", 1)[1] in KEEP_QT_PLUGINS
    match = re.search(r"PySide6/Qt/lib/(Qt\w+)\.framework", path)
    if match:
        return match.group(1) in KEEP_QT
    match = re.search(r"PySide6/(Qt\w+)\.(?:abi3\.so|pyi)$", path)
    if match:
        return match.group(1) in KEEP_PY_MODULES
    return True


a.binaries = [entry for entry in a.binaries if _keep(entry[0])]
a.datas = [entry for entry in a.datas if _keep(entry[0])]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="stems-bin",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="stems-dist",
)

app = BUNDLE(
    coll,
    name="Stems.app",
    icon=str(root / "assets/logo/stems-tower.icns"),
    bundle_identifier="com.c4milo.stems",
    info_plist={
        "CFBundleDisplayName": "Stems",
        "CFBundleName": "Stems",
        "LSUIElement": False,
        "NSAppleEventsUsageDescription": "Stems needs Apple Events access to automate Ableton export dialogs.",
    },
)
