; Bộ cài Inno Setup 6 — build bằng `make installer` (Makefile truyền AppVersion).
; Người cài chọn: cài cho mọi user (cần quyền Administrator) hoặc chỉ cho user hiện tại (không cần admin).
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "FB Comment Tool"
#define AppExe "FBCommentTool.exe"

[Setup]
; AppId cố định: giữ nguyên qua các phiên bản để bộ cài nhận ra bản cũ và nâng cấp đúng chỗ
AppId={{8C1F4E2A-5B7D-4E39-9A61-3F0D2C7B9E15}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=FB Comment Tool
VersionInfoVersion={#AppVersion}
DefaultDirName={autopf}\FBCommentTool
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=dialog commandline
UsedUserAreasWarning=no
OutputDir=..\dist\installer
OutputBaseFilename=FBCommentTool-Setup
SetupIconFile=..\assets\app.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
; cùng tên mutex với fbtool/winutil.py: bộ cài / gỡ cài yêu cầu đóng app đang chạy
AppMutex=FBCommentTool.SingleInstance
CloseApplications=yes
RestartApplications=no
SetupMutex=FBCommentTool.Setup

[Languages]
#if FileExists(AddBackslash(CompilerPath) + "Languages\Vietnamese.isl")
Name: "vi"; MessagesFile: "compiler:Languages\Vietnamese.isl"
#endif
Name: "en"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Tạo biểu tượng ngoài Desktop"; GroupDescription: "Tùy chọn:"
Name: "autostart"; Description: "Khởi động cùng Windows (chạy ẩn ở khay hệ thống)"; GroupDescription: "Tùy chọn:"; Flags: unchecked

[InstallDelete]
; xóa thư viện của bản cũ trước khi chép bản mới (tránh sót file thừa khi nâng cấp)
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\dist\FBCommentTool\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
Root: HKA; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "FBCommentTool"; ValueData: """{app}\{#AppExe}"" --minimized"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#AppExe}"; Description: "Mở {#AppName}"; Flags: nowait postinstall skipifsilent
; cập nhật tự động chạy bộ cài ở chế độ im lặng → mở lại app sau khi cài xong
Filename: "{app}\{#AppExe}"; Flags: nowait; Check: WizardSilent

[Code]
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  DataDir: String;
begin
  if CurUninstallStep <> usPostUninstall then
    Exit;
  DataDir := ExpandConstant('{userappdata}\FBCommentTool');
  if DirExists(DataDir) and (not UninstallSilent) then
    if MsgBox('Xóa luôn dữ liệu của tool (tài khoản, phiên đăng nhập Facebook, lịch sử job) tại:' + #13#10 +
              DataDir + ' ?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES then
      DelTree(DataDir, True, True, True);
end;
