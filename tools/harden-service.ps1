param(
  [string]$ServiceName = "WeishiFTP",
  [string]$InstallDir = "D:\Program Files\WeishiFTP",
  [string]$DataDir = "$env:ProgramData\WeishiFTP",
  [string[]]$GroupRoots = @(),
  [string]$Account = "WeishiFTPsvc",
  [switch]$Apply
)
$ErrorActionPreference = "Stop"
Write-Host "唯识科技SFTP 服务低权限运行脚本"
Write-Host "服务：$ServiceName"
Write-Host "安装目录：$InstallDir"
Write-Host "数据目录：$DataDir"
Write-Host "服务账号：$Account"
if (-not $Apply) {
  Write-Host "`n当前为预演模式。确认无误后追加 -Apply 执行。" -ForegroundColor Yellow
  Write-Host "执行前请确认：服务账号需要对账号组根目录有修改权限；低权限账号无法自动写 Windows 防火墙规则，需保留防火墙自动封禁或改用特权计划任务。"
  exit 0
}

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { throw "请以管理员身份运行 PowerShell。" }

# 1. 创建/复用本地服务账号
$newPassword = ([Guid]::NewGuid().ToString("N").Substring(0,20) + "Aa1!")
$secure = ConvertTo-SecureString -String $newPassword -AsPlainText -Force
if (-not (Get-LocalUser -Name $Account -ErrorAction SilentlyContinue)) {
  New-LocalUser -Name $Account -Password $secure -Description "WeishiFTP low privilege service account" -PasswordNeverExpires | Out-Null
  $servicePwd = $newPassword
  Write-Host "已创建本地账号 $Account"
} else {
  $servicePwd = $env:WEISHI_SVC_PASSWORD
  if (-not $servicePwd) { throw "账号 $Account 已存在，请设置环境变量 WEISHI_SVC_PASSWORD 为其密码后重试。" }
  Write-Host "账号 $Account 已存在，使用 WEISHI_SVC_PASSWORD"
}

# 2. ACL：安装目录只读执行；数据目录与账号组根目录可修改
icacls $InstallDir /grant "${Account}:(OI)(CI)RX" /T | Out-Null
icacls $DataDir /grant "${Account}:(OI)(CI)M" /T | Out-Null
foreach ($root in $GroupRoots) {
  if (Test-Path -LiteralPath $root) {
    icacls $root /grant "${Account}:(OI)(CI)M" /T | Out-Null
    Write-Host "已授权账号组目录 $root"
  }
}

# 3. 服务账号切换（sc.exe 只设置登录身份）
sc.exe config $ServiceName obj= ".\$Account" password= "$servicePwd" | Out-Null
Write-Host "已把服务登录身份改为 .\$Account"
Write-Host "如果服务启动报 1069（登录失败），请到 secpol.msc → 本地策略 → 用户权限分配 → 作为服务登录，加入 $Account。" -ForegroundColor Yellow
Write-Host "低权限账号不能执行 netsh 防火墙封禁；请在管理台关闭“防火墙自动封禁”，或配置以 SYSTEM 运行的特权计划任务。" -ForegroundColor Yellow
Write-Host "完成后重启服务：Restart-Service $ServiceName"
