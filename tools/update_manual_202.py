# -*- coding: utf-8 -*-
"""从 2.0.1 说明书生成 2.0.2（V4.2）版。

2.0.2 是 3.12 打包链迁移：exe 改由 Python 3.12 构建，打包收成一条命令，
3.8 保留为 legacy。正文新增 5.4.22 一节，讲清两套包怎么选、一条命令怎么打。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.1.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.2.html"

EXE_SIZE = "19,905,200"
EXE_HASH = "7C9D6F4FFA635C210E9593603CDB1E2759AB010ADA1C1A0092BE991B401DB0B6"
SETUP_SIZE = "58,025,176"
SETUP_HASH = "F34E8B84C119BCE9FAB34C983DFA1918A880C099C0922A71E97B75BBBC3E9370"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 2.0.1</title>",
    "<title>唯识科技SFTP 使用说明书 2.0.2</title>")
sub("文档版本：V4.1（对应软件 2.0.1）", "文档版本：V4.2（对应软件 2.0.2）")
sub("更新日期：2026-12-01", "更新日期：2026-12-27")

section = """<h2>5.4.22 Python 3.12 打包与 legacy 包（2.0.2 新增）</h2>
<p>2.0.2 起 exe 用 <strong>Python 3.12</strong> 构建，打包从原来手工四步收成一条命令；
需要兼容更老的系统时，仍可用 <strong>3.8 legacy</strong> 打一份等价功能的包。两套包功能一致，只是运行时与依赖不同。</p>

<h3>两套包怎么选</h3>
<ul>
  <li><strong>默认装 3.12 包</strong>：Release 里主推的就是它（<code>WeishiFTP.exe</code> 与
      <code>WeishiFTP-Setup-2.0.2.exe</code>）。Windows 10 / 11、Windows Server 2016 及以上都建议用它，
      依赖全部是 3.12 新轮子，安全更新跟得上。</li>
  <li><strong>老系统才用 legacy</strong>：Windows Server 2012 R2 这类环境，如果主包启动异常，用
      <code>--legacy</code> 打的 3.8 包即可，功能、界面、数据格式完全相同，可以直接互换（同一份
      <code>sftp.db</code> 两边都能读）。</li>
  <li><strong>体积差异别当成功能差异</strong>：3.12 包 exe 约 19.9 MB、安装包约 58.0 MB；
      3.8 包 exe 约 13.3 MB、安装包约 51.5 MB。只是运行时和依赖的打包体积不同。</li>
  <li><strong>怎么确认手上这份是哪个</strong>：管理台「版本与构建」卡片里的 <code>python</code> 字段，
      或者 exe 同目录的 <code>build_info.json</code>，会如实写 <code>3.12.x</code> 或 <code>3.8.x</code>。</li>
</ul>

<h3>打包只要一条命令</h3>
<ul>
  <li>先装 3.12 口径的打包依赖：<code>python -m pip install -r requirements-312.txt</code>
      （3.8 老环境仍用原来的 <code>requirements.txt</code>，两份 pin 不能混用）。</li>
  <li>然后 <code>python tools/build_exe.py</code>：脚本自己找 3.12 解释器，缺 PyInstaller 会直接告诉你要装哪份依赖，
      不会跑到一半才报错。</li>
  <li>它按固定顺序做完四件事：PyInstaller（<code>build.spec</code>）→ <code>tools/sign_build.py</code>
      （没证书会明确写「跳过」，不算失败）→ <code>tools/write_build_info.py</code> → Inno Setup 6（<code>installer.iss</code>）。</li>
  <li>结束时打印 exe 与安装包的大小和 SHA-256，可直接粘进发版说明；<code>--no-installer</code> 只出 exe，
      <code>--legacy</code> 用 3.8 打 legacy 包，<code>--python &lt;路径&gt;</code> 指定解释器。</li>
</ul>

<h3>本次发布包的校验值</h3>
<ul>
  <li>exe：%s 字节，SHA-256 <span class="mono">%s</span></li>
  <li>安装包：%s 字节，SHA-256 <span class="mono">%s</span></li>
</ul>

""" % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>账号组共享带宽与并发排队（2.0.1 新增）</li>",
    "      <li>账号组共享带宽与并发排队（2.0.1 新增）</li>\n"
    "      <li>Python 3.12 打包与 legacy 包（2.0.2 新增）</li>")

# ---- 11.4 校验表：新增 2.0.2 行，2.0.1 降为历史
sub("<tr><td>WeishiFTP.exe（2.0.1）</td>",
    '<tr><td>WeishiFTP.exe（2.0.2）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-2.0.2.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（2.0.1，历史）</td>' % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH))
sub("<tr><td>WeishiFTP-Setup-2.0.1.exe</td>", "<tr><td>WeishiFTP-Setup-2.0.1.exe（历史）</td>")
sub("Get-FileHash .\\WeishiFTP-Setup-2.0.1.exe", "Get-FileHash .\\WeishiFTP-Setup-2.0.2.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>2.0.1</strong></td>'
row = ('<tr><td><strong>2.0.2</strong></td><td>2026-12-27</td>'
       '<td>3.12 打包链迁移：exe 改由 Python 3.12 构建，打包收成 <code>tools/build_exe.py</code> 一条命令'
       '（含依赖预检与产物哈希输出），3.8 保留为 legacy 包</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>2.0.1 · 2026-12-27 · 限速与并发治理</h3>"
detail = """<h3>2.0.2 · 2026-12-27 · 3.12 打包链迁移</h3>
<p><span class="tag">改进</span> <span class="tag">工程化</span></p>
<ul>
  <li><strong>依赖口径</strong>：新增 <code>requirements-312.txt</code>，3.12 口径全部精确锁定
      （<code>pyinstaller 6.22.3</code>、<code>pywin32 312</code>、<code>cryptography 51.0.1</code>、
      <code>paramiko 5.1.0</code>、<code>flask 3.1.3</code>、<code>pyftpdlib 2.2.0</code>、<code>waitress 3.0.2</code> 等）；
      <code>requirements.txt</code> 原样保留给 3.8 legacy 与老环境（旧 pin 没有 cp312 轮子，不能混用）。</li>
  <li><strong>一条命令打包</strong>：新增 <code>tools/build_exe.py</code>，默认找 3.12、<code>--legacy</code> 走 3.8、
      <code>--no-installer</code> 只出 exe、<code>--python</code> 指定解释器；先做环境预检
      （缺 PyInstaller 直接给要装的 requirements 命令、缺 Inno Setup 明确跳过）。</li>
  <li><strong>固定流水线</strong>：PyInstaller（<code>build.spec</code>）→ <code>sign_build.py</code>
      （无证书明确跳过）→ <code>write_build_info.py</code> → <code>ISCC installer.iss</code>，
      结束时打印 exe 与安装包的大小和 SHA-256。</li>
  <li><strong>CI 与安装验证</strong>：<code>ci.yml</code> 补上 2.0.1 / 2.0.2 的用例步骤；
      <code>install-check.yml</code> 改用 Python 3.12 + <code>requirements-312.txt</code>，与发布包口径一致。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_202_packaging.py</code>（46 项），
      全量回归脚本数 36 → 37 个、合计 1,755 项，Python 3.8 与 3.12 两个运行时全绿。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>覆盖安装即可，运行时逻辑与 2.0.1 完全一致，数据格式不变。</li>
  <li>exe 体积由 13.3 MB 增至 19.9 MB（3.12 运行时与依赖更大），安装包 58.0 MB。</li>
  <li>Windows Server 2012 R2 等老系统如遇主包启动异常，改用 <code>--legacy</code> 的 3.8 包，功能相同。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
