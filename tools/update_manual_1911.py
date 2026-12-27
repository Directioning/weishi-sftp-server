# -*- coding: utf-8 -*-
"""从 1.9.9 说明书生成 1.9.11 版：
- 封面与文档版本号
- 5.4 之后新增 5.4.1「批量操作与权限模板」正文小节
- 11.4 校验表（新增 1.9.11 行，1.9.9 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.9.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.11.html"

EXE_SIZE = "13,108,960"
EXE_HASH = "94AA11D274D39D97E396B4340DF11A92FB84FDF5E9A2ECDD5766BA469B0B46D3"
SETUP_SIZE = "51,310,515"
SETUP_HASH = "F929F0519D65038EE8A495504341C0E67F236889881AC595B20C0409A1C469C5"

OLD_EXE_SIZE = "13,098,082"
OLD_EXE_HASH = "B686DFB64570DDC5311B0169CA8C8C9CFBB78E7DA6D9528DDCE857282F6C6547"
OLD_SETUP_SIZE = "51,302,060"
OLD_SETUP_HASH = "420275FD5B7995E00E8A4FB46DE77F2772C38BF29053DB48EA5A158ED574F2AC"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:60])
        return False
    html = html.replace(old, new, count)
    return True


# ---- 封面 / 文档版本
sub("<title>唯识科技SFTP 使用说明书 1.9.9</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.11</title>")
sub("文档版本：V2.4（对应软件 1.9.9）", "文档版本：V2.5（对应软件 1.9.11）")

# ---- 5.4 之后补「批量操作与权限模板」正文
section = """<h2>5.4.1 账号批量操作与权限模板（1.9.11 新增）</h2>
<p>账号一多，「给二十个外包账号关掉删除权限」这类事就不该一个个点。1.9.11 在账号管理页加了勾选列与批量条，
并把常用的一套权限存成可复用模板。</p>
<h3>批量操作</h3>
<ul>
  <li>列表每行最左边是勾选框，表头的勾选框可全选/取消；只勾了部分行时表头显示为半选状态，右侧「已选 N 个」实时更新。</li>
  <li>批量条支持六种动作：<strong>批量启用</strong>、<strong>批量禁用</strong>、<strong>强制下线</strong>、
      <strong>改分组</strong>（右侧选目标账号组）、<strong>改权限</strong>（选权限模式，勾「完全控制/读/写/删」时可覆盖组权限）、
      <strong>套用权限模板</strong>（下拉选模板）。</li>
  <li>点「执行」后逐账号处理，不会因为某个账号报错就中断整批；完成后页面提示成功、跳过与失败的账号名单。</li>
  <li>批量禁用会顺带断开该账号的在线会话，避免出现「已经禁用了但还连着」的空档。</li>
  <li>每次批量操作写一条 <code>user_batch</code> 审计，记录动作、成功数、跳过名单与前 30 个账号名，全部失败时标记为失败。</li>
  <li>本版<strong>不提供批量删除</strong>：删除账号是不可逆操作，误勾一下删掉一批的风险不值得省那几次点击，需要删除仍请逐个确认。</li>
</ul>
<h3>权限模板</h3>
<ul>
  <li>入口：「账号管理」→ 批量条右侧「管理模板」，或左侧导航「权限模板」。</li>
  <li>模板只保存<strong>权限与策略</strong>：权限模式与权限位、禁止删除/重命名/覆盖、仅公钥登录、SFTP/FTP 开关、最大并发、上传与下载限速。
      模板<strong>不含</strong>账号名、密码、所属账号组、SSH 公钥与备注——套用模板不会把你挪到别的组，也不会覆盖已有公钥。</li>
  <li>新建模板时可以从某个现有账号「复制一份」，把该账号当前的权限、防护、协议、并发与限速直接铺进表单，再改个别字段保存。</li>
  <li>模板是<strong>拷贝应用，不是活绑定</strong>：套用到账号之后，账号与模板就脱钩了。之后改模板不会回头改已经在用的账号，
      避免「改一个模板，二十个生产账号的权限全变了」。要改已经在用的账号，需要重新套一次。</li>
  <li>某些字段在具体账号上无法生效时会跳过并在页面提示，例如：模板要求「仅公钥登录」但该账号没有配公钥；
      模板把 SFTP 与 FTP 都关掉（会强制给账号留下 SFTP，否则账号等于不可用）。</li>
  <li>套用入口有两个：账号编辑页顶部的「套用权限模板」卡片（单个账号），或账号列表批量条（一批账号）。</li>
  <li>模板的新增、修改、删除与套用分别记 <code>template_save</code> / <code>template_delete</code> / <code>template_apply</code> 审计。</li>
  <li>删除模板不影响已经套用过它的账号：模板与账号之间不存引用，删了模板账号照旧。</li>
</ul>

"""

sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")
# 目录补一条
sub("      <li>账号管理</li>\n      <li>批量导入与导出</li>",
    "      <li>账号管理</li>\n      <li>批量操作与权限模板（1.9.11 新增）</li>\n      <li>批量导入与导出</li>")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.9）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.9.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            ) % (OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.11）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.11.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.9，历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.9.exe（历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH,
     OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.9.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.11.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.9</strong></td>'
row = ('<tr><td><strong>1.9.11</strong></td><td>2026-12-27</td>'
       '<td>账号批量操作：勾选后批量启用、禁用、强制下线、改分组、改权限；新增权限模板，'
       '把常用权限策略存成可复用模板（拷贝应用不活绑定）；顺带修正 exe 版本信息资源里长期停留在 1.8.0 的版本号</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.9 · 2026-12-27 · 版本历史、配额预留与 SHA-256</h3>"
detail = """<h3>1.9.11 · 2026-12-27 · 账号批量操作与权限模板</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>账号页批量操作</strong>：账号列表新增勾选列（表头全选、半选状态、已选计数），批量条支持批量启用、批量禁用、强制下线、改分组、改权限与套用模板六种动作。一次提交逐账号执行并收集失败名单，批量禁用会顺带踢掉在线会话。对应 1.9.3 审查意见 #27。</li>
  <li><strong>权限模板</strong>：新增 <code>perm_templates</code> 表与管理台「权限模板」页，模板只存权限与策略字段（权限模式、权限位、三项防护、仅公钥登录、SFTP/FTP 开关、最大并发、上下行限速），不含账号名、密码、分组、公钥与备注；可从现有账号一键复制出模板。对应 1.9.3 审查意见 #28。</li>
  <li><strong>拷贝应用而非活绑定</strong>：套用后账号与模板脱钩，之后改模板不会回头改在用账号，避免批量误改生产权限。</li>
  <li><strong>不可生效字段会跳过并提示</strong>：模板要求仅公钥登录但账号无公钥时跳过该字段；模板把两个协议都关掉时强制保留 SFTP，防止把账号锁死。</li>
  <li><strong>不提供批量删除</strong>：删除账号不可逆，保留逐个确认。</li>
  <li><strong>审计</strong>：新增 <code>user_batch</code>、<code>template_save</code>、<code>template_delete</code>、<code>template_apply</code> 四个事件，批量操作记录动作、成功数与跳过名单（超长截断）。</li>
  <li><strong>版本号来源对齐</strong>：<code>version_info.txt</code> 长期停在 <code>1.8.0</code>（exe 右键属性显示的版本），本版与 <code>app/config.py</code>、<code>installer.iss</code> 一起对齐到 1.9.11。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>数据库新增 <code>perm_templates</code> 表与唯一索引，启动时自动建立，已有账号、账号组、审计记录不受影响。</li>
  <li>覆盖安装即可，配置文件格式未变；模板功能不启用也不影响原有账号权限。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
