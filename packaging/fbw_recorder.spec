# Project: FBW Recorder
# Repository: https://github.com/klusik/fbw_recorder
# File: packaging/fbw_recorder.spec
# Module Type: PyInstaller configuration
# Purpose: Freeze the desktop and independent worker into one onedir payload.
# Responsibilities: Include Qt platform hooks, diagnostic registries and notices.
# Author: Rudolf Klusal
# License: GPL-3.0-only
# Onedir layout adapted from PHP Gallery winapp/uploader.spec.
# Copyright (c) 2026 Rudolf Klusal. Upstream MIT notice in licenses/.

import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files

root = Path(SPECPATH).parent
simconnect_dll = root / "runtime/simconnect/SimConnect.dll"
configuration = Analysis(
    [str(root / "src/fbw_recorder/__main__.py")],
    pathex=[str(root / "src")],
    datas=collect_data_files("fbw_recorder", includes=["resources/**"]) + [
        (str(root / "LICENSE"), "."),
        (str(root / "THIRD_PARTY_NOTICES.md"), "."),
        (str(root / "licenses"), "licenses"),
    ],
    binaries=[(str(simconnect_dll), "runtime/simconnect")] if sys.platform == "win32" else [],
    hiddenimports=[],
    excludes=["tkinter", "PyQt5", "PyQt6", "PySide6.QtWebEngineWidgets"],
    noarchive=False,
)
bytecode = PYZ(configuration.pure)
launcher = EXE(
    bytecode,
    configuration.scripts,
    [],
    exclude_binaries=True,
    name="FBWRecorder",
    debug=False,
    strip=False,
    upx=False,
    console=False,
)
bundle = COLLECT(
    launcher,
    configuration.binaries,
    configuration.datas,
    strip=False,
    upx=False,
    name="FBWRecorder",
)
