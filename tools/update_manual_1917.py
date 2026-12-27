# -*- coding: utf-8 -*-
"""从 1.9.16 说明书生成 1.9.17 版：
- 封面与文档版本号
- 5.4.8 之后新增 5.4.9 ~ 5.4.15（管理台可用性：#51 - #57）
- 11.4 校验表（新增 1.9.17 行，1.9.16 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.16.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.17.html"

EXE_SIZE = "13,190,350"
EXE_HASH = "1051B192762A461A3DA2D2FEEC604CF7174AE6DBEFB08F482EC0648E6ABC6F8E"
SETUP_SIZE = "51,391,753"
SETUP_HASH = "F0C14029E05C6D8C5BA9926D2B02807E334D7AABE6EAE811D6004B32FA785AC6"

OLD_EXE_SIZE = "13,165,664"
OLD_EXE_HASH = "0E7CEFC859669FB6BD8C334C879B1A34A6F2C208D48B2345C8A47140465A1A7A"
OLD_SETUP_SIZE = "51,364,423"
OLD_SETUP_HASH = "F3BE4AABCF36D8E420F7511ED2FE857ECF2851859E16E2DB29B2FAD52D15164A"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:70])
        return False
    html = html.replace(old, new, count)
    return True


sub("<title>唯识科技SFTP 使用说明书 1.9.16</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.17</title>")
sub("文档版本：V3.0（对应软件 1.9.16）", "文档版本：V3.1（对应软件 1.9.17）")

section = """<h2>5.4.9 管理台在手机与平板上使用（1.9.17 新增）</h2>
<p>以前管理台是照着 1440 宽的显示器排的：手机上打开要么整页缩得看不清，要么左右横拖，
点「新建账号」还得先在屏幕上找半天。1.9.17 按窗口宽度重新排了一遍，窄屏下是另一套更顺手的布局。</p>

<h3>宽度不够时会发生什么</h3>
<ul>
  <li><strong>小于 860 像素</strong>（手机横屏、竖屏、小平板）：左侧导航收进左上角的☰按钮，
      点开是覆盖式抽屉，点导航项或按 <code>Esc</code> 自动收起，右侧同时压一层半透明遮罩防止误点。</li>
  <li><strong>顶栏固定在顶部</strong>：往下滚表格时，快速搜索、运行状态、当前管理员一直可见。</li>
  <li><strong>表单改单列</strong>：账号、账号组、系统设置里原本左右两栏的输入项竖着排，不再挤成一条缝。</li>
  <li><strong>底部操作条吸底</strong>：长表单的「保存 / 取消」贴着屏幕底部，不用滚到最后才能提交。</li>
  <li><strong>表格自己横向滚</strong>：列多时只在表格区域内左右滑，整页不会被撑宽。</li>
  <li><strong>提示条改到屏幕顶部</strong>，宽度跟随窗口，不会再被裁掉右半边。</li>
</ul>

<h3>触屏上额外做的调整</h3>
<ul>
  <li>按钮、输入框、下拉框的最小点按高度加大，手指点不容易点错相邻项。</li>
  <li>鼠标悬停才出现的按钮在纯触屏设备上改为常显，避免「点不出来」。</li>
  <li>把手机横过来（宽度变大）后自动回到桌面布局，无需刷新页面。</li>
</ul>

<h2>5.4.10 表格工具：显示哪些列、按哪列排序、列拖宽（1.9.17 新增）</h2>
<p>账号、审计日志、账号组、版本历史等列表都能用同一套表格工具，规则一致：</p>

<h3>列设置</h3>
<ul>
  <li>表格右上角「列设置」点开是复选框面板，勾掉不关心的列（例如「备注」「最近登录」），表格立刻变窄。</li>
  <li>「重置」把列显示、列宽、排序一起恢复默认。</li>
  <li>列数不超过 3 列的表格不显示「列设置」，只保留排序与列宽，免得小表也被工具条占地方。</li>
</ul>

<h3>排序</h3>
<ul>
  <li>点表头在<strong>升序 → 降序 → 不排序</strong>之间循环，表头会显示箭头。</li>
  <li>数值列（大小、并发、次数）按数字比，日期列按时间比，其余按中文拼音顺序比——
      不会出现「10 排在 9 前面」这种字符串排序。</li>
  <li>排序只影响当前这一页看到的行，不改变服务端分页顺序。</li>
</ul>

<h3>列宽</h3>
<ul>
  <li>把鼠标移到表头两列之间的分隔线上，光标变成左右箭头，拖动即可改宽。</li>
  <li>双击分隔线恢复该列默认宽度。</li>
  <li>列宽有最小值，拖不到「看不见内容」的程度。</li>
</ul>

<h3>这些设置存在哪里</h3>
<ul>
  <li>存在浏览器本地（<code>localStorage</code>），键名 <code>weishi:table:&lt;页面&gt;</code>，不写服务器数据库。</li>
  <li>换浏览器、换电脑、清缓存后回到默认；同一台电脑的同一位管理员下次打开保持上次的样子。</li>
</ul>

<h2>5.4.11 常用筛选条件一键复用（1.9.17 新增）</h2>
<p>排查问题时常年只用那两三个筛选：某个账号组、某个时间段、只看失败。1.9.17 让它们变成一排按钮。</p>
<ul>
  <li>在「账号管理」和「审计日志」的筛选区，填好条件后点「保存当前筛选」，起个名字（例如「财务组失败登录」）。</li>
  <li>之后点这一排里的名字，就按当时保存的条件重新查询，不用再一项项选。</li>
  <li>名字后面的 <code>×</code> 删除该条；最多保存 12 条，超出时提示先清理。</li>
  <li>筛选同样存在浏览器本地（<code>weishi:filters:&lt;页面&gt;</code>），属于「这台电脑这位管理员」的习惯，不会影响别人。</li>
</ul>

<h2>5.4.12 全局快速搜索（1.9.17 新增）</h2>
<p>顶栏中间多了一个搜索框，作用是不用先想「这个账号在哪个页面」。</p>

<h3>怎么用</h3>
<ul>
  <li>按 <code>Ctrl + K</code> 或直接按 <code>/</code> 把光标送进搜索框。</li>
  <li>输入账号名、账号组名或备注的任意片段，下方边打边出结果，分三组：
      <strong>账号</strong>（含所属组、启用状态、有效期）、<strong>账号组</strong>、<strong>页面</strong>（账号管理、审计日志、系统设置、安全封禁、未完成上传、数据备份、流量统计等）。</li>
  <li><code>↑</code> <code>↓</code> 选择，<code>Enter</code> 打开，<code>Esc</code> 关闭。</li>
  <li>账号最多列 8 条、账号组 4 条、页面 4 条；结果多了请把关键词写长一点。</li>
</ul>

<h3>边界</h3>
<ul>
  <li>只搜账号、账号组与固定页面入口，不搜文件内容，也不搜审计日志正文（日志请用审计日志页自己的筛选）。</li>
  <li>搜索走的是管理员会话，未登录不会返回任何结果。</li>
  <li>关键字截断到 48 个字符，够用且避免异常长的输入拖慢接口。</li>
</ul>

<h2>5.4.13 保存设置后到底要不要重启（1.9.17 新增）</h2>
<p>「改完保存了，为什么没生效」是运维最常问的一句。1.9.17 把答案直接写在保存之后的提示里。</p>
<ul>
  <li>保存系统设置后，提示会说明这次<strong>共改了几项</strong>，以及<strong>哪些需要重启哪个服务</strong>才生效，
      例如「需重启 SFTP 服务：监听端口、最大连接数」。</li>
  <li>如果改的全是「保存即生效」的项目，提示会明确写「全部为保存即生效，无需重启任何服务」。</li>
  <li>需要重启时同时写一条审计，事件里带上是哪几个服务，事后可追溯「这次重启是谁改出来的」。</li>
  <li>设置页的每张卡片标题旁有固定徽标：「改地址 / 端口需重启本服务」「改端口 / 被动段需重启 FTP」
      「改管理台地址 / 端口会重启管理台」，改之前就能看到后果。</li>
</ul>

<h2>5.4.14 配置项说明与推荐值（1.9.17 新增）</h2>
<p>系统设置页最下方新增「配置项说明与推荐值」一栏，把全部 <strong>71 项</strong>配置集中成一张对照表：</p>
<ul>
  <li>每一行给出：配置项名称与内部键名、<strong>这项到底管什么</strong>、<strong>推荐填什么</strong>、以及生效方式。</li>
  <li>生效方式分五种，用彩色小标签标出：保存即生效、新连接生效、需重启 SFTP 服务、需重启 FTP 服务、需重启管理台。</li>
  <li>按功能分组：SFTP 服务、FTP / FTPS 服务、防暴力破解与连接限制、连接与容量、管理与密钥、安全告警、
      回收站 / 版本备份与上传扫描、品牌与外观、来源地域与连接记录、磁盘保护与自动备份。</li>
  <li>不知道该填多少时，先按推荐值填，再按实际业务量微调；推荐值是给「几十人内网共享」这种常见规模的保守取值。</li>
  <li>表格支持上面的表格工具（搜索、列设置、排序），也能直接搜键名，例如输入 <code>max_conn</code> 定位并发上限。</li>
</ul>

<h2>5.4.15 统一提示：成功、失败与注意事项（1.9.17 新增）</h2>
<p>以前提示是页面顶部的一条彩色横条，容易和页面内容混在一起，长表单保存后还得往上找。1.9.17 改成浮在角落的提示条：</p>
<ul>
  <li>四类：<strong>成功</strong>（绿色）、<strong>失败</strong>（红色）、<strong>注意</strong>（橙色）、<strong>说明</strong>（蓝色），左侧色条加圆形图标，一眼分清。</li>
  <li>自动消失时间不同：成功 4 秒、说明 5 秒、注意 7 秒，<strong>失败不自动消失</strong>——
      报错往往要照着提示改输入，留在屏幕上直到手动关闭。</li>
  <li>右上角 <code>×</code> 随时关闭；多条提示竖向堆叠，不会互相盖住。</li>
  <li>屏幕阅读器可感知（<code>aria-live</code>），失败提示带 <code>role="alert"</code>。</li>
  <li>窄屏时提示条移到屏幕顶部并收窄宽度，适配手机操作。</li>
</ul>

"""
sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")

sub("      <li>账号组存储目录迁移与结果校验（1.9.16 新增）</li>",
    "      <li>账号组存储目录迁移与结果校验（1.9.16 新增）</li>\n"
    "      <li>管理台在手机与平板上使用（1.9.17 新增）</li>\n"
    "      <li>表格工具：显示哪些列、按哪列排序、列拖宽（1.9.17 新增）</li>\n"
    "      <li>常用筛选条件一键复用（1.9.17 新增）</li>\n"
    "      <li>全局快速搜索（1.9.17 新增）</li>\n"
    "      <li>保存设置后到底要不要重启（1.9.17 新增）</li>\n"
    "      <li>配置项说明、推荐值与生效方式（1.9.17 新增）</li>\n"
    "      <li>统一提示：成功、失败与注意事项（1.9.17 新增）</li>")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.16）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.16.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            ) % (OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.17）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.17.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.16，历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.16.exe（历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH,
     OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.16.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.17.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.16</strong></td>'
row = ('<tr><td><strong>1.9.17</strong></td><td>2026-12-27</td>'
       '<td>管理台可用性批次：手机 / 平板响应式布局与抽屉导航、表格自定义列 / 排序 / 拖拽列宽、'
       '常用筛选条件保存复用、全局快速搜索（Ctrl+K）、保存设置后提示需重启哪个服务、'
       '71 项配置说明与推荐值对照表、统一浮动提示</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.16 · 2026-12-27 · 扩展名策略、续传验证与目录迁移</h3>"
detail = """<h3>1.9.17 · 2026-12-27 · 管理台可用性（响应式、表格工具、快速搜索、配置说明）</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>手机 / 平板布局</strong>（审查意见 #51）：<code>style.css</code> 新增 1100 / 980 / 860 / 560 / 400 像素
      五档断点与 <code>hover:none</code> 触屏适配。<code>base.html</code> 增加☰按钮与遮罩，
      860 像素以下侧栏转为覆盖式抽屉（<code>body.nav-open</code>，<code>Esc</code> 关闭、点导航后自动收起、
      宽度回到 860 以上自动复位）；顶栏吸顶、表单单列、操作条吸底、表格区域内横向滚动。
  <li><strong>表格工具</strong>（审查意见 #52）：新增 <code>app/static/table-tools.js</code>，
      为带 <code>data-table-tools</code> 的表格提供「列设置」复选框面板、表头三态排序
      （数值 / 日期 / 中文 <code>localeCompare</code>）、<code>col-resizer</code> 拖拽列宽与双击复位。
      设置存 <code>weishi:table:&lt;key&gt;</code>，≤3 列的表自动隐藏列设置按钮；支持 <code>data-nosort</code> 关闭排序。
      已接入账号、账号组、审计日志、版本历史、未完成上传、回收站、流量统计、安全封禁、权限模板、运行体检等 13 处表格。
  <li><strong>常用筛选</strong>（审查意见 #53）：新增 <code>app/static/filter-presets.js</code>，
      在 <code>form[data-filter-preset]</code> 后插入预设条，支持保存当前筛选（最多 12 条）、
      点选重查、单条删除，存 <code>weishi:filters:&lt;key&gt;</code>；已接入账号管理与审计日志。
  <li><strong>全局快速搜索</strong>（审查意见 #54）：顶栏新增搜索框，<code>Ctrl+K</code> 或 <code>/</code> 聚焦；
      新增 <code>/api/quick-search</code> 接口（<code>login_required</code>，关键字截断 48 字符），
      返回账号（最多 8）、账号组（4）、固定页面（4）三组结果；前端 <code>app/static/quick-search.js</code>
      提供 180 毫秒防抖、<code>↑↓/Enter/Esc</code> 键盘操作。
  <li><strong>保存后的生效说明</strong>（审查意见 #55）：保存系统设置时先整理出本次实际变更，
      由 <code>settings_meta.describe_changes()</code> 生成中文摘要（改了几项、哪些需重启哪个服务、
      或全部保存即生效），以提示条展示，并在需要重启时追加一条审计；
      三张设置卡片标题旁增加固定的生效徽标。
  <li><strong>配置项说明与推荐值</strong>（审查意见 #56）：新增 <code>app/settings_meta.py</code>，
      收录全部 <strong>71 项</strong>配置的名称、说明、推荐值、生效方式与作用范围，
      提供 <code>grouped / explain / changed_keys / describe_changes / restart_targets</code> 等函数；
      设置页底部新增「配置项说明与推荐值」对照表（支持表格工具的搜索、列设置与排序）。
  <li><strong>统一提示</strong>（审查意见 #57）：新增 <code>app/static/toast.js</code>，
      四类提示（success / error / warning / info）、分级自动消失（失败不自动消失）、
      服务端渲染的提示由 <code>adopt()</code> 接管，支持关闭按钮与 <code>aria-live</code>；
      <code>base.html</code> 的提示区改为 <code>.toast-stack</code> 容器。
  <li><strong>测试</strong>：新增 <code>tests/test_1917_ui.py</code>（93 项），覆盖断点样式与抽屉脚本、
      表格工具脚本与 13 处接入、筛选预设、快速搜索接口（含权限与截断）、
      保存摘要与重启提示、71 项配置元数据完整性、提示条渲染与自动消失分级。
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>本版为管理台前端与说明性改动，<strong>数据库结构、服务端协议、配置文件格式均无变化</strong>，
      覆盖安装后无需迁移，SFTP / FTP 客户端不受影响。</li>
  <li>表格列设置与常用筛选保存在浏览器本地，换电脑不同步；清理浏览器数据会恢复默认。</li>
  <li>窄屏布局以 860 像素为分界：服务器上的 RDP 会话窗口较窄时也会进入移动布局，
      属预期行为，把窗口拉宽即恢复。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
