; Inno Setup script for the Windows installer. Build the PyInstaller folder first (dist\libmn), then:
;   iscc /DAppVersion=0.1.0 packaging\windows\libmn.iss
; Installs per user (no admin prompt) into %LOCALAPPDATA%\Programs\libmn.

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif

[Setup]
AppId={{69D512C7-DA5A-4372-8C42-3A8E49A5C3B8}
AppName=flacmn library
AppVersion={#AppVersion}
AppPublisher=spcmn
DefaultDirName={localappdata}\Programs\libmn
DefaultGroupName=flacmn library
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=..\..\dist
OutputBaseFilename=libmn-{#AppVersion}-windows-x64-setup
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
UninstallDisplayIcon={app}\libmn.exe
#ifexist "..\icons\libmn.ico"
SetupIconFile=..\icons\libmn.ico
#endif

[Files]
Source: "..\..\dist\libmn\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\flacmn library"; Filename: "{app}\libmn.exe"
Name: "{userdesktop}\flacmn library"; Filename: "{app}\libmn.exe"; Tasks: desktopicon

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Run]
Filename: "{app}\libmn.exe"; Description: "Start flacmn library"; Flags: nowait postinstall skipifsilent

[Code]
// The window is drawn by Microsoft Edge WebView2. Windows 11 always has it; on Windows 10 it may be missing.
function WebView2Installed(): Boolean;
var v: String;
begin
  Result := RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', v) and (v <> '') and (v <> '0.0.0.0');
  if not Result then
    Result := RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', v) and (v <> '') and (v <> '0.0.0.0');
end;

procedure CurStepChanged(CurStep: TSetupStep);
var code: Integer;
begin
  if (CurStep = ssPostInstall) and not WebView2Installed() then
    if MsgBox('flacmn library needs the Microsoft Edge WebView2 Runtime, which is not installed. Open the download page now?',
              mbConfirmation, MB_YESNO) = IDYES then
      ShellExec('open', 'https://developer.microsoft.com/microsoft-edge/webview2/', '', '', SW_SHOWNORMAL, ewNoWait, code);
end;
