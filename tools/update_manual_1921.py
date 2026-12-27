# -*- coding: utf-8 -*-
"""从 1.9.20 说明书生成 1.9.21 版。

1.9.21 是工程化批次（审查意见 #64 / #65 / #66 / #69）：CI 矩阵、安装/升级/卸载自动验证、
发版自动化（更新日志 + SHA256 + 附件）、传输性能基线。用户侧可见的只有「发布附件多了一份
SHA256SUMS.txt」和「每次发版都会在干净机器上装一遍再卸一遍」，正文新增 5.4.19 一节说明怎么自查。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.20.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.21.html"

EXE_SIZE = "13,235,357"
EXE_HASH = "14B42E99FCBD1DC1159CD6CF77FD1D29F69F96068D0310CF0FDFB0142154618B"
SETUP_SIZE = "51,437,745"
SETUP_HASH = "441A5A2F1FD6D328BA48FC0F59B989B266CCD54FE82D98A79B9EA649B5725074"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 1.9.20</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.21</title>")
sub("文档版本：V3.4（对应软件 1.9.20）", "文档版本：V3.5（对应软件 1.9.21）")

section = """<h2>5.4.19 拿到安装包之后怎么自查：校验值与干净机器验证（1.9.21 新增）</h2>
<p>1.9.21 不改变任何功能，改的是「发布这件事本身」。对使用者的直接好处是：每个版本的附件多了一份
<code>SHA256SUMS.txt</code>，而且这次发版在正式发出前，已经在干净机器上把安装 → 升级 → 卸载走了一遍。</p>

<h3>校验下载到的包</h3>
<ul>
  <li>Release 附件里有 <code>SHA256SUMS.txt</code>，里面是每个附件（主程序、安装包、说明书）的
      SHA256 与文件名。PowerShell 下可以这样对：</li>
</ul>
<pre>Get-FileHash .\\WeishiFTP-Setup-1.9.21.exe -Algorithm SHA256</pre>
<ul>
  <li>哈希一致说明文件没在下载途中被截断或篡改；不一致请不要安装，重新下载。</li>
  <li>说明书 11.4 节的校验表里也记着同一组数值，三处（Release 正文、<code>SHA256SUMS.txt</code>、
      说明书）应当一致。</li>
</ul>

<h3>「干净机器验证」到底验了什么</h3>
<ul>
  <li><strong>安装</strong>：静默安装到临时目录，检查安装目录里有主程序，<code>--version</code>
      输出与版本号一致，数据目录里的 <code>sftp.db</code> 确实被初始化。</li>
  <li><strong>升级</strong>：用同一个安装包再装一次（覆盖安装），确认原有数据文件与一个预先写入的
      标记文件都还在——这就是「升级不丢数据」的机器验证。</li>
  <li><strong>卸载</strong>：静默卸载后确认程序目录已清理，而数据目录里的数据库与标记文件
      <strong>仍然保留</strong>（默认不删用户数据）。</li>
  <li>这三步现在由 <code>tools/verify_install.py</code> 完成，并在 GitHub Actions 的
      「Install check」工作流里用<strong>已发布的安装包</strong>跑一遍，日志公开可查。</li>
</ul>

<h3>传输性能基线</h3>
<ul>
  <li>每次发版前会在回环网卡上用 32 MB 数据测一次 SFTP / FTP 的上下行吞吐（每个方向测 3 次取最好值），
      结果存进仓库 <code>docs/benchmarks/&lt;版本&gt;.json</code>。</li>
  <li>与上一版基线对比，任一项跌幅超过 25% 会标记为「性能回归」，提醒开发者在发版前先查清楚原因，
      避免「功能都对、但悄悄变慢」这类问题被带进正式版。</li>
</ul>

<h3>对使用者的实际影响</h3>
<ul>
  <li>软件本身、配置项、界面、协议行为<strong>均无变化</strong>，覆盖安装即可。</li>
  <li>新增的 <code>SHA256SUMS.txt</code> 只是附件，不参与安装；不需要可以忽略。</li>
</ul>

"""

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>断电、蓝屏、磁盘写满之后：启动自检与数据库版本（1.9.20 新增）</li>",
    "      <li>断电、蓝屏、磁盘写满之后：启动自检与数据库版本（1.9.20 新增）</li>\n"
    "      <li>拿到安装包之后怎么自查：校验值与干净机器验证（1.9.21 新增）</li>")

# ---- 11.4 校验表：新增 1.9.21 行，1.9.20 降为历史
old_head = ('  <tr><td>WeishiFTP.exe（1.9.20）</td><td>13,235,384 字节<br><span class="mono">'
            'E768AE485B666B5558448E14B8CD553C462B65D5EAC121DF16C03A8D3CF92807</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.20.exe</td><td>51,438,908 字节<br><span class="mono">'
            '68368E2FA0900CBE71869913E6BA54D98F186E77F8F80069C14810262E0ED437</span></td></tr>\n')
new_head = (
    '  <tr><td>WeishiFTP.exe（1.9.21）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.21.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.20，历史）</td><td>13,235,384 字节<br><span class="mono">'
    'E768AE485B666B5558448E14B8CD553C462B65D5EAC121DF16C03A8D3CF92807</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.20.exe（历史）</td><td>51,438,908 字节<br><span class="mono">'
    '68368E2FA0900CBE71869913E6BA54D98F186E77F8F80069C14810262E0ED437</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)
sub(old_head, new_head)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.20.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.21.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.20</strong></td>'
row = ('<tr><td><strong>1.9.21</strong></td><td>2026-12-27</td>'
       '<td>工程化与发布自动化：CI 扩为 Python 3.8 / 3.11 / 3.13 × Windows 双镜像矩阵，'
       '安装 / 升级 / 卸载与数据保留在干净机器上自动验证，发版一条命令生成正文 + SHA256SUMS + 附件，'
       '传输性能留基线并标记回归</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.20 · 2026-12-27 · 可靠性（故障恢复与数据库版本迁移）</h3>"
detail = """<h3>1.9.21 · 2026-12-27 · 工程化与发布自动化</h3>
<p><span class="tag">改进</span></p>
<ul>
  <li><strong>CI 矩阵</strong>（审查意见 #64）：<code>ci.yml</code> 的测试 job 从单点
      「windows-2022 + Python 3.8」扩成矩阵——<code>windows-2022 / 3.8</code>、
      <code>windows-2022 / 3.11</code>、<code>windows-latest / 3.13</code>，
      <code>fail-fast: false</code> 让某个组合失败不掩盖其他组合的结果；
      3.13 上若固定版本依赖没有 wheel，自动退回不锁版本的安装。原单独的
      <code>compat313</code> job 职责被矩阵吸收，已删除。</li>
  <li><strong>安装 / 升级 / 卸载自动验证</strong>（审查意见 #65）：新增
      <code>tools/verify_install.py</code>，在干净机器上用已发布的安装包走
      静默安装 → 版本校验 → 覆盖安装（升级）→ 数据保留校验 → 静默卸载 → 数据保留校验；
      <code>--dry-run</code> 只做静态检查，避免在跑着正式服务的机器上误装误卸。
      新增 <code>.github/workflows/install-check.yml</code>，用 Release 里的安装包在
      <code>windows-2022</code> 上跑全流程，支持手动指定 tag。</li>
  <li><strong>发版自动化</strong>（审查意见 #66）：新增 <code>tools/gen_release.py</code>，
      从 <code>CHANGELOG.md</code> 抽当前版本段落生成发布正文，计算每个附件的 SHA256 与字节数，
      生成 GNU 风格 <code>SHA256SUMS.txt</code> 与本地 <code>RELEASE-x.y.z.md</code>；
      <code>--publish</code> 建或更新 Release 并上传附件，同名附件已存在则跳过。</li>
  <li><strong>传输性能基线</strong>（审查意见 #69）：新增 <code>tools/bench_transfer.py</code>，
      回环网卡上用 32 MB 数据测 SFTP / FTP 上下行吞吐（每方向 3 次取最好值），
      结果写入 <code>docs/benchmarks/&lt;版本&gt;.json</code>；与上一版基线对比，
      任一项跌幅超过 25% 标记回归并以非零码退出。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_1921_infra.py</code>（63 项），
      覆盖发布正文与校验清单（段落抽取、哈希、GNU 行格式、正文结构、缺段落报错）、
      安装验证脚本（静默参数、版本校验、数据保留标记、dry-run 早退、静态检查）、
      性能回归判定（阈值边界、缺字段跳过、基线挑选、重复次数）与 CI 矩阵接线。
      全量回归脚本数 33 → 34 个，合计 1,584 项。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>软件功能、配置项与界面<strong>均无变化</strong>，覆盖安装即可。</li>
  <li>Release 附件新增 <code>SHA256SUMS.txt</code>，只用于校验下载完整性，不参与安装。</li>
  <li>本版起性能基线纳入发布流程，后续版本若出现吞吐明显下降会在发布前被标记出来。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
