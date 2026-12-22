; Workbench for Windows: per-user installer (Inno Setup 6).
; Built by build.ps1, which stages everything first:
;   stage\app\Workbench.exe (+ WebView2 DLLs, runtimes\)   the shell
;   stage\app\bin\uv.exe                                    pinned uv
;   stage\app\tools\<id>\...                                the tools (no tests/dev files)
;   stage\opens.iss                                         Open With entries from the tools' "opens"
; and runs: iscc /DAppVersion=1.2.3 /DStageDir=...\stage /DRepoDir=... /O...\Output installer.iss

#ifndef AppVersion
  #define AppVersion "0.1.0"
#endif
#ifndef StageDir
  #define StageDir AddBackslash(SourcePath) + "stage"
#endif
#ifndef RepoDir
  #define RepoDir AddBackslash(SourcePath) + "..\.."
#endif
#define AppExe "Workbench.exe"
#define AppUserModelID "io.github.huuben5334.workbench"

[Setup]
AppId={{6B0E3C1A-7F4D-4E8B-9C2A-5D1F8E3B7A40}
AppName=Workbench
AppVersion={#AppVersion}
AppVerName=Workbench {#AppVersion}
AppPublisher=Workbench
AppPublisherURL=https://github.com/HuuBen5334/UnethicalToolkit
AppSupportURL=https://github.com/HuuBen5334/UnethicalToolkit/issues
VersionInfoVersion={#AppVersion}
; Per user: no admin rights, installs to %LOCALAPPDATA%\Programs\Workbench.
PrivilegesRequired=lowest
DefaultDirName={autopf}\Workbench
DisableProgramGroupPage=yes
DisableDirPage=auto
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputBaseFilename=Workbench-Setup
SetupIconFile=workbench.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName=Workbench
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
; Workbench holds this mutex while it runs: setup and uninstall ask you to quit it first.
AppMutex=Workbench.Instance
CloseApplications=yes
RestartApplications=no
ChangesAssociations=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"
Name: "openwith"; Description: "Add Workbench to ""Open with"" for PDF and media files (your default apps stay the same)"; GroupDescription: "File types:"

[InstallDelete]
; An update replaces each tool completely. The folder can be one the user already had, so
; only Workbench's own tools go: keep a tool listed here and below after removing it.
Type: filesandordirs; Name: "{app}\tools\doc-chat"
Type: filesandordirs; Name: "{app}\tools\image-tools"
Type: filesandordirs; Name: "{app}\tools\media-extractor"
Type: filesandordirs; Name: "{app}\tools\pdf-editor"

[Files]
Source: "{#StageDir}\app\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#RepoDir}\LICENSE"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "{#RepoDir}\THIRD_PARTY.md"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist

[Icons]
Name: "{autoprograms}\Workbench"; Filename: "{app}\{#AppExe}"; AppUserModelID: "{#AppUserModelID}"
Name: "{autodesktop}\Workbench"; Filename: "{app}\{#AppExe}"; AppUserModelID: "{#AppUserModelID}"; Tasks: desktopicon

[Registry]
; "Open with" only (HKCU): a ProgID for Workbench, listed under each extension's
; OpenWithProgids and the app's SupportedTypes. The extensions' defaults are never touched.
Root: HKCU; Subkey: "Software\Classes\Workbench.File"; ValueType: string; ValueName: ""; ValueData: "Workbench"; Flags: uninsdeletekey; Tasks: openwith
Root: HKCU; Subkey: "Software\Classes\Workbench.File"; ValueType: string; ValueName: "FriendlyTypeName"; ValueData: "Workbench"; Tasks: openwith
Root: HKCU; Subkey: "Software\Classes\Workbench.File\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"",0"; Tasks: openwith
Root: HKCU; Subkey: "Software\Classes\Workbench.File\shell\open"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "Workbench"; Tasks: openwith
Root: HKCU; Subkey: "Software\Classes\Workbench.File\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: openwith
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExe}"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "Workbench"; Flags: uninsdeletekey; Tasks: openwith
Root: HKCU; Subkey: "Software\Classes\Applications\{#AppExe}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#AppExe}"" ""%1"""; Tasks: openwith
#ifexist StageDir + "\opens.iss"
  #include StageDir + "\opens.iss"
#endif

[Run]
Filename: "{app}\{#AppExe}"; Description: "Start Workbench"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Rebuildable things go; your tools' data (DATA\data), logs and settings stay.
Type: filesandordirs; Name: "{localappdata}\Workbench\envs"
Type: filesandordirs; Name: "{localappdata}\Workbench\python"
Type: filesandordirs; Name: "{localappdata}\Workbench\cache"
Type: filesandordirs; Name: "{localappdata}\Workbench\webview2"
Type: filesandordirs; Name: "{app}\tools\doc-chat"
Type: filesandordirs; Name: "{app}\tools\image-tools"
Type: filesandordirs; Name: "{app}\tools\media-extractor"
Type: filesandordirs; Name: "{app}\tools\pdf-editor"
Type: dirifempty; Name: "{app}\tools"

[Code]
const
  WebView2Key = 'Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2Url = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';

function HasVersion(Root: Integer; Key: String): Boolean;
var
  V: String;
begin
  Result := RegQueryStringValue(Root, Key, 'pv', V) and (V <> '') and (V <> '0.0.0.0');
end;

function WebView2Installed: Boolean;
begin
  Result := HasVersion(HKLM, 'SOFTWARE\WOW6432Node\' + WebView2Key) or
            HasVersion(HKLM, 'SOFTWARE\' + WebView2Key) or
            HasVersion(HKCU, 'Software\' + WebView2Key);
end;

function InitializeSetup: Boolean;
var
  Code: Integer;
begin
  Result := True;
  if not WebView2Installed and not WizardSilent then
  begin
    if MsgBox('Workbench needs the Microsoft Edge WebView2 Runtime, which is not installed on this PC ' +
              '(Windows 11 and up-to-date Windows 10 have it).' + #13#10#13#10 +
              'Open Microsoft''s download page now? Setup will continue; install the runtime before starting Workbench.',
              mbConfirmation, MB_YESNO) = IDYES then
      ShellExec('open', WebView2Url, '', '', SW_SHOWNORMAL, ewNoWait, Code);
  end;
end;
