; Project: FBW Recorder
; Repository: https://github.com/klusik/fbw_recorder
; File: packaging/installer.iss
; Module Type: Windows installer
; Purpose: Install and upgrade the x64 onedir recorder per user.
; Responsibilities: Manage application files and the Start menu shortcut.
; Author: Rudolf Klusal
; License: GPL-3.0-only
; Onedir packaging adapted from PHP Gallery winapp/installer.iss.
; Copyright (c) 2026 Rudolf Klusal. Upstream MIT notice in licenses/.

#ifndef AppVersion
  #error AppVersion must be supplied by the release build.
#endif
#ifndef AppBundle
  #error AppBundle must point to a complete onedir build.
#endif

[Setup]
AppId={{EDA64DAE-C573-479E-92B6-2E867E1E5CB7}
AppName=FBW Recorder
AppVersion={#AppVersion}
SetupArchitecture=x64
AppPublisher=Rudolf Klusal
AppPublisherURL=https://github.com/klusik/fbw_recorder
DefaultDirName={localappdata}\Programs\FBW Recorder
DefaultGroupName=FBW Recorder
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
OutputBaseFilename=FBWRecorder-{#AppVersion}-Setup
UninstallDisplayIcon={app}\FBWRecorder.exe
VersionInfoVersion={#AppVersion}
VersionInfoDescription=FBW Recorder Windows Installer

[Files]
Source: "{#AppBundle}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\FBW Recorder"; Filename: "{app}\FBWRecorder.exe"

[Run]
Filename: "{app}\FBWRecorder.exe"; Description: "Open FBW Recorder"; Flags: nowait postinstall skipifsilent
