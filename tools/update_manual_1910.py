# -*- coding: utf-8 -*-
"""从 1.9.8 说明书生成 1.9.10 版：
- 封面与文档版本号
- 11.4 校验表（新增 1.9.10 行，1.9.8 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.8.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.10.html"

EXE_SIZE = "13,089,968"
EXE_HASH = "9450CD23F7295F622892C10534FB8F162D3A3C79D28BB91738F290854397D0D2"
SETUP_SIZE = "51,289,652"
SETUP_HASH = "179D06A214557996D6D3F0E914E8F487B15CEC716573E31A52C1897D8E110E25"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:60])
        return False
    html = html.replace(old, new, count)
    return True


# ---- 封面 / 文档版本
sub("<title>唯识科技SFTP 使用说明书 1.9.8</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.10</title>")
sub("文档版本：V2.2（对应软件 1.9.8）", "文档版本：V2.3（对应软件 1.9.10）")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.8）</td><td>13,083,958 字节<br><span class="mono">'
            '6D760D0C0B8763E99EFF96F6484C5B9A101C73AEFF778186290C327FCD33DB9C</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.8.exe</td><td>51,285,465 字节<br><span class="mono">'
            '864B0C89A6B44BFEDFBE7E9288F52492EDC15013B857F1AC65F0F575722C9D3B</span></td></tr>\n')
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.10）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.10.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.8，历史）</td><td>13,083,958 字节<br><span class="mono">'
    '6D760D0C0B8763E99EFF96F6484C5B9A101C73AEFF778186290C327FCD33DB9C</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.8.exe（历史）</td><td>51,285,465 字节<br><span class="mono">'
    '864B0C89A6B44BFEDFBE7E9288F52492EDC15013B857F1AC65F0F575722C9D3B</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.8.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.10.exe")

# ---- 12.2 总览
anchor = '  <tr><td><strong>1.9.8</strong></td>'
row = ('  <tr><td><strong>1.9.10</strong></td><td>2026-12-27</td>'
       '<td>运行监控与深色模式：总览新增「数据库与告警」卡（数据库 / WAL 大小、空闲页、完整性检查、告警队列），'
       '后台维护新增每日数据库检查；告警出口加上限与重试；界面支持跟随系统的深色模式</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.8 · 2026-12-27 · 数据可靠性加固</h3>"
detail = """<h3>1.9.10 · 2026-12-27 · 运行监控与深色模式</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>总览新增「数据库与告警」卡</strong>：一屏看清数据库文件大小、WAL 日志大小、空闲页占比、最近一次完整性检查、告警队列深度与告警失败次数。WAL 超过 64 MB 或空闲页超过 25% 时，卡片右上角直接给出提示，并建议执行一次 WAL 截断检查点。</li>
  <li><strong>后台维护新增第 7 个任务「数据库检查」</strong>：每天跑一次 <code>PRAGMA quick_check</code>，顺带在 WAL 超过阈值时做截断检查点，结果写进维护日志的「上次运行 / 结果」两列，异常会记 <code>failures</code> 并在总览提示。</li>
  <li><strong>告警出口有了上限与重试</strong>：同一来源在抑制窗口内的重复告警只入队一次、其余合并计数；队列固定 200 条，溢出时丢弃并计 <code>dropped</code>，不再无界吃内存；每条告警最多重试 2 次（5 秒 / 10 秒退避），最近一次错误与发生时间可在总览看到。</li>
  <li><strong>深色模式</strong>：右上角主题按钮在「跟随系统 / 浅色 / 深色」三态间循环，选择记在浏览器本地；页面在样式加载前就先把主题定好，刷新不会先白一下再变黑。</li>
</ul>
<p><span class="tag">修复</span></p>
<ul>
  <li><strong>告警队列无界</strong>：以前告警积压多少就占多少内存，长时间 webhook 不通会把进程拖到卡死；现在有上限、有丢弃计数、有健康状态。</li>
  <li><strong>深色模式下浅底深字的组件</strong>：安全防护清单、资源与磁盘卡、图表网格与表尾原来仍是浅色底，切到深色后字几乎看不清，已统一到暗色面板并补足对比度。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>无数据库结构变更，覆盖安装即可，账号、目录、审计记录不受影响。</li>
  <li>WAL 截断是 SQLite 官方支持的常规维护操作，只回收已提交数据的历史日志，不会丢已提交事务。</li>
  <li>本版同时把 CI 扩展到 Python 3.13（2.0.0 的前置验证）；随包发布的 exe 仍由 3.8 构建，运行环境与之前一致，不需要装 Python。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
