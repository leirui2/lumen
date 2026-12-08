# 在本地验证 Inno Setup 能否编译出安装包。
# 需要本机装有 Inno Setup 6： https://jrsoftware.org/isdl.php
#
# 用法（先构建 dist\Lumen）：
#   $env:LUMEN_BUILD_MODE="onedir"
#   python -m PyInstaller lumen.spec --noconfirm --clean --distpath dist
#   powershell -File packaging\windows\test_installer.ps1

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")

$candidates = @(
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe",
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
)
$iscc = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1

if (-not $iscc) {
    Write-Host "未找到 Inno Setup 6。"
    Write-Host "下载: https://jrsoftware.org/isdl.php"
    Write-Host "或:   winget install JRSoftware.InnoSetup"
    exit 2
}
Write-Host "ISCC: $iscc"

if (-not (Test-Path "dist\Lumen\Lumen.exe")) {
    Write-Host "缺少 dist\Lumen\Lumen.exe，请先执行 onedir 构建"
    exit 3
}

& $iscc "/DMyAppVersion=0.1.0-test" `
        "/DMySourceDir=$((Resolve-Path 'dist\Lumen').Path)" `
        "packaging\windows\installer.iss"
if ($LASTEXITCODE -ne 0) {
    Write-Host "ISCC 失败: $LASTEXITCODE"
    exit $LASTEXITCODE
}

Get-ChildItem dist\*.exe | Where-Object { $_.Name -like "*setup*" } |
    ForEach-Object { Write-Host ("产物: {0}  {1:N1} MB" -f $_.Name, ($_.Length/1MB)) }
