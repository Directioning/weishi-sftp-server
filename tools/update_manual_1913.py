# -*- coding: utf-8 -*-
"""从 1.9.12 说明书生成 1.9.13 版：
- 封面与文档版本号
- 5.4.2 之后新增 5.4.3「运行体检」正文小节
- 11.4 校验表（新增 1.9.13 行，1.9.12 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.12.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.13.html"

EXE_SIZE = "13,130,474"
EXE_HASH = "AEFA8046E3CD86C797667820E89D4AD463EDD92667F3A3A62CD392A079773699"
SETUP_SIZE = "51,331,871"
SETUP_HASH = "7F46FC35184CE4E0960DD6487DDDE179CBB17A77A6A66B7A85745AC56FA43216"

OLD_EXE_SIZE = "13,119,817"
OLD_EXE_HASH = "182E885419D6F0B82B2AEBF1BE3114C2060D35A5DAB9A0FFE83FCC7BE74C9535"
OLD_SETUP_SIZE = "51,319,972"
OLD_SETUP_HASH = "42C71F115219AB17BFB247EF54BE1110FC1E6F34AB1A4076A5EA22979580B052"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:60])
        return False
    html = html.replace(old, new, count)
    return True


# ---- 封面 / 文档版本
sub("<title>唯识科技SFTP 使用说明书 1.9.12</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.13</title>")
sub("文档版本：V2.6（对应软件 1.9.12）", "文档版本：V2.7（对应软件 1.9.13）")

# ---- 5.4.2 之后补「运行体检」正文
section = """<h2>5.4.3 运行体检：端口、磁盘、数据库与证书（1.9.13 新增）</h2>
<p>服务跑着但客户端连不上，最常见的原因就四个：端口没监听、端口被别人占了、磁盘满了、数据库坏了。
以前要判断这些得登服务器敲 <code>netstat</code>；1.9.13 把它们收到左侧导航「运行体检」一页里。</p>
<h3>页面怎么用</h3>
<ul>
  <li>顶部六张卡：总体状态（正常 / 注意 / 异常 / 未知）、各级别项数、当前在线连接数（SFTP 与 FTP 分开计数）。</li>
  <li>下面按「服务与端口」「存储」「数据库」「HTTPS 证书」分组逐项列出检查项、状态、结果与说明，红色是必须处理的异常。</li>
  <li>右上角「重新检查」重新算一次。页面每次打开都实时重算，<strong>不写库、不改配置、不启停服务</strong>。</li>
</ul>
<h3>端口检查（含占用者）</h3>
<ul>
  <li>对 SFTP、FTP / FTPS、管理台三个配置端口逐个检查，正常时显示<strong>实际监听地址</strong>（如 <code>0.0.0.0:2222</code>）与占用它的进程 PID 和进程名。</li>
  <li>服务没启动、端口空着：显示「未监听」，状态为注意，提示启动服务。</li>
  <li>服务没启动但端口被别的程序监听：状态为异常，并直接告诉你是哪个 PID、哪个程序占着，这就是<strong>启动失败最常见的原因</strong>。</li>
  <li>服务显示在运行但端口连不上：状态为异常，提示检查绑定失败或防火墙拦截。</li>
  <li>读不到系统监听表（权限不足、反向代理或端口映射）时不会误报故障：SFTP / FTP 会退化为回环探测并提示「可连接但未读到监听表」；管理台这一项因为正在响应本页请求，直接判为正常并说明原因。</li>
</ul>
<h3>存储、数据库与证书</h3>
<ul>
  <li><strong>存储</strong>：数据目录以及每个账号组根目录所在的磁盘各报一条（同一盘符自动合并），显示剩余空间与已用百分比；剩余不足 2 GB 标注意，不足 512 MB 标异常，并提示上传可能被低空间保护拒绝。</li>
  <li><strong>数据库</strong>：主库文件大小与路径、WAL 文件大小（超 64 MB 标注意并建议做一次截断检查点）、空闲页占比（偏高时建议 VACUUM）、一次轻量读取测试（账号数、审计条数），以及审计写入健康（失败次数与待补写条数）。</li>
  <li><strong>HTTPS 证书</strong>：只在启用 HTTPS 时出现，显示到期日与剩余天数；30 天内标注意，已过期标异常。未生成证书时说明「首次启用 HTTPS 时自动生成」。</li>
  <li>所有检查都带超时并允许降级：某一项拿不到数据只会显示「未知」并写明原因，不会把整页拖垮。</li>
</ul>
<h3>在线连接明细</h3>
<ul>
  <li>页面底部列出当前所有连接：账号、<strong>协议</strong>（SFTP / FTP）、来源 IP、<strong>已连接时长</strong>、空闲时长、累计上传 / 下载。</li>
  <li>按已连接时长从长到短排序，长期挂着不动的连接一眼就能看出来。</li>
  <li>总览页的「在线会话」也补上了协议徽标与已连接时长，不用切页面对照。</li>
</ul>

"""
sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")
# 目录补一条
sub("      <li>流量统计与三级并发限制（1.9.12 新增）</li>",
    "      <li>流量统计与三级并发限制（1.9.12 新增）</li>\n      <li>运行体检：端口、磁盘、数据库与证书（1.9.13 新增）</li>")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.12）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.12.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            ) % (OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.13）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.13.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.12，历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.12.exe（历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH,
     OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.12.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.13.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.12</strong></td>'
row = ('<tr><td><strong>1.9.13</strong></td><td>2026-12-27</td>'
       '<td>新增「运行体检」页：端口实际监听地址与占用进程、磁盘余量、数据库健康、HTTPS 证书到期提醒；'
       '在线连接补协议、来源与已连接时长；新增统一测试运行器固定测试项数口径</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.12 · 2026-12-27 · 账号流量统计与三级并发限制</h3>"
detail = """<h3>1.9.13 · 2026-12-27 · 运行体检</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>「运行体检」页</strong>：新增 <code>app/health.py</code> 与 <code>templates/health.html</code>，左侧导航「系统 → 运行体检」。
      页面只读快照，实时检查端口、存储、数据库与证书，不写库、不改配置、不启停服务。对应 1.9.3 审查意见 #43。</li>
  <li><strong>端口占用与实际监听地址</strong>：解析系统监听表（Windows <code>netstat -ano</code>，其它平台 <code>ss -tlnp</code>），
      为 SFTP、FTP / FTPS、管理台逐个显示<strong>真实绑定地址</strong>与占用进程 PID / 进程名；
      服务未启动却被别的程序占端口时直接判异常并指出占用者；服务在跑但端口不可连也判异常。对应审查意见 #44。</li>
  <li><strong>端口检查降级</strong>：读不到监听表时不误报——SFTP / FTP 退化为回环探测并提示「可连接但未读到监听表」，
      管理台因正在响应本页请求判为正常；中文 Windows 的 <code>netstat</code> / <code>tasklist</code> 输出按系统 ANSI 代码页解码，避免 GBK 乱码导致读线程异常退出。</li>
  <li><strong>存储与数据库体检</strong>：数据目录与每个账号组根目录按盘符去重报剩余空间，少于 2 GB 注意、少于 512 MB 异常；
      数据库复用 1.9.10 已有的 <code>db.db_health()</code>，补上主库 / WAL / 空闲页 / 读取测试 / 审计写入五项，口径与总览页一致。</li>
  <li><strong>证书到期提醒</strong>：启用 HTTPS 时在体检页展示到期日与剩余天数（30 天内注意、已过期异常），
      复用 1.9.6 的 <code>runtime.certificate_info()</code>，两处口径统一。对应审查意见 #45。</li>
  <li><strong>在线连接明细</strong>：新增 <code>health.session_rows()</code>，把 SFTP 与 FTP 两边的会话统一成
      账号 / 协议 / 来源 IP / 已连接时长 / 空闲 / 上传下载六列，按已连接时长倒序；总览页「在线会话」也补上协议徽标与已连接时长。对应审查意见 #42。</li>
  <li><strong>统一测试运行器</strong>：新增 <code>tools/run_tests.py</code>，一次性跑完 <code>tests/test_*.py</code> 并输出唯一口径的
      「脚本数 / 合计项数」，README 与 CHANGELOG 引用它的输出，避免徽章与正文数字再次对不上（审查意见 #62 / #63）。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>本版<strong>不改数据库结构</strong>，无迁移动作；配置项也没有新增。</li>
  <li>端口检查需要读取系统监听表，普通用户权限一般足够；若在受限账号下运行，会显示「未知 / 注意」并写明原因，不影响其它检查。</li>
  <li>「运行体检」不做写操作，可以随时点「重新检查」，对正在传输的业务没有影响。</li>
  <li>覆盖安装即可，配置文件格式未变。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
