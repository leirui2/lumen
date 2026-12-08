; Lumen 流明 —— Windows 安装器（Inno Setup 6）
;
; 由 GitHub Actions 调用：
;   iscc /DMyAppVersion=0.1.0 /DMySourceDir=dist\Lumen packaging\windows\installer.iss
;
; 产物：Lumen-<version>-windows-x64-setup.exe

#ifndef MyAppVersion
  #define MyAppVersion "0.1.0"
#endif
#ifndef MySourceDir
  #define MySourceDir "dist\Lumen"
#endif

#define MyAppName "Lumen 流明"
#define MyAppShortName "Lumen"
#define MyAppPublisher "leirui2"
#define MyAppURL "https://github.com/leirui2/lumen"
#define MyAppExeName "Lumen.exe"

; .iss 位于 packaging\windows\，所以 LicenseFile / SetupIconFile / OutputDir
; 都要以仓库根为基准显式写 "..\..\"。
; （SourcePath 是 ISCC 的预定义只读变量，不能赋值，别想着改写它。）
#define RepoRoot "..\.."

[Setup]
AppId={{8F3A2C71-4B9E-4D62-9E1A-7C5D3B84F0A2}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
DefaultDirName={autopf}\{#MyAppShortName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
LicenseFile={#RepoRoot}\LICENSE
OutputDir={#RepoRoot}\dist
OutputBaseFilename=Lumen-{#MyAppVersion}-windows-x64-setup
SetupIconFile={#RepoRoot}\lumen\resources\lumen.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; 不需要管理员权限也能装到用户目录（无 UAC 弹窗）
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog

[Languages]
; Inno Setup 6 的 Languages 目录里没有 English.isl —— 英文就是 Default.isl
; 本身。简体中文在 6.x 也已并入 Default，无需额外文件。
; 想加其它语言时，从安装目录 Languages\ 下按实际文件名引用。
Name: "default"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"
Name: "associate"; Description: "关联图片与 DICOM 文件（打开方式）"; GroupDescription: "附加任务:"

[Files]
; MySourceDir 一律传绝对路径（CI 与本地脚本都把 dist\Lumen 解析成绝对路径），
; 因为 [Files] 的相对路径基准是 .iss 所在目录 packaging\windows\，
; 而不是仓库根，容易多踩一层目录。
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\卸载 {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; 文件关联：只写 HKCU，不污染系统级
Root: HKCU; Subkey: "Software\Classes\Lumen.Image"; ValueType: string; ValueName: ""; ValueData: "Lumen 图片"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Image\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#MyAppExeName},0"; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Image\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Dicom"; ValueType: string; ValueName: ""; ValueData: "Lumen DICOM"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Dicom\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#MyAppExeName},0"; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Dicom\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Tasks: associate

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
