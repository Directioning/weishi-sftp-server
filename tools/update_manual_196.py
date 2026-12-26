# -*- coding: utf-8 -*-
"""把说明书从 1.9.5 更新到 1.9.6：服务稳定性、磁盘保护、自动备份、证书提醒。"""
from pathlib import Path

DOCS = Path(r"C:\Users\EDY\Doubao\chats\2026-11-24\new-chat\SFTP-Server\docs")
SRC = DOCS / "唯识科技SFTP-使用说明书-1.9.5.html"
OUT = DOCS / "唯识科技SFTP-使用说明书-1.9.6.html"
html = SRC.read_text(encoding="utf-8")

EXE_SIZE = "13,064,499"
EXE_SHA = "B58D7D265AF1908077B233E497D843D8AC849D46B7488AD899F9F905579ACE5D"
SETUP_SIZE = "51,263,286"
SETUP_SHA = "29715594238F3CD1FF3BF3A40EBB391B11E90BBF906F2A360444870ECB64D284"


def rep(old, new, count=1):
    global html
    assert old in html, old[:80]
    html = html.replace(old, new, count)


rep("<title>唯识科技SFTP 使用说明书 1.9.5</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.6</title>")
rep("文档版本：V1.9（对应软件 1.9.5）", "文档版本：V2.0（对应软件 1.9.6）")

# ---------- 11.4 版本与文件校验
rep('  <tr><td>WeishiFTP.exe（1.9.5）</td>',
    '  <tr><td>WeishiFTP.exe（1.9.6）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.6.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.5，历史）</td>' % (EXE_SIZE, EXE_SHA, SETUP_SIZE, SETUP_SHA))
rep('<tr><td>WeishiFTP-Setup-1.9.5.exe</td>', '<tr><td>WeishiFTP-Setup-1.9.5.exe（历史）</td>')
rep('校验命令：<code>Get-FileHash .\\WeishiFTP-Setup-1.9.5.exe -Algorithm SHA256</code>',
    '校验命令：<code>Get-FileHash .\\WeishiFTP-Setup-1.9.6.exe -Algorithm SHA256</code>')

# ---------- 12.2 版本总览
rep('<tr><td><strong>1.9.5</strong></td><td>2026-12-26</td>',
    '<tr><td><strong>1.9.6</strong></td><td>2026-12-26</td>'
    '<td>后台维护改为可停止可观测的调度器（回收站/日志保留/自动备份/磁盘检查四项各自留痕），'
    '新增磁盘低空间写保护、每日自动备份与证书到期提醒，管理台 HTTPS 收紧到 TLS 1.2 以上</td></tr>\n'
    '  <tr><td>1.9.5</td><td>2026-12-26</td>')

# ---------- 12.3 各版本明细：补 1.9.6
DETAIL = '''<h3>1.9.6 · 2026-12-26 · 服务稳定性、磁盘保护与自动备份</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>后台维护可停止、可观测</strong>：原来的维护是一个睡 1 小时的裸线程，停不掉也看不到它在干什么。现在改成调度器，四个任务（回收站清理、日志保留、每日自动备份、磁盘检查）分别记录上次运行时间、耗时、结果与最近错误，总览页和设置页都能直接看；某个任务出错不影响其它任务，连续失败 3 轮会在总览页红条提示；关停服务时会先停下维护线程再关数据库，不再挂住。</li>
  <li><strong>磁盘低空间保护</strong>：写入前先看目标目录所在磁盘还剩多少空间，低于阈值（默认 2048 MB，可在「系统设置 → 磁盘保护与自动备份」调整）直接拒绝上传/覆盖，并给出「剩余 X MB，保护阈值 Y MB」的中文提示。SFTP 与 FTP 两条通道都生效，避免写到一半磁盘满把文件写坏、数据库也写不进去。阈值填 0 可关闭该保护。</li>
  <li><strong>每日自动备份</strong>：到设定小时后的第一次维护轮次自动备份一次，内容与「数据备份」页手动生成的完全相同（数据库、配置、必要密钥），落在数据目录 <code>backups\\</code>（目录名可改），默认保留 7 份并自动删除最旧的。当天只跑一次，重启不会重复备份；成功写 <code>auto_backup</code>、失败写 <code>auto_backup_fail</code> 审计。设置页可点「立即执行一次维护」立刻跑一轮。</li>
  <li><strong>证书到期提醒</strong>：设置页显示管理台证书的到期日与剩余天数，不足 30 天或已过期时给出提示。</li>
</ul>
<p><span class="tag">改进</span></p>
<ul>
  <li><strong>HTTPS 加密参数收紧</strong>：启用 HTTPS 时只允许 TLS 1.2 及以上，关闭压缩、禁用不安全重协商。需要对外网暴露时，仍建议在前面再放一层反向代理（Nginx / IIS ARR）做证书与访问控制。</li>
  <li><strong>同秒备份不再互相覆盖</strong>：手动「立即执行」与定时备份落在同一秒时，文件名自动加序号（<code>-2</code>、<code>-3</code>），不会出现备份份数永远是 1 的情况。</li>
  <li><strong>总览页新增「后台维护」卡片</strong>：运行状态、上次/下次执行时间、四个任务的结果、最近自动备份文件名、磁盘告警一屏可见。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>不改数据库表结构，升级后直接覆盖安装即可；新增的 5 个配置项（磁盘阈值、自动备份开关/小时/保留份数/目录）默认值即可用。</li>
  <li>自动备份默认开启（每天 3 点）。若机器在 3 点关机，会在开机后的第一次维护轮次补跑当天这一次。</li>
  <li>磁盘保护默认阈值 2048 MB。小容量测试机如被误拦，可把阈值调小或填 0。</li>
</ul>

'''
rep('<h2>12.3 各版本明细</h2>\n\n', '<h2>12.3 各版本明细</h2>\n\n' + DETAIL)

OUT.write_text(html, encoding="utf-8")
print("written", OUT.name, len(html))
