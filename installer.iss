; 唯识科技SFTP · Inno Setup 安装脚本
; 编译：ISCC.exe installer.iss

#define MyAppName "唯识科技SFTP"
#define MyAppVersion "2.0.3"
#define MyAppPublisher "唯识科技"
#define MyAppExeName "WeishiFTP.exe"
#define MyLegacyExeName "WeishiFTP-legacy.exe"
#define MyServiceName "WeishiFTP"
#define LegacyServiceName "DoubaoFTPServer"
#define MyDataDir "WeishiFTP"
#define LegacyDataDir "DoubaoFTPServer"

[Setup]
AppId={{8E4B9F1A-3C2D-4A55-9B31-0F7C2A8D5E10}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
VersionInfoVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppName} 安装程序
VersionInfoProductName={#MyAppName}
VersionInfoProductVersion={#MyAppVersion}
VersionInfoCopyright=Copyright (C) 2026 {#MyAppPublisher}
DefaultDirName={autopf}\WeishiFTP
DefaultGroupName={#MyAppName}
UsePreviousAppDir=no
UninstallDisplayName={#MyAppName}
UninstallDisplayIcon={app}\{#MyAppExeName}
OutputDir=dist
OutputBaseFilename=WeishiFTP-Setup-{#MyAppVersion}
SetupIconFile=app.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
MinVersion=6.3
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes
RestartApplications=no
DisableProgramGroupPage=yes
LicenseFile=LICENSE.txt

[Languages]
Name: "zh"; MessagesFile: "installer-lang\ChineseSimplified.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面「启动唯识科技SFTP服务」快捷方式"; GroupDescription: "附加快捷方式:"
Name: "firewall"; Description: "在 Windows 防火墙放行 TCP 2222（SFTP）"; GroupDescription: "网络:"; Flags: checkedonce
Name: "firewallftp"; Description: "在 Windows 防火墙放行 TCP 21 与 30000-30009（FTP/FTPS，随服务自动启动，可在管理台停止）"; GroupDescription: "网络:"; Flags: checkedonce

[Files]
Source: "dist\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
; 2.0.0：构建信息与签名状态（管理台「版本与构建」卡片读它，缺失时自动退回运行环境）
Source: "dist\build_info.json"; DestDir: "{app}"; Flags: ignoreversion skipifsourcedoesntexist
Source: "dist\legacy\{#MyAppExeName}"; DestDir: "{app}"; DestName: "{#MyLegacyExeName}"; Flags: ignoreversion
Source: "redist\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: IsLegacyOS
Source: "README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "app.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "管理台.url"; DestDir: "{app}"; Flags: ignoreversion
Source: "LICENSE.txt"; DestDir: "{app}"; Flags: ignoreversion
Source: "tools\harden-service.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion

[INI]
Filename: "{app}\WeishiFTP.ini"; Section: "data"; Key: "Dir"; String: "{code:GetDataDir}"

[Registry]
Root: HKLM; Subkey: "Software\WeishiFTP"; ValueType: string; ValueName: "DataDir"; ValueData: "{code:GetDataDir}"; Flags: uninsdeletevalue

[Icons]
Name: "{group}\启动唯识科技SFTP服务"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--start-service"; IconFilename: "{app}\{#MyAppExeName}"; Comment: "启动 Windows 服务 WeishiFTP，并打开管理台"
Name: "{group}\唯识科技SFTP 管理台"; Filename: "{app}\管理台.url"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\使用说明"; Filename: "{app}\README.md"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\唯识科技SFTP 管理台"; Filename: "{app}\管理台.url"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon
Name: "{autodesktop}\启动唯识科技SFTP服务"; Filename: "{app}\{#MyAppExeName}"; Parameters: "--start-service"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "正在安装 Server 2012 R2 兼容运行库…"; Flags: runhidden waituntilterminated; Check: IsLegacyOS
Filename: "{sys}\sc.exe"; Parameters: "stop {#MyServiceName}"; Flags: runhidden; StatusMsg: "正在停止旧服务…"
Filename: "{sys}\sc.exe"; Parameters: "stop {#LegacyServiceName}"; Flags: runhidden
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#MyAppExeName} /T"; Flags: runhidden
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM {#MyLegacyExeName} /T"; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "delete {#MyServiceName}"; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "delete {#LegacyServiceName}"; Flags: runhidden
Filename: "{app}\{code:GetServiceExe}"; Parameters: "--init-only --data-dir ""{code:GetDataDir}"""; StatusMsg: "正在初始化数据库与管理员账号…"; Flags: runhidden waituntilterminated
Filename: "{app}\{code:GetServiceExe}"; Parameters: "--set-web-host {code:GetWebHost} --data-dir ""{code:GetDataDir}"""; StatusMsg: "正在设置管理台访问方式…"; Flags: runhidden waituntilterminated
Filename: "{sys}\sc.exe"; Parameters: "create {#MyServiceName} binPath= ""{app}\{code:GetServiceExe} --service-run"" start= auto DisplayName= ""{#MyAppName}"""; Flags: runhidden waituntilterminated; StatusMsg: "正在注册 Windows 服务…"
Filename: "{sys}\sc.exe"; Parameters: "description {#MyServiceName} ""唯识科技SFTP 文件服务 + Web 管理台（默认端口 2222 / 8080）"""; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "failure {#MyServiceName} reset= 86400 actions= restart/5000/restart/5000/restart/5000"; Flags: runhidden waituntilterminated; StatusMsg: "正在配置服务自动恢复…"
Filename: "{sys}\sc.exe"; Parameters: "failureflag {#MyServiceName} 1"; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""豆包 SFTP (2222)"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""唯识科技SFTP (2222)"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""唯识科技SFTP (2222)"" dir=in action=allow protocol=TCP localport=2222 profile=any description=""唯识科技SFTP 文件服务"""; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""唯识科技SFTP FTP (21)"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""唯识科技SFTP FTP (21)"" dir=in action=allow protocol=TCP localport=21 profile=any description=""唯识科技SFTP FTP/FTPS 控制端口"""; Flags: runhidden; Tasks: firewallftp
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""唯识科技SFTP FTP 被动端口"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""唯识科技SFTP FTP 被动端口"" dir=in action=allow protocol=TCP localport=30000-30009 profile=any description=""唯识科技SFTP FTP/FTPS 被动数据端口"""; Flags: runhidden; Tasks: firewallftp
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""唯识科技SFTP 管理台"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""唯识科技SFTP 管理台"" dir=in action=allow protocol=TCP localport=8080 profile=any description=""唯识科技SFTP 管理台（局域网访问）"""; Flags: runhidden; Check: WantWebLan
Filename: "{sys}\sc.exe"; Parameters: "start {#MyServiceName}"; Flags: runhidden waituntilterminated; StatusMsg: "正在启动服务…"
Filename: "http://127.0.0.1:8080"; Description: "打开唯识科技SFTP 管理台"; Flags: postinstall shellexec nowait skipifsilent unchecked

[UninstallRun]
Filename: "{sys}\sc.exe"; Parameters: "stop {#MyServiceName}"; Flags: runhidden; RunOnceId: "StopService"
Filename: "{sys}\sc.exe"; Parameters: "delete {#MyServiceName}"; Flags: runhidden; RunOnceId: "DeleteService"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""唯识科技SFTP (2222)"""; Flags: runhidden; RunOnceId: "DelFirewall"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""唯识科技SFTP FTP (21)"""; Flags: runhidden; RunOnceId: "DelFirewallFtp"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""唯识科技SFTP FTP 被动端口"""; Flags: runhidden; RunOnceId: "DelFirewallFtpPassive"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""唯识科技SFTP 管理台"""; Flags: runhidden; RunOnceId: "DelWebFirewall"

[Code]
var
  InitialPwd: string;
  HadExistingData: Boolean;
  DataDirPage: TInputDirWizardPage;
  WebAccessPage: TInputOptionWizardPage;
  CredMemo: TNewMemo;
  CopyAllBtn: TNewButton;

function DefaultDataDir(): string;
begin
  Result := ExpandConstant('{commonappdata}\{#MyDataDir}');
end;

function LegacyDataDirPath(): string;
begin
  Result := ExpandConstant('{commonappdata}\{#LegacyDataDir}');
end;

function TrimDir(Dir: string): string;
begin
  Result := Trim(Dir);
  while (Length(Result) > 3) and
        ((Result[Length(Result)] = '\') or (Result[Length(Result)] = '/')) do
    Delete(Result, Length(Result), 1);
end;

function StoredDataDir(): string;
var
  Value: string;
begin
  Result := '';
  if RegQueryStringValue(HKEY_LOCAL_MACHINE, 'Software\WeishiFTP', 'DataDir', Value) then
    Result := Trim(Value);
  if Result = '' then
    Result := DefaultDataDir();
end;

function IniDataDir(): string;
var
  Value: string;
begin
  Result := '';
  Value := ExpandConstant('{app}\WeishiFTP.ini');
  if FileExists(Value) then
    Result := Trim(GetIniString('data', 'Dir', '', Value));
end;

function SelectedDataDir(Param: string): string;
begin
  if Assigned(DataDirPage) then
    Result := TrimDir(ExpandConstant(Trim(DataDirPage.Values[0])));
  if Result = '' then
    Result := TrimDir(StoredDataDir());
  if Result = '' then
    Result := TrimDir(DefaultDataDir());
end;

function GetDataDir(Param: string): string;
begin
  Result := SelectedDataDir(Param);
end;

function ExistingDataDir(): string;
var
  D: string;
begin
  Result := '';
  D := DefaultDataDir();
  if FileExists(D + '\sftp.db') then Result := D;
  if Result = '' then
  begin
    D := LegacyDataDirPath();
    if FileExists(D + '\sftp.db') then Result := D;
  end;
end;

function InitializeSetup(): Boolean;
var
  D: string;
begin
  { 覆盖安装/旧数据迁移时保留原有管理员密码；仅首次安装生成初始密码 }
  D := StoredDataDir();
  HadExistingData := FileExists(D + '\sftp.db');
  if not HadExistingData then
    HadExistingData := FileExists(DefaultDataDir() + '\sftp.db') or
                       FileExists(LegacyDataDirPath() + '\sftp.db');
  Result := True;
end;

function PasswordIntroText(): string;
begin
  if HadExistingData then
    Result := '本次覆盖安装已保留原有管理员账号和密码，未重置。'
  else
    Result := '首次安装生成的管理员初始密码如下。';
end;

procedure InitializeWizard;
begin
  DataDirPage := CreateInputDirPage(
    wpSelectDir,
    '数据目录',
    '选择数据库、主机密钥、审计日志和账号数据的保存位置。',
    '建议放在服务器本地磁盘（如 D:\WeishiFTPData），不要放在网络盘、同步盘或会被清理的临时目录。安装后不要手工移动，否则服务会找不到账号库。',
    False, '');
  DataDirPage.Add('数据目录：');
  DataDirPage.Values[0] := StoredDataDir();
  if Trim(ExpandConstant('{param:DATADIR|}')) <> '' then
    DataDirPage.Values[0] := Trim(ExpandConstant('{param:DATADIR|}'));

  WebAccessPage := CreateInputOptionPage(
    wpSelectTasks,
    '管理台访问方式',
    '选择管理台监听范围。生产环境需要局域网或 NAT 映射访问时选第二项。',
    '仅本机最安全；开放局域网会自动添加防火墙规则，但管理台仍是 HTTP 明文，建议放在 VPN 或 HTTPS 反向代理之后。',
    False, False);
  WebAccessPage.Add('仅本机访问（127.0.0.1，推荐）');
  WebAccessPage.Add('允许局域网 / NAT 访问（0.0.0.0，并自动添加防火墙规则）');
  WebAccessPage.Values[0] := True;
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  D: string;
  ResultCode: Integer;
begin
  Result := True;
  if Assigned(DataDirPage) and (CurPageID = DataDirPage.ID) then
  begin
    D := SelectedDataDir('');
    if D = '' then
    begin
      MsgBox('请选择数据目录。', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if CompareText(D, TrimDir(ExpandConstant('{app}'))) = 0 then
    begin
      MsgBox('数据目录不能与程序安装目录相同，请选择其他目录。', mbError, MB_OK);
      Result := False;
      Exit;
    end;
    if not DirExists(D) then
    begin
      Exec(ExpandConstant('{sys}\cmd.exe'), '/C mkdir "' + D + '"', '', SW_HIDE,
           ewWaitUntilTerminated, ResultCode);
      if not DirExists(D) then
      begin
        MsgBox('无法创建数据目录：' + #13#10 + D + #13#10 +
               '请检查路径是否合法、是否有写入权限，或父目录是否存在。', mbError, MB_OK);
        Result := False;
      end;
    end;
  end;
end;

function WantWebLan(): Boolean;
begin
  Result := WebAccessPage.Values[1];
end;

function GetWebHost(Param: string): string;
begin
  if WantWebLan() then
    Result := '0.0.0.0'
  else
    Result := '127.0.0.1';
end;

function WebAccessText(): string;
begin
  if WantWebLan() then
    Result := '已开放局域网/NAT（0.0.0.0:8080）'
  else
    Result := '仅本机（127.0.0.1）';
end;

function IsLegacyOS(): Boolean;
var
  VI: TWindowsVersion;
begin
  GetWindowsVersionEx(VI);
  { Windows 8.1 / Server 2012 R2（6.3）使用 Python 3.8 兼容版 }
  Result := (VI.Major < 10);
end;

function GetServiceExe(Param: string): string;
begin
  if IsLegacyOS() then
    Result := '{#MyLegacyExeName}'
  else
    Result := '{#MyAppExeName}';
end;

procedure StopAndDeleteService(const ServiceName: string);
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\net.exe'), 'stop ' + ServiceName, '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExeName} /T', '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyLegacyExeName} /T', '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
  Sleep(3000);
  Exec(ExpandConstant('{sys}\sc.exe'), 'delete ' + ServiceName, '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
  Sleep(1000);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
  D: string;
begin
  { 覆盖安装前先停掉新旧服务并清理残留进程，避免 exe 被占用 }
  StopAndDeleteService('{#MyServiceName}');
  StopAndDeleteService('{#LegacyServiceName}');
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyAppExeName} /T', '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#MyLegacyExeName} /T', '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
  Sleep(1500);

  { 以最终选择的数据目录判断是否保留管理员密码；迁移前检查，避免新目录为空导致误判 }
  D := SelectedDataDir('');
  HadExistingData := FileExists(D + '\sftp.db') or
                     FileExists(DefaultDataDir() + '\sftp.db') or
                     FileExists(LegacyDataDirPath() + '\sftp.db');
  Result := '';
end;

procedure MigrateLegacyData();
var
  OldDir, NewDir, Cmd: string;
  ResultCode: Integer;
begin
  NewDir := SelectedDataDir('');
  if (NewDir = '') or FileExists(NewDir + '\sftp.db') then
    Exit;

  OldDir := DefaultDataDir();
  if not (DirExists(OldDir) and FileExists(OldDir + '\sftp.db')) then
    OldDir := LegacyDataDirPath();
  if not (DirExists(OldDir) and FileExists(OldDir + '\sftp.db')) then
    Exit;
  if CompareText(TrimDir(OldDir), TrimDir(NewDir)) = 0 then
    Exit;

  Cmd := '/C xcopy /E /I /H /K /Y "' + OldDir + '" "' + NewDir + '" >nul';
  Exec(ExpandConstant('{sys}\cmd.exe'), Cmd, '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode);
  if ResultCode >= 8 then
    MsgBox('数据迁移失败，新服务将使用空数据库。旧数据仍保留在：' + #13#10 +
           OldDir + #13#10#13#10 +
           '可停止服务后手动复制 sftp.db、host_key、secret.key 到：' + #13#10 +
           NewDir, mbError, MB_OK)
  else
    { 保留原密码文件；本地升级不应把已有管理员密码当作“初始密码”展示 }
    DeleteFile(NewDir + '\管理员初始密码.txt');
end;

procedure SetClipboardText(Value: string);
var
  TmpFile, Cmd: string;
  ResultCode: Integer;
begin
  { 用临时文件 + clip.exe，避免 cmd echo 的尾随空格，也兼容 Server 2012 R2 }
  TmpFile := ExpandConstant('{tmp}\weishi_clip.txt');
  Cmd := '/C type "' + TmpFile + '"| "' + ExpandConstant('{sys}\clip.exe') + '"';
  if not SaveStringToFile(TmpFile, Value, False) then
  begin
    MsgBox('复制失败：无法创建临时文件。', mbError, MB_OK);
    Exit;
  end;
  Exec(ExpandConstant('{sys}\cmd.exe'), Cmd, '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  DeleteFile(TmpFile);
  if ResultCode <> 0 then
    MsgBox('复制失败，请在文本框中选中后按 Ctrl+C。', mbError, MB_OK);
end;

procedure CopyCredentials(Sender: TObject);
begin
  { 一次复制两行：第一行账号，第二行密码；密码缺失时至少复制账号。 }
  if InitialPwd <> '' then
    SetClipboardText('admin' + #13#10 + InitialPwd)
  else
    SetClipboardText('admin');
  CopyAllBtn.Caption := '已复制';
end;

function ServiceExePath(): string;
begin
  if IsLegacyOS() then
    Result := ExpandConstant('{app}\{#MyLegacyExeName}')
  else
    Result := ExpandConstant('{app}\{#MyAppExeName}');
end;

function GetInitialPassword(): string;
var
  Lines: TArrayOfString;
  I: Integer;
  PwdFile: string;
begin
  Result := '';
  PwdFile := SelectedDataDir('') + '\管理员初始密码.txt';
  if LoadStringsFromFile(PwdFile, Lines) then
  begin
    for I := 0 to GetArrayLength(Lines) - 1 do
    begin
      if Pos('InitialPassword:', Lines[I]) = 1 then
      begin
        Result := Trim(Copy(Lines[I], Pos(':', Lines[I]) + 1, Length(Lines[I])));
        Exit;
      end;
    end;
  end;
end;

function TryGenerateAdminPassword(): string;
var
  ResultCode: Integer;
begin
  { 完成页兜底：即使前面的 [Run] 因旧进程占用而失败，这里再生成一次。 }
  Exec(ServiceExePath(), '--reset-admin', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(1200);
  Result := GetInitialPassword();
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    MigrateLegacyData();
end;

procedure CurPageChanged(CurPageID: Integer);
var
  Pwd, PwdFile, DataDir: string;
begin
  if CurPageID = wpFinished then
  begin
    DataDir := SelectedDataDir('');
    PwdFile := DataDir + '\管理员初始密码.txt';
    if HadExistingData then
    begin
      { 覆盖安装不重置密码，也不展示首次安装时留下的旧密码文件 }
      InitialPwd := '';
      WizardForm.FinishedLabel.Caption :=
        '安装完成。' + #13#10#13#10 +
        'Windows 服务 WeishiFTP 已注册并启动。' + #13#10 +
        '开始菜单/桌面已创建「启动唯识科技SFTP服务」快捷方式。' + #13#10 +
        'SFTP 端口：2222    管理台：http://127.0.0.1:8080' + #13#10 +
        '数据目录：' + DataDir + #13#10 +
        '管理台访问：' + WebAccessText() + #13#10#13#10 +
        PasswordIntroText() + #13#10 +
        '请继续使用您当前的管理员密码登录管理台。' + #13#10#13#10 +
        '如确需重置密码，可在服务器管理员命令行执行：' + #13#10 +
        ServiceExePath() + ' --reset-admin';
      WizardForm.FinishedLabel.AutoSize := True;
    end
    else
    begin
      Pwd := GetInitialPassword();
      if Pwd = '' then
        Pwd := TryGenerateAdminPassword();
      InitialPwd := Pwd;

      WizardForm.FinishedLabel.Caption :=
        '安装完成。' + #13#10#13#10 +
        'Windows 服务 WeishiFTP 已注册并启动。' + #13#10 +
        '开始菜单/桌面已创建「启动唯识科技SFTP服务」快捷方式。' + #13#10 +
        'SFTP 端口：2222    管理台：http://127.0.0.1:8080' + #13#10 +
        '数据目录：' + DataDir + #13#10 +
        '管理台访问：' + WebAccessText() + #13#10#13#10 +
        PasswordIntroText() + #13#10 +
        '密码文件：' + PwdFile;
      if Pwd = '' then
        WizardForm.FinishedLabel.Caption := WizardForm.FinishedLabel.Caption + #13#10#13#10 +
          '自动生成密码失败。请以管理员身份在该服务器运行：' + #13#10 +
          ServiceExePath() + ' --reset-admin';
      WizardForm.FinishedLabel.AutoSize := True;

      { 首次安装：固定提供账号/密码区域与复制按钮 }
      if CredMemo = nil then
      begin
        CredMemo := TNewMemo.Create(WizardForm);
        CredMemo.Parent := WizardForm.FinishedPage;
        CredMemo.Left := WizardForm.FinishedLabel.Left;
        CredMemo.Top := WizardForm.FinishedLabel.Top + WizardForm.FinishedLabel.Height + ScaleY(10);
        CredMemo.Width := WizardForm.FinishedLabel.Width - ScaleX(150);
        CredMemo.Height := ScaleY(78);
        CredMemo.ReadOnly := True;
        CredMemo.ScrollBars := ssVertical;
        CredMemo.Color := clWindow;
        CredMemo.TabStop := True;

        CopyAllBtn := TNewButton.Create(WizardForm);
        CopyAllBtn.Parent := WizardForm.FinishedPage;
        CopyAllBtn.Left := CredMemo.Left + CredMemo.Width + ScaleX(8);
        CopyAllBtn.Top := CredMemo.Top + ScaleY(20);
        CopyAllBtn.Width := ScaleX(136);
        CopyAllBtn.Height := ScaleY(34);
        CopyAllBtn.OnClick := @CopyCredentials;
      end;

      if Pwd <> '' then
      begin
        CopyAllBtn.Caption := '复制账号和密码';
        CredMemo.Text := '管理员账号：admin' + #13#10 +
                         '初始密码：' + Pwd + #13#10 +
                         '点「复制账号和密码」→ 粘贴为两行：账号 / 密码';
      end
      else
      begin
        CopyAllBtn.Caption := '复制管理员账号';
        CredMemo.Text := '管理员账号：admin' + #13#10 +
                         '初始密码：未能自动生成' + #13#10 +
                         '请按上方提示执行 --reset-admin 后重新打开本页。';
      end;
    end;
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: string;
begin
  if CurUninstallStep = usPostUninstall then
  begin
    DataDir := IniDataDir();
    if DataDir = '' then
      DataDir := StoredDataDir();
    if MsgBox('是否同时删除账号数据库、主机密钥和审计日志？' + #13#10 +
              '选择“否”将保留 ' + DataDir + '，便于以后重装恢复。',
              mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(DataDir, True, True, True);
  end;
end;














