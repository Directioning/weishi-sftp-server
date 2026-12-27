# -*- coding: utf-8 -*-
"""从 1.9.19 说明书生成 1.9.20 版。

1.9.20 是可靠性批次（审查意见 #68 / #70）：
- 数据库结构改为带版本的迁移（dbmigrate），升级前自动备份、失败可回滚
- 启动自检（recovery）：完整性检查、磁盘余量、上次异常退出的处置与提示
- 顺带修掉一个真实存在的升级 bug：老库（1.9.8 之前建库）因索引先于补列建立而无法升级
用户可感知变化集中在「故障诊断」页，正文新增 5.4.18 一节。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.19.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.20.html"

EXE_SIZE = "13,235,384"
EXE_HASH = "E768AE485B666B5558448E14B8CD553C462B65D5EAC121DF16C03A8D3CF92807"
SETUP_SIZE = "51,438,908"
SETUP_HASH = "68368E2FA0900CBE71869913E6BA54D98F186E77F8F80069C14810262E0ED437"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 1.9.19</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.20</title>")
sub("文档版本：V3.3（对应软件 1.9.19）", "文档版本：V3.4（对应软件 1.9.20）")

section = """<h2>5.4.18 断电、蓝屏、磁盘写满之后：启动自检与数据库版本（1.9.20 新增）</h2>
<p>1.9.20 补齐的是「出事之后」这一段。以前服务重启只会照常起来，数据库有没有被写坏、
上次是不是被强制关掉、磁盘还剩多少，都要等人自己去看；现在启动时会先自检一遍，
并把结果记下来，随时在「故障诊断」页查看。</p>

<h3>启动自检做了什么</h3>
<ul>
  <li><strong>数据库完整性</strong>：用 SQLite <code>quick_check</code> 检查库文件是否损坏，
      损坏时不会静默继续写入，而是把问题写进自检报告。</li>
  <li><strong>结构版本</strong>：库文件里记录一个结构版本号，启动时与程序需要的版本比对，
      低版本自动升级、高版本拒绝启动（防止新库被旧程序打开写坏）。</li>
  <li><strong>上次是否异常退出</strong>：正常停止会留标记，启动时发现标记还在，就判定上次是被
      断电 / 强杀 / 蓝屏打断，报告里会写明「上次未正常停止」，并顺带回读未落盘的审计记录。</li>
  <li><strong>磁盘余量</strong>：启动时读一次数据盘剩余空间，低于保护阈值会在报告里提示。</li>
  <li>自检结论写入审计（事件 <code>startup_recovery</code>），并在「故障诊断」页显示两张新卡片：
      「结构版本 vN / vM」「上次启动自检」，下方明细卡列出所有不通过的检查项与处理建议。</li>
</ul>

<h3>数据库结构升级：先备份，再迁移，失败回滚</h3>
<ul>
  <li>升级前自动把当前库备份到 <code>数据目录\\db_backup\\db-v旧版本-时间戳.sqlite3</code>，
      备份失败则不升级（宁可不升，也不冒险改库）。</li>
  <li>每一步结构变更都写进历史表 <code>db_migrations</code>（版本、名称、时间、备份路径、是否成功），
      升级过程在一个事务里完成，中途出错整步回滚并自动还原备份。</li>
  <li>提供命令行工具：<code>python -m app.dbmigrate status|upgrade|rollback [版本]</code>，
      可在服务停止后用来自查结构版本、手动升级或回退到指定版本。</li>
</ul>

<h3>顺带修掉的一个真实升级 bug</h3>
<p>1.9.8 给审计日志加过一列 <code>event_uid</code>，并建了唯一索引；但索引语句写在了「补列」之前，
导致 <strong>1.9.8 之前建库的老系统</strong>升级时会报 <code>no such column: event_uid</code>，服务起不来。
这个问题在本机一台长期使用的老库上复现，本版把索引挪到补列之后再建，老库可正常升级到结构 v1。</p>

<h3>对使用者的实际影响</h3>
<ul>
  <li>配置项、账号、权限、界面布局均无变化；「故障诊断」页多了两张卡片和一张自检明细卡。</li>
  <li>从 1.9.8 之前的老版本直接升级到本版，第一次启动会慢几秒（做完整性检查与备份），属正常现象。</li>
  <li>若自检报告提示数据库损坏，请先停止服务，用 <code>db_backup</code> 里最新的备份替换
      <code>weishi.db</code> 后再启动。</li>
</ul>

"""

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>两套协议同一套判定：SFTP 与 FTP 不再各自解释规则（1.9.19 新增）</li>",
    "      <li>两套协议同一套判定：SFTP 与 FTP 不再各自解释规则（1.9.19 新增）</li>\n"
    "      <li>断电、蓝屏、磁盘写满之后：启动自检与数据库版本（1.9.20 新增）</li>")

# ---- 11.4 校验表：新增 1.9.20 行，1.9.19 降为历史
old_head = ('  <tr><td>WeishiFTP.exe（1.9.19）</td><td>13,224,893 字节<br><span class="mono">'
            '81C0EE2C99F88A3AF4E8F5BCA688EED6AD99F818B5D4CFD5E92C144BA58400DF</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.19.exe</td><td>51,427,414 字节<br><span class="mono">'
            '8503898463D2C30F82CD011855045FEE46C644BFEDCD09838280E1B3C54B6357</span></td></tr>\n')
new_head = (
    '  <tr><td>WeishiFTP.exe（1.9.20）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.20.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.19，历史）</td><td>13,224,893 字节<br><span class="mono">'
    '81C0EE2C99F88A3AF4E8F5BCA688EED6AD99F818B5D4CFD5E92C144BA58400DF</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.19.exe（历史）</td><td>51,427,414 字节<br><span class="mono">'
    '8503898463D2C30F82CD011855045FEE46C644BFEDCD09838280E1B3C54B6357</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)
sub(old_head, new_head)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.19.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.20.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.19</strong></td>'
row = ('<tr><td><strong>1.9.20</strong></td><td>2026-12-27</td>'
       '<td>可靠性批次：数据库结构版本化迁移（升级前自动备份、失败回滚、命令行自查），'
       '启动自检（完整性 / 结构版本 / 上次异常退出 / 磁盘余量）并接入故障诊断页，'
       '修复 1.9.8 之前老库无法升级的索引建序 bug</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.19 · 2026-12-27 · 工程可维护性（SFTP 引擎拆分、共用文件管理服务）</h3>"
detail = """<h3>1.9.20 · 2026-12-27 · 可靠性（故障恢复与数据库版本迁移）</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>数据库结构版本迁移</strong>（审查意见 #70）：新增 <code>app/dbmigrate.py</code>，
      <code>SCHEMA_VERSION = 1</code>，结构变更按步骤登记（<code>STEPS</code>），
      每步在一个事务里执行并写入历史表 <code>db_migrations</code>（版本 / 名称 / 时间 / 备份路径 / 是否成功）。
      升级前 <code>backup_db()</code> 把当前库复制到 <code>db_backup\\db-v旧版本-时间戳.sqlite3</code>，
      备份失败即中止；升级中途异常自动 <code>restore_backup()</code> 回滚。
      提供命令行：<code>python -m app.dbmigrate status | upgrade | rollback [版本]</code>。</li>
  <li><strong>启动自检</strong>（审查意见 #68）：新增 <code>app/recovery.py</code>——
      <code>integrity_check()</code>（<code>PRAGMA quick_check</code>）、<code>latest_backup()</code>、
      <code>startup_check(interrupted)</code> 汇总完整性、结构版本、上次是否正常停止、磁盘余量，
      结论写入设置键 <code>last_recovery</code> 与审计事件 <code>startup_recovery</code>；
      <code>app/runtime.py</code> 启动时（发现未正常停止标记之后）调用，异常时不影响服务启动。</li>
  <li><strong>故障诊断页</strong>：新增两张统计卡「结构版本 vN / vM」「上次启动自检」（通过 / 有 N 项需处理），
      以及「启动自检」明细卡（逐项列出检查结果、问题清单、发现备份时的还原提示）。</li>
  <li><strong>修复老库升级 bug</strong>：1.9.8 的 <code>idx_audit_uid</code> 唯一索引原先写在 SCHEMA 里，
      早于补 <code>event_uid</code> 列的 ALTER 执行，导致 1.9.8 之前建库的实例升级时报
      <code>no such column: event_uid</code>；本版把索引移到补列之后创建，本机老库实测可升级到结构 v1。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_1920_recovery_migrate.py</code>（59 项），
      覆盖空库初始化、老库补列升级、版本号单调、备份产物与回滚还原、事务失败回滚、
      高版本拒绝降级、自检四类结论（正常 / 完整性异常 / 未正常停止 / 磁盘不足）、
      诊断页渲染与审计事件。全量回归脚本数 32 → 33 个，合计 1,521 项。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>首次启动会做一次完整性检查与备份，耗时数秒；备份文件在 <code>数据目录\\db_backup</code>，
      可按需清理旧份，但建议保留最近一到两份。</li>
  <li>结构版本高于程序所需时会拒绝启动，用于防止把被新版本改过的库交给旧程序打开。</li>
  <li>配置项与账号数据无需任何人工处理，覆盖安装即可。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
