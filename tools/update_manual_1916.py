# -*- coding: utf-8 -*-
"""从 1.9.15 说明书生成 1.9.16 版：
- 封面与文档版本号
- 5.4.6 之后新增 5.4.7「按账号组限制上传扩展名」与 5.4.8「账号组存储目录迁移与校验」
- 11.4 校验表（新增 1.9.16 行，1.9.15 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.15.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.16.html"

EXE_SIZE = "13,165,664"
EXE_HASH = "0E7CEFC859669FB6BD8C334C879B1A34A6F2C208D48B2345C8A47140465A1A7A"
SETUP_SIZE = "51,364,423"
SETUP_HASH = "F3BE4AABCF36D8E420F7511ED2FE857ECF2851859E16E2DB29B2FAD52D15164A"

OLD_EXE_SIZE = "13,155,073"
OLD_EXE_HASH = "57C5D954CFA9D4820849C0A8D82BE0C699A3A3CE00D73E21BAF8D0F9622CBED2"
OLD_SETUP_SIZE = "51,359,011"
OLD_SETUP_HASH = "C24FEB137B1464E753AE4EB48940E19E718088025E14FA074BB9AF0B14FEC5E6"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:60])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 1.9.15</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.16</title>")
sub("文档版本：V2.9（对应软件 1.9.15）", "文档版本：V3.0（对应软件 1.9.16）")

section = """<h2>5.4.7 按账号组限制上传扩展名（1.9.16 新增）</h2>
<p>共享目录最怕的不是有人上传，而是「什么都敢往里放」：财务目录里出现 <code>.exe</code>、
备份目录里混进脚本文件，事后没人说得清是谁放进来的。1.9.16 在账号组上给两道名单：</p>

<h3>两道名单</h3>
<ul>
  <li><strong>允许上传的扩展名（白名单）</strong>：填了内容就只允许这些类型；留空 = 不限。</li>
  <li><strong>禁止上传的扩展名（黑名单）</strong>：填了就一律拒绝，<strong>优先级高于白名单</strong>。</li>
  <li>写法：逗号、分号、顿号、空格、换行都能分隔，<code>.xlsx</code> 与 <code>xlsx</code> 等价，大小写无关。</li>
  <li>无扩展名的文件用 <code>(none)</code> 表示，例如 <code>xlsx,pdf,(none)</code>；白名单写 <code>*</code> 等于不限。</li>
  <li>两道名单都留空时<strong>不做任何限制</strong>，与升级前完全一致。</li>
</ul>

<h3>拦截发生在哪里</h3>
<ul>
  <li>SFTP 与 FTP / FTPS 都在<strong>上传开始时</strong>判定一次，命中就返回失败并写一条拒绝审计
      （账号、来源 IP、路径、被拒原因）。</li>
  <li>只限制「写入 / 覆盖 / 新建」，不限制读取、下载、删除、改名——已有文件的下载与清理流程不受影响。</li>
  <li>判定按最终文件名（含扩展名）进行，改名成允许的类型再上传属于正常操作。</li>
</ul>

<h3>配置位置</h3>
<ul>
  <li>「账号组 → 编辑」页，空间配额与并发上限旁边两行：白名单、黑名单。</li>
  <li>保存时会自动规范化（去点、小写、去重、逗号分隔），页面上看到的就是实际生效的清单。</li>
  <li>组内账号继承组策略；账号页不提供单账号覆盖，避免策略碎片化。</li>
</ul>

<h2>5.4.8 账号组存储目录迁移与结果校验（1.9.16 新增）</h2>
<p>换盘、换服务器盘符、把机械盘换到 SSD 时，手工搬目录最容易出的事不是搬不动，而是
<strong>搬完没人核对</strong>——少几个文件、少几 GB，等到有人下载失败才发现。
1.9.16 在账号组编辑页提供「迁移存储目录」。</p>

<h3>迁移怎么走</h3>
<ul>
  <li>填目标目录（服务器本地绝对路径），点「开始迁移并校验」。</li>
  <li>程序按顶层条目复制到目标目录，保留目录结构与文件修改时间。</li>
  <li>复制完成后做<strong>结果校验</strong>：文件数、总字节、逐文件大小与修改时间，全部一致才算通过。</li>
  <li>校验通过才把账号组切到新目录并写审计（原目录 → 新目录、文件数、总字节）。</li>
  <li>任何一项对不上就<strong>删掉目标侧的副本并回滚</strong>，账号组仍指向原目录，已有会话与文件不受影响。</li>
</ul>

<h3>几条边界</h3>
<ul>
  <li>目标目录不能与当前目录相同，也不能互为父子目录（否则会把文件搬进自己里）。</li>
  <li>目标盘剩余空间不足直接拒绝，并在提示里给出「需要多少、可用多少」。</li>
  <li>目标目录里已有同名内容时拒绝执行，避免与既有文件混在一起。</li>
  <li>迁移期间该组账号的<strong>上传 / 写入被拒绝</strong>（提示「存储目录正在迁移」），读取与下载不受影响。</li>
  <li>迁移只搬内容、<strong>不删源目录</strong>；校验通过后源目录保留原样，确认无误后请人工清理。</li>
</ul>

"""
sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")
sub("      <li>一个账号访问多个目录：额外授权目录（1.9.15 新增）</li>",
    "      <li>一个账号访问多个目录：额外授权目录（1.9.15 新增）</li>\n"
    "      <li>按账号组限制上传扩展名：白 / 黑名单（1.9.16 新增）</li>\n"
    "      <li>账号组存储目录迁移与结果校验（1.9.16 新增）</li>")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.15）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.15.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            ) % (OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.16）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.16.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.15，历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.15.exe（历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH,
     OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.15.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.16.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.15</strong></td>'
row = ('<tr><td><strong>1.9.16</strong></td><td>2026-12-27</td>'
       '<td>账号组新增上传扩展名白 / 黑名单（SFTP 与 FTP 统一拦截并记审计）；'
       '新增账号组存储目录迁移（复制 + 逐文件校验，失败回滚，迁移期拒绝写入）；'
       '大文件断线续传不再复制半截文件做版本快照</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.15 · 2026-12-27 · 一账号多授权目录</h3>"
detail = """<h3>1.9.16 · 2026-12-27 · 扩展名策略、续传验证与目录迁移</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>上传扩展名策略</strong>（审查意见 #37）：新增 <code>app/exts.py</code>，提供白名单 / 黑名单的
      解析、规范化（去点、小写、去重）、判定与中文说明；账号组表新增
      <code>upload_allow_exts</code> / <code>upload_deny_exts</code> 两列（老库启动时自动补列，默认空）。
      黑名单优先于白名单，两道名单都空时不做限制；无扩展名文件用 <code>(none)</code> 表示。
  <li><strong>SFTP / FTP 统一拦截</strong>：会话建立时把两道名单注入会话上下文，上传开始时判定一次，
      命中即拒绝并写 <code>deny</code> 审计；只限制写入与覆盖，不限制读取、下载、删除与改名。
  <li><strong>账号组表单</strong>：组编辑页新增两行输入（白名单、黑名单），保存时规范化后入库；
      校验失败回填时保留填过的原文。
  <li><strong>断线续传</strong>（审查意见 #39）：新增 <code>pending.has_unfinished()</code> 与
      <code>db.pending_find_path()</code>；SFTP 的 APPE / 偏移写入与 FTP 的 APPE / REST 续传，
      在检测到该路径还有未完成上传记录时<strong>跳过版本快照</strong>——否则一个 10 GB 的半成品
      每次续传都会被整份复制一次。完整覆盖（TRUNC）仍然照旧做版本。
  <li><strong>存储目录迁移</strong>（审查意见 #40）：新增 <code>app/migrate.py</code>，
      提供 <code>scan</code>（文件数 / 子目录数 / 总字节）、<code>plan</code>（同目录、父子目录、
      空间不足、目标已有同名内容等前置检查）与 <code>run</code>（复制 → 逐文件校验文件数 / 总字节 /
      大小 / 修改时间 → 切库；失败删除目标侧副本回滚）。迁移期间该组写入被拒绝，读取不受影响。
  <li><strong>管理台</strong>：账号组编辑页新增「迁移存储目录」卡片，POST
      <code>/groups/&lt;id&gt;/migrate</code> 带 CSRF 校验，迁移结果与失败原因写入审计
      （<code>group_migrate</code> / <code>group_migrate_request</code>）。
  <li><strong>测试</strong>：新增 <code>tests/test_1916_exts_resume_migrate.py</code>（96 项），
      覆盖名单解析与判定、SFTP / FTP 拦截、续传跳过快照与完整覆盖仍快照、迁移前检查、
      校验失败回滚、正常迁移与审计、迁移期写保护、管理台三个入口。
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>账号组表新增两列，首次启动自动补列，<strong>默认空 = 不限</strong>，老部署行为不变。</li>
  <li>迁移只复制内容、不删源目录；确认新目录无误后请人工清理旧目录，避免磁盘被占用两份。</li>
  <li>迁移大目录耗时与文件数相关，期间该组无法上传；建议在业务空档执行。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
