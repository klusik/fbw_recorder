# FBW Recorder architecture

The desktop and recorder run as different processes for the same user. The
desktop starts or attaches to the recorder for the selected profile. Closing
the window can keep the live recorder visible in the tray. Explicit Stop asks
the worker to finish its current writes and close the recording. The same
profile lets a restarted desktop reconnect to a worker left by a crash.

## MVC boundaries

| Owner | Responsibility |
| --- | --- |
| View and presentation | Qt Widgets, user actions, bounded display models and charts |
| Controller | Navigation and asynchronous dispatch of user intent |
| Services | Recorder lifecycle, local commands, redaction and support archive orchestration |
| Models and repository | Typed observations, sessions, incidents, SQLite transactions and snapshot reads |
| Collectors | Independently owned read-only sources and factual source health |
| Analysis | FDR format conversion and column-aware calculations |
| Composition | Desktop and worker entry points, dependency injection and user preferences |

The GUI event loop owns widgets and model changes. Qt jobs own blocking IPC,
preferences, FDR processing and archive I/O. The recorder owns SQLite writes
and dispatches one polling owner per collector. Its loopback IPC accepts a
profile-local token and explicit bounded commands. It has no remote listener
or access to general command execution. A collector exception degrades the
affected source while other sources keep reporting.

## Time and durable intent

UTC locates events across sources. The monotonic clock orders local observations
through simulator pauses. Simulator time is useful for comparing airborne states
and can jump. Each event also carries session identity, source ordering, quality
and a versioned payload. Observed states, derived timing and replay facts stay
identifiable in the timeline and exported evidence.

A user marker applies to a single session. It protects the pre-incident window
immediately and admits post-incident data as it arrives. Archive assembly
streams a read transaction into a private temporary file, validates it and
replaces the requested path after completion. Inspecting an archive uses local
validation and bounded reads. See [storage format](docs/STORAGE_FORMAT.md)
and [privacy](docs/PRIVACY.md).

## Toolchain

The supported source and packaged runtime is standard CPython 3.14 x64.
`.python-version` pins 3.14.10 in hosted BASIC, Windows FULL and package builds.
Python dependencies resolve from `uv.lock`. Qt uses PySide6 Essentials and
the native Windows platform plugin. Live charts use Qt painting and bounded
series. The supported user interface is a native Windows desktop app.

Windows packages use PyInstaller onedir and Inno Setup 7.1.1 x64. The x64
installer and portable ZIP use one frozen directory. Build provenance binds
each tested executable, compiler, setup stub and notice to an exact Git tree.
See [release](RELEASE.md).
