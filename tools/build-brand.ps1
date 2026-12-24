<#
.SYNOPSIS
    换品牌打包：把“唯识科技SFTP”替换成客户自己的产品名与公司名，然后重新编译 exe 与安装包。

.DESCRIPTION
    修改三处编译期信息：
      app\config.py         APP_NAME + 品牌默认值（运行时还可在管理台“品牌与外观”里再改）
      version_info.txt      exe 属性里的公司名、文件说明、产品名
      installer.iss         安装包标题、发布者、开始菜单/卸载项名称

    保留不变的：程序文件名 WeishiFTP.exe、Windows 服务名 WeishiFTP、默认安装目录、数据目录。
    原因：这些是升级与数据兼容的锚点，改名会导致老版本无法覆盖升级、数据目录对不上。

.EXAMPLE
    .\tools\build-brand.ps1 -ProductName "星辰文件交换平台" -Company "星辰科技" -Tagline "安全文件流转" -Kicker "STAR SECURE TRANSFER" -Build
#>
param(
    [Parameter(Mandatory = $true)][string]$ProductName,
    [Parameter(Mandatory = $true)][string]$Company,
    [string]$Tagline = "安全文件传输",
    [string]$Kicker = "",
    [switch]$Build
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$config = Join-Path $root "app\config.py"
$verInfo = Join-Path $root "version_info.txt"
$iss = Join-Path $root "installer.iss"

foreach ($f in @($config, $verInfo, $iss)) {
    if (-not (Test-Path $f)) { throw "找不到文件：$f" }
}

function Set-FileText([string]$path, [string]$text) {
    Set-Content -LiteralPath $path -Value $text -NoNewline -Encoding utf8
}

function Esc([string]$s) { $s -replace '([\\"])', '\$1' }

Write-Host "== 换品牌：$ProductName / $Company =="

# 1) app/config.py
$t = Get-Content -LiteralPath $config -Raw -Encoding utf8
$t = [regex]::Replace($t, 'APP_NAME = "[^"]*"', 'APP_NAME = "' + (Esc $ProductName) + '"')
$t = [regex]::Replace($t, '"brand_product": [^,\r\n]*', '"brand_product": APP_NAME')
$t = [regex]::Replace($t, '"brand_company": "[^"]*"', '"brand_company": "' + (Esc $Company) + '"')
$t = [regex]::Replace($t, '"brand_tagline": "[^"]*"', '"brand_tagline": "' + (Esc $Tagline) + '"')
if ($Kicker) {
    $t = [regex]::Replace($t, '"brand_kicker": "[^"]*"', '"brand_kicker": "' + (Esc $Kicker) + '"')
}
Set-FileText $config $t
Write-Host "  已更新 app/config.py"

# 2) version_info.txt
$t = Get-Content -LiteralPath $verInfo -Raw -Encoding utf8
$t = [regex]::Replace($t, "StringStruct\('CompanyName', '[^']*'\)", "StringStruct('CompanyName', '" + $Company + "')")
$t = [regex]::Replace($t, "StringStruct\('FileDescription', '[^']*'\)", "StringStruct('FileDescription', '" + $ProductName + "')")
$t = [regex]::Replace($t, "StringStruct\('ProductName', '[^']*'\)", "StringStruct('ProductName', '" + $ProductName + "')")
Set-FileText $verInfo $t
Write-Host "  已更新 version_info.txt"

# 3) installer.iss
$t = Get-Content -LiteralPath $iss -Raw -Encoding utf8
$t = [regex]::Replace($t, '#define MyAppName "[^"]*"', '#define MyAppName "' + $ProductName + '"')
$t = [regex]::Replace($t, '#define MyAppPublisher "[^"]*"', '#define MyAppPublisher "' + $Company + '"')
$t = $t -replace 'VersionInfoVersion=[0-9.]+', 'VersionInfoVersion={#MyAppVersion}'
$t = $t -replace 'VersionInfoProductVersion=[0-9.]+', 'VersionInfoProductVersion={#MyAppVersion}'
Set-FileText $iss $t
Write-Host "  已更新 installer.iss"

if (-not $Build) {
    Write-Host ""
    Write-Host "仅修改了源文件。加 -Build 参数可直接编译，或在项目根目录执行："
    Write-Host "  .\tools\py38\python.exe -m PyInstaller --noconfirm build.spec"
    Write-Host '  & "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer.iss'
    exit 0
}

Push-Location $root
try {
    Write-Host "== 编译 exe =="
    & ".\tools\py38\python.exe" -m PyInstaller --noconfirm build.spec | Select-Object -Last 3
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 编译失败" }

    Write-Host "== 编译安装包 =="
    $iscc = "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
    if (-not (Test-Path $iscc)) { throw "找不到 Inno Setup：$iscc" }
    & $iscc "installer.iss" | Select-Object -Last 3
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup 编译失败" }

    $exe = Get-Item "dist\WeishiFTP.exe"
    $setup = Get-ChildItem "dist\WeishiFTP-Setup-*.exe" | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    Write-Host ""
    Write-Host "完成："
    "  {0}  {1:N0} 字节  SHA256 {2}" -f $exe.Name, $exe.Length, (Get-FileHash $exe.FullName -Algorithm SHA256).Hash
    "  {0}  {1:N0} 字节  SHA256 {2}" -f $setup.Name, $setup.Length, (Get-FileHash $setup.FullName -Algorithm SHA256).Hash
}
finally {
    Pop-Location
}
