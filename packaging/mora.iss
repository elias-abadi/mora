; Inno Setup script for the mora installer. Built by packaging/build.ps1.
#ifndef MyAppVersion
  #define MyAppVersion "1.0.0"
#endif

[Setup]
AppId={{AEDECB19-824B-48FC-868A-0BAC41F7E23D}
AppName=mora
AppVersion={#MyAppVersion}
AppPublisher=Elias Abadi
AppPublisherURL=https://github.com/elias-abadi/mora
AppSupportURL=https://github.com/elias-abadi/mora/issues
DefaultDirName={localappdata}\Programs\mora
DefaultGroupName=mora
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\release-output
OutputBaseFilename=mora-setup-{#MyAppVersion}
SetupIconFile=..\assets\mora.ico
UninstallDisplayIcon={app}\mora.exe
LicenseFile=..\LICENSE
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no
AppMutex=Local\mora.SingleInstance
MinVersion=10.0

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "german"; MessagesFile: "compiler:Languages\German.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "..\dist\mora\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; Opening the shortcut shows mora's app window: a fresh start opens it, and
; when mora already runs in the tray the second start asks that instance to
; show it (mora/win/app_lifecycle.py). The AppUserModelID matches
; mora/ui/win11.APP_ID so the window's taskbar button belongs to this entry.
Name: "{autoprograms}\mora"; Filename: "{app}\mora.exe"; Comment: "Autocorrect and autofill for Windows"; AppUserModelID: "EliasAbadi.mora"
Name: "{autodesktop}\mora"; Filename: "{app}\mora.exe"; Tasks: desktopicon; AppUserModelID: "EliasAbadi.mora"

[Run]
Filename: "{app}\mora.exe"; Description: "{cm:LaunchProgram,mora}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\mora.exe"; Parameters: "--uninstall"; Flags: runhidden waituntilterminated skipifdoesntexist; RunOnceId: "StopMora"

; Personal data in %LOCALAPPDATA%\mora (learned words, snippets, settings and
; the encrypted API key) is intentionally kept on uninstall so that an update
; or reinstall does not lose it. Delete that folder to remove everything.
