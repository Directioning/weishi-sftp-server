# 检查 FTP 控制端口与被动端口是否可以从当前网络连到服务器
# 用法（在客户端 Windows 上执行，管理员不需要）：
#   pwsh -File .\check-ftp-ports.ps1 -Target 198.51.100.20 -ControlPort 22221 -PassiveStart 30000 -PassiveEnd 30009
param(
    [Parameter(Mandatory = $true)][string]$Target,
    [int]$ControlPort = 21,
    [int]$PassiveStart = 30000,
    [int]$PassiveEnd = 30009,
    [int]$TimeoutMs = 2500
)

function Test-TcpPort {
    param([string]$Host, [int]$Port, [int]$TimeoutMs)
    $client = New-Object Net.Sockets.TcpClient
    try {
        $task = $client.ConnectAsync($Host, $Port)
        if ($task.Wait($TimeoutMs) -and $client.Connected) { return $true }
        return $false
    } catch {
        return $false
    } finally {
        $client.Close()
    }
}

Write-Host "目标 $Target，控制端口 $ControlPort" -ForegroundColor Cyan
$controlOk = Test-TcpPort -Host $Target -Port $ControlPort -TimeoutMs $TimeoutMs
Write-Host ("  {0} 控制端口 {1}" -f $(if ($controlOk) { "[通]" } else { "[不通]" }), $ControlPort) `
    -ForegroundColor $(if ($controlOk) { "Green" } else { "Red" })

$open = @()
$closed = @()
for ($p = $PassiveStart; $p -le $PassiveEnd; $p++) {
    if (Test-TcpPort -Host $Target -Port $p -TimeoutMs $TimeoutMs) { $open += $p } else { $closed += $p }
}

Write-Host ("被动端口 {0}-{1}：通 {2} 个，不通 {3} 个" -f $PassiveStart, $PassiveEnd, $open.Count, $closed.Count)
if ($open.Count) { Write-Host ("  可连：{0}" -f ($open -join ", ")) -ForegroundColor Green }
if ($closed.Count) { Write-Host ("  不可连：{0}" -f ($closed -join ", ")) -ForegroundColor Red }

Write-Host ""
if (-not $controlOk) {
    Write-Host "控制端口都不通：先检查路由器是否映射了控制端口、Windows 防火墙是否放行。" -ForegroundColor Yellow
} elseif ($closed.Count -eq 0) {
    Write-Host "控制端口与全部被动端口都通，FTP/FTPS 可正常列目录与传输。" -ForegroundColor Green
} else {
    Write-Host "控制端口通、部分被动端口不通：请在路由器上把 TCP 被动端口段整体映射到服务器内网 IP。" -ForegroundColor Yellow
    Write-Host "若路由器只能做单端口映射，可把服务端“被动端口起止”改成一行一个端口，例如 30000-30000。" -ForegroundColor Yellow
    Write-Host "注意：从内网访问自己的公网 IP 时，部分路由器不支持 NAT 回环，结果可能与外网实测不同。" -ForegroundColor DarkGray
}
