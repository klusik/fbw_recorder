# Code map

| Path | Ownership |
| --- | --- |
| `src/fbw_recorder/__main__.py` | Python and frozen process entry points |
| `src/fbw_recorder/application/` | Native app composition, global Windows hotkey and tray |
| `src/fbw_recorder/controllers/` | Qt background dispatch and incident workflow |
| `src/fbw_recorder/views/` and `presentation/` | Windows desktop pages, table models and charts |
| `src/fbw_recorder/models/records.py` | Collector states and typed data exchanged between layers |
| `src/fbw_recorder/infrastructure/settings.py` | Per-user configuration and platform paths |
| `src/fbw_recorder/collectors/` | SimConnect, process, FBW, FDR, Windows and loopback diagnostics |
| `src/fbw_recorder/repositories/storage.py` | SQLite storage, incident windows and snapshot reads |
| `src/fbw_recorder/services/` | Worker and client IPC, archive export and redaction |
| `src/fbw_recorder/analysis/fdr/` | Version detection, converter selection and analysis |
| `scripts/audit.py` | Central verification registry |
| `scripts/source_contracts.py` | Mandatory authoring and boundary checks |
| `packaging/` and `scripts/build_windows.py` | Native build, installation and upgrade checks |
| `.github/workflows/` and `.github/scripts/control.py` | Hosted BASIC, evidence and maintainer controls |

Start with the owner of the input or state transition. Add regression evidence
under the matching suite and update the documentation in the same commit.
See [testing](TESTING.md) and [repository rules](AGENTS.md).
