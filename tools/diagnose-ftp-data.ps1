# 在“服务器”上运行，排查 FTP 被动模式连不上（150 后超时/拒绝）
# 用法：pwsh -File .\diagnose-ftp-data.ps1 -FtpPort 21 -PassiveStart 30000 -PassiveEnd 30009
param(
    [int]$FtpPort = 21,
    [int]$PassiveStart = 30000,
    [int]$PassiveEnd = 30009
)

Write-Host "=== 1. 网络位置（决定防火墙配置文件） ===" -ForegroundColor Cyan
Get-NetConnectionProfile | Select-Object Name, InterfaceAlias, NetworkCategory | Format-Table -AutoSize

Write-Host "=== 2. 服务监听情况 ===" -ForegroundColor Cyan
$listen = Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
    Where-Object { $_.LocalPort -eq $FtpPort -or ($_.LocalPort -ge $PassiveStart -and $_.LocalPort -le $PassiveEnd) }
if ($listen) {
    $listen | Select-Object LocalAddress, LocalPort, OwningProcess | Sort-Object LocalPort | Format-Table -AutoSize
    Write-Host "LocalAddress 必须是 0.0.0.0 或路由器映射到的那个内网 IP。" -ForegroundColor DarkGray
} else {
    Write-Host "没有发现 FTP/被动端口在监听：FTP 服务可能没启动，或端口被改过。" -ForegroundColor Yellow
}

Write-Host "=== 3. 防火墙里的唯识科技规则 ===" -ForegroundColor Cyan
$rules = Get-NetFirewallRule -ErrorAction SilentlyContinue |
    Where-Object { $_.DisplayName -like '*唯识科技SFTP*' }
if ($rules) {
    foreach ($r in $rules) {
        $pf = $r | Get-NetFirewallPortFilter
        "{0} | 方向={1} 动作={2} 启用={3} 配置={4} 端口={5}" -f `
            $r.DisplayName, $r.Direction, $r.Action, $r.Enabled, $r.Profile, ($pf.LocalPort -join ',')
    }
    Write-Host "配置(Profile)必须覆盖当前网络位置；当前是 Public 而规则只有 Domain/Private 时，被动端口会被静默丢弃。" -ForegroundColor DarkGray
} else {
    Write-Host "没有找到唯识科技SFTP 相关规则（安装时可能没勾选放行）。" -ForegroundColor Yellow
}

Write-Host "=== 4. 本机直连被动端口 ===" -ForegroundColor Cyan
Write-Host "注意：只有 FileZilla 正在“读取目录列表”的瞬间，被动端口才处于监听，建议边点 FileZilla 边看第 2 步。" -ForegroundColor DarkGray

Write-Host "=== 5. 最近一次被动端口绑定记录（需 1.7.0 新版） ===" -ForegroundColor Cyan
$logPath = Join-Path $env:ProgramData 'WeishiFTP\app.log'
if (Test-Path $logPath) {
    Get-Content $logPath -Tail 400 | Select-String '被动数据通道' | Select-Object -Last 5 | ForEach-Object { $_.Line }
} else {
    Write-Host "未找到 $logPath（数据目录可能不在默认位置）。" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "=== 结论怎么读 ===" -ForegroundColor Cyan
Write-Host "· 第 2 步看到 0.0.0.0:被动端口 在监听，但外网 20 秒超时 → 路由器没有把被动端口段映射到本机（只映射控制端口不够）。"
Write-Host "· 第 2 步监听地址是某个内网 IP，且和路由器映射目标不一致 → 在设置里把监听地址改为 0.0.0.0。"
Write-Host "· 第 3 步配置是 Domain/Private，而第 1 步显示 Public → 需补一条覆盖 Public 的放行规则。"
Write-Host "· 路由器只支持单端口映射 → 把“被动端口起止”设成同一个端口，只映射它。"
