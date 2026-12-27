# -*- coding: utf-8 -*-
"""从 2.0.3 说明书生成 2.0.4（V4.4）版。

2.0.4 是备份 / 迁移 / 演练闭环：包里带清单与 SHA256SUMS，换机前只读检查，
恢复前用临时目录真演一遍。正文新增 5.4.24 一节。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.3.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.4.html"

EXE_SIZE = "19,950,986"
EXE_HASH = "0DD456F65BE430D09889A04AE81E5889DFBD99E5CBAFAC2CB69F6826D6C1F665"
SETUP_SIZE = "58,070,038"
SETUP_HASH = "2864C6311B7F7E0AD284C617FB3574158B02D8367711E7E8415C5E7DA3B671ED"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 2.0.3</title>",
    "<title>唯识科技SFTP 使用说明书 2.0.4</title>")
sub("文档版本：V4.3（对应软件 2.0.3）", "文档版本：V4.4（对应软件 2.0.4）")

section = """<h2>5.4.24 备份、跨机迁移与恢复演练（2.0.4 新增）</h2>
<p>2.0.4 把「备份」做成能直接交接的东西：包里有账号目录清单和审计摘要，换机前可以先只读判断能不能落地，
恢复前也能不碰生产数据先真演一遍。入口都在「数据备份」页。</p>

<h3>备份包里现在有什么</h3>
<ul>
  <li>数据库一致性快照（SQLite 在线备份 API，不是直接拷文件）、SSH 主机密钥、审计哈希链密钥
      <code>secret.key</code>、来源白名单与证书（有则带）。</li>
  <li><strong>账号目录清单 inventory</strong>：每个账号组的目录、配额、权限位、组内账号数、未分组账号数。
      换机时不用先装回旧机，就能知道新机要准备哪些目录。</li>
  <li><strong>审计摘要 audit_summary</strong>：最近 30 天的审计总量、失败量、事件构成前 10。</li>
  <li><strong>SHA256SUMS.txt</strong>：与 Release 附件同格式，<code>certutil -hashfile</code> 或
      <code>Get-FileHash</code> 都能对。</li>
  <li>格式版本升到 2，<strong>旧包仍然能读能恢复</strong>；只拒绝「比本机程序更高版本」打的包。</li>
</ul>

<h3>换机前：迁移检查（只读）</h3>
<ul>
  <li>上传旧机导出的包，点「检查能否迁移」，逐项给结论：包是否完整、程序版本差异、
      每个账号组目录在新机是否存在、配额是否超过目录所在盘的余量、主机密钥与审计链密钥是否齐全。</li>
  <li>三档结论：<strong>可迁移</strong> / <strong>需人工处理</strong> / <strong>不可迁移</strong>。
      缺目录、配额超盘余量会逐条列名字与原因，不会只说一句「有问题」。</li>
  <li>这一步不改任何文件，也不动新机的数据库；结论会存下来，刷新页面还能看到上次结果。</li>
</ul>

<h3>恢复前：恢复演练（不动生产数据）</h3>
<ul>
  <li>上传要演练的包，系统把包解到系统临时目录里<strong>真的恢复一遍</strong>，然后核对：
      核心表是否齐全（groups / users / audit_logs / db_migrations）、结构版本是否在本机支持范围内、
      各表条数与清单是否一致、SSH 主机密钥能否解析、审计链密钥是否在。</li>
  <li>全部通过 → 清理临时目录，结论「通过」；有失败项 → <strong>保留临时目录</strong>并在页面标出路径，
      方便排查，排查完手工删。</li>
  <li>演练期间生产库、生产密钥、生产配置全是只读：库文件的修改时间与体积不会变。</li>
  <li>演练通过之后再去「从备份恢复」暂存，心里才有底——这是推荐顺序。</li>
</ul>

<h3>命令行同样能做</h3>
<ul>
  <li><code>WeishiFTP.exe --backup D:\\bak\\x.wftpbackup</code>：生成全量备份包，打印体积、账号/组/审计条数与 SHA-256。</li>
  <li><code>--plan D:\\bak\\x.wftpbackup</code>：迁移前检查，逐项打印 ok / warn / block。</li>
  <li><code>--drill D:\\bak\\x.wftpbackup</code>：恢复演练，逐项打印检查结果。</li>
</ul>

<h3>本次发布包的校验值</h3>
<ul>
  <li>exe：%s 字节，SHA-256 <span class="mono">%s</span></li>
  <li>安装包：%s 字节，SHA-256 <span class="mono">%s</span></li>
</ul>

""" % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>审计与合规报表：六类口径、Excel/HTML/PDF、定时投递（2.0.3 新增）</li>",
    "      <li>审计与合规报表：六类口径、Excel/HTML/PDF、定时投递（2.0.3 新增）</li>\n"
    "      <li>备份、跨机迁移检查与恢复演练（2.0.4 新增）</li>")

# ---- 11.4 校验表：新增 2.0.4 行，2.0.3 降为历史
sub("<tr><td>WeishiFTP.exe（2.0.3）</td>",
    '<tr><td>WeishiFTP.exe（2.0.4）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-2.0.4.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（2.0.3，历史）</td>' % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH))
sub("<tr><td>WeishiFTP-Setup-2.0.3.exe</td>", "<tr><td>WeishiFTP-Setup-2.0.3.exe（历史）</td>")
sub("Get-FileHash .\\WeishiFTP-Setup-2.0.3.exe", "Get-FileHash .\\WeishiFTP-Setup-2.0.4.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>2.0.2</strong></td>'
row = ('<tr><td><strong>2.0.4</strong></td><td>2026-12-27</td>'
       '<td>备份 / 迁移 / 演练：备份包新增账号目录清单、审计摘要与 SHA256SUMS；换机前只读检查'
       '（目录、配额、密钥，冲突逐条列名）；恢复演练在临时目录真恢复并核对核心表、结构版本、条数与主机密钥，'
       '生产数据不动；命令行 <code>--backup / --plan / --drill</code></td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>2.0.1 · 2026-12-27 · 限速与并发治理</h3>"
detail = """<h3>2.0.4 · 2026-12-27 · 备份 / 迁移 / 演练</h3>
<p><span class="tag">新功能</span> <span class="tag">可运维性</span></p>
<ul>
  <li><strong>包内容升级</strong>：新增 <code>inventory</code>（账号组目录、配额、权限位、组内账号数、
      未分组账号）、<code>audit_summary</code>（最近 30 天总量 / 失败量 / 事件前 10）与
      <code>SHA256SUMS.txt</code>；格式版本 1 → 2，旧包仍可读可恢复，只拒更高版本。</li>
  <li><strong>校验加严</strong>：<code>SHA256SUMS.txt</code> 与清单里同一文件的哈希不一致即判损坏。</li>
  <li><strong>迁移检查</strong>：新增 <code>plan_migration()</code>，只读判断包完整性、版本差异、
      组目录是否存在、配额是否超盘余量、密钥是否齐全；结论 ok / warn / block，
      冲突项逐条列名字，结果落 <code>last_migration_plan.json</code>。</li>
  <li><strong>恢复演练</strong>：新增 <code>drill_restore()</code>，把包解到系统临时目录真恢复一遍，
      核对核心表、结构版本、条数、主机密钥可加载与审计链密钥；全部通过才清理目录，
      有失败项保留目录待排查；生产库与密钥全程只读。</li>
  <li><strong>界面与命令行</strong>：备份页新增「跨机迁移检查」「恢复演练」两张卡片，
      分别记审计 <code>backup_migration_plan</code> / <code>backup_restore_drill</code>；
      命令行补 <code>--backup</code>、<code>--plan</code>、<code>--drill</code>；路由 92 → 94 条。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_204_backup.py</code>（56 项），
      全量回归 39 脚本 / 1,893 项，Python 3.8 与 3.12 双绿。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>覆盖安装即可，数据库结构不变（仍为 v2）；旧版打的备份包仍可恢复。</li>
  <li>迁移检查与演练都只读，不会影响正在跑的 SFTP 会话。</li>
  <li>演练失败时临时目录会保留在系统 temp 下，排查完记得手工删除（含主机密钥副本）。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
