# Third-party notices

FBW Recorder is licensed under GPL-3.0-only. See LICENSE. The installer bundles
the notices and license texts discoverable in the installed wheels. The
unmodified third-party software retains its own terms.

| Component | Origin and terms |
| --- | --- |
| PHP Gallery authoring, CI, packaging and SimConnect transport | Copyright (c) 2026 Rudolf Klusal. MIT text in licenses/PHP-Gallery-MIT.txt. The adapted paths are listed in docs/REFERENCE_PROVENANCE.md. |
| FlyByWire FDR Analysis | FlyByWire Simulations contributors. GPLv3 at commit ba28508a221c05f535ef05a92e5e7f5658d00d0d. Recorder calculations cite the original scripts. |
| FlyByWire converter | FlyByWire Simulations contributors. GPLv3 at Aircraft commit 9cc12dd9035b112a2acc45e98ef76643b1ce1079. The source-built executable has its own corresponding source attachment, including the original license, headers, converter code and Cargo.lock. Historical executable downloads are external user-supplied tools. |
| PySide6 Essentials, shiboken6 and Qt | The Qt Company and contributors. Qt for Python is available under LGPL-3.0-only, GPL-2.0-only or GPL-3.0-only. See the included notices and the exact Qt and Qt for Python sources. The onedir build keeps the dynamic libraries replaceable. |
| psutil | Giampaolo Rodola' and contributors. BSD 3-Clause. |
| CPython | Python Software Foundation and contributors. PSF License Version 2 and bundled notices. |
| PyInstaller | PyInstaller Development Team and contributors. GPLv2 or later with the bootloader distribution exception. |
| Inno Setup | Jordan Russell, Martijn Laan and contributors. Inno Setup license applies to the installer technology. |
| Microsoft SimConnect | Microsoft. The Windows distributions bundle the unmodified MSFS 2024 SDK Core 1.7.3 DLL from the pinned PHP Gallery reference under the Microsoft SDK terms. Provenance is recorded in docs/REFERENCE_PROVENANCE.md. |
| SimBridge and Aircraft package files | FlyByWire Simulations contributors. Read-only sources for discovery and diagnostics. |

For the frozen toolchain's versions, see BUILD.json. The application source
is the archive of the exact source SHA recorded in that manifest. The tagged
merge has the same source tree. The converter source accompanies a build that
includes the converter.

- [FBW Recorder source](https://github.com/klusik/fbw_recorder)
- [FlyByWire FDR Analysis source](https://github.com/flybywiresim/fdr-analysis/tree/ba28508a221c05f535ef05a92e5e7f5658d00d0d)
- [FlyByWire converter source](https://github.com/flybywiresim/aircraft/tree/9cc12dd9035b112a2acc45e98ef76643b1ce1079/tools/fdr2csv)
- [Qt 6.10.3 source](https://download.qt.io/official_releases/qt/6.10/6.10.3/single/)
- [Qt for Python 6.10.3 source](https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.10.3)
- [CPython 3.14.10 source](https://www.python.org/downloads/release/python-31410/)
- [Inno Setup 7.1.1 source and license](https://github.com/jrsoftware/issrc/tree/is-7_1_1)
- [MSFS 2024 SDK terms](https://docs.flightsimulator.com/msfs2024/retail/introduction/sdk-eula/)
