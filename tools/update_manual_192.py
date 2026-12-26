# -*- coding: utf-8 -*-
"""把说明书从 1.9.1/V1.5 更新到 1.9.2/V1.6：白名单试算、模式切换确认、账号页提示。"""
from pathlib import Path

SRC = Path(r"C:\Users\EDY\Doubao\chats\2026-11-24\new-chat\SFTP-Server\docs\唯识科技SFTP-使用说明书-1.9.1.html")
OUT = SRC.with_name("唯识科技SFTP-使用说明书-1.9.2.html")
html = SRC.read_text(encoding="utf-8")

EXE_SIZE = "13,033,617"
EXE_SHA = "AE76D171A6A02F4702190ED51B90A267B9AF8F6744D1CF19E1EB320C208FEC5B"
SETUP_SIZE = "51,234,386"
SETUP_SHA = "3DB586BDB8E74D5548D35559A08669C0BB3562242D2D279C41A22B8F5A31BD44"


def rep(old, new, count=1):
    global html
    assert old in html, old[:60]
    html = html.replace(old, new, count)


rep("<title>唯识科技SFTP 使用说明书 1.9.1</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.2</title>")
rep("文档版本：V1.5（对应软件 1.9.1）",
    "文档版本：V1.6（对应软件 1.9.2）")

# ---------- 5.15 追加「试算」小节（插在「排查」小节之前）
TRIAL = """<h3>白名单试算：这个 IP 到底会不会被拦（1.9.2）</h3>
<p>不用猜，也不用真去连一次：在「来源白名单 geo_allow.txt」卡片上方输入任意 IP，点「试算」，页面会同时给出<strong>两种模式</strong>下的判定：</p>
<table>
  <tr><th style="width:22%">模式</th><th>判定依据</th></tr>
  <tr><td>仅允许中国大陆来源（cn）</td><td>命中内置中国大陆 IP 段即放行；否则看是否在服务级白名单里</td></tr>
  <tr><td>仅允许白名单 IP（ip）</td><td><strong>只</strong>看服务级白名单，内置中国段不参与——国内 IP 也可能被拒</td></tr>
</table>
<p>结果表会列出「结果（放行/拒绝）」「原因」「命中条目」三列，命中的是哪一条网段一目了然。试算<strong>只做判定演算，不修改任何配置</strong>，可以放心反复试。内网、回环、链路本地来源永远放行；IPv6 来源目前不参与地域过滤。</p>
<p class="small">典型用法：先试算你自己的出口 IP。如果 cn 模式放行、ip 模式拒绝，说明你用的是「仅允许白名单 IP」模式但没把这个 IP 写进白名单——这就是「明明加了白名单还被拦」的最常见原因。</p>
<h3>切换「仅允许白名单 IP」时的确认</h3>
<p>1.9.2 起，在「来源地域限制」下拉框里选到「仅允许白名单 IP」时会先弹确认框，写明后果：除内网/回环外，所有未列入服务级白名单的来源都会在连接阶段被断开（SFTP 2222 / FTP 5621），<strong>管理台 8080 不受影响</strong>，仍可登录修改。若保存时白名单仍为空，页面顶部会再给出红色提示并记一条 <code>settings_update</code> 审计。</p>
<h3>账号页的提示（1.9.2）</h3>
<p>账号编辑页的「IP 白名单」已改名为「IP 白名单（账号级）」，下方直接写明：这里只管这一个账号，若来源在握手阶段就被 <code>geo_block</code> 拦掉，加在这里无效，要去系统设置。功能说明页也新增了「两个白名单的区别」一节。</p>

"""
rep('<h3>排查「IP 已经在里面还被拦」</h3>', TRIAL + '<h3>排查「IP 已经在里面还被拦」</h3>')

# ---------- 11.4 校验表
rep('<tr><td>WeishiFTP.exe（1.9.1）</td>',
    '<tr><td>WeishiFTP.exe（1.9.2）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.2.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.1，历史）</td>' % (EXE_SIZE, EXE_SHA, SETUP_SIZE, SETUP_SHA))
rep('<tr><td>WeishiFTP-Setup-1.9.1.exe</td>', '<tr><td>WeishiFTP-Setup-1.9.1.exe（历史）</td>')
rep('校验命令：<code>Get-FileHash .\\WeishiFTP-Setup-1.9.1.exe -Algorithm SHA256</code>',
    '校验命令：<code>Get-FileHash .\\WeishiFTP-Setup-1.9.2.exe -Algorithm SHA256</code>')

# ---------- 12.2 总览
rep('<tr><td><strong>1.9.1</strong></td><td>2026-12-26</td>',
    '<tr><td><strong>1.9.2</strong></td><td>2026-12-26</td><td>白名单试算、模式切换确认、账号级白名单提示、CI 补齐</td></tr>\n'
    '  <tr><td>1.9.1</td><td>2026-12-26</td>')

# ---------- 12.3 明细
DETAIL = """<h3>1.9.2 · 2026-12-26 · 白名单试算与概念澄清</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>白名单试算</strong>：系统设置页「来源白名单」卡片上方可输入任意 IP，同时给出 cn 与 ip 两种模式下的「放行/拒绝 + 原因 + 命中条目」，只演算不写配置。</li>
  <li><strong>切换确认</strong>：把「来源地域限制」切到「仅允许白名单 IP」时弹确认，写明会断开全部未列入白名单的公网来源、管理台不受影响；保存时白名单为空会再给红色提示并记审计。</li>
  <li><strong>账号页提示</strong>：账号编辑页 IP 白名单改名为「IP 白名单（账号级）」，下方提示这是账号级收紧、<code>geo_block</code> 要去系统设置处理，并给出跳转链接。</li>
  <li><strong>功能说明页</strong>新增「两个白名单的区别」一节，含对照表、按审计事件判断加在哪、四种推荐配法。</li>
</ul>
<p><span class="tag">工程</span></p>
<ul>
  <li>CI 补齐 7 个此前未纳管的测试脚本（管理员/备份恢复、白名单 UI、库迁移、公钥登录、加固、备份防护、安全封禁），此后任一用例失败都会让 CI 变红，避免带红用例发版。</li>
  <li>白名单 UI 测试由 26 项扩到 44 项（新增试算、模式确认、账号页提示等用例）。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>无数据库结构变更，覆盖安装即可；<code>geo_allow.txt</code>、账号与配置全部沿用。</li>
</ul>

"""
rep('<h3>1.9.1 · 2026-12-26 · 来源白名单在线维护</h3>',
    DETAIL + '<h3>1.9.1 · 2026-12-26 · 来源白名单在线维护</h3>')

OUT.write_text(html, encoding="utf-8")
print("已生成:", OUT)
print("大小:", OUT.stat().st_size, "字节")
