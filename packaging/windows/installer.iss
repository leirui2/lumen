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

[Types]
Name: "standalone"; Description: "独立安装（仅 Lumen）"
Name: "replaceviewer"; Description: "替换系统看图软件（关联图片 / DICOM / RAW）"; Flags: iscustom

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "附加任务:"
; 设为默认看图程序：把扩展名指向 Lumen 的专属 ProgID。
;
; 注意：Windows 出于安全设计**不允许程序静默抢走"默认应用"**
; （UserChoice 的 Hash 由系统校验，程序算错了会被系统删掉）。
; 所以这里能做到的是"右键 → 打开方式 → Lumen" 一等公民 + 双击可用；
; 想让它成为真正的默认，还要在 设置 → 默认应用 里点一下。
; 安装完会自动打开那个设置页引导用户。
Name: "associate"; Description: "关联图片与 DICOM 文件（设为默认打开方式）"; GroupDescription: "附加任务:"; Flags: checkedonce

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
; ---- 专属 ProgID（不覆盖系统自带的 .jpg 等，随时可改回）----
Root: HKCU; Subkey: "Software\Classes\Lumen.Image"; ValueType: string; ValueName: ""; ValueData: "Lumen 图片"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Image\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#MyAppExeName},0"; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Image\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Dcm"; ValueType: string; ValueName: ""; ValueData: "Lumen DICOM"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Dcm\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#MyAppExeName},0"; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Dcm\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Raw"; ValueType: string; ValueName: ""; ValueData: "Lumen RAW"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Raw\DefaultIcon"; ValueType: string; ValueName: ""; ValueData: "{app}\{#MyAppExeName},0"; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\Lumen.Raw\shell\open\command"; ValueType: string; ValueName: ""; ValueData: """{app}\{#MyAppExeName}"" ""%1"""; Tasks: associate

; ---- 扩展名 → Lumen 的 ProgID ----
; 只写 HKCU，不动 HKLM：无需管理员权限，不影响别的用户。
; 卸载时 uninsdeletekey 会清掉。
;
; 用 Preprocessor 逐项展开（Inno Setup 没有原生的"列表循环"）。
#define ExtToProgId(Ext, ProgId) "Root: HKCU; Subkey: \"Software\Classes\{#Ext}\"; ValueType: string; ValueName: \"\"; ValueData: \"{#ProgId}\"; Flags: uninsdeletekey; Tasks: associate"

[Registry]
Root: HKCU; Subkey: "Software\Classes\.jpg"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.jpeg"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.jpe"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.jfif"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.png"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.bmp"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.dib"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.gif"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.webp"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.tif"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.tiff"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.ico"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.tga"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.psd"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.heic"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.heif"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.avif"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.jxl"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.svg"; ValueType: string; ValueName: ""; ValueData: "Lumen.Image"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.dcm"; ValueType: string; ValueName: ""; ValueData: "Lumen.Dcm"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.dicom"; ValueType: string; ValueName: ""; ValueData: "Lumen.Dcm"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.ima"; ValueType: string; ValueName: ""; ValueData: "Lumen.Dcm"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.dc3"; ValueType: string; ValueName: ""; ValueData: "Lumen.Dcm"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.cr2"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.cr3"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.nef"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.arw"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.raf"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.orf"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.rw2"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.pef"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.dng"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate
Root: HKCU; Subkey: "Software\Classes\.srw"; ValueType: string; ValueName: ""; ValueData: "Lumen.Raw"; Flags: uninsdeletekey; Tasks: associate

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "立即启动 {#MyAppName}"; Flags: nowait postinstall skipifsilent
; 装完引导去「默认应用」设置页，把 Lumen 设为真正的默认看图程序
;
; 🔴 三个坑叠在一起，这里一次说清：
;
; 1) 不能裸写 Filename: "ms-settings:defaultapps"。
;    Inno Setup 的 [Run] 默认用 CreateProcess 启动，CreateProcess 只认
;    **文件路径**，不认协议 URI（ms-settings: 由 ShellExecute 处理）→
;    "CreateProcess failed; code 2 / 系统找不到指定的文件"。
;
; 2) 包一层 explorer.exe 时，**不能用 {sys}**。
;    {sys} = C:\Windows\system32，而 explorer.exe **不在那里**。
;    本机实测：
;      C:\Windows\explorer.exe            → 存在
;      C:\Windows\system32\explorer.exe   → 不存在   ← 0.1.2 就栽在这
;    {win} = C:\Windows 才对。
;
; 3) 最终采用 **shellexec**：让 Inno Setup 自己用 ShellExecute 启动，
;    直接把协议 URI 交给系统解析。这样既不依赖 explorer.exe 的路径，
;    也不受 CreateProcess 限制。
Filename: "ms-settings:defaultapps"; Description: "去「默认应用」把 Lumen 设为默认看图程序"; Flags: postinstall skipifsilent shellexec nowait
