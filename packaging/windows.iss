; Inno Setup script for the Windows installer. Built by .github/workflows/release.yml:
;   iscc /DAppVersion=0.2.0 /DSourceDir=dist\dropdock packaging\windows.iss
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\dropdock"
#endif

[Setup]
AppId={{8E0B2C2A-6C1D-4E7B-9C1E-D40DD0C4A001}
AppName=dropdock
AppVersion={#AppVersion}
AppPublisher=GustafMos
AppPublisherURL=https://github.com/GustafMos/dropdock
DefaultDirName={autopf}\dropdock
DefaultGroupName=dropdock
DisableProgramGroupPage=yes
; installs for the current user without admin rights; the dialog lets an admin install for everyone
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
OutputDir=..\release
OutputBaseFilename=dropdock-{#AppVersion}-windows-setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\dropdock.exe

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\dropdock"; Filename: "{app}\dropdock.exe"
Name: "{group}\Uninstall dropdock"; Filename: "{uninstallexe}"
Name: "{autodesktop}\dropdock"; Filename: "{app}\dropdock.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\dropdock.exe"; Description: "Start dropdock"; Flags: nowait postinstall skipifsilent
