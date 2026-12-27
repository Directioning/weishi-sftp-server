# -*- coding: utf-8 -*-
"""从 1.9.17 说明书生成 1.9.18 版。

1.9.18 是工程可维护性版本（审查意见 #58 / #61）：
- Web 层从单文件拆成 app/web 包（86 条路由逐条等价迁移）
- 统一异常出口（AppError 家族）与静默异常日志规范
用户可感知的变化是「报错更清楚、日志更能查」，因此正文新增 5.4.16 一节；
同时更新封面、11.4 校验表、12.2 总览、12.3 明细。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.17.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.18.html"

EXE_SIZE = "13,213,725"
EXE_HASH = "A0D4204F5E95C1EE9EE70334E7B33199F8FF65C152CCB0A3DBDB98087DAA747A"
SETUP_SIZE = "51,415,529"
SETUP_HASH = "522DC46F115C3A6D119C770645584CACBFE6AA2BF4FC69F51CF178E116CE225D"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 1.9.17</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.18</title>")
sub("文档版本：V3.1（对应软件 1.9.17）", "文档版本：V3.2（对应软件 1.9.18）")

section = """<h2>5.4.16 报错信息与日志：出问题时能看到什么（1.9.18 新增）</h2>
<p>1.9.18 没有新按钮，改变的是「出错时的表现」。以前同一个错误在不同页面可能一会儿是网页、一会儿是
一堆 HTML、一会儿只在控制台闪一下就没了；现在按统一规则处理，运维照着提示和日志就能定位。</p>

<h3>接口报错统一成一段说明</h3>
<ul>
  <li>凡是页面里通过接口调用的动作（表格刷新、保存、批量操作、导出等），失败时统一返回一条
      <code>{&quot;ok&quot;: false, &quot;error&quot;: {&quot;code&quot;: &quot;...&quot;, &quot;message&quot;: &quot;...&quot;}}</code> 结构，
      前端提示条直接显示 <code>message</code>，不再出现「整页变成一段 JSON」。</li>
  <li>错误码固定四种：<code>validation_error</code>（输错了，400）、<code>permission_denied</code>（权限不够，403）、
      <code>not_found</code>（对象不在了，404）、<code>conflict</code>（状态冲突，409）。
      看到码就知道是「改输入」还是「找管理员要权限」还是「刷新页面重来」。</li>
  <li>普通页面（非接口）出错时，仍然停留在原页面，并在顶部弹出提示条说明原因，不再跳转到空白错误页。</li>
  <li>未预料的内部错误（500）统一显示一页带错误编号的说明，编号同时写进服务日志，报障时把这串编号发过来即可定位。</li>
</ul>

<h3>日志里不再有「静默吞掉的异常」</h3>
<ul>
  <li>以前为了不让某个非关键操作中断，代码里有若干处「出错就跳过」的写法，代价是问题发生时日志里什么都没有。
      1.9.18 把这些位置全部改成<strong>记一条 debug 级日志（含堆栈）后继续</strong>，共 70 处。</li>
  <li>默认日志级别是 INFO，所以正常运行时不会因为这些记录变吵；排查问题时把日志级别调到 DEBUG，
      就能看到「哪一步失败了、失败原因是什么」。</li>
  <li>真正影响主流程的错误仍是 ERROR 级，带完整堆栈，例如上传落盘失败、数据库写入失败。</li>
</ul>

<h3>对使用者的实际影响</h3>
<ul>
  <li>配置项、账号、权限、数据库结构<strong>均无变化</strong>，覆盖安装即可，客户端无感知。</li>
  <li>遇到「点了没反应」的老问题时，现在大概率能在提示条或 DEBUG 日志里看到原因，不必再靠猜。</li>
</ul>

"""

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>统一提示：成功、失败与注意事项（1.9.17 新增）</li>",
    "      <li>统一提示：成功、失败与注意事项（1.9.17 新增）</li>\n"
    "      <li>报错信息与日志：出问题时能看到什么（1.9.18 新增）</li>")

# ---- 11.4 校验表：新增 1.9.18 行，1.9.17 降为历史
old_head = ('  <tr><td>WeishiFTP.exe（1.9.17）</td><td>13,190,350 字节<br><span class="mono">'
            '1051B192762A461A3DA2D2FEEC604CF7174AE6DBEFB08F482EC0648E6ABC6F8E</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.17.exe</td><td>51,391,753 字节<br><span class="mono">'
            'F0C14029E05C6D8C5BA9926D2B02807E334D7AABE6EAE811D6004B32FA785AC6</span></td></tr>\n')
new_head = (
    '  <tr><td>WeishiFTP.exe（1.9.18）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.18.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.17，历史）</td><td>13,190,350 字节<br><span class="mono">'
    '1051B192762A461A3DA2D2FEEC604CF7174AE6DBEFB08F482EC0648E6ABC6F8E</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.17.exe（历史）</td><td>51,391,753 字节<br><span class="mono">'
    'F0C14029E05C6D8C5BA9926D2B02807E334D7AABE6EAE811D6004B32FA785AC6</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)
sub(old_head, new_head)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.17.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.18.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.17</strong></td>'
row = ('<tr><td><strong>1.9.18</strong></td><td>2026-12-27</td>'
       '<td>工程可维护性批次：管理台 Web 层由单文件拆分为 10 个路由模块（86 条路由逐条等价迁移，'
       '含路由快照回归测试）、统一业务异常出口（400 / 403 / 404 / 409 结构化错误码）与 500 错误编号、'
       '70 处静默忽略的异常改为记录 debug 日志</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.17 · 2026-12-27 · 管理台可用性（响应式、表格工具、快速搜索、配置说明）</h3>"
detail = """<h3>1.9.18 · 2026-12-27 · 工程可维护性（Web 层拆分、异常与日志规范）</h3>
<p><span class="tag">改进</span></p>
<ul>
  <li><strong>报错统一成结构化说明</strong>（审查意见 #61）：新增业务异常家族
      <code>AppError</code> 与 <code>ValidationError</code>(400) / <code>PermissionDeniedError</code>(403) /
      <code>NotFoundError</code>(404) / <code>ConflictError</code>(409)，在应用层统一捕获：
      接口请求返回 <code>{"ok": false, "error": {"code", "message", "detail"}}</code>，
      页面请求在原页弹出提示条并回跳，500 错误显示带编号的错误页且编号同时写入日志。</li>
  <li><strong>静默异常全部留痕</strong>（审查意见 #61）：全仓 <strong>70 处</strong>
      「<code>except: pass / continue</code>」改为 <code>log.debug(..., exc_info=True)</code> 后继续，
      正常级别（INFO）不变吵，排查时可调 DEBUG 看到失败原因与堆栈。</li>
  <li><strong>Web 层拆分</strong>（审查意见 #58）：原 <code>app/web.py</code>（3,148 行、86 条路由）
      拆为 <code>app/web/</code> 包——<code>factory.py</code>（应用装配、错误处理、钩子）、
      <code>helpers.py</code>（公共辅助）、<code>routes/</code> 下 10 个模块
      （dashboard / auth / users / groups / files / logs / security / settings / ops / api）。
      单文件均由 <code>build(app, ctx)</code> 注册路由，路由表 <code>rule / endpoint / methods</code>
      与拆分前逐条比对完全一致。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_1918_web_split.py</code>（65 项），
      包含 1.9.17 路由表快照（<code>tests/data/urlmap_1917.json</code>，87 条含 static）比对、
      单文件行数上限、静默 except 扫描（含 web 包）、AppError 各错误码行为。全量回归脚本数 30 → 31 个。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>本版为内部结构重组，<strong>配置项、数据库结构、SFTP / FTP 协议行为、界面功能均无变化</strong>，
      覆盖安装即可，无需迁移，客户端无感知。</li>
  <li>若有自行编写的二次开发脚本 <code>from app.web import xxx</code>，原有函数名保持不变；
      仅 <code>app.web</code> 由模块变为包，<code>import app.web</code> 用法仍兼容。</li>
  <li>需要排查细节问题时，可把日志级别调为 DEBUG 以查看原先被静默忽略的异常记录。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
