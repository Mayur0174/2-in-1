; Inno Setup script for DualAudio (per-user install, no admin rights needed)
#define AppName "DualAudio"
#define AppVersion "1.0.0"
#define AppExe "DualAudio.exe"

[Setup]
AppId={{6B0D8B9E-3F52-4C55-9B7B-2D1A6E0C4F11}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=DualAudio
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=DualAudio-Setup
SetupIconFile=..\assets\dualaudio.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
AppMutex=DualAudioSingleInstance
CloseApplications=yes

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "startup"; Description: "Start DualAudio when I sign in to Windows"; GroupDescription: "Startup:"; Flags: unchecked

[Files]
Source: "..\dist\DualAudio.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\dist\DualAudio-CLI-Test.exe"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion isreadme

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autoprograms}\DualAudio loopback test (CLI)"; Filename: "{app}\DualAudio-CLI-Test.exe"; Check: FileExists(ExpandConstant('{app}\DualAudio-CLI-Test.exe'))
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon
Name: "{userstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: startup

[Run]
Filename: "{app}\{#AppExe}"; Description: "Launch DualAudio"; Flags: nowait postinstall skipifsilent
