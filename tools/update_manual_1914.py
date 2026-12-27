# -*- coding: utf-8 -*-
"""从 1.9.13 说明书生成 1.9.14 版：
- 封面与文档版本号
- 5.4.3 之后新增 5.4.4「未完成上传」与 5.4.5「诊断包」正文小节
- 11.4 校验表（新增 1.9.14 行，1.9.13 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.13.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.14.html"

EXE_SIZE = "13,147,714"
EXE_HASH = "B3B79F1C8EFA1EC89CE10E6D2FEDC848217112D464BAC3AACF7973059D0B545E"
SETUP_SIZE = "51,352,089"
SETUP_HASH = "307DBE86F762B7223A72FF98E89B34DFB933B5529FCBB01F0E1F8448B6F933B7"

OLD_EXE_SIZE = "13,130,474"
OLD_EXE_HASH = "AEFA8046E3CD86C797667820E89D4AD463EDD92667F3A3A62CD392A079773699"
OLD_SETUP_SIZE = "51,331,871"
OLD_SETUP_HASH = "7F46FC35184CE4E0960DD6487DDDE179CBB17A77A6A66B7A85745AC56FA43216"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:60])
        return False
    html = html.replace(old, new, count)
    return True


# ---- 封面 / 文档版本
sub("<title>唯识科技SFTP 使用说明书 1.9.13</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.14</title>")
sub("文档版本：V2.7（对应软件 1.9.13）", "文档版本：V2.8（对应软件 1.9.14）")

# ---- 5.4.3 之后补「未完成上传」与「诊断包」正文
section = """<h2>5.4.4 未完成上传：断线留下的半截文件（1.9.14 新增）</h2>
<p>上传传到一半断线、超配额被拒、或者直接把客户端关掉，磁盘上就会留下一个只写了一半的文件。
管理员平时看不到它，只会在某天发现「这文件怎么打不开」，或者某天发现磁盘被这些半截文件吃满了。
1.9.14 在左侧导航「系统 → 未完成上传」里把这些都列出来。</p>

<h3>它是怎么被记下来的</h3>
<ul>
  <li>SFTP 与 FTP 的每次上传，开始时在数据库登记一条记录（账号、协议、虚拟路径、真实路径、开始时间）。</li>
  <li>正常上传结束<strong>自动删除这条记录</strong>，所以列表里剩下的都是异常的。</li>
  <li>断线、失败、超配额、客户端强退、服务被停：记录保留并标记为「未完成」。</li>
  <li>服务重启时，上一进程留下的「进行中」记录一律视为被中断，自动转成「未完成」。</li>
  <li>为了不拖慢传输，只在开始与结束各写一次数据库，所以「已写入」是最后一次已知大小，
      不是实时进度；页面上「残留文件」一列显示的是磁盘上文件<strong>当前实际大小</strong>。</li>
</ul>

<h3>页面怎么用</h3>
<ul>
  <li>顶部六张卡：未完成条数、进行中条数、磁盘上还能找到的残留文件数、这些文件合计占用、当前保留天数、最近一次清理时间。</li>
  <li>下方「记录列表」最多显示最近 200 条，含账号、协议、虚拟路径、已写入、状态、开始与最后更新时间。</li>
  <li><strong>仅删记录</strong>：只把这条记录从列表里去掉，磁盘上的文件原样保留（确认文件另有用途时用）。</li>
  <li><strong>清理文件</strong>：把半截文件移入回收站（回收站过期后才彻底删除，仍可恢复），然后删掉记录。</li>
  <li>右上角<strong>立即清理</strong>：按当前保留天数马上清理一次，不用等后台任务。</li>
</ul>

<h3>清理策略（在「系统设置」里改）</h3>
<ul>
  <li><strong>未完成上传记录保留天数</strong>：默认 7 天，超过的天数由后台维护任务每小时清理一次。</li>
  <li><strong>到期时连残留文件一起清理</strong>：<strong>默认关闭</strong>。关闭时只删记录、保留磁盘文件，
      避免服务端替用户决定「这个半截文件不要了」；开启后到期记录对应的残留文件会移入回收站。</li>
  <li>这套逻辑和「立即清理」按钮共用同一个函数，手工清理与自动清理结果一致。</li>
</ul>

<h2>5.4.5 诊断包：一键导出脱敏的运行信息（1.9.14 新增）</h2>
<p>现场报障时最耗时的一步是「让对方把日志和配置发过来」，而管理员又不敢直接打包整个数据目录——
里面躺着密码哈希、TOTP 密钥、Webhook 令牌和证书私钥。1.9.14 在「系统 → 诊断包」提供一个可以放心外发的 zip。</p>

<h3>包内九个文件</h3>
<ul>
  <li><code>README.txt</code>：这个包是什么、脱敏了哪些东西、怎么读。</li>
  <li><code>env.json</code>：程序版本、数据目录、Python 版本、平台。</li>
  <li><code>health.json</code>：生成时刻的运行体检快照（端口、存储、数据库、证书）。</li>
  <li><code>settings.json</code>：系统设置全量，敏感字段替换为 <code>***</code>。</li>
  <li><code>summary.json</code>：账号组与账号的关键属性（不含密码哈希、公钥、TOTP）。</li>
  <li><code>audit_recent.csv</code>：最近 1000 条审计事件，详情做关键词脱敏。</li>
  <li><code>app.log.tail.txt</code>：应用日志尾部（最多 200 KB）。</li>
  <li><code>audit_fail.log.tail.txt</code>：审计应急落盘文件尾部（如有）。</li>
  <li><code>pending_uploads.csv</code>：未完成上传清单。</li>
</ul>

<h3>脱敏边界</h3>
<ul>
  <li><strong>会保留</strong>：账号名、来源 IP、文件路径、时间戳、错误信息——这些是定位问题必需的。</li>
  <li><strong>会移除</strong>：密码、密码哈希、TOTP 密钥、Webhook 令牌、SMTP 密码、API Key，
      以及证书与 SSH 私钥的整块内容；日志里形如 <code>password=xxx</code>、<code>token xxx</code> 的片段同样替换。</li>
  <li>仍然担心内网路径泄露时，可以只把 <code>health.json</code> 与 <code>audit_recent.csv</code> 发出去，其余文件留着自己对照。</li>
  <li>导出动作本身会记一条审计（谁、什么时候、包多大），但包里不包含这条审计之外的任何凭据。</li>
</ul>

"""
sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")
# 目录补两条
sub("      <li>运行体检：端口、磁盘、数据库与证书（1.9.13 新增）</li>",
    "      <li>运行体检：端口、磁盘、数据库与证书（1.9.13 新增）</li>\n"
    "      <li>未完成上传：断线留下的半截文件（1.9.14 新增）</li>\n"
    "      <li>诊断包：一键导出脱敏的运行信息（1.9.14 新增）</li>")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.13）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.13.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            ) % (OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.14）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.14.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.13，历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.13.exe（历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH,
     OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.13.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.14.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.13</strong></td>'
row = ('<tr><td><strong>1.9.14</strong></td><td>2026-12-27</td>'
       '<td>新增「未完成上传」页与定期清理（登记中断的上传、可移入回收站、保留天数与是否删文件可配）；'
       '新增「诊断包」一键导出脱敏日志与运行环境；维护任务增至八项</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.13 · 2026-12-27 · 运行体检</h3>"
detail = """<h3>1.9.14 · 2026-12-27 · 未完成上传与诊断包</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>未完成上传登记</strong>：新增 <code>pending_uploads</code> 表与 <code>app/pending.py</code>。
      SFTP 的 <code>SFTPHandle</code> 与 FTP 的 <code>_TrackedFile</code> 在上传开始登记一行、正常结束删行，
      失败 / 超配额 / 断线保留并标为「未完成」；服务重启时把残留的「进行中」记录转为「未完成」。对应审查意见 #38。</li>
  <li><strong>「未完成上传」页</strong>：新增 <code>templates/pending.html</code> 与 <code>/pending</code> 路由（列表、仅删记录、
      清理文件移入回收站、立即清理）。顶部六张卡显示条数、进行中、残留文件数、残留占用、保留天数与最近清理时间。</li>
  <li><strong>定期清理</strong>：维护任务新增第八项 <code>cleanup_pending</code>，按「未完成上传记录保留天数」（默认 7 天）清理；
      是否连残留文件一起清理由设置项控制，<strong>默认只删记录、不动文件</strong>，避免误删用户还想续传的文件。</li>
  <li><strong>诊断包</strong>：新增 <code>app/diagnostics.py</code> 与 <code>templates/diagnostics.html</code>，
      <code>/diagnostics/export</code> 现场生成 zip 并直接下载，不落临时文件。对应审查意见 #48。</li>
  <li><strong>脱敏规则</strong>：键名命中 password / passwd / secret / token / private / hash / totp / api_key / credential 的
      一律替换为 <code>***</code>；证书与 SSH 私钥整块移除；日志与审计详情里 <code>password=xxx</code>、<code>token xxx</code>
      形态的片段替换。账号名、来源 IP、文件路径保留，因为排障必需。</li>
  <li><strong>包内容九件</strong>：README、env、health、settings、summary、audit_recent.csv（最近 1000 条）、
      app.log.tail.txt（最多 200 KB）、audit_fail.log.tail.txt、pending_uploads.csv。</li>
  <li><strong>审计</strong>：导出、仅删记录、清理文件、手动清理各记一条审计，含操作管理员与结果。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>本版<strong>新增数据库表</strong> <code>pending_uploads</code> 与索引，首次启动自动创建，不修改既有表，无需手工迁移。</li>
  <li>新增两个设置项：<code>pending_keep_days</code>（默认 7）、<code>pending_auto_delete</code>（默认 0）；
      旧配置文件缺少这两项时按默认值运行。</li>
  <li>覆盖安装即可，服务启动后「未完成上传」页为空是正常的——只有发生过中断的上传才会有记录。</li>
  <li>诊断包在同一台机器上可以重复导出，每次文件名带时间戳，互不覆盖。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
