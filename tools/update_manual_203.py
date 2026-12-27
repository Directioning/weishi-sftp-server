# -*- coding: utf-8 -*-
"""从 2.0.2 说明书生成 2.0.3（V4.3）版。

2.0.3 是审计与合规报表：六类口径、Excel+HTML+PDF 一键生成、定时投递与死信。
正文新增 5.4.23 一节，讲清口径怎么算、报表怎么出、定时怎么配。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.2.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.3.html"

EXE_SIZE = "19,937,845"
EXE_HASH = "06F83A1A9135723295AC5554F4F26554D94D7C2E47340CFA4D4A018B1F747E97"
SETUP_SIZE = "58,055,277"
SETUP_HASH = "4AB128ECABC4F60126D6D8BA5FCCC9E64AAD632F7C3EEEB8DDBBCEA95B0577B4"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 2.0.2</title>",
    "<title>唯识科技SFTP 使用说明书 2.0.3</title>")
sub("文档版本：V4.2（对应软件 2.0.2）", "文档版本：V4.3（对应软件 2.0.3）")

section = """<h2>5.4.23 审计与合规报表（2.0.3 新增）</h2>
<p>2.0.3 起，散在审计日志里的动作可以按周期汇总成一份能直接交出去的报表：<strong>Excel + HTML + PDF</strong>
三种格式一次生成，也可以每月定时生成并自动投递。入口在导航「审计报表」。</p>

<h3>先看口径：六类动作，每条只归一类</h3>
<ul>
  <li>六类是固定的：<strong>登录与认证</strong> / <strong>越权与拒绝</strong> / <strong>删除与回收</strong> /
      <strong>下载与外发</strong> / <strong>账号与权限变更</strong> / <strong>封禁与锁定</strong>。
      后五类在报表里标为「高风险」，单独给一个风险总数。</li>
  <li>一条审计记录<strong>只会落进一类</strong>，所以报表里还有一栏「未归类」。
      这样总数 = 六类之和 + 未归类，加总能对上，不会同一件事被数两遍。</li>
  <li>每类都带失败次数与前几名操作账号；另有<strong>按日趋势</strong>和<strong>失败登录 IP 排行</strong>
      （含事件构成与最后一次时间），排查爆破、越权时直接看这两块。</li>
</ul>

<h3>周期怎么选</h3>
<ul>
  <li>周 = 本周一 00:00 起；月 = 当月 1 日起；季 = 当季首日起；年 = 1 月 1 日起；都算到「现在」。</li>
  <li>要指定区间选「自定义」，填起止日期即可；<strong>起止填反了会自动纠正</strong>，不会报错也不会出空表。</li>
  <li>报表文件名固定为 <code>审计报表-起始日_结束日</code>，同一周期重复生成会覆盖，不会堆一堆同名文件。</li>
</ul>

<h3>生成的三个文件</h3>
<ul>
  <li><strong>Excel</strong>：六张工作表 —— 概览 / 分类统计 / 按日趋势 / 高风险明细 / 失败登录 IP / 活跃账号，
      表头深蓝底白字，交财务或审计方时不用再二次排格式。</li>
  <li><strong>HTML</strong>：A4 可打印版式，浏览器里直接「打印 → 另存为 PDF」也行。</li>
  <li><strong>PDF</strong>：用本机 Edge / Chrome 无头打印生成。<strong>机器上没有浏览器时会明确写出原因</strong>，
      并保留已经出好的 Excel 与 HTML，不会假装成功。</li>
  <li>高风险明细最多收 5000 行，避免一次拖爆内存；超出会在概览里注明已截断。</li>
</ul>

<h3>定时生成与投递</h3>
<ul>
  <li>「系统设置 → 审计与合规报表」里配四项：报表目录、定时开关、周期、每月第几天（1–28）。</li>
  <li>开启后，维护循环里的第 9 个任务 <code>scheduled_report</code> 到点自动生成，并按已有的告警渠道
      （Webhook / SMTP）投递，不需要另配一套通道。</li>
  <li>投递失败<strong>重试 3 次</strong>（间隔 0 / 1 / 3 秒），最终失败落 <code>report_dead_letter.jsonl</code>；
      每次尝试都记进 <code>report_delivery.jsonl</code>，页面「投递轨迹」就是读它。</li>
  <li>没有配置任何通道时，投递会直接失败并写明「未配置通道」——这是提示，不是故障。</li>
</ul>

<h3>不用界面也能出报表</h3>
<ul>
  <li><code>WeishiFTP.exe --report month</code>：按周期生成到默认目录，打印产物路径。</li>
  <li><code>--report custom --report-from 2026-10-01 --report-to 2026-12-31</code>：指定区间。</li>
  <li><code>--report-out D:\\报表</code> 换目录，<code>--report-no-pdf</code> 跳过 PDF，
      <code>--report-deliver</code> 生成完顺手按配置通道投递。</li>
</ul>

<h3>本次发布包的校验值</h3>
<ul>
  <li>exe：%s 字节，SHA-256 <span class="mono">%s</span></li>
  <li>安装包：%s 字节，SHA-256 <span class="mono">%s</span></li>
</ul>

""" % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>Python 3.12 打包与 legacy 包（2.0.2 新增）</li>",
    "      <li>Python 3.12 打包与 legacy 包（2.0.2 新增）</li>\n"
    "      <li>审计与合规报表：六类口径、Excel/HTML/PDF、定时投递（2.0.3 新增）</li>")

# ---- 11.4 校验表：新增 2.0.3 行，2.0.2 降为历史
sub("<tr><td>WeishiFTP.exe（2.0.2）</td>",
    '<tr><td>WeishiFTP.exe（2.0.3）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-2.0.3.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（2.0.2，历史）</td>' % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH))
sub("<tr><td>WeishiFTP-Setup-2.0.2.exe</td>", "<tr><td>WeishiFTP-Setup-2.0.2.exe（历史）</td>")
sub("Get-FileHash .\\WeishiFTP-Setup-2.0.2.exe", "Get-FileHash .\\WeishiFTP-Setup-2.0.3.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>2.0.1</strong></td>'
row = ('<tr><td><strong>2.0.3</strong></td><td>2026-12-27</td>'
       '<td>审计与合规报表：登录 / 越权 / 删除 / 下载 / 账号变更 / 封禁六类按周月季年一键汇总为 '
       'Excel + HTML + PDF，每条只归一类、加总对得上；支持每月定时生成并复用告警渠道投递（失败重试 + 死信）</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>2.0.1 · 2026-12-27 · 限速与并发治理</h3>"
detail = """<h3>2.0.3 · 2026-12-27 · 审计与合规报表</h3>
<p><span class="tag">新功能</span> <span class="tag">合规</span></p>
<ul>
  <li><strong>统计口径</strong>：六类固定顺序（登录与认证 / 越权与拒绝 / 删除与回收 / 下载与外发 /
      账号与权限变更 / 封禁与锁定），后五类为高风险；每条审计记录只归一类，另设「未归类」一栏，
      总数 = 六类之和 + 未归类，加总对得上、不重复计数。</li>
  <li><strong>一键生成</strong>：新增 <code>app/report.py</code>，Excel 六张工作表（概览 / 分类统计 / 按日趋势 /
      高风险明细 / 失败登录 IP / 活跃账号），HTML 走 A4 可打印版式并全程转义，PDF 用本机 Edge / Chrome
      无头打印；<strong>没有浏览器时明确报原因并保留 Excel 与 HTML</strong>。</li>
  <li><strong>定时与投递</strong>：设置新增「审计与合规报表」分组（目录 / 开关 / 周期 / 每月第几天 1–28）；
      维护循环新增第 9 个任务 <code>scheduled_report</code>，到点生成并复用告警渠道投递；
      失败重试 3 次（0/1/3 秒），落 <code>report_dead_letter.jsonl</code>，每次尝试记
      <code>report_delivery.jsonl</code> 轨迹。</li>
  <li><strong>管理台与命令行</strong>：导航新增「审计报表」页（生成表单 / 定时状态 / 报表列表 / 投递轨迹，
      可下载 xlsx、html、pdf）；路由模块 10 → 11 组、总路由 86 → 92 条；命令行补
      <code>--report</code>、<code>--report-from/--report-to</code>、<code>--report-out</code>、
      <code>--report-no-pdf</code>、<code>--report-deliver</code>。</li>
  <li><strong>审计</strong>：生成 / 删除 / 投递分别记 <code>report_generate</code> /
      <code>report_delete</code> / <code>report_deliver</code>。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_203_report.py</code>（81 项），覆盖周期边界与起止纠正、
      六类归属与加总、失败 IP 口径、导出渲染与转义、投递失败落死信、定时 due 判定、页面与路由登记；
      全量回归 38 脚本 / 1,839 项，Python 3.8 与 3.12 双绿。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>覆盖安装即可，数据库结构不变（仍为 v2），老配置无需改动。</li>
  <li>定时报表默认关闭，需要时在「系统设置 → 审计与合规报表」里显式打开。</li>
  <li>PDF 依赖本机 Edge 或 Chrome；服务器是纯内核版（无浏览器）时只会出 Excel 与 HTML，属预期行为。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
