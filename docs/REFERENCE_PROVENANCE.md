# Reference provenance

Authoring and audit conventions were adapted from PHP Gallery `develop` at
`1888993de210d998c9ce11a31b3b2f2064b4df78`. The FBW Recorder contract and source
requirements are from the supplied implementation specification, sections
3–4, 19, 21, and 23.

The Python audit uses Python's standard-library AST and is a purpose-built
implementation of the relevant declaration, header, import, and numeric-policy
checks. It does not import or copy PHP Gallery application code.

The CI and release workflow structure in `.github/workflows/` and the trusted
control pattern in `.github/scripts/control.py` adapt the reference repository's
CI-first, evidence-bound release conventions. The Windows onedir build in
`scripts/build_windows.py`, `packaging/fbw_recorder.spec`, and
`packaging/installer.iss` adapts the relevant build and installer conventions
from PHP Gallery `winapp/build_installer.py`, `winapp/uploader.spec`, and
`winapp/installer.iss`. These adaptations were authored for FBW Recorder and
are not runtime dependencies on the reference project. In particular,
`release-qualification.yml` calls the reusable `windows-package.yml` workflow
for the frozen source SHA, and `install-inno.ps1` verifies the digest of the
upstream Inno Setup 7.1.1 x64 installer before provisioning the compiler. Their
PHP Gallery reference commit is `1888993de210d998c9ce11a31b3b2f2064b4df78`.

The original MIT terms for those adaptations are preserved in
`licenses/PHP-Gallery-MIT.txt`, and affected file headers retain that
attribution. Third-party converter and application provenance is recorded in
`THIRD_PARTY_NOTICES.md`; any adapted upstream vendor source must retain its
original copyright and license in the source itself.

## SimConnect transport

The current PHP Gallery `develop` head was verified again before the runtime
update. The following references are fixed to
[1888993de210d998c9ce11a31b3b2f2064b4df78](https://github.com/klusik/PHP_gallery/tree/1888993de210d998c9ce11a31b3b2f2064b4df78/winapp).

| PHP Gallery reference | Adaptation in FBW Recorder |
| --- | --- |
| `winapp/uploader/simconnect_location.py` | Native ctypes declarations, loading, read-only request handling, OPEN identity and packet validation. |
| `winapp/uploader/simconnect_flight.py` | Continuous recording lifecycle, connection ownership and recovery patterns. |
| `winapp/uploader/simconnect_time.py` | Shared ABI and HRESULT references. Simulator clock writes are outside the recorder transport. |
| `winapp/uploader.spec` and `winapp/installer.iss` | Application-relative `runtime/simconnect` layout and onedir installation. |
| `winapp/tests/test_simconnect.py`, `winapp/tests/test_simconnect_flight.py`, `winapp/tests/test_simconnect_time.py` | Native packet, lifecycle and failure-case regression references. |

FBW Recorder runs independently of PHP Gallery and preserves its MIT notice
and attribution on the adapted source.

## SimConnect binary and redistribution

The PHP Gallery `winapp/SimConnect.dll` reference matches the Microsoft Flight
Simulator 2024 SDK Core 1.7.3 installer byte for byte. The SDK installer MSI
lists the native `SimConnect SDK/lib/SimConnect.dll` as file sequence 508 in
`cab5.cab`, where the member is `filtEQeYbpLedi0MhYth1bxHyr8SqE`. The DLL is
84,480 bytes and its PE header reports AMD64 and PE32+. Its resource table has
no Windows file-version resource. Report SDK Core 1.7.3 as the package origin
and leave the file version unset. The verified SHA-256 is
`b10de7adf4c62e5f66c89dd6d01b64091bbbcec83411cfe191d6b85fbee61d15`.
The upstream file is checked in at `runtime/simconnect/SimConnect.dll`.
Windows builds verify its digest and PE architecture in the checkout, then
package that same file into the installer and portable ZIP. Native
qualification checks the actual DLL loaded from each finished package.
[PHP Gallery binary](https://github.com/klusik/PHP_gallery/blob/1888993de210d998c9ce11a31b3b2f2064b4df78/winapp/SimConnect.dll)
· [Microsoft SDK archive](https://sdk.flightsimulator.com/msfs2024/files/installers/1.7.3/MSFS2024_SDK_Core_Installer_1.7.3.zip)

Microsoft SDK terms apply to the DLL. Section 2(e) addresses distribution of
distributable code. The PHP Gallery MIT notice applies to the adapted PHP
Gallery source. Review the applicable Microsoft distribution terms as part of
maintainer release approval.
[Microsoft SDK EULA](https://docs.flightsimulator.com/msfs2024/retail/introduction/sdk-eula/)
· [SDK reference](https://docs.flightsimulator.com/msfs2024/retail/programming-apis/simconnect/simconnect-sdk/)
