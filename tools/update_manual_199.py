# -*- coding: utf-8 -*-
"""从 1.9.10 说明书生成 1.9.9 版（1.9.8 之后跳过的一档，本轮补齐）：
- 封面与文档版本号
- 5.8 之后新增 5.8.1「版本历史」正文小节
- 11.4 校验表（新增 1.9.9 行，1.9.10 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.10.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.9.html"

EXE_SIZE = "13,098,082"
EXE_HASH = "B686DFB64570DDC5311B0169CA8C8C9CFBB78E7DA6D9528DDCE857282F6C6547"
SETUP_SIZE = "51,302,060"
SETUP_HASH = "420275FD5B7995E00E8A4FB46DE77F2772C38BF29053DB48EA5A158ED574F2AC"

OLD_EXE_SIZE = "13,089,968"
OLD_EXE_HASH = "9450CD23F7295F622892C10534FB8F162D3A3C79D28BB91738F290854397D0D2"
OLD_SETUP_SIZE = "51,289,652"
OLD_SETUP_HASH = "179D06A214557996D6D3F0E914E8F487B15CEC716573E31A52C1897D8E110E25"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:60])
        return False
    html = html.replace(old, new, count)
    return True


# ---- 封面 / 文档版本
sub("<title>唯识科技SFTP 使用说明书 1.9.10</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.9</title>")
sub("文档版本：V2.3（对应软件 1.9.10）", "文档版本：V2.4（对应软件 1.9.9）")

# ---- 5.8 之后补「版本历史」正文
section = """<h2>5.8.1 版本历史（1.9.9 新增）</h2>
<ul>
  <li>已存在的文件被再次上传覆盖前，系统会自动存一份旧版本快照，并登记到数据库；「版本历史」页可以按账号组与路径关键字筛选查看。</li>
  <li>每条记录显示文件名、账号组、原路径、大小、SHA-256、覆盖账号与快照时间；快照文件被手工删除时标记「文件缺失」，不会被当成可用版本。</li>
  <li>「下载」把快照作为附件取回（文件名带版本号），「恢复」把快照写回原路径——恢复前会先把当前内容也存一份，操作同样可反悔。</li>
  <li>保留份数由「系统设置 → 回收站、版本备份与上传扫描」里的保留数量决定；超出保留份数的旧快照连同登记行一起清理，不留点不开的幽灵条目。</li>
  <li>页面顶部还有「文件完整性校验」：选账号组、填相对路径，服务器端流式计算当前文件的 SHA-256，可与客户端 <code>Get-FileHash</code> 结果对账；超过 4 GB 或无法读取时显示「未计算」，不返回错误哈希。</li>
</ul>
<p class="small">上传配额：从 1.9.9 起，上传过程中的已写字节会计入账号组配额判定（「预留」），两个大文件同时上传不会各自看到上传前的用量、一起把配额写爆。FTP 与 SFTP 走同一套判定。</p>

"""

sub("<h2>5.9 系统设置（逐项说明）</h2>", section + "<h2>5.9 系统设置（逐项说明）</h2>")
# 目录补一条
sub("      <li>回收站</li>\n      <li>系统设置（逐项说明）</li>",
    "      <li>回收站</li>\n      <li>版本历史（1.9.9 新增）</li>\n      <li>系统设置（逐项说明）</li>")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.10）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.10.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            ) % (OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.9）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.9.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.10，历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.10.exe（历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH,
     OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.10.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.9.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.10</strong></td>'
row = ('<tr><td><strong>1.9.9</strong></td><td>2026-12-27</td>'
       '<td>文件版本历史：覆盖前快照登记进数据库，管理台可查看、下载、恢复、清理；'
       '上传在途字节计入配额预留，并发上传不再写爆配额；新增 SHA-256 文件完整性校验</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.10 · 2026-12-27 · 运行监控与深色模式</h3>"
detail = """<h3>1.9.9 · 2026-12-27 · 版本历史、配额预留与 SHA-256</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>「版本历史」页面</strong>：覆盖前的旧版本快照除了落盘，还登记进 <code>version_snapshots</code> 表（账号组、虚拟路径、存储路径、大小、SHA-256、操作人、时间）。页面支持按账号组与路径关键字筛选，逐条查看并下载、恢复、清理。对应 1.9.3 审查意见 #34。</li>
  <li><strong>恢复可反悔</strong>：恢复前先把当前文件再存一份快照，再用临时文件加原子替换写回，路径越界直接拒绝；恢复与清理都会写审计（<code>version_restore</code> / <code>version_delete</code>）。</li>
  <li><strong>保留策略与登记行一致</strong>：超出保留份数的旧快照被删除时，对应登记行同步删除，不会留下点不开的条目；目录里没有登记的旧快照按「孤儿」忽略，不做自动迁移，避免升级时误动历史数据。</li>
  <li><strong>上传配额预留</strong>：storage 新增 <code>begin_upload / add_upload / end_upload / pending</code>，配额判定把在途字节合进已用量；SFTP 每个写块落盘前先判定，FTP 写入时同样判定，超限即中断传输。对应审查意见 #20。</li>
  <li><strong>SHA-256 文件校验</strong>：版本历史页内可选账号组 + 相对路径，服务器端流式计算 SHA-256，与客户端对账；超过 4 GB 或读取失败返回「未计算」。对应审查意见 #36。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>数据库新增 <code>version_snapshots</code> 表与索引，启动时自动建立，已有账号、目录、审计记录不受影响。</li>
  <li>本版之前的快照只存在于 <code>versions/</code> 目录、没有登记行，页面不会列出，但不会被删除；需要保留的旧快照可继续从磁盘取用。</li>
  <li>配额预留只影响并发上传时的判定口径，单文件上传行为与之前一致。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)


