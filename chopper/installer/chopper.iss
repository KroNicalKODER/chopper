; Per-user installer, no admin. Built by build.py, which passes Version and App (the folder to pack).
[Setup]
AppId={{6E0B5B0E-6E0C-4C57-9E0B-3B1B7C2D9A41}
AppName=Chopper
AppVersion={#Version}
DefaultDirName={localappdata}\Programs\Chopper
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputBaseFilename=ChopperSetup-{#Version}
SetupIconFile={#App}\chopper.ico
UninstallDisplayIcon={app}\chopper.ico
WizardStyle=modern
Compression=lzma2/fast
SolidCompression=yes
CloseApplications=no

[Messages]
FinishedLabel=Chopper is installed. Its first start downloads about 400 MB once (the model that hides personal data from the agent).

[InstallDelete]
Type: filesandordirs; Name: "{app}\chopper-runtime"

[Files]
Source: "{#App}\*"; DestDir: "{app}"; Flags: recursesubdirs ignoreversion
Source: "..\..\LICENSE"; DestDir: "{app}"
Source: "..\..\NOTICE"; DestDir: "{app}"

[Dirs]
Name: "{app}\chopper-models"

[Icons]
Name: "{userprograms}\Chopper"; Filename: "{app}\chopper-runtime\pythonw.exe"; Parameters: "-m chopper"; IconFilename: "{app}\chopper.ico"

[Run]
Filename: "{app}\chopper-runtime\pythonw.exe"; Parameters: "-m chopper"; Description: "Open Chopper"; Flags: postinstall nowait skipifsilent

[UninstallRun]
Filename: "{app}\chopper-runtime\python.exe"; Parameters: "-m chopper --quit"; Flags: runhidden; RunOnceId: "Quit"

[UninstallDelete]
Type: files; Name: "{app}\first_run.lock"
Type: filesandordirs; Name: "{app}\chopper-runtime"
Type: filesandordirs; Name: "{app}\chopper-models"

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var Code: Integer;
begin
  { an update: the running Chopper holds the files about to be replaced }
  if FileExists(ExpandConstant('{app}\chopper-runtime\python.exe')) then
    Exec(ExpandConstant('{app}\chopper-runtime\python.exe'), '-m chopper --quit', '', SW_HIDE, ewWaitUntilTerminated, Code);
  Result := '';
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
var Data: String; Remove: Boolean;
begin
  Data := ExpandConstant('{localappdata}\Chopper');
  if (Step <> usPostUninstall) or not DirExists(Data) then Exit;
  { /DELETEDATA=1 answers for a silent uninstall; without it a silent uninstall keeps the data }
  if UninstallSilent then
    Remove := ExpandConstant('{param:DELETEDATA|0}') = '1'
  else
    Remove := MsgBox('Also delete your Chopper data (Chops, vault, resumes, browser logins, logs)?' + #13#10 + Data + #13#10#13#10 +
      'This cannot be undone. No keeps it for a later install.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
  if Remove then DelTree(Data, True, True, True);
end;
