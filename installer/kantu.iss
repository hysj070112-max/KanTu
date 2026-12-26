; KanTu（看图器）Inno Setup 6 安装包构建脚本
; 编码要求：UTF-8 with BOM
;
; 核心特性：
; 1. 版本号唯一从 ..\kantu\__init__.py 动态读取，不在此处重复定义版本号。
; 2. 默认当前用户免管理员安装（PrivilegesRequired=lowest），允许用户在启动弹窗中选择“为所有用户安装”。
; 3. 内置简体中文（installer\ChineseSimplified.isl）与英文双语安装向导。
; 4. 可选任务：桌面快捷方式、关联常见图片格式（写入 HKCU，复用程序内同一 ProgID "KanTu.ImageFile"，互不冲突）。
; 5. 卸载时彻底清理快捷方式与 HKCU 文件关联，并询问是否删除 %APPDATA%\KanTu 与 %LOCALAPPDATA%\KanTu 中的配置与缩略图缓存。

#define MyAppName "KanTu"
#define MyAppDisplayName "KanTu 看图器"
#define MyAppExeName "KanTu.exe"
#define MyAppPublisher "KanTu contributors"
#define MyAppURL "https://github.com/hysj070112-max/KanTu"
#define MyProgId "KanTu.ImageFile"

; 从单一版本源 ..\kantu\__init__.py 动态读取 __version__（同时支持命令行 /DMyAppVersion=... 传入）
#ifndef MyAppVersion
  #define InitFilePath AddBackslash(SourcePath) + "..\kantu\__init__.py"
  #define InitFileHandle FileOpen(InitFilePath)
  #define ParsedVersion ""
  #if InitFileHandle
    #sub ParseVersionLine
      #define CurLine Trim(FileRead(InitFileHandle))
      #if Pos("__version__", CurLine) == 1
        #define Quote1 Pos('"', CurLine)
        #if Quote1 > 0
          #define TailStr Copy(CurLine, Quote1 + 1, Len(CurLine) - Quote1)
          #define Quote2 Pos('"', TailStr)
          #if Quote2 > 0
            #define ParsedVersion Copy(TailStr, 1, Quote2 - 1)
          #endif
        #endif
      #endif
    #endsub
    #for {0; !FileEof(InitFileHandle); 0} ParseVersionLine
    #expr FileClose(InitFileHandle)
  #endif
  #if ParsedVersion != ""
    #define MyAppVersion ParsedVersion
  #else
    #error "无法从 ..\kantu\__init__.py 解析 __version__"
  #endif
#endif

[Setup]
AppId={{7B8D4F12-6C3E-4E9B-9A51-8E2C4D6F91A3}
AppName={#MyAppDisplayName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppDisplayName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppDisplayName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
#if VER >= 0x06030000
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
#else
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64
#endif
OutputDir=Output
OutputBaseFilename=KanTu-Setup-{#MyAppVersion}-x64
SetupIconFile=..\kantu\resources\icons\kantu.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppDisplayName}
VersionInfoVersion={#MyAppVersion}.0
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppDisplayName} Setup
VersionInfoProductName={#MyAppDisplayName}
VersionInfoProductTextVersion={#MyAppVersion}
ChangesAssociations=yes
CloseApplications=yes
WizardStyle=modern
ShowLanguageDialog=auto
Compression=lzma2/fast
SolidCompression=yes

[Languages]
Name: "chinesesimplified"; MessagesFile: "compiler:Default.isl,ChineseSimplified.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
chinesesimplified.FileAssocGroup=文件关联：
english.FileAssocGroup=File associations:
chinesesimplified.AssocCommonImages=关联常见图片、相机 RAW 与漫画格式（写入当前用户 HKCU，与程序内文件关联互通）(&F)
english.AssocCommonImages=&Associate common image, camera RAW, and manga formats (per-user HKCU)
chinesesimplified.ConfirmRemoveUserData=是否同时删除 KanTu 的个人配置文件与缩略图磁盘缓存？%n%n• 配置目录：%APPDATA%\KanTu%n• 缩略图缓存：%LOCALAPPDATA%\KanTu%n%n（若计划重新安装并保留自定义快捷键与收藏夹，请选择“否”。）
english.ConfirmRemoveUserData=Do you also want to delete your KanTu configuration and thumbnail disk cache?%n%n• Config: %APPDATA%\KanTu%n• Thumbnail cache: %LOCALAPPDATA%\KanTu%n%n(Choose "No" if you plan to reinstall and keep your custom shortcuts and bookmarks.)

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "associmages"; Description: "{cm:AssocCommonImages}"; GroupDescription: "{cm:FileAssocGroup}"

[Files]
Source: "..\dist\KanTu\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
#if FileExists(AddBackslash(SourcePath) + "..\LICENSE")
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion
#endif
#if FileExists(AddBackslash(SourcePath) + "..\THIRD_PARTY_LICENSES.md")
Source: "..\THIRD_PARTY_LICENSES.md"; DestDir: "{app}"; Flags: ignoreversion
#endif

[Icons]
Name: "{autoprograms}\{#MyAppDisplayName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"
Name: "{autodesktop}\{#MyAppDisplayName}"; Filename: "{app}\{#MyAppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Registry]
; 与 kantu/app/file_assoc.py 严格共用同一套 HKCU ProgID ("KanTu.ImageFile") 与 RegisteredApplications 结构
Root: HKCU; Subkey: "Software\Classes\{#MyProgId}"; ValueType: string; ValueName: ""; ValueData: "KanTu 看图器图片"; Flags: uninsdeletekey; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\{#MyProgId}"; ValueType: string; ValueName: "FriendlyTypeName"; ValueData: "KanTu 看图器图片"; Flags: uninsdeletekey; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\{#MyProgId}\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: """{app}\_internal\kantu\resources\icons\kantu.ico"",0"; Flags: uninsdeletekey; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\{#MyProgId}\shell\open"; ValueType: string; ValueName: "FriendlyAppName"; ValueData: "{#MyAppDisplayName}"; Flags: uninsdeletekey; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\{#MyProgId}\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Flags: uninsdeletekey; Tasks: associmages

Root: HKCU; Subkey: "Software\KanTu"; Flags: uninsdeletekey; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities"; ValueType: string; ValueName: "ApplicationName"; ValueData: "{#MyAppDisplayName}"; Flags: uninsdeletekey; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities"; ValueType: string; ValueName: "ApplicationDescription"; ValueData: "KanTu 本地高性能图片查看器"; Flags: uninsdeletekey; Tasks: associmages
Root: HKCU; Subkey: "Software\RegisteredApplications"; ValueType: string; ValueName: "KanTu"; ValueData: "Software\KanTu\Capabilities"; Flags: uninsdeletevalue; Tasks: associmages

; 23 种支持关联扩展名（与 kantu/app/file_assoc.py 中 ALL_ASSOCIABLE_EXTENSIONS 完全一致）
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jpg"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.jpg\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".jpeg"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.jpeg\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".png"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.png\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".bmp"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.bmp\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".gif"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.gif\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".webp"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.webp\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".tif"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.tif\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".tiff"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.tiff\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".ico"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.ico\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".svg"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.svg\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".tga"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.tga\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".psd"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.psd\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".heic"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.heic\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".heif"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.heif\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".avif"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.avif\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".rw2"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.rw2\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".cr2"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.cr2\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".nef"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.nef\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".arw"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.arw\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".dng"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.dng\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".cbz"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.cbz\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".cb7"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.cb7\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\KanTu\Capabilities\FileAssociations"; ValueType: string; ValueName: ".cbr"; ValueData: "{#MyProgId}"; Flags: uninsdeletevalue; Tasks: associmages
Root: HKCU; Subkey: "Software\Classes\.cbr\OpenWithProgids"; ValueType: string; ValueName: "{#MyProgId}"; ValueData: ""; Flags: uninsdeletevalue; Tasks: associmages

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppDisplayName, '&', '&&')}}"; Flags: nowait postinstall skipifsilent

[Code]
procedure CleanRuntimeHkcuAssociations();
var
  Exts: array[0..22] of String;
  I: Integer;
begin
  Exts[0] := '.jpg';
  Exts[1] := '.jpeg';
  Exts[2] := '.png';
  Exts[3] := '.bmp';
  Exts[4] := '.gif';
  Exts[5] := '.webp';
  Exts[6] := '.tif';
  Exts[7] := '.tiff';
  Exts[8] := '.ico';
  Exts[9] := '.svg';
  Exts[10] := '.tga';
  Exts[11] := '.psd';
  Exts[12] := '.heic';
  Exts[13] := '.heif';
  Exts[14] := '.avif';
  Exts[15] := '.rw2';
  Exts[16] := '.cr2';
  Exts[17] := '.nef';
  Exts[18] := '.arw';
  Exts[19] := '.dng';
  Exts[20] := '.cbz';
  Exts[21] := '.cb7';
  Exts[22] := '.cbr';

  for I := 0 to High(Exts) do
  begin
    RegDeleteValue(HKCU, 'Software\Classes\' + Exts[I] + '\OpenWithProgids', '{#MyProgId}');
  end;

  RegDeleteValue(HKCU, 'Software\RegisteredApplications', 'KanTu');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\KanTu');
  RegDeleteKeyIncludingSubkeys(HKCU, 'Software\Classes\{#MyProgId}');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  RoamingDir: String;
  LocalDir: String;
  HasUserData: Boolean;
begin
  if CurUninstallStep = usUninstall then
  begin
    // 确保即便用户在安装后通过程序内部“设置 -> 文件关联”注册过 HKCU 关联，卸载时也能彻底清除不留残余
    CleanRuntimeHkcuAssociations();

    RoamingDir := ExpandConstant('{userappdata}\KanTu');
    LocalDir := ExpandConstant('{localappdata}\KanTu');
    HasUserData := DirExists(RoamingDir) or DirExists(LocalDir);

    if HasUserData and (not UninstallSilent()) then
    begin
      if SuppressibleMsgBox(
        ExpandConstant('{cm:ConfirmRemoveUserData}'),
        mbConfirmation,
        MB_YESNO or MB_DEFBUTTON2,
        IDNO
      ) = IDYES then
      begin
        if DirExists(RoamingDir) then
          DelTree(RoamingDir, True, True, True);
        if DirExists(LocalDir) then
          DelTree(LocalDir, True, True, True);
      end;
    end;
  end;
end;
