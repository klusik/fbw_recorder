# FBW Recorder user guide

FBW Recorder runs locally and records diagnostic observations from enabled
sources. It does not send telemetry automatically. The Overview page reports
whether events are being received, which sources are available, the active
flight identity, and local storage use.

## Start and stop

Choose **Start / reconnect** to launch the recorder worker or reconnect to it.
The application never starts a worker just because the window opened. Choose
**Stop recorder** or **Exit** to request a normal stop. Closing the window hides
it in the system tray when a tray is available; use the tray menu to reopen or
exit. On Windows, Ctrl+Shift+F9 marks an incident globally.

## Incidents

Choose **Mark incident** when an issue occurs. The recorder keeps the incident
attached to the current session while collecting the configured pre and post
windows. The Incidents page lets you select an incident, update its short
description or reference, and export it after the flight has ended.

## Review and export

Before writing a support ZIP, review the category summary in the export dialog.
Raw FDR files are excluded unless **Include original raw FDR files** is selected.
Original logs and raw FDR may contain personal information and are not
guaranteed anonymous. The application does not send the archive anywhere.

## Timeline and flight data

Timeline presents recent events with source and severity filters. Flight Data
shows recorded simulator and system observations. Pages update from bounded
worker requests while the recorder continues in the background.

## Offline FDR analysis and archives

Open a CSV for immediate offline analysis. An FDR file uses the converter
configured in Settings and remains on the local computer. Open a support ZIP to
validate it for offline analysis without extracting files into shared paths.

## Settings

Settings controls enabled collectors, local disk budget, pre and post incident
windows, and the incident shortcut. Source changes take effect after the
recorder is restarted. Recordings, settings and incident history live in the
recorder profile, and the simulator installation remains read-only.

Both Windows distributions include SimConnect and load it automatically.
The SimConnect path override is available for diagnostics. Source status
shows when SimConnect is unavailable and the other collectors can continue
recording.
