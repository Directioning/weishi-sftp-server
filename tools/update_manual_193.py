# -*- coding: utf-8 -*-
"""把说明书从 1.9.2/V1.6 更新到 1.9.3/V1.7：审计日志一键加入来源白名单。"""
from pathlib import Path

SRC = Path(r"C:\Users\EDY\Doubao\chats\2026-11-24\new-chat\SFTP-Server\docs\唯识科技SFTP-使用说明书-1.9.2.html")
OUT = SRC.with_name("唯识科技SFTP-使用说明书-1.9.3.html")
html = SRC.read_text(encoding="utf-8")

EXE_SIZE = "13,036,512"
EXE_SHA = "E474B151B957622B71A319D70DF08DDF5D83280F052ABBC4ECA1281D214B0C28"
SETUP_SIZE = "51,236,730"
SETUP_SHA = "CBBF7A17E8883C9EC0C7DAAE68954332284D4667702F1C1709022C49B7420B15"


def rep(old, new, count=1):
    global html
    assert old in html, old[:60]
    html = html.replace(old, new, count)


rep("<title>唯识科技SFTP 使用说明书 1.9.2</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.3</title>")
rep("文档版本：V1.6（对应软件 1.9.2）",
    "文档版本：V1.7（对应软件 1.9.3）")

# ---------- 5.15 追加「一键加入」小节（插在「排查」小节之前）
ONE_CLICK = """<h3>最省事的做法：在审计日志里一键加入（1.9.3）</h3>
<p>看到 <code>geo_block</code> 记录后，不必再回设置页手抄 IP：打开<strong>审计日志</strong>，事件筛「地域拒绝」，被拦的那一行右侧新增「来源白名单」操作列，两个按钮：</p>
<table>
  <tr><th style="width:20%">按钮</th><th>写入内容</th><th>什么时候用</th></tr>
  <tr><td>加本 IP</td><td><code>该来源/32</code></td><td>来源是固定公网出口（公司专线、机房 EIP）</td></tr>
  <tr><td>加 /24</td><td><code>该来源所在网段/24</code></td><td>家用宽带、移动网络等出口会在同段内漂移</td></tr>
</table>
<p>点击后先弹确认框，确认即写入 <code>geo_allow.txt</code>（追加在文件末尾，并写一行注释记录加入时间与操作人），<strong>立即生效，无需重启</strong>，同时记一条 <code>settings_update</code> 审计。页面会自动回到你原来的筛选结果。</p>
<p>几种不会写入的情况，都有明确提示：</p>
<ul>
  <li>该 IP 已被现有条目覆盖（例如已有 <code>203.0.113.0/24</code>）→ 提示被哪条覆盖，不重复写入，白名单不会被堆成几十行。</li>
  <li>内网 / 回环 / 链路本地来源 → 本来就不受地域限制，提示无需加入。</li>
  <li>地域限制处于「关闭」状态 → 同样是无需加入；IPv6 来源亦不参与过滤。</li>
  <li>只读审计员看不到这一列，也无法通过接口写入（403）。</li>
</ul>
<p class="small">常见误区：把来源加到<strong>账号编辑页</strong>的「IP 白名单（账号级）」里，对 <code>geo_block</code> 无效——那是账号级收紧，管的是登录阶段。地域拦截请用本节的按钮或系统设置页的白名单。</p>

"""
rep('<h3>排查「IP 已经在里面还被拦」</h3>', ONE_CLICK + '<h3>排查「IP 已经在里面还被拦」</h3>')

# ---------- 11.4 校验表
rep('<tr><td>WeishiFTP.exe（1.9.2）</td>',
    '<tr><td>WeishiFTP.exe（1.9.3）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.3.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.2，历史）</td>' % (EXE_SIZE, EXE_SHA, SETUP_SIZE, SETUP_SHA))
rep('<tr><td>WeishiFTP-Setup-1.9.2.exe</td>', '<tr><td>WeishiFTP-Setup-1.9.2.exe（历史）</td>')
rep('校验命令：<code>Get-FileHash .\\WeishiFTP-Setup-1.9.2.exe -Algorithm SHA256</code>',
    '校验命令：<code>Get-FileHash .\\WeishiFTP-Setup-1.9.3.exe -Algorithm SHA256</code>')

# ---------- 12.2 总览
rep('<tr><td><strong>1.9.2</strong></td><td>2026-12-26</td>',
    '<tr><td><strong>1.9.3</strong></td><td>2026-12-26</td><td>审计日志一键加入来源白名单、内网判定修正</td></tr>\n'
    '  <tr><td>1.9.2</td><td>2026-12-26</td>')

# ---------- 12.3 明细
DETAIL = """<h3>1.9.3 · 2026-12-26 · 审计日志一键加入来源白名单</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>审计日志操作列</strong>：<code>geo_block</code> 行右侧新增「加本 IP」「加 /24」两个按钮，点击确认即把来源写入 <code>geo_allow.txt</code> 并立即生效，同时记 <code>settings_update</code> 审计；写入位置附带时间与操作人注释。</li>
  <li><strong>重复与无效写入拦截</strong>：已被现有条目覆盖、内网/回环/链路本地、地域限制关闭、IPv6 等情况给出对应提示且不写文件；只读审计员无此列且接口返回 403。</li>
  <li><strong>审计页事件筛选</strong>新增「地域拒绝」「地域拒绝汇总」两项，可直接筛出被拦记录。</li>
  <li><strong>功能说明页与账号页</strong>同步指向「审计日志 → 地域拒绝 → 加本 IP」这条最短路径。</li>
</ul>
<p><span class="tag">修正</span></p>
<ul>
  <li><strong>内网判定</strong>：不再用 <code>is_private</code> 判内网，改为回环 + 链路本地 + RFC1918 + 100.64.0.0/10。此前 Python 会把 192.0.2.0/24、198.51.100.0/24、203.0.113.0/24 等文档保留段也算作私有，导致真实公网来源被误判成「内网来源、无需加入白名单」。</li>
  <li><strong>多按钮确认</strong>：同一表单内的不同提交按钮可以各自携带确认文案，避免「加 /24」与「加本 IP」共用一句提示。</li>
</ul>
<p><span class="tag">工程</span></p>
<ul>
  <li>白名单 UI 用例由 44 项扩到 71 项（新增 <code>add_entry</code> 覆盖判定、一键加入全链路、权限与边界用例）。</li>
  <li>全量 15 个测试脚本 + GitHub Actions 全部通过。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>无数据库结构变更，覆盖安装即可；已写入的 <code>geo_allow.txt</code> 与账号配置全部沿用。</li>
  <li>若你此前因为「内网来源无需加入」的提示而没能把某个公网 IP 加进白名单，升级后重新试算一次即可正常加入。</li>
</ul>

"""
rep('<h3>1.9.2 · 2026-12-26 · 白名单试算与概念澄清</h3>',
    DETAIL + '<h3>1.9.2 · 2026-12-26 · 白名单试算与概念澄清</h3>')

OUT.write_text(html, encoding="utf-8")
print("已生成:", OUT)
print("大小:", OUT.stat().st_size, "字节")
