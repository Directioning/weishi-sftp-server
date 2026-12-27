# -*- coding: utf-8 -*-
"""从 2.0.0 说明书生成 2.0.1（V4.1）版。

2.0.1 是限速与并发治理：账号 / 账号组共享带宽池（令牌桶 + 票据轮转），
并发满了先排队等空位。正文新增 5.4.21 一节，讲清楚三件事：
组的带宽上限怎么算、为什么多开连接不再翻倍、并发排队是什么感觉。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.0.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-2.0.1.html"

EXE_SIZE = "13,253,224"
EXE_HASH = "5BA0C57F471CBAA89E2F40C2D6AB57B45320FCC48F3BFA95FF7DACDBD771FE40"
SETUP_SIZE = "51,460,584"
SETUP_HASH = "0644855BB2EC0583454F216DAFF94FA992D82842E40153F5C4FFD6795EC42600"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 2.0.0</title>",
    "<title>唯识科技SFTP 使用说明书 2.0.1</title>")
sub("文档版本：V4.0（对应软件 2.0.0）", "文档版本：V4.1（对应软件 2.0.1）")

section = """<h2>5.4.21 账号组共享带宽与并发排队（2.0.1 新增）</h2>
<p>以前限速是「按连接」算的：一个账号配了 512 KB/s，开两条连接实际就是 1 MB/s，
客户端多开线程就能绕过限制；并发满了则直接拒绝，用户看到报错不知道是「等一下就好」还是「真没权限」。
2.0.1 把这两件事改成了更符合直觉的模型。</p>

<h3>限速改成「按账号 / 按账号组共享一份配额」</h3>
<ul>
  <li><strong>账号级共享</strong>：同一个账号的所有连接（SFTP 与 FTP 都算）共用一个桶，
      下载、上传分别计。开 10 条连接也只吃账号上配的那一份速度，多开不再翻倍。</li>
  <li><strong>账号组共享池</strong>：账号组编辑页新增「组带宽上限（KB/s）」。
      填了之后，组内所有账号、所有连接共用一个桶，按票据轮转分：每条连接拿到接近均分的速率，
      而不是先连上的先抢。</li>
  <li><strong>两级都配时以组为准</strong>：组上限代表整组的总出口，是硬约束；
      只配了一级时就用那一级。</li>
  <li><strong>都不配就是不限速</strong>：账号的上下行限速留 0、组的组带宽留 0，行为和以前一样。</li>
  <li><strong>突发不会被打断</strong>：桶里有默认 0.5 秒的突发额度，小文件连着传不会被卡成「一秒传一点」，
      平均速率仍然按配置走。</li>
</ul>

<h3>并发满了先排队，不是直接报错</h3>
<ul>
  <li>当账号、账号组或全站的并发上限命中时，服务端会让这条连接<strong>排队等空位</strong>，
      默认最多等 5 秒（「系统设置 → 连接与容量 → 并发已满时排队等待」）。</li>
  <li>等到空位立即放行，登录成功；等不到才拒绝，并且原因里写明「已排队 X 秒仍无空位」，
      客户端能看出是排队超时，而不是密码或权限问题。</li>
  <li>把它改成 0 就回到旧行为：一超额立刻拒绝。对「连接数必须严格卡死、不允许排队」的场景，
      调 0 即可。</li>
  <li>排队是公平的：同一账号的多个等待者轮流判断，不会出现某条连接一直排不上。</li>
</ul>

<h3>总览页的「限速与队列」卡片</h3>
<ul>
  <li>四个数字：限速池数量（当前有多少个共享桶在工作）、限速生效次数与平均等待、
      累计放行量、排队后成功 / 仍被拒的次数与最长等待。</li>
  <li>下方表格列出放行量最大的几个池：池名（账号或组 + 方向）、配置速率、排队人数与峰值、
      生效次数、放行量。排查「谁在占带宽」时直接看这张表。</li>
  <li>这些计数都在进程内，服务重启即清零，只用于观察，不参与限速判定。</li>
</ul>

<h3>怎么配才合理（建议）</h3>
<ul>
  <li>按部门建账号组，给组配一个总出口（例如 20 MB/s），组内账号再按人配小的上限；
      这样组不会把线路打满，个人也不会互相抢。</li>
  <li>对外发布目录、备份拉取这类「机器账号」，用账号级限速即可，不必进组。</li>
  <li>并发排队默认 5 秒适合办公场景；面向自动化脚本、要求失败快的地方，调成 1～2 秒。</li>
</ul>

"""

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>怎么确认「这台跑的是哪个构建、有没有签名」（2.0.0 新增）</li>",
    "      <li>怎么确认「这台跑的是哪个构建、有没有签名」（2.0.0 新增）</li>\n"
    "      <li>账号组共享带宽与并发排队（2.0.1 新增）</li>")

# ---- 11.4 校验表：新增 2.0.1 行，2.0.0 降为历史
old_head = ('  <tr><td>WeishiFTP.exe（2.0.0）</td><td>13,238,991 字节<br><span class="mono">'
            '7C2600BD4F7BBD739873A9B22CE799A4F5FDC0B0EADEB0BBFB4BAD9AD2160E4E</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-2.0.0.exe</td><td>51,442,348 字节<br><span class="mono">'
            '02A5D60B6B665E676FA808DF1D8268662A140FD904B1346A9AD06D115BE6856E</span></td></tr>\n')
new_head = (
    '  <tr><td>WeishiFTP.exe（2.0.1）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-2.0.1.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（2.0.0，历史）</td><td>13,238,991 字节<br><span class="mono">'
    '7C2600BD4F7BBD739873A9B22CE799A4F5FDC0B0EADEB0BBFB4BAD9AD2160E4E</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-2.0.0.exe（历史）</td><td>51,442,348 字节<br><span class="mono">'
    '02A5D60B6B665E676FA808DF1D8268662A140FD904B1346A9AD06D115BE6856E</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH)
sub(old_head, new_head)
sub("Get-FileHash .\\WeishiFTP-Setup-2.0.0.exe", "Get-FileHash .\\WeishiFTP-Setup-2.0.1.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>2.0.0</strong></td>'
row = ('<tr><td><strong>2.0.1</strong></td><td>2026-12-27</td>'
       '<td>限速与并发治理：账号 / 账号组共享带宽池（令牌桶 + 票据轮转，多开连接不再翻倍），'
       '并发满载先排队等空位（可配 0～60 秒），总览新增「限速与队列」卡片</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>2.0.0 · 2026-12-27 · 里程碑：构建信息自证与代码签名</h3>"
detail = """<h3>2.0.1 · 2026-12-27 · 限速与并发治理</h3>
<p><span class="tag">新增</span> <span class="tag">改进</span></p>
<ul>
  <li><strong>令牌桶限速</strong>：新增 <code>app/sched.py</code>，按速率补令牌，
      默认突发额度 0.5 秒流量，单次授予按「速率 / 8」切块并限制在 4～64 KB，
      避免一个大请求抢走整个桶；限速器与旧 <code>transfers.Throttle</code> 同签名，
      SFTP 与 FTP 两侧直接换用，不改调用点。</li>
  <li><strong>账号级共享</strong>：同一账号的多条连接共用一份配额，多开不再翻倍。</li>
  <li><strong>账号组共享池</strong>：<code>groups.max_kbps</code>（新列，新库建表即有、老库自动迁移），
      组内所有连接共用一个桶，按票据轮转（deficit round robin）接近均分；两级都配时以组为准。</li>
  <li><strong>并发排队准入</strong>：<code>limits.check_admission</code> 新增排队参数，
      三级上限命中后先等空位（新设置项 <code>admission_wait_seconds</code>，默认 5 秒，0 = 旧行为），
      超时拒绝并写明「已排队 X 秒仍无空位」；SFTP 与 FTP 走同一入口。</li>
  <li><strong>管理台</strong>：总览新增「限速与队列」卡片（池数量、在等连接与峰值、生效次数与平均等待、
      累计放行量、排队放行 / 拒绝与最长等待，以及放行量最大的池明细）；账号组编辑页新增组带宽上限并附说明。</li>
  <li><strong>结构迁移</strong>：<code>SCHEMA_VERSION</code> 1 → 2，新增步骤
      「2.0.1 账号组带宽共享池：groups.max_kbps」，老库启动自动补列、幂等。</li>
  <li><strong>回归防线</strong>：新增 <code>tests/test_201_throttle.py</code>（72 项），
      全量回归脚本数 35 → 36 个，合计 1,709 项，Python 3.8 与 3.12 两个运行时全绿。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>覆盖安装即可，<code>groups</code> 表自动补 <code>max_kbps</code>（默认 0 = 组不额外限速），
      原有账号、目录、日志照常保留。</li>
  <li>默认排队 5 秒：并发满时客户端最多多等 5 秒；希望保持「立刻拒绝」请把该值改为 0。</li>
  <li>不需要账号组共享带宽时，组带宽留 0 即可，限速仍按账号生效。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
