# -*- coding: utf-8 -*-
"""从 1.9.21 说明书生成 2.0.0（V4.0）版。

2.0.0 是里程碑版（审查意见 #67）：构建信息 build_info.json、代码签名接入（无证书明确跳过）、
管理台总览「版本与构建」卡片与页脚签名徽标、Python 基线抬到 3.12。
正文新增 5.4.20 一节，讲怎么在现场确认「跑的是哪个构建、有没有签名」。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.21.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.0.html"

EXE_SIZE = "13,238,991"
EXE_HASH = "7C2600BD4F7BBD739873A9B22CE799A4F5FDC0B0EADEB0BBFB4BAD9AD2160E4E"
SETUP_SIZE = "51,442,348"
SETUP_HASH = "02A5D60B6B665E676FA808DF1D8268662A140FD904B1346A9AD06D115BE6856E"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 1.9.21</title>",
    "<title>唯识科技SFTP 使用说明书 2.0.0</title>")
sub("文档版本：V3.5（对应软件 1.9.21）", "文档版本：V4.0（对应软件 2.0.0）")

section = """<h2>5.4.20 怎么确认「这台跑的是哪个构建、有没有签名」（2.0.0 新增）</h2>
<p>以前遇到「客户现场装的是不是我们发的那份」「SmartScreen 为什么弹窗」这类问题，只能看版本号，
容易说不清。2.0.0 把这两件事直接摆到管理台上，并且背后有一份可以核对的构建信息文件。</p>

<h3>总览页的「版本与构建」卡片</h3>
<ul>
  <li>打开管理台首页，右侧新增一张「版本与构建」卡片，列出：版本号、构建模式（打包版 / 源码运行）、
      构建时间与构建机、打包用的 Python 版本、运行平台、主程序路径与文件修改时间、当前数据目录。</li>
  <li>同一张卡片展示<strong>代码签名状态</strong>：已签名会显示签名者名称；未签名会写清原因
      （例如「未配置代码签名证书」「未找到 signtool.exe」）。<strong>没签就明说没签</strong>，
      不会出现「以为签过」。</li>
  <li>卡片底部注明信息来源：装的是打包版时读 exe 旁边的 <code>build_info.json</code>；
      源码运行时显示「运行环境（没有 build_info.json）」，此时构建时间等字段为空是正常的。</li>
  <li>页面底部的版本行也会带一个签名徽标，和图卡里的结论一致。</li>
</ul>

<h3>build_info.json 是什么</h3>
<ul>
  <li>打包流程在生成 exe 后，会把版本、构建时间、构建机、打包用的 Python、平台与 git 短提交写进
      <code>build_info.json</code>，安装包会带着它一起安装到程序目录。</li>
  <li>它是只读的记录文件，不参与运行逻辑；即使被删除或内容损坏，服务照常启动，
      卡片会退回「运行环境」的说法。可以放心复制它去做交付留档。</li>
</ul>

<h3>签名是怎么做的（给运维和交付同学）</h3>
<ul>
  <li>打包脚本 <code>tools/sign_build.py</code> 调用 Windows SDK 的 <code>signtool.exe</code>，
      用 SHA-256 摘要加时间戳签名，签完再 <code>verify</code> 回读签名者名称。</li>
  <li>证书通过环境变量提供：<code>WEISHI_SIGN_CERT</code> + <code>WEISHI_SIGN_PASS</code>（pfx 文件），
      或 <code>WEISHI_SIGN_THUMBPRINT</code>（证书已导入本机证书存储）。</li>
  <li>没有证书时脚本会打印「未配置证书，跳过签名」，并把结果写进 <code>sign-status.json</code>；
      加 <code>--require</code> 参数则要求必须有签名，缺证书直接失败——这一档留给 CI 用。</li>
  <li>签名只影响 Windows 的 SmartScreen 与文件属性里的「数字签名」页，
      对 SFTP / FTP 传输、权限与审计没有任何影响。</li>
</ul>

<h3>Python 版本口径</h3>
<ul>
  <li>2.0.0 起推荐 <strong>Python 3.12</strong>；3.8 仍可运行，3.13 也已通过完整测试。</li>
  <li>发布的 exe 仍由 3.8 打包，以兼容更老的 Windows（含 Server 2012 R2）；
      3.12 的验证由 CI 的全量测试矩阵承担。</li>
</ul>

"""

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>拿到安装包之后怎么自查：校验值与干净机器验证（1.9.21 新增）</li>",
    "      <li>拿到安装包之后怎么自查：校验值与干净机器验证（1.9.21 新增）</li>\n"
    "      <li>怎么确认「这台跑的是哪个构建、有没有签名」（2.0.0 新增）</li>")

# ---- 11.4 校验表：新增 2.0.0 行，1.9.21 降为历史
old_head = ('  <tr><td>WeishiFTP.exe（1.9.21）</td><td>13,235,357 字节<br><span class="mono">'
            '14B42E99FCBD1DC1159CD6CF77FD1D29F69F96068D0310CF0FDFB0142154618B</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.21.exe</td><td>51,437,745 字节<br><span class="mono">'
            '441A5A2F1FD6D328BA48FC0F59B989B266CCD54FE82D98A79B9EA649B5725074</span></td></tr>\n')
new_head = (
    '  <tr><td>WeishiFTP.exe（2.0.0）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-2.0.0.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.21，历史）</td><td>13,235,357 字节<br><span class="mono">'
    '14B42E99FCBD1DC1159CD6CF77FD1D29F69F96068D0310CF0FDFB0142154618B</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.21.exe（历史）</td><td>51,437,745 字节<br><span class="mono">'
    '441A5A2F1FD6D328BA48FC0F59B989B266CCD54FE82D98A79B9EA649B5725074</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)
sub(old_head, new_head)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.21.exe", "Get-FileHash .\\WeishiFTP-Setup-2.0.0.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.21</strong></td>'
row = ('<tr><td><strong>2.0.0</strong></td><td>2026-12-27</td>'
       '<td>里程碑：构建信息 build_info.json 与代码签名接入（无证书明确跳过），'
       '管理台总览新增「版本与构建」卡片与签名徽标，Python 基线抬到 3.12（CI 覆盖 3.8 / 3.11 / 3.12 / 3.13）</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.21 · 2026-12-27 · 工程化与发布自动化</h3>"
detail = """<h3>2.0.0 · 2026-12-27 · 里程碑：构建信息自证与代码签名</h3>
<p><span class="tag">新增</span> <span class="tag">改进</span></p>
<ul>
  <li><strong>构建信息自证</strong>（审查意见 #67）：新增 <code>app/buildinfo.py</code>，
      打包后读 exe 边上的 <code>build_info.json</code>，源码运行时按环境现算，
      对外只暴露固定字段的一组构建信息（版本、是否打包、Python、平台、构建时间、构建者、
      主程序路径与修改时间、数据目录、签名状态与签名者、信息来源）。</li>
  <li><strong>构建信息写入</strong>：新增 <code>tools/write_build_info.py</code>，打包后一行命令生成
      <code>dist/build_info.json</code>，记录版本、构建时间、构建机、打包用的 Python、平台与 git 短提交；
      安装包会把它一并装到程序目录，便于现场核对与交付留档。</li>
  <li><strong>代码签名接入</strong>：新增 <code>tools/sign_build.py</code>，按
      <code>WEISHI_SIGN_CERT</code> + <code>WEISHI_SIGN_PASS</code>（pfx）或
      <code>WEISHI_SIGN_THUMBPRINT</code>（本机证书存储）调用 Windows SDK 的 <code>signtool</code>
      做 SHA-256 签名并加时间戳，签完 <code>verify</code> 回读签名者；<strong>没有证书时明确跳过并写明原因</strong>，
      结果写 <code>sign-status.json</code>，<code>--require</code> 下缺证书直接失败。</li>
  <li><strong>管理台「版本与构建」卡片</strong>：总览新增卡片展示版本、构建模式、构建时间与构建机、
      打包用的 Python 与平台、主程序路径与修改时间、数据目录、签名状态与签名者，底部注明信息来源；
      页脚新增「已签名 / 未签名」徽标。卡片只读一个 JSON 与运行环境，<code>build_info.json</code>
      缺失或损坏时自动降级，不影响启动。</li>
  <li><strong>Python 基线 3.12</strong>：CI 矩阵加入 <code>windows-2022 / 3.12</code>，
      形成 3.8 / 3.11 / 3.12 / 3.13 四组；README 与说明书改为推荐 3.12，
      发布的 exe 仍由 3.8 打包以兼容老系统。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_200_buildinfo.py</code>（50 项），
      覆盖构建信息字段与降级（无文件 / 坏 JSON / 非 dict）、写入工具产物与签名状态继承、
      签名工具在无证书 / 证书路径不存在 / <code>--require</code> 下的行为、总览卡片与页脚徽标、
      block/endblock 平衡、CI 矩阵含 3.12、README 与 CHANGELOG 口径。
      全量回归脚本数 34 → 35 个，合计 1,569 项。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>SFTP / FTP 传输、权限、配额、审计行为<strong>均无变化</strong>，覆盖安装即可，
      原有账号、目录与日志照常保留。</li>
  <li>安装目录新增 <code>build_info.json</code>（构建记录）与可选的 <code>sign-status.json</code>
      （签名结果），都是只读记录文件，可删除、可留档，不影响运行。</li>
  <li>没有配置代码签名证书时，管理台会显示「未签名」，这是如实呈现而不是故障；
      需要消除 SmartScreen 提示请配置 OV / EV 证书后重新打包签名。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
