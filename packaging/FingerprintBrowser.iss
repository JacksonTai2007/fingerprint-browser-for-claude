; 指纹浏览器的安装程序（Inno Setup 7）。由 packaging\build.ps1 编译，不要直接编译：
; 它先把程序文件和最新内核放进 StageDir，再用 /D 传入版本号、目录和内核的 SHA-256，并生成 engine-files.inc。
;
; 约定：
; - 按用户安装，不需要管理员权限：环境数据（profiles、ui-data）就在安装目录里，目录必须是当前用户能写的。
; - 原位升级：只覆盖程序文件；从不碰 profiles、ui-data 和旧内核。以前用 install.ps1 装的目录按桌面快捷方式认出来。
; - 内核已经是同一个（chrome.dll 的 SHA-256 和全部文件大小相同）时不重新安装，正在运行的环境不受影响。
; - 先装内核、后装程序文件：内核最大，最可能失败（磁盘满、文件被占用），而失败时 Inno 只删新加的文件、不恢复被覆盖的，
;   所以内核装完之前不碰程序文件，失败后原来的版本照样能用。安装过程中也不能取消。
; - 换内核时清单 fp-engine.json 先写成“正在安装”，全部文件就位后才换成真的：中途断电或出错时，启动器按“清单不符”拒绝，不会用半个内核。
; - 卸载默认保留环境数据；静默卸载只有带 /DELETEDATA=1 才删除。

#ifndef AppVersion
  #error 请用 packaging\build.ps1 编译
#endif
; 名称和 AppId 只有安装测试会换（build.ps1 -TestIdentity）：测试装的和正式装的互不影响
#ifndef AppName
  #define AppName "指纹浏览器"
#endif
#ifndef AppGuid
  #define AppGuid "6FB5C739-FDD2-451A-B21F-19638008E98B"
#endif
#ifndef SetupSuffix
  #define SetupSuffix ""
#endif
#define AppPublisher "JacksonTai2007"
#define AppUrl "https://github.com/JacksonTai2007/fingerprint-browser-for-claude"
#define AppExe "FingerprintBrowser.exe"
#define RelayExe "FingerprintProxy.exe"
#define EngineId "chromium-privacy-150"

[Setup]
AppId={{{#AppGuid}}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppUrl}
AppSupportURL={#AppUrl}/issues
AppUpdatesURL={#AppUrl}/releases
VersionInfoVersion={#AppVersion}.0
VersionInfoProductTextVersion={#AppVersion}
VersionInfoDescription={#AppName}安装程序
VersionInfoCopyright=Copyright (c) 2026 {#AppPublisher}. MIT License.
SetupArchitecture=x64
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
PrivilegesRequired=lowest
DefaultDirName={code:DefaultDir}
DirExistsWarning=no
DisableWelcomePage=no
DisableDirPage=no
AllowCancelDuringInstall=no
DisableProgramGroupPage=yes
DefaultGroupName={#AppName}
LicenseFile={#StageDir}\license-page.txt
CloseApplications=no
; 按用户安装、不提权，用不着这项防护；开着的话会传给装完后打开的程序，环境目录里有目录联接时浏览器会读不了
RedirectionGuard=no
SetupLogging=yes
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
OutputDir={#OutputDir}
OutputBaseFilename=FingerprintBrowser-{#AppVersion}-x64-Setup{#SetupSuffix}
SetupIconFile=assets\app.ico
WizardStyle=modern dynamic windows11
WizardImageFile=assets\wizard-side-202.png,assets\wizard-side-269.png,assets\wizard-side-336.png,assets\wizard-side-430.png
WizardImageFileDynamicDark=assets\wizard-side-202-dark.png,assets\wizard-side-269-dark.png,assets\wizard-side-336-dark.png,assets\wizard-side-430-dark.png
WizardSmallImageFile=assets\wizard-small-58.png,assets\wizard-small-77.png,assets\wizard-small-97.png,assets\wizard-small-124.png
WizardSmallImageFileDynamicDark=assets\wizard-small-58.png,assets\wizard-small-77.png,assets\wizard-small-97.png,assets\wizard-small-124.png
Compression={#AppCompression}
SolidCompression=yes
; 内核只在需要时安装（Check: NeedEngine），不算进向导显示的空间：按最大的情况加上
ExtraDiskSpaceRequired={#EngineBytes}
LZMAUseSeparateProcess=yes
LZMADictionarySize=131072
LZMANumFastBytes=273
TimeStampsInUTC=yes

[Languages]
Name: "zh"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Messages]
zh.WelcomeLabel1=欢迎使用[name]安装向导
zh.SelectDirDesc=您想将[name]安装在哪里？
zh.SelectDirLabel3=安装程序将把[name]安装到下面的文件夹中。
zh.SelectTasksLabel2=选择安装时要执行的附加任务，然后点击“下一步”。
zh.ReadyLabel1=安装程序准备就绪，现在可以开始安装[name]。
zh.PreparingDesc=安装程序正在准备安装[name]。
zh.InstallingLabel=正在安装[name]，请稍候。
zh.FinishedHeadingLabel=[name]已安装完成
zh.FinishedLabelNoIcons=[name]已经安装到这台电脑。
zh.FinishedLabel=[name]已经安装到这台电脑，可以从开始菜单或桌面快捷方式打开。
zh.ConfirmUninstall=要卸载%1吗？%n%n环境的登录状态和浏览器数据默认保留，卸载后会再问一次是否删除。
zh.UninstallStatusLabel=正在卸载%1，请稍候。
zh.UninstalledAll=%1已经卸载。
zh.UninstalledMost=%1已经卸载。%n%n安装目录里还留着环境数据或旧内核，不需要的话可以手动删除。

[CustomMessages]
zh.DesktopIcon=在桌面创建快捷方式
zh.LaunchApp=打开指纹浏览器

[Tasks]
Name: "desktopicon"; Description: "{cm:DesktopIcon}"

[Files]
; 顺序见文件开头的约定。solidbreak：内核跳过时不用先解压它就能装后面的文件
Source: "{#StageDir}\engine-installing.json"; DestDir: "{app}\{#EngineId}"; DestName: "fp-engine.json"; Flags: ignoreversion; Check: NeedEngine
Source: "{#StageDir}\engine\{#EngineId}\*"; DestDir: "{app}\{#EngineId}"; Excludes: "\fp-engine.json,\chrome.exe"; Flags: ignoreversion recursesubdirs createallsubdirs; Check: NeedEngine
Source: "{#StageDir}\engine\{#EngineId}\chrome.exe"; DestDir: "{app}\{#EngineId}"; Flags: ignoreversion; Check: NeedEngine
; 总是写：清单丢了、坏了时重新安装能修好
Source: "{#StageDir}\engine\{#EngineId}\fp-engine.json"; DestDir: "{app}\{#EngineId}"; Flags: ignoreversion solidbreak
; 有环境开着自己的代理时，转发程序正在运行，不能覆盖：先让开位置（见 MoveRelayAside）
Source: "{#StageDir}\app\{#RelayExe}"; DestDir: "{app}"; Flags: ignoreversion; BeforeInstall: MoveRelayAside
Source: "{#StageDir}\app\*"; DestDir: "{app}"; Excludes: "\{#RelayExe}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Comment: "管理多个相互独立的浏览器环境"; AppUserModelID: "FingerprintBrowser.Manager"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Comment: "管理多个相互独立的浏览器环境"; AppUserModelID: "FingerprintBrowser.Manager"; Tasks: desktopicon

[Run]
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent

[InstallDelete]
; 以前升级时让开位置的旧转发程序（还在用的这次删不掉，下次再删）。这一段在装文件之前执行：原来的版本还要用的东西不能放在这里，见 CurStepChanged
Type: files; Name: "{app}\FingerprintProxy.old-*.exe"

[UninstallDelete]
; 内核运行时会在自己的目录里写 debug.log 等文件：内核目录整个删掉
Type: filesandordirs; Name: "{app}\{#EngineId}"
Type: files; Name: "{app}\FingerprintProxy.old-*.exe"
; 在本机构建内核时被强行中断留下的临时目录
Type: filesandordirs; Name: "{app}\{#EngineId}.partial-*"
; 从 install.ps1 的安装升级来的：这些目录在安装前就有，卸载不会自动删，空了才删
Type: dirifempty; Name: "{app}\ui\css"
Type: dirifempty; Name: "{app}\ui\img"
Type: dirifempty; Name: "{app}\ui\js"
Type: dirifempty; Name: "{app}\ui"
Type: dirifempty; Name: "{app}\check"
Type: dirifempty; Name: "{app}\data"

[Code]
const
  UiWindowClass = 'Chrome_WidgetWin_1';
  UiWindowTitle = '指纹浏览器';
  WM_CLOSE = $0010;
  CLSID_ShellLink = '{00021401-0000-0000-C000-000000000046}';
  MaxDirLength = 120;

type
  IShellLinkW = interface(IUnknown)
    '{000214F9-0000-0000-C000-000000000046}'
    procedure Dummy;
    procedure Dummy2;
    procedure Dummy3;
    procedure GetDescription(pszName: String; cchMaxName: Integer); safecall;
    procedure SetDescription(pszName: String); safecall;
    procedure GetWorkingDirectory(pszDir: String; cchMaxPath: Integer); safecall;
    procedure SetWorkingDirectory(pszDir: String); safecall;
    procedure GetArguments(pszArgs: String; cchMaxPath: Integer); safecall;
  end;
  IPersist = interface(IUnknown)
    '{0000010C-0000-0000-C000-000000000046}'
    procedure GetClassID(var classID: TGUID); safecall;
  end;
  IPersistFile = interface(IPersist)
    '{0000010B-0000-0000-C000-000000000046}'
    procedure IsDirty; safecall;
    procedure Load(pszFileName: String; dwMode: Longint); safecall;
  end;

var
  DirNote: TNewStaticText;
  RelayPath, RelayAside: String;   { 转发程序的位置，和这次安装给旧的改的名字（见 MoveRelayAside） }
  EngineChecked, EngineNeeded: Boolean;
  EngineCheckedDir: String;

function FindWindowExW(Parent, After: HWND; ClassName, Title: String): HWND; external 'FindWindowExW@user32.dll stdcall';
function GetWindowThreadProcessId(Wnd: HWND; var ProcessId: DWORD): DWORD; external 'GetWindowThreadProcessId@user32.dll stdcall';
function GetDriveTypeW(Root: String): UINT; external 'GetDriveTypeW@kernel32.dll stdcall';

{ ---------- 已有安装 ---------- }

function IsInstallDir(Dir: String): Boolean;
begin
  Result := (Dir <> '') and FileExists(AddBackslash(Dir) + 'fp.ps1');
end;

{ install.ps1 建的桌面快捷方式：powershell.exe … -File "<安装目录>\fp.ps1"。读不了、对不上时返回空 }
function LegacyDir: String;
var
  Obj: IUnknown;
  Args, Dir: String;
  P: Integer;
begin
  Result := '';
  try
    if FileExists(ExpandConstant('{userdesktop}\指纹浏览器.lnk')) then
    begin
      Obj := CreateComObject(StringToGuid(CLSID_ShellLink));
      IPersistFile(Obj).Load(ExpandConstant('{userdesktop}\指纹浏览器.lnk'), 0);
      Args := StringOfChar(#0, 2048);
      IShellLinkW(Obj).GetArguments(Args, 2048);
      P := Pos(#0, Args);
      if P > 0 then
        SetLength(Args, P - 1);
      P := Pos('-File "', Args);
      if P > 0 then
      begin
        Dir := Copy(Args, P + 7, Length(Args));
        P := Pos('\fp.ps1"', Dir);
        if P > 1 then
        begin
          Dir := Copy(Dir, 1, P - 1);
          if IsInstallDir(Dir) then
            Result := Dir;
        end;
      end;
    end;
  except
    Log('读不了已有的桌面快捷方式：' + GetExceptionMessage);
  end;
  { install.ps1 的默认目录 }
  if (Result = '') and IsInstallDir(ExpandConstant('{localappdata}\FingerprintBrowserForClaude')) then
    Result := ExpandConstant('{localappdata}\FingerprintBrowserForClaude');
end;

function DefaultDir(Param: String): String;
begin
  Result := LegacyDir;
  if Result = '' then
    Result := ExpandConstant('{autopf}\FingerprintBrowser');
end;

{ 安装目录里的环境数；没有固定内核（配置里没有 engine）的数目放进 Following }
function CountProfiles(Dir: String; var Following: Integer): Integer;
var
  Find: TFindRec;
  Config: AnsiString;
begin
  Result := 0;
  Following := 0;
  if (Dir <> '') and FindFirst(AddBackslash(Dir) + 'profiles\*', Find) then
  try
    repeat
      if (Find.Attributes and FILE_ATTRIBUTE_DIRECTORY <> 0) and (Find.Name <> '.') and (Find.Name <> '..') and
         FileExists(AddBackslash(Dir) + 'profiles\' + Find.Name + '\fingerprint.json') then
      begin
        Result := Result + 1;
        if LoadStringFromFile(AddBackslash(Dir) + 'profiles\' + Find.Name + '\fingerprint.json', Config) and
           (Pos('"chromium', String(Config)) = 0) then
          Following := Following + 1;
      end;
    until not FindNext(Find);
  finally
    FindClose(Find);
  end;
end;

{ 升级后会换内核的环境数：没有固定内核的。最新内核已经装着时，它们早就在用了，返回 0 }
function SwitchingProfiles(Dir: String): Integer;
begin
  CountProfiles(Dir, Result);
  if FileExists(AddBackslash(Dir) + '{#EngineId}\chrome.exe') then
    Result := 0;
end;

{ ---------- 内核 ---------- }

function SameSize(Dir, Name: String; Size: Int64): Boolean;
var
  Actual: Int64;
begin
  Result := FileSize64(AddBackslash(Dir) + Name, Actual) and (Actual = Size);
  if not Result then
    Log('内核文件不同或缺少：' + Name);
end;

{ build.ps1 按内核目录生成：EngineFilesMatch(Dir) 逐个核对文件大小 }
#include EngineFilesInc

{ 安装目录里是不是已经有完全相同的内核：是就不重新安装，正在用它的环境不受影响。清单不在这里比较：它总是重写。
  结果记下来：安装过程中不能因为文件正在被换而改变 }
function NeedEngine: Boolean;
var
  Dir: String;
begin
  Dir := ExpandConstant('{app}\{#EngineId}');
  if not EngineChecked or (EngineCheckedDir <> Dir) then
  begin
    EngineNeeded := True;
    if EngineFilesMatch(Dir) then
    try
      EngineNeeded := CompareText(GetSHA256OfFile(Dir + '\chrome.dll'), '{#EngineSha256}') <> 0;
    except
      Log('核对已有内核失败：' + GetExceptionMessage);
    end;
    EngineChecked := True;
    EngineCheckedDir := Dir;
    if EngineNeeded then Log('需要安装内核 {#EngineId}') else Log('内核 {#EngineId} 已经是同一个，跳过');
  end;
  Result := EngineNeeded;
end;

{ ---------- 正在运行的程序 ---------- }

function StartsWith(Prefix, S: String): Boolean;
begin
  Result := CompareText(Copy(S, 1, Length(Prefix)), Prefix) = 0;
end;

function QueryProcesses(Where: String): Variant;
var
  Locator, Service: Variant;
begin
  Locator := CreateOleObject('WbemScripting.SWbemLocator');
  Service := Locator.ConnectServer('.', 'root\CIMV2');
  Result := Service.ExecQuery('SELECT Name, ProcessId, ExecutablePath, CommandLine FROM Win32_Process WHERE ' + Where);
end;

function TextOf(Value: Variant): String;
begin
  if VarIsNull(Value) then Result := '' else Result := Value;
end;

{ 从 Dir 里的内核启动的浏览器主进程数（Prefix 是内核目录）；管理界面自己的不算 }
function BrowsersFrom(Prefix, AppDir: String): Integer;
var
  Found: Variant;
  I: Integer;
  Line: String;
begin
  Result := 0;
  try
    Found := QueryProcesses('Name = ''chrome.exe''');
    for I := 0 to Found.Count - 1 do
      if StartsWith(AddBackslash(Prefix), TextOf(Found.ItemIndex(I).ExecutablePath)) then
      begin
        Line := TextOf(Found.ItemIndex(I).CommandLine);
        if (Pos(' --type=', Line) = 0) and (Pos(Lowercase(AddBackslash(AppDir) + 'ui-data'), Lowercase(Line)) = 0) then
          Result := Result + 1;
      end;
  except
    Log('查不了正在运行的浏览器：' + GetExceptionMessage);
  end;
end;

{ 管理界面还在不在：它的本机服务（powershell.exe 运行这个目录的 fp.ps1 -Ui），或它的窗口（数据目录是 ui-data 的浏览器；
  服务意外退出后窗口可能还开着，同样占着内核文件） }
function UiRunning(AppDir: String): Boolean;
var
  Found: Variant;
  I: Integer;
  Line: String;
begin
  Result := False;
  try
    Found := QueryProcesses('Name = ''powershell.exe'' OR Name = ''chrome.exe''');
    for I := 0 to Found.Count - 1 do
    begin
      Line := Lowercase(TextOf(Found.ItemIndex(I).CommandLine));
      if CompareText(TextOf(Found.ItemIndex(I).Name), 'chrome.exe') = 0 then
      begin
        if (Pos(Lowercase(AddBackslash(AppDir) + 'ui-data'), Line) > 0) and (Pos(' --type=', Line) = 0) then
          Result := True;
      end
      else if (Pos(Lowercase('"' + AddBackslash(AppDir) + 'fp.ps1" -Ui'), Line) > 0) and (Pos('-nobrowser', Line) = 0) then
        Result := True;
    end;
  except
    Log('查不了管理界面是否在运行：' + GetExceptionMessage);
  end;
end;

{ 旧的转发程序让开位置，新的照常装上：正在运行的不能覆盖，但可以改名。总是改名、不直接删：没装成时要放回去（DeinitializeSetup），
  否则 Inno 回滚时会把新的删掉，用自己的代理的环境就都打不开了 }
procedure MoveRelayAside;
begin
  RelayPath := ExpandConstant('{app}\{#RelayExe}');
  RelayAside := ExpandConstant('{app}\FingerprintProxy.old-') + GetDateTimeString('yyyymmddhhnnss', #0, #0) + '.exe';
  if not FileExists(RelayPath) then
    RelayAside := ''
  else if not RenameFile(RelayPath, RelayAside) then
  begin
    Log('转发程序不能改名：' + RelayPath);
    RelayAside := '';
  end;
end;

{ 新文件都装好了才清理旧的：中途失败时，原来的版本还要用它们 }
procedure CurStepChanged(CurStep: TSetupStep);
var
  Dir: String;
begin
  if CurStep <> ssPostInstall then
    Exit;
  if RelayAside <> '' then
    DeleteFile(RelayAside);   { 还有环境在用的删不掉，等它们关闭后由下次安装或卸载删 }
  RelayAside := '';
  { 1.0 的内置扩展（拦截 claude.ai 的部分请求）已经去掉；连同内核写在里面的 _metadata 一起删 }
  Dir := ExpandConstant('{app}\extensions');
  DelTree(Dir + '\claude-privacy', True, True, True);
  RemoveDir(Dir);
end;

{ 没装成：旧的转发程序放回去 }
procedure DeinitializeSetup;
begin
  if (RelayAside <> '') and not FileExists(RelayPath) then
    RenameFile(RelayAside, RelayPath);
end;

{ 这个安装目录的转发程序还在不在：它们在各自的浏览器退出约 10 秒后自己退出 }
function RelayRunning(AppDir: String): Boolean;
var
  Found: Variant;
  I: Integer;
begin
  Result := False;
  try
    Found := QueryProcesses('Name = ''{#RelayExe}''');
    for I := 0 to Found.Count - 1 do
      if StartsWith(AddBackslash(AppDir), TextOf(Found.ItemIndex(I).ExecutablePath)) then
        Result := True;
  except
    Log('查不了转发程序是否在运行：' + GetExceptionMessage);
  end;
end;

function ProcessImage(ProcessId: DWORD): String;
var
  Found: Variant;
begin
  Result := '';
  try
    Found := QueryProcesses('ProcessId = ' + IntToStr(ProcessId));
    if Found.Count > 0 then
      Result := TextOf(Found.ItemIndex(0).ExecutablePath);
  except
  end;
end;

{ 给这个安装目录的管理窗口发关闭消息（等同点窗口的 ×），等窗口和服务都退出；最多等 20 秒。只关管理窗口，不动环境窗口 }
function CloseUi(AppDir: String): Boolean;
var
  Wnd: HWND;
  Pid: DWORD;
  I: Integer;
begin
  for I := 1 to 40 do
  begin
    if not UiRunning(AppDir) then
    begin
      Result := True;
      Exit;
    end;
    if I mod 8 = 1 then
    begin
      Wnd := 0;
      repeat
        Wnd := FindWindowExW(0, Wnd, UiWindowClass, UiWindowTitle);
        if Wnd <> 0 then
        begin
          GetWindowThreadProcessId(Wnd, Pid);
          if StartsWith(AddBackslash(AppDir), ProcessImage(Pid)) then
            PostMessage(Wnd, WM_CLOSE, 0, 0);
        end;
      until Wnd = 0;
    end;
    Sleep(500);
  end;
  Result := not UiRunning(AppDir);
end;

{ ---------- 向导 ---------- }

procedure UpdateDirNote(Sender: TObject);
var
  Dir: String;
  Count, Following: Integer;
begin
  Dir := RemoveBackslashUnlessRoot(Trim(WizardForm.DirEdit.Text));
  if IsInstallDir(Dir) then
  begin
    Count := CountProfiles(Dir, Following);
    DirNote.Caption := Format('这里已经装有指纹浏览器（%d 个环境）。会原位升级，环境、登录状态和旧内核都保留。', [Count]);
  end
  else
    DirNote.Caption := '环境数据（登录状态、Cookie 等）也保存在这个文件夹里，请选当前用户能写的位置。';
end;

procedure InitializeWizard;
var
  Dir: String;
  Count, Following: Integer;
begin
  Dir := RemoveBackslashUnlessRoot(WizardDirValue);
  if IsInstallDir(Dir) then
  begin
    Count := CountProfiles(Dir, Following);
    Following := SwitchingProfiles(Dir);
    WizardForm.WelcomeLabel2.Caption := Format('检测到已有安装，将原位升级到 {#AppVersion}：'#13#10'%s'#13#10#13#10 +
      '已有的 %d 个环境、登录状态和旧内核都保留。安装时不联网。', [Dir, Count]);
    if Following > 0 then
      WizardForm.WelcomeLabel2.Caption := WizardForm.WelcomeLabel2.Caption + #13#10#13#10 +
        Format('升级后默认使用最新的 150 隐私内核。其中 %d 个环境没有固定内核，下次打开时会换用它，指纹变化一次，已登录的账号可能需要重新验证。', [Following]);
  end
  else
    WizardForm.WelcomeLabel2.Caption := '将在这台电脑上安装指纹浏览器 {#AppVersion}，自带最新的 150 隐私内核。'#13#10#13#10 +
      '只给当前用户安装，不需要管理员权限；安装时不联网。';

  DirNote := TNewStaticText.Create(WizardForm);
  DirNote.Parent := WizardForm.SelectDirPage;
  DirNote.AutoSize := False;
  DirNote.WordWrap := True;
  DirNote.Left := WizardForm.DirEdit.Left;
  DirNote.Top := WizardForm.DirEdit.Top + WizardForm.DirEdit.Height + ScaleY(12);
  DirNote.Width := WizardForm.DirBrowseButton.Left + WizardForm.DirBrowseButton.Width - DirNote.Left;
  DirNote.Height := ScaleY(48);
  WizardForm.DirEdit.OnChange := @UpdateDirNote;
  UpdateDirNote(nil);
end;

{ 安装目录要能写：环境数据也放在里面 }
function DirProblem(Dir: String): String;
var
  Existing, Probe, Given: String;
begin
  Result := '';
  { /DIR= 的相对路径会被接到当前目录后面：按写法拒绝，免得装到想不到的地方 }
  Given := ExpandConstant('{param:DIR}');
  if (Copy(Dir, 1, 2) = '\\') or (GetDriveTypeW(Copy(Dir, 1, 3)) = 4) then
    Result := '不能装在网络位置，请选本机磁盘上的文件夹。'
  else if (Copy(Dir, 2, 2) <> ':\') or ((Given <> '') and (Copy(Given, 2, 2) <> ':\')) then
    Result := '请填写完整的文件夹路径，例如 D:\Apps\FingerprintBrowser。'
  else if Length(Dir) > MaxDirLength then
    Result := Format('文件夹路径太长（最多 %d 个字符）：浏览器数据的路径更长，会超过 Windows 的限制。', [MaxDirLength])
  else if Length(Dir) <= 3 then
    Result := '不能直接装在磁盘根目录，请选一个文件夹。'
  else
  begin
    { 往上找到已经存在的那一级，试着写一个文件 }
    Existing := Dir;
    while (Length(Existing) > 3) and not DirExists(Existing) do
      Existing := ExtractFileDir(Existing);
    Probe := GenerateUniqueName(Existing, '.tmp');
    if SaveStringToFile(Probe, 'x', False) then
      DeleteFile(Probe)
    else
      Result := '当前用户不能写这个文件夹：' + Existing + #13#10'环境数据要保存在安装目录里，请换一个位置（不要选 Program Files）。';
  end;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Problem: String;
begin
  Result := True;
  if CurPageID = wpSelectDir then
  begin
    Problem := DirProblem(RemoveBackslashUnlessRoot(WizardDirValue));
    if Problem <> '' then
    begin
      SuppressibleMsgBox(Problem, mbError, MB_OK, IDOK);
      Result := False;
    end;
  end;
end;

function UpdateReadyMemo(Space, NewLine, MemoUserInfoInfo, MemoDirInfo, MemoTypeInfo, MemoComponentsInfo, MemoGroupInfo, MemoTasksInfo: String): String;
var
  Count, Following: Integer;
begin
  Result := MemoDirInfo + NewLine + NewLine + '内核：' + NewLine + Space + '150 隐私内核 {#EngineVersion}（最新，安装包自带）';
  Count := CountProfiles(WizardDirValue, Following);
  Following := SwitchingProfiles(WizardDirValue);
  if Count > 0 then
    Result := Result + NewLine + NewLine + '已有环境：' + NewLine + Space + Format('%d 个，全部保留', [Count]);
  if Following > 0 then
    Result := Result + NewLine + Space + Format('其中 %d 个没有固定内核，下次打开时换用最新内核（指纹变化一次）', [Following]);
  if MemoTasksInfo <> '' then
    Result := Result + NewLine + NewLine + MemoTasksInfo;
end;

function InitializeSetup: Boolean;
var
  Installed: String;
  Old, New: Int64;
begin
  Result := True;
  if RegQueryStringValue(HKCU, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{{#AppGuid}}_is1', 'DisplayVersion', Installed) and
     StrToVersion(Installed, Old) and StrToVersion('{#AppVersion}', New) and (ComparePackedVersion(Old, New) > 0) then
    Result := SuppressibleMsgBox(Format('已经装了更新的版本 %s。确定要换成旧版本 {#AppVersion} 吗？', [Installed]), mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  Dir, Engine: String;
  Count: Integer;
begin
  Result := '';
  Dir := ExpandConstant('{app}');
  { 静默安装时没有目录页：在这里再查一次 }
  Result := DirProblem(Dir);
  if Result <> '' then
    Exit;
  if UiRunning(Dir) then
  begin
    if SuppressibleMsgBox('指纹浏览器的管理窗口正在运行，安装前需要先关闭它。'#13#10'正在运行的环境不受影响。', mbInformation, MB_OKCANCEL, IDOK) <> IDOK then
    begin
      Result := '管理窗口还开着，没有改动任何文件。';
      Exit;
    end;
    if not CloseUi(Dir) then
    begin
      Result := '管理窗口没有关掉。请手动关闭指纹浏览器后重试；没有改动任何文件。';
      Exit;
    end;
  end;
  Engine := AddBackslash(Dir) + '{#EngineId}';
  if DirExists(Engine) and NeedEngine then
  begin
    Count := BrowsersFrom(Engine, Dir);
    while Count > 0 do
    begin
      if SuppressibleMsgBox(Format('要更新内核，但有 %d 个环境正在用它。请先关闭这些环境的浏览器窗口，再点“重试”。', [Count]), mbInformation, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
      begin
        Result := Format('有 %d 个环境正在使用要更新的内核，没有改动任何文件。请关闭它们后重试。', [Count]);
        Exit;
      end;
      Count := BrowsersFrom(Engine, Dir);
    end;
  end;
end;

{ ---------- 卸载 ---------- }

{ 用户确认卸载之后、删除任何文件之前：等环境关闭，再关掉管理窗口。取消时什么都没有改动 }
procedure CloseBeforeUninstall(Dir: String);
var
  Count, I: Integer;
begin
  Count := BrowsersFrom(Dir, Dir);
  while Count > 0 do
  begin
    if SuppressibleMsgBox(Format('有 %d 个环境正在运行。请先关闭它们的浏览器窗口，再点“重试”。', [Count]), mbInformation, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
      Abort;
    Count := BrowsersFrom(Dir, Dir);
  end;
  if UiRunning(Dir) and not CloseUi(Dir) then
  begin
    SuppressibleMsgBox('管理窗口没有关掉。请手动关闭指纹浏览器后再卸载。', mbError, MB_OK, IDOK);
    Abort;
  end;
  { 刚关掉的环境的转发程序还要一会儿才退出：等它们放开文件 }
  for I := 1 to 40 do
  begin
    if not RelayRunning(Dir) then
      Break;
    Sleep(500);
  end;
end;

{ 删除安装目录下的一个数据目录；\\?\ 前缀让超过 260 个字符的路径也删得掉 }
function DeleteData(Path: String): Boolean;
begin
  Result := not DirExists(Path) or DelTree('\\?\' + Path, True, True, True);
  if not Result then
    Log('没有删干净：' + Path);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Dir: String;
  Count, Following: Integer;
  Remove, Done: Boolean;
begin
  Dir := ExpandConstant('{app}');
  if CurUninstallStep = usAppMutexCheck then
    CloseBeforeUninstall(Dir);
  if CurUninstallStep <> usPostUninstall then
    Exit;
  Count := CountProfiles(Dir, Following);
  if UninstallSilent then
    Remove := ExpandConstant('{param:DELETEDATA|0}') = '1'
  else if (Count > 0) or DirExists(Dir + '\ui-data') then
    Remove := SuppressibleTaskDialogMsgBox('要保留环境数据吗？',
      Format('安装目录里有 %d 个环境的配置、登录状态和浏览器数据：'#13#10'%s'#13#10#13#10'保留的话，以后重新安装到同一个文件夹就能接着用。删除后无法恢复。', [Count, Dir]),
      mbConfirmation, MB_YESNO, ['保留数据', '全部删除'], 0, IDYES) = IDNO
  else
    Remove := False;
  if Remove then
  begin
    Done := DeleteData(Dir + '\profiles');
    Done := DeleteData(Dir + '\ui-data') and Done;
    if not Done then
      SuppressibleMsgBox('有些环境数据没有删掉，可能正被其他程序使用。请稍后手动删除这个文件夹：'#13#10 + Dir, mbError, MB_OK, IDOK);
  end;
  { 目录空了才会删掉；还有环境数据或旧内核时留着 }
  RemoveDir(Dir);
end;
