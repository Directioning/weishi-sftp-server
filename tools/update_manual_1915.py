# -*- coding: utf-8 -*-
"""从 1.9.14 说明书生成 1.9.15 版：
- 封面与文档版本号
- 5.4.5 之后新增 5.4.6「一个账号访问多个目录」
- 11.4 校验表（新增 1.9.15 行，1.9.14 降为历史）
- 12.2 总览新增一行
- 12.3 明细新增一节
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.14.html"
DST = ROOT / "docs" / "唯识科技SFTP-使用说明书-1.9.15.html"

EXE_SIZE = "13,155,073"
EXE_HASH = "57C5D954CFA9D4820849C0A8D82BE0C699A3A3CE00D73E21BAF8D0F9622CBED2"
SETUP_SIZE = "51,359,011"
SETUP_HASH = "C24FEB137B1464E753AE4EB48940E19E718088025E14FA074BB9AF0B14FEC5E6"

OLD_EXE_SIZE = "13,147,714"
OLD_EXE_HASH = "B3B79F1C8EFA1EC89CE10E6D2FEDC848217112D464BAC3AACF7973059D0B545E"
OLD_SETUP_SIZE = "51,352,089"
OLD_SETUP_HASH = "307DBE86F762B7223A72FF98E89B34DFB933B5529FCBB01F0E1F8448B6F933B7"

html = SRC.read_text(encoding="utf-8")


def sub(old, new, count=1):
    global html
    if old not in html:
        print("MISS:", old[:60])
        return False
    html = html.replace(old, new, count)
    return True


# ---- 封面 / 文档版本
sub("<title>唯识科技SFTP 使用说明书 1.9.14</title>",
    "<title>唯识科技SFTP 使用说明书 1.9.15</title>")
sub("文档版本：V2.8（对应软件 1.9.14）", "文档版本：V2.9（对应软件 1.9.15）")

# ---- 5.4.5 之后补「一个账号访问多个目录」
section = """<h2>5.4.6 一个账号访问多个目录（1.9.15 新增）</h2>
<p>过去一个账号只能落在一个账号组根目录里。要给同一个人「财务的目录 + 图纸的目录」，
只能建两个账号，或者把两个目录做成同一个父目录下的兄弟目录——后者等于顺手把父目录也暴露给了他。
1.9.15 给账号增加<strong>额外授权目录</strong>：主目录不变，另外挂若干个目录，客户端看到的仍是一棵统一的树。</p>

<h3>客户端看到的样子</h3>
<ul>
  <li>账号组根目录仍然挂在 <code>/</code>，与以前完全一致。</li>
  <li>每个额外授权目录挂在 <code>/挂载名</code>，例如 <code>/财务共享</code>、<code>/工程图纸</code>。</li>
  <li>SFTP 与 FTP / FTPS 都是同一套映射，两种协议看到的目录结构完全相同。</li>
  <li>根目录列表里会自动多出这些挂载目录，客户端不需要知道它们是不同的物理磁盘。</li>
</ul>

<h3>在管理台怎么配</h3>
<ul>
  <li>进入「账号管理 → 编辑」，页面底部新增<strong>额外授权目录</strong>区块。</li>
  <li>填<strong>挂载名</strong>（客户端看到的目录名，最长 32 字符）与<strong>真实目录</strong>（服务器本地绝对路径，
      必须已存在），点「添加挂载」。</li>
  <li>列表里每一行显示虚拟路径、真实目录与状态；<strong>目录不存在</strong>标记表示这块盘当前读不到，
      此时该挂载下的访问会被拒绝，等目录恢复后自动可用。</li>
  <li><strong>解除挂载</strong>只是去掉这条映射，真实目录与里面的文件都原样保留。</li>
</ul>

<h3>几条边界</h3>
<ul>
  <li><strong>挂载名不能重复</strong>：同一账号下重名、或同一目录被挂两次都会被拒绝并提示原因。</li>
  <li><strong>不能与主目录条目撞名</strong>：如果账号组根目录下已经有同名文件或文件夹，会要求换个挂载名，
      否则同一个虚拟路径有两种解释。</li>
  <li><strong>挂载点不能被客户端删除或改名</strong>：删除、重命名挂载点会被拒绝并记审计，避免有人误解成「删数据」；
      要调整关系请回管理台解除挂载。</li>
  <li><strong>配额仍按账号组根目录统计</strong>：挂在别的盘上的目录不计入该组配额，避免同一块盘被重复计算。</li>
  <li><strong>磁盘空间保护按实际写入的盘判断</strong>：往挂载目录上传时检查的是那块盘的剩余空间，
      而不是账号组根目录所在盘。</li>
  <li>路径越界仍按各自的根目录校验：挂载目录里的 <code>..</code> 出不去这个挂载自己。</li>
</ul>

<h3>审计</h3>
<ul>
  <li>新增挂载、解除挂载各记一条审计（操作管理员、账号、挂载名与路径、结果）。</li>
  <li>客户端尝试删除或重命名挂载点会被记为拒绝事件，便于追查误操作。</li>
</ul>

"""
sub("<h2>5.5 批量导入与导出</h2>", section + "<h2>5.5 批量导入与导出</h2>")
# 目录补一条
sub("      <li>诊断包：一键导出脱敏的运行信息（1.9.14 新增）</li>",
    "      <li>诊断包：一键导出脱敏的运行信息（1.9.14 新增）</li>\n"
    "      <li>一个账号访问多个目录：额外授权目录（1.9.15 新增）</li>")

# ---- 11.4 校验表
old_rows = ('  <tr><td>WeishiFTP.exe（1.9.14）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            '  <tr><td>WeishiFTP-Setup-1.9.14.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
            ) % (OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
new_rows = (
    '  <tr><td>WeishiFTP.exe（1.9.15）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.15.exe</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP.exe（1.9.14，历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
    '  <tr><td>WeishiFTP-Setup-1.9.14.exe（历史）</td><td>%s 字节<br><span class="mono">%s</span></td></tr>\n'
) % (EXE_SIZE, EXE_HASH, SETUP_SIZE, SETUP_HASH,
     OLD_EXE_SIZE, OLD_EXE_HASH, OLD_SETUP_SIZE, OLD_SETUP_HASH)
sub(old_rows, new_rows)
sub("Get-FileHash .\\WeishiFTP-Setup-1.9.14.exe", "Get-FileHash .\\WeishiFTP-Setup-1.9.15.exe")

# ---- 12.2 总览
anchor = '<tr><td><strong>1.9.14</strong></td>'
row = ('<tr><td><strong>1.9.15</strong></td><td>2026-12-27</td>'
       '<td>新增账号「额外授权目录」：一个账号可同时访问账号组根目录与多个外部目录，'
       'SFTP / FTP 统一映射为 /挂载名；挂载点禁删禁改名、磁盘保护按实际写入盘判断</td></tr>\n')
sub(anchor, row + anchor)

# ---- 12.3 明细
detail_anchor = "<h3>1.9.14 · 2026-12-27 · 未完成上传与诊断包</h3>"
detail = """<h3>1.9.15 · 2026-12-27 · 一账号多授权目录</h3>
<p><span class="tag">新增</span></p>
<ul>
  <li><strong>数据层</strong>：新增 <code>user_roots</code> 表（账号、挂载名、真实路径、创建时间）与唯一索引
      <code>idx_user_roots_user(user_id, name)</code>；新增 <code>list_user_roots / get_user_root /
      add_user_root / update_user_root / delete_user_root / count_user_roots</code> 六个函数。
      账号删除时挂载记录随之级联清理（连接已开启 <code>PRAGMA foreign_keys=ON</code>）。对应审查意见 #33。</li>
  <li><strong>映射模块</strong>：新增 <code>app/mounts.py</code>，负责挂载名校验（≤32 字符、禁 <code>.</code> /
      <code>..</code> / 斜杠与 Windows 保留字符）、路径校验（必须绝对路径且目录存在）、
      虚拟路径分派 <code>split()</code>、根目录挂载点枚举 <code>children()</code>、
      新增时的三类冲突检查 <code>reserve()</code>（重名 / 同一目录重复挂载 / 与主目录同名条目遮挡）。</li>
  <li><strong>SFTP 侧</strong>：<code>_resolve()</code> 先按挂载分派再拼真实路径，越界校验仍按各自根目录；
      <code>list_folder()</code> 在根目录补挂载点目录项；<code>remove</code> / <code>rename</code> 拒绝操作挂载点；
      磁盘空间保护改按「实际写入的那块盘」判断（<code>_target_root()</code>）；会话建立时把账号挂载注入会话上下文。</li>
  <li><strong>FTP / FTPS 侧</strong>：<code>_VirtualFS</code> 覆盖 <code>ftp2fs()</code> / <code>fs2ftp()</code>
      做虚拟路径与真实路径的双向映射，<code>listdir()</code> 在根目录补挂载名，
      <code>rmdir</code> / <code>remove</code> / <code>rename</code> 拦截挂载点，磁盘保护同样按目标盘判断。</li>
  <li><strong>管理台</strong>：账号编辑页新增「额外授权目录」区块（列表 + 状态 + 添加表单 + 解除挂载），
      新增 <code>/users/&lt;id&gt;/roots/add</code> 与 <code>/users/&lt;id&gt;/roots/&lt;root_id&gt;/delete</code>
      两个路由，均带 CSRF 校验并各记一条审计。</li>
  <li><strong>测试</strong>：新增 <code>tests/test_1915_mounts.py</code>（85 项），覆盖数据层六函数与级联删除、
      挂载名与路径校验、三类冲突、<code>split</code> / <code>children</code>、SFTP 分派与越界、
      FTP 双向映射与挂载点拦截、管理台三个路由。</li>
</ul>
<p><span class="tag">升级注意</span></p>
<ul>
  <li>本版<strong>新增数据库表</strong> <code>user_roots</code> 与索引，首次启动自动创建，不修改既有表，无需手工迁移。</li>
  <li>不配置任何额外授权目录时，行为与 1.9.14 完全一致（根目录仍是账号组根目录）。</li>
  <li>挂载目录建议放在与账号组根目录不同的盘上才有意义；同一块盘上挂载不会改变配额口径。</li>
  <li>覆盖安装即可，已登录的会话在服务重启后按新配置生效。</li>
</ul>

"""
sub(detail_anchor, detail + detail_anchor)

DST.write_text(html, encoding="utf-8")
print("written", DST, DST.stat().st_size)
