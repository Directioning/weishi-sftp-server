# -*- coding: utf-8 -*-
"""从 1.9.11 说明书生成 1.9.12 版：
- 封面与文档版本号
- 5.4.1 之后新增 5.4.2「流量统计与三级并发限制」正文小节
- 5.9 系统设置里补「全站并发上限」说明
- 11.4 校验表（新增 1.9.12 行，1.9.11 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.11.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.12.html"

EXE_SIZE = "13,119,817"
EXE_HASH = "182E885419D6F0B82B2AEBF1BE3114C2060D35A5DAB9A0FFE83FCC7BE74C9535"
SETUP_SIZE = "51,319,972"
SETUP_HASH = "42C71F115219AB17BFB247EF54BE1110FC1E6F34AB1A4076A5EA22979580B052"

OLD_EXE_SIZE = "13,108,960"
OLD_EXE_HASH = "94AA11D274D39D97E396B4340DF11A92FB84FDF5E9A2ECDD5766BA469B0B46D3"
OLD_SETUP_SIZE = "51,310,515"
OLD_SETUP_HASH = "F929F0519D65038EE8A495504341C0E67F236889881AC595B20C0409A1C469C5"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:60])
        return False
    html = html.replace(old, new, count)
    return True


# ---- 封面 / 文档版本
sub("<title>唯识科技SFTP 使用说明书 1.9.11</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.12</title>")
sub("文档版本：V2.5（对应软件 1.9.11）", "文档版本：V2.6（对应软件 1.9.12）")

# ---- 5.4.1 之后补「流量统计与三级并发限制」正文
section = """<h2>5.4.2 流量统计与三级并发限制（1.9.12 新增）</h2>
<p>1.9.12 补上两件运维天天要问的事：<strong>这个账号这个月传了多少</strong>，以及
<strong>一共有多少人连着</strong>。两件事都要在传输层计数，所以放在同一版做。</p>
<h3>账号流量统计</h3>
<ul>
  <li>入口：左侧导航「流量统计」。页面顶部是今日 / 本月的上传与下载合计、今日有流量的账号数、当前在线连接数与全站上限。</li>
  <li>中间的「近 N 天全站趋势」表格按天列出上传、下载与合计，右上角可切换近 7 / 30 / 90 天。</li>
  <li>下面的「按账号统计」按今日流量降序排列，列出每个账号的今日与本月上下行，SFTP 与 FTP / FTPS <strong>合计</strong>；顶部搜索框可按账号名过滤。</li>
  <li>账号编辑页也能直接看到该账号的今日与本月流量，不用再切到流量页找。</li>
  <li><strong>统计口径</strong>：单个文件传输结束时记一次账（上传、下载分别记字节数），不做每一个数据块的累加，
      所以不会因为大量小文件把数据库写满；内存里按「账号 + 日期」攒，攒够 4 MB 或距上次落库超过 30 秒写一次数据库，
      服务关停前会强制刷盘，重启不丢数。</li>
  <li>页面显示的是「已落库 + 尚未落库」的合计值，不会因为账本还没刷盘就少显示一截；流量页底部会显示还有多少组增量待写库。</li>
  <li>数据按自然日归档，只保留日表，月度和区间都由日表汇总，不额外维护月表，避免两个口径对不上；超过 400 天的记录每天最多清理一次。</li>
  <li>统计失败不影响传输：落库写不进去时只记日志，内存账本保留，下一轮继续尝试。</li>
</ul>
<h3>三级并发限制</h3>
<ul>
  <li>并发上限分<strong>三级</strong>：账号 → 账号组 → 全站。登录时逐级检查，任一级到顶就拒绝，并在审计里写清是哪一级、上限多少。</li>
  <li><strong>跨协议合计</strong>：同一账号的 SFTP 与 FTP / FTPS 连接算在一起。以前两个协议各算各的，
      「账号上限 3」时开三个 SFTP 再开三个 FTP 也能过，现在不会。</li>
  <li>账号级：账号编辑页的「最大并发连接」，留空或 0 时回落到系统设置里的单账号默认值。</li>
  <li>账号组级：账号组表单新增「组并发连接上限」，0 表示不限；限制的是这个组里所有账号加起来的同时在线数。</li>
  <li>全站级：系统设置 → 访问与并发 → 「全站并发上限」，0 表示不限，用来给整台服务器的连接总数兜底。</li>
  <li>任一级填 0 就是该级不限，可以只开其中一两级；拒绝文案分别是
      「该账号并发连接已达上限 N」「所属账号组并发连接已达上限 N」「全站并发连接已达上限 N」。</li>
</ul>

"""
sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")
# 目录补一条
sub("      <li>批量操作与权限模板（1.9.11 新增）</li>",
    "      <li>批量操作与权限模板（1.9.11 新增）</li>\n      <li>流量统计与三级并发限制（1.9.12 新增）</li>")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.11）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.11.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            ) % (OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.12）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.12.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.11，历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.11.exe（历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH,
     OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.11.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.12.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.11</strong></td>'
row = ('<tr><td><strong>1.9.12</strong></td><td>2026-12-27</td>'
       '<td>账号流量统计：按自然日记录每个账号的上传与下载字节数，新增「流量统计」页看今日 / 本月与近 7·30·90 天趋势；'
       '并发限制升级为账号 → 账号组 → 全站三级，判定跨 SFTP 与 FTP 合计，账号组新增组并发上限、设置页新增全站并发上限</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.11 · 2026-12-27 · 账号批量操作与权限模板</h3>"
detail = """<h3>1.9.12 · 2026-12-27 · 账号流量统计与三级并发限制</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>账号流量统计</strong>：新增 <code>traffic_daily(username, day, up_bytes, down_bytes)</code> 表与 <code>app/limits.py</code> 里的内存账本，
      单个文件传输结束时按账号记一次上传 / 下载字节数（SFTP 在文件句柄关闭时、FTP 在被追踪文件关闭时），
      攒够 4 MB 或距上次落库超过 30 秒写库一次，落库只扣「确实写成功」的部分，服务关停前强制刷盘。对应 1.9.3 审查意见 #29。</li>
  <li><strong>「流量统计」页</strong>：今日 / 本月上下行合计、今日有流量账号数、在线连接数与全站上限；
      近 7 / 30 / 90 天全站逐日趋势；按账号表格按今日流量降序，SFTP 与 FTP 合计，支持按账号搜索。页面数字包含尚未落库的增量。</li>
  <li><strong>账号页显示流量</strong>：账号编辑页直接显示该账号今日与本月上传 / 下载，并说明统计口径。</li>
  <li><strong>三级并发限制</strong>：新增跨协议会话登记表（<code>sid → 协议 / 账号 / 组 ID</code>），SFTP 与 FTP 登录登记、断开反注册，
      判定按<strong>账号 → 账号组 → 全站</strong>逐级进行，同一账号两种协议的连接一起算，逐级给出具体拒绝原因。对应 1.9.3 审查意见 #31。</li>
  <li><strong>组并发上限</strong>：<code>groups</code> 表新增 <code>max_sessions</code>（老库启动时自动补列，默认 0 不限），账号组表单新增「组并发连接上限」字段。</li>
  <li><strong>全站并发上限</strong>：新增设置项 <code>max_sessions_global</code>（默认 0 不限），设置页可改，保存时校验 0-1000。</li>
  <li><strong>审计</strong>：被拒登录写 <code>login_denied</code>，明细里直接写明是哪一级上限、上限值多少。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>数据库新增 <code>traffic_daily</code> 表与索引，<code>groups</code> 表自动补 <code>max_sessions</code> 列，启动时完成，已有账号与组不受影响。</li>
  <li>已有配置不会自动开启任何上限：组并发上限默认 0、全站并发上限默认 0，升级后行为与 1.9.11 一致，需要时再逐级设置。</li>
  <li>流量统计从升级之后开始记录，历史流量无法回溯（之前版本没有保存这项数据）。</li>
  <li>覆盖安装即可，配置文件格式未变。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
