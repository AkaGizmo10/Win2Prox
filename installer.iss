; Instalador Inno Setup para Win2Prox (opcional, tras build.ps1)
#define MyAppName "Win2Prox"
#define MyAppVersion "0.1.0"
#define MyAppExe "Win2Prox.exe"

[Setup]
AppName={#MyAppName}
AppVersion={#MyAppVersion}
DefaultDirName={autopf}\Win2Prox
DefaultGroupName=Win2Prox
OutputBaseFilename=Setup-Win2Prox
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
SolidCompression=yes

[Files]
Source: "dist\{#MyAppExe}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\Win2Prox"; Filename: "{app}\{#MyAppExe}"
Name: "{commondesktop}\Win2Prox"; Filename: "{app}\{#MyAppExe}"
