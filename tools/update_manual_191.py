# -*- coding: utf-8 -*-
"""把说明书从 1.9.0/V1.4 更新到 1.9.1/V1.5：来源白名单在线维护、变更记录与校验信息。"""
from pathlib import Path

SRC = Path(r"C:\Users\EDY\Doubao\chats\2026-11-24\new-chat\SFTP-Server\docs\唯识科技SFTP-使用说明书-1.9.0.html")
OUT = SRC.with_name("唯识科技SFTP-使用说明书-1.9.1.html")
html = SRC.read_text(encoding="utf-8")

EXE_SIZE = "13,030,123"
EXE_SHA = "5AC43AF7C67D070D9F21E5BD3EC4999DB8BD3D7B9106ABE8B6C2F1A79BC96594"
SETUP_SIZE = "51,231,964"
SETUP_SHA = "5EC6A7F1F5C43A76BA0ECE08062E1E27DC83EF78F69B3025EDB4801E7F2E7C4C"


def rep(old, new, count=1):
    global html
    assert old in html, old[:60]
    html = html.replace(old, new, count)


# ---------- 封面与标题
rep("<title>唯识科技SFTP 使用说明书 1.9.0</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.1</title>")
rep("文档版本：V1.4（对应软件 1.9.0）",
    "文档版本：V1.5（对应软件 1.9.1）")

# ---------- 目录
rep("      <li>数据备份与恢复</li>\n",
    "      <li>数据备份与恢复</li>\n"
    "      <li>来源白名单在线维护</li>\n")

# ---------- 新增 5.15
NEW_SECTION = """
<h2>5.15 来源白名单在线维护（geo_allow.txt）</h2>
<p>1.9.1 起，「系统设置」页底部新增「<strong>来源白名单 geo_allow.txt</strong>」卡片，可以直接在浏览器里查看和编辑服务级白名单，不必再去数据目录找文件、改完手动重启。</p>
<h3>两个容易混淆的「白名单」</h3>
<table>
  <tr><th style="width:26%">位置</th><th>作用范围</th><th>拦下来时的提示</th></tr>
  <tr><td><strong>系统设置 → 来源白名单</strong>（服务级 <code>geo_allow.txt</code>）</td><td>对所有协议、所有账号生效；也是「仅允许白名单 IP」模式唯一认可的清单</td><td><code>geo_block</code>：来源不在白名单 geo_allow.txt 内（管理台：系统设置 → 来源白名单）</td></tr>
  <tr><td><strong>账号管理 → 并发 / IP 白名单</strong>（账号级 <code>ip_allowlist</code>）</td><td>只收紧某一个账号还能从哪里登录，是叠加条件，不会放宽任何限制</td><td><code>login_fail</code>：来源 IP 不在白名单</td></tr>
</table>
<p class="warn">常见误区：把 IP 加到<strong>账号级</strong>白名单，仍会被地域过滤拦掉。地域过滤只看服务级 <code>geo_allow.txt</code>；而且「仅允许白名单 IP」模式<strong>不参考内置中国大陆段</strong>，国内 IP 也必须写进这个文件，否则一样被拒。</p>
<h3>在线编辑</h3>
<ol>
  <li>侧栏「系统设置」→ 拉到页面底部「来源白名单 geo_allow.txt」；</li>
  <li>卡片右上角显示当前状态：<strong>已创建 · N 条</strong>或<strong>尚未创建</strong>；下方显示文件路径、最后修改时间、已生效网段数与加载错误（若有）；</li>
  <li>在文本框里一行写一条，支持三种写法：<code>203.0.113.10</code>（单个 IP）、<code>198.51.100.0/24</code>（网段）、<code>203.0.113.1-203.0.113.50</code>（区间）；<code>#</code> 开头为注释，注释与空行会被原样保留；</li>
  <li>点「保存白名单」。</li>
</ol>
<h3>保存时的校验与生效</h3>
<ul>
  <li><strong>逐行校验</strong>：任何一行无法识别（例如写错成 <code>300.1.1.1</code> 或中文），整次保存<strong>整体拒绝</strong>，页面提示出错行号，现有白名单不受影响；</li>
  <li>校验通过后原子替换文件（先写临时文件再改名），不会出现写一半的残缺文件；</li>
  <li><strong>立即生效</strong>，无需重启服务，已建立的连接不受影响；</li>
  <li>每次保存都会写一条 <code>settings_update</code> 审计（含操作人、条数）。</li>
</ul>
<h3>排查「IP 已经在里面还被拦」</h3>
<ol>
  <li>先看卡片状态是不是<strong>已创建</strong>、条数是否包含目标 IP：没创建或条数为 0，说明文件根本没写到这台机器的数据目录；</li>
  <li>确认目标 IP 的来源地域确实是该出口 IP（NAT、多出口、运营商回程都可能与预期不同）；</li>
  <li>看审计日志里被拒的 <code>geo_block</code> 记录，比对「来源 IP」与你写入的是否完全一致；</li>
  <li>「仅允许白名单 IP」模式下，若临时需要放开，建议先切到「仅允许中国大陆来源」观察，再逐步收紧。</li>
</ol>
<p class="small">服务级白名单是降低扫描噪声的手段，不是安全边界；真正的边界仍应做在路由器/防火墙上。</p>
"""

rep("<h1>6 客户端接入指南</h1>", NEW_SECTION.strip() + "\n\n<h1>6 客户端接入指南</h1>")

# ---------- 11.4 校验表
rep('<tr><td>WeishiFTP.exe（1.9.0）</td>',
    '<tr><td>WeishiFTP.exe（1.9.1）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.1.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.0，历史）</td>' % (EXE_SIZE, EXE_SHA, SETUP_SIZE, SETUP_SHA))
rep('<tr><td>WeishiFTP-Setup-1.9.0.exe</td>', '<tr><td>WeishiFTP-Setup-1.9.0.exe（历史）</td>')
rep('校验命令：<code>Get-FileHash .\\WeishiFTP-Setup-1.9.0.exe -Algorithm SHA256</code>',
    '校验命令：<code>Get-FileHash .\\WeishiFTP-Setup-1.9.1.exe -Algorithm SHA256</code>')

# ---------- 12.2 总览
rep('<tr><td><strong>1.9.0</strong></td><td>2026-12-25</td>',
    '<tr><td><strong>1.9.1</strong></td><td>2026-12-26</td><td>来源白名单在线维护、地域拒绝提示更明确</td></tr>\n'
    '  <tr><td>1.9.0</td><td>2026-12-25</td>')

# ---------- 12.3 明细
DETAIL = """<h3>1.9.1 · 2026-12-26 · 来源白名单在线维护</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li>「系统设置」页新增「来源白名单 geo_allow.txt」卡片：显示文件是否存在、条数、最后修改时间、生效网段数与加载错误，并提供文本框<strong>直接编辑保存</strong>。</li>
  <li>保存时逐行校验（单 IP / CIDR / 区间 / <code>#</code> 注释），有非法行<strong>整体拒绝并指出行号</strong>，不会写坏现有文件；注释与空行原样保留。</li>
  <li>保存后<strong>立即生效、无需重启</strong>，并写入 <code>settings_update</code> 审计（操作人 + 条数）。</li>
</ul>
<p><span class="tag">修复 / 优化</span></p>
<ul>
  <li>地域拒绝提示更明确：<code>来源不在白名单 geo_allow.txt 内（管理台：系统设置 → 来源白名单）</code>，指出下一步去哪里处理。</li>
  <li>设置页「来源地域限制」说明改为强调两个白名单的区别，并明确「仅允许白名单 IP」模式不参考内置中国大陆段。</li>
  <li>修正两处过期的自动化用例（永久封禁明细断言、账号表列宽断言），全量测试恢复全绿。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>本版无数据库结构变更，可直接覆盖升级；<code>geo_allow.txt</code> 与现有配置全部沿用。</li>
  <li>若之前在「仅允许白名单 IP」模式下把 IP 加错了位置（账号级），升级后到新卡片里补齐即可。</li>
</ul>

"""
rep('<h3>1.9.0 · 2026-12-25 · 数据备份与恢复、只读审计员、审计检索</h3>',
    DETAIL + '<h3>1.9.0 · 2026-12-25 · 数据备份与恢复、只读审计员、审计检索</h3>')

OUT.write_text(html, encoding="utf-8")
print("已生成:", OUT)
print("大小:", OUT.stat().st_size, "字节")
