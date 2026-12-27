# -*- coding: utf-8 -*-
"""从 1.9.18 说明书生成 1.9.19 版。

1.9.19 是工程可维护性第二批（审查意见 #59 / #60）：
- SFTP 引擎从单文件拆成 app/sftp 包（兼容入口保留）
- SFTP 与 FTP 共用一套文件管理判定（app/fileservice.py）
用户可感知的变化是「同一文件在两套协议下结论一致」，正文新增 5.4.17 一节；
同时更新封面、11.4 校验表、12.2 总览、12.3 明细。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.18.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.19.html"

EXE_SIZE = "13,224,893"
EXE_HASH = "81C0EE2C99F88A3AF4E8F5BCA688EED6AD99F818B5D4CFD5E92C144BA58400DF"
SETUP_SIZE = "51,427,414"
SETUP_HASH = "8503898463D2C30F82CD011855045FEE46C644BFEDCD09838280E1B3C54B6357"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 1.9.18</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.19</title>")
sub("文档版本：V3.2（对应软件 1.9.18）", "文档版本：V3.3（对应软件 1.9.19）")

section = """<h2>5.4.17 两套协议同一套判定：SFTP 与 FTP 不再各自解释规则（1.9.19 新增）</h2>
<p>1.9.19 没有新按钮，也没有新配置项。改变的是「判定的出处」：以前同一个文件用 SFTP 传和用 FTP 传，
若干检查（是否越界、是否可写、配额够不够、磁盘还剩多少、覆盖前要不要留快照、删除进不进回收站）
是两段各自实现的代码，细节上出现过不一致；现在这些都收进 <code>app/fileservice.py</code> 一处，
两套协议只是调用方。</p>

<h3>你现在能观察到的差别</h3>
<ul>
  <li><strong>结论一致</strong>：同一个账号、同一个路径，无论客户端走 SFTP 还是 FTP，被拦下的原因和提示相同
      （例如越界、只读、配额满、磁盘不足），不会再出现「SFTP 能传、FTP 说空间不够」这类分歧。</li>
  <li><strong>覆盖前的版本快照一致</strong>：两个协议都会在覆盖已有文件前先做版本快照（按组设置决定保留份数），
      FTP 上传覆盖不再漏记。</li>
  <li><strong>删除进回收站一致</strong>：两个协议的删除都会先尝试移入回收站，回收站不可用时才退回真实删除，
      行为与提示对齐。</li>
  <li><strong>批量破坏性操作计数跨协议累计</strong>：同一账号短时间内大量删除 / 覆盖，无论是用哪种协议操作的，
      都计进同一个计数，达到阈值照旧告警（阈值与时间窗仍在「设置 → 安全」里）。</li>
  <li><strong>写入过程中的配额判定统一</strong>：上传途中超出配额时，两个协议都在写入时就失败结束，
      不会先把磁盘写满再报错。</li>
</ul>

<h3>内部结构变化（对使用者透明）</h3>
<ul>
  <li>SFTP 引擎由原来的单文件（约 1,276 行）拆成 <code>app/sftp/</code> 包：
      <code>common</code>（审计与路径判定）、<code>session</code>、<code>handle</code>（文件句柄读写）、
      <code>interface</code>（权限与策略入口）、<code>auth</code>（SSH 认证）、
      <code>transport</code>（传输计数与限速）、<code>app</code>（服务装配）。</li>
  <li><code>app/sftp_server.py</code> 保留为兼容入口，继续导出 <code>SFTPServerApp</code> /
      <code>SFTPInterface</code> / <code>SFTPHandle</code> / <code>SSHServer</code> 等原有名字，
      自测脚本和二次开发代码无需改动。</li>
</ul>

<h3>对使用者的实际影响</h3>
<ul>
  <li>配置项、账号、权限、数据库结构、界面<strong>均无变化</strong>，覆盖安装即可，客户端无感知。</li>
  <li>唯一可能注意到的变化是个别错误提示的<strong>先后顺序</strong>：先判权限、再判扩展名 / 配额 / 磁盘，
      提示文字本身未改，仍按原含义阅读。</li>
</ul>

"""

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>报错信息与日志：出问题时能看到什么（1.9.18 新增）</li>",
    "      <li>报错信息与日志：出问题时能看到什么（1.9.18 新增）</li>\n"
    "      <li>两套协议同一套判定：SFTP 与 FTP 不再各自解释规则（1.9.19 新增）</li>")

# ---- 11.4 校验表：新增 1.9.19 行，1.9.18 降为历史
old_head = ('  <tr><td>WeishiFTP.exe（1.9.18）</td><td>13,213,725 字节<br><span class="mono">'
            'A0D4204F5E95C1EE9EE70334E7B33199F8FF65C152CCB0A3DBDB98087DAA747A</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.18.exe</td><td>51,415,529 字节<br><span class="mono">'
            '522DC46F115C3A6D119C770645584CACBFE6AA2BF4FC69F51CF178E116CE225D</span></td></tr>\n')
new_head = (
    '  <tr><td>WeishiFTP.exe（1.9.19）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.19.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.18，历史）</td><td>13,213,725 字节<br><span class="mono">'
    'A0D4204F5E95C1EE9EE70334E7B33199F8FF65C152CCB0A3DBDB98087DAA747A</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.18.exe（历史）</td><td>51,415,529 字节<br><span class="mono">'
    '522DC46F115C3A6D119C770645584CACBFE6AA2BF4FC69F51CF178E116CE225D</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)
sub(old_head, new_head)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.18.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.19.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.18</strong></td>'
row = ('<tr><td><strong>1.9.19</strong></td><td>2026-12-27</td>'
       '<td>工程可维护性批次（续）：SFTP 引擎由单文件拆分为 app/sftp 包（兼容入口保留），'
       'SFTP 与 FTP 的路径归属 / 权限 / 配额 / 磁盘 / 覆盖快照 / 回收站删除 / 批量告警计数'
       '收敛到同一套文件管理服务</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.18 · 2026-12-27 · 工程可维护性（Web 层拆分、异常与日志规范）</h3>"
detail = """<h3>1.9.19 · 2026-12-27 · 工程可维护性（SFTP 引擎拆分、共用文件管理服务）</h3>
<p><span class="tag">改进</span></p>
<ul>
  <li><strong>共用文件管理服务</strong>（审查意见 #60）：新增 <code>app/fileservice.py</code>
      （<code>FileService</code>），把原先 SFTP 与 FTP 各写一遍的判定收成一处——
      <code>allows</code> / <code>require</code>（权限）、<code>target_root</code> / <code>mount_point</code>
      （归属与挂载）、<code>quota_exceeded</code>（配额）、<code>pre_write</code>（磁盘保护 + 扩展名策略）、
      <code>before_overwrite</code>（覆盖前版本快照，含续传跳过）、<code>delete_file</code>（回收站，失败回退真删）、
      <code>note_destructive</code>（批量破坏性操作计数）、<code>invalidate_usage</code>（用量缓存失效）。</li>
  <li><strong>SFTP 引擎拆分</strong>（审查意见 #59）：原 <code>app/sftp_server.py</code>（1,276 行）拆为
      <code>app/sftp/</code> 包——<code>common</code>（33 行）、<code>session</code>（26 行）、
      <code>handle</code>（193 行）、<code>interface</code>（约 380 行）、<code>auth</code>（267 行）、
      <code>transport</code>（111 行）、<code>app</code>（277 行）；
      <code>app/sftp_server.py</code> 退化为约 30 行兼容入口，原导出名（<code>SFTPServerApp</code> /
      <code>SFTPInterface</code> / <code>SFTPHandle</code> / <code>SSHServer</code> / <code>_audit</code> /
      <code>_inside</code> / <code>SFTP_FLAG_*</code>）全部保留，未识别属性经 <code>__getattr__</code> 转发。</li>
  <li><strong>FTP 侧同步收口</strong>：<code>app/ftp_server.py</code> 的 <code>_VirtualFS</code> 改为委托
      <code>FileService</code>（归属 / 挂载 / 配额 / 写前关卡 / 覆盖快照 / 删除 / 回收站），
      上传途中的配额判定也改为调用 <code>quota_exceeded</code>，两套协议不再各自持有实现。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_1919_split_service.py</code>（82 项），
      覆盖包结构行数上限、兼容导出与 <code>__module__</code>、共用服务能力清单、权限与归属判定
      （含 SFTP / FTP 对同一路径结论一致）、配额边界与磁盘保护拦截、覆盖快照三态（skip / resume / snapshot）、
      回收站与回退真删、跨协议批量计数、以及「同一判定不再各写一遍」的源码扫描。
      全量回归脚本数 31 → 32 个，合计 1,459 项。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>本版为内部结构重组，<strong>配置项、数据库结构、界面功能、协议行为均无变化</strong>，
      覆盖安装即可，无需迁移，客户端无感知。</li>
  <li>错误提示的<strong>判定顺序</strong>略有调整（权限 → 扩展名 / 配额 / 磁盘 → 覆盖前快照），
      与 SFTP 侧统一；提示文字未改。</li>
  <li>二次开发若 <code>from app.sftp_server import xxx</code>，用法不变；也可直接用
      <code>from app.fileservice import FileService</code> 复用同一套判定。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
