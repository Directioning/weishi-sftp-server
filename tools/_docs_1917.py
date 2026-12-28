# -*- coding: utf-8 -*-
"""1.9.17 发版物料：README / CHANGELOG / ci.yml / RELEASE-1.9.17.md"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
README = ROOT / "README.md"
CHANGELOG = ROOT / "CHANGELOG.md"
CI = ROOT / ".github" / "workflows" / "ci.yml"
RELEASE = ROOT / "RELEASE-1.9.17.md"

# ---------------------------------------------------------------- README
r = README.read_text(encoding="utf-8")
subs = [
    ("version-1.9.16-2ea44f", "version-1.9.17-2ea44f"),
    ("tests-29%20scripts%20passed", "tests-30%20scripts%20passed"),
    ("%E5%AE%89%E8%A3%85%E5%8C%85%20v1.9.16", "%E5%AE%89%E8%A3%85%E5%8C%85%20v1.9.17"),
    ("[使用说明书（55 页 PDF）](docs/唯识科技SFTP-使用说明书-1.9.16.pdf)",
     "[使用说明书（59 页 PDF）](docs/唯识科技SFTP-使用说明书-1.9.17.pdf)"),
    ("`WeishiFTP-Setup-1.9.16.exe`", "`WeishiFTP-Setup-1.9.17.exe`"),
    ("# 1218 项自动化测试（29 个脚本，与 CI 同口径）", "# 1311 项自动化测试（30 个脚本，与 CI 同口径）"),
    ("当前基线：**1218 项全部通过**（29 个脚本）", "当前基线：**1311 项全部通过**（30 个脚本）"),
]
for old, new in subs:
    if old not in r:
        print("README MISS:", old[:50])
    r = r.replace(old, new)

BULLETS = """- **管理台手机 / 平板布局**（1.9.17）：`style.css` 补 1100 / 980 / 860 / 560 / 400 五档断点与 `hover:none` 触屏适配；860 像素以下左侧导航收起为覆盖式抽屉（☰ 开关、`Esc` 关闭、点导航自动收起、拉宽自动复位），顶栏吸顶、表单单列、长表单操作条吸底、宽表格只在表格区域内横向滚动；对应 1.9.3 审查意见 #51
- **表格工具：自定义列、排序与列宽**（1.9.17）：账号、审计日志、账号组、版本历史等 13 处表格统一提供「列设置」复选框（勾掉不关心的列）、表头三态排序（数值按数字、日期按时间、中文按拼音，不是字符串比较）与拖拽列宽（双击复位），设置存浏览器 `localStorage` 的 `weishi:table:<页面>`，三列以内的表自动隐藏列设置；对应 1.9.3 审查意见 #52
- **常用筛选一键复用**（1.9.17）：账号管理与审计日志支持把当前筛选条件存成命名预设（最多 12 条），下次点名字直接重查，单条可删；存在浏览器本地，属「这台电脑这位管理员」的习惯；对应 1.9.3 审查意见 #53
- **全局快速搜索**（1.9.17）：顶栏搜索框支持 `Ctrl + K` 或 `/` 聚焦，边打边出结果，分账号（含所属组、启用状态、有效期，最多 8 条）、账号组（4 条）与固定页面（4 条）三组，`↑ ↓` 选择、`Enter` 打开、`Esc` 关闭；接口 `/api/quick-search` 带登录校验、关键字截断 48 字符；对应 1.9.3 审查意见 #54
- **保存设置后说明要不要重启**（1.9.17）：保存系统设置后提示「共修改几项、哪些需重启哪个服务、或全部保存即生效」，需要重启时额外写一条审计；设置页三张卡片标题旁固定标注生效范围（改地址 / 端口需重启本服务等）；对应 1.9.3 审查意见 #55
- **71 项配置说明与推荐值**（1.9.17）：系统设置页底部新增「配置项说明与推荐值」对照表，按十组列出每项的名称与键名、管什么、推荐填什么、生效方式（保存即生效 / 新连接生效 / 需重启 SFTP / FTP / 管理台），支持表格工具的搜索与筛选，不知道填多少时按推荐值起步；对应 1.9.3 审查意见 #56
- **统一提示条**（1.9.17）：提示改为角落浮层，成功 / 失败 / 注意 / 说明四类各配色与图标，自动消失按级别分级（成功 4 秒、说明 5 秒、注意 7 秒、**失败不消失**），可手动关闭、多条竖向堆叠、支持 `aria-live` 与 `role="alert"`；对应 1.9.3 审查意见 #57
"""
anchor = "- **审计可靠写入**（1.9.4）："
if anchor not in r:
    print("README MISS anchor bullets")
r = r.replace(anchor, BULLETS + anchor, 1)

SHOT_ROWS = """| 管理台可用性（1.9.17） | |
| --- | --- |
| ![配置项说明与推荐值](docs/screenshots/settings-reference.png) | ![表格工具与常用筛选](docs/screenshots/users-list.png) |

![手机宽度下的账号管理](docs/screenshots/users-mobile.png)

"""
shot_anchor = "| 账号组扩展名策略与目录迁移（1.9.16） | |"
if shot_anchor in r:
    r = r.replace(shot_anchor, SHOT_ROWS + shot_anchor, 1)
else:
    print("README MISS shot anchor")
README.write_text(r, encoding="utf-8")
print("README ok", len(r))

# ---------------------------------------------------------------- CHANGELOG
c = CHANGELOG.read_text(encoding="utf-8")
head = "# 更新日志\n\n"
assert c.startswith(head)
entry = """## 1.9.17 · 2026-12-27

### 新增：管理台手机 / 平板布局（审查意见 #51）

- `app/static/style.css` 追加 1100 / 980 / 860 / 560 / 400 五档断点与 `@media (hover:none)` 触屏适配。
- `base.html` 增加☰按钮（`#navToggle`）与遮罩（`#navBackdrop`）：860 像素以下侧栏转为覆盖式抽屉，
  开合切换 `body.nav-open`，`Esc` 关闭、点导航项后自动收起、窗口回到 860 以上自动复位。
- 窄屏下顶栏吸顶、表单两栏改单列、长表单操作条吸底、宽表格只在表格区域内横向滚动；
  提示条移到屏幕顶部并按窗口收窄，不再被裁掉右半边。

### 新增：表格工具（审查意见 #52）

- 新增 `app/static/table-tools.js`：列设置复选框面板 + 重置、表头三态排序、`col-resizer` 拖拽列宽（双击复位）。
- 排序按列类型比较：数值列比数字、日期列比时间、其余按中文 `localeCompare`，避免字符串排序把 10 排到 9 前面。
- 设置存 `localStorage` 的 `weishi:table:<页面>`；三列以内的表自动隐藏列设置，`data-nosort` 可关闭排序。
- 已接入账号、账号组、审计日志、版本历史、未完成上传、回收站、流量统计、安全封禁、权限模板、运行体检等 13 处表格。

### 新增：常用筛选条件复用（审查意见 #53）

- 新增 `app/static/filter-presets.js`：在 `form[data-filter-preset]` 后插入预设条，支持命名保存当前筛选（最多 12 条）、
  点选重查、单条删除，存 `weishi:filters:<页面>`。
- 已接入账号管理（`users`）与审计日志（`logs`）。

### 新增：全局快速搜索（审查意见 #54）

- 顶栏新增搜索框（`Ctrl + K` 或 `/` 聚焦），前端 `app/static/quick-search.js` 提供 180 毫秒防抖与
  `↑ ↓ / Enter / Esc` 键盘操作。
- 新增接口 `GET /api/quick-search`（`login_required`）：关键字截断 48 字符，模糊匹配账号
  （用户名 / 账号组 / 备注，最多 8 条）、账号组（4 条）与固定页面表（4 条），返回分组结果与跳转地址。

### 新增：保存设置后的生效说明（审查意见 #55）

- 系统设置的 POST 先整理本次实际变更再落库，由 `settings_meta.describe_changes()` 生成中文摘要：
  「本次共修改 N 项配置。需重启 SFTP 服务：监听端口……」，全部为即时生效时明确写「无需重启任何服务」。
- 需要重启时以 warning 级别提示并额外写一条审计（含目标服务），事后可追溯重启由哪次修改引起。
- SFTP / FTP / 管理台三张卡片标题旁增加固定生效徽标（改地址 / 端口需重启本服务等）。

### 新增：配置项说明与推荐值（审查意见 #56）

- 新增 `app/settings_meta.py`：收录全部 **71 项** 配置的 `key / group / label / hint / recommend / effect`，
  提供 `effect_label`、`get`、`explain`、`grouped`、`changed_keys`、`summarize`、`describe_changes`、
  `restart_targets`；生效方式分「保存即生效 / 新连接生效 / 需重启 SFTP 服务 / 需重启 FTP 服务 / 需重启管理台」。
- 设置页底部新增 `#settings-reference` 对照表，按十组渲染，接入表格工具（可搜索键名、可收列）。

### 新增：统一提示条（审查意见 #57）

- 新增 `app/static/toast.js`：success / error / warning / info 四类，自动消失分级
  （成功 4 秒、说明 5 秒、注意 7 秒、失败不自动消失），`adopt()` 接管服务端渲染的提示，暴露
  `window.WeishiToast.show / dismiss / normalize`。
- `base.html` 的提示区改为 `.toast-stack`（`aria-live="polite"`，失败带 `role="alert"`），带关闭按钮与 `data-kind`。

### 测试与打包

- 新增 `tests/test_1917_ui.py`（93 项），覆盖断点样式与抽屉脚本、表格工具脚本与 13 处接入、
  筛选预设、快速搜索接口（含权限与关键字截断）、保存摘要与重启提示、71 项配置元数据完整性、提示条分级。
- 全量回归：**30 个脚本 / 1311 项**，Python 3.8 与 3.13 双绿。
- 升级无需迁移：数据库结构、服务端协议与配置文件格式均无变化。

"""
c = head + entry + c[len(head):]
CHANGELOG.write_text(c, encoding="utf-8")
print("CHANGELOG ok", len(c))

# ---------------------------------------------------------------- ci.yml
y = CI.read_text(encoding="utf-8")
step_old = """      - name: Upload extension policy, resume, group migration (96)
        run: python tests/test_1916_exts_resume_migrate.py
"""
step_new = step_old + """      # 1.9.17 新增：管理台可用性（响应式 / 表格工具 / 筛选预设 / 快速搜索 / 配置说明 / 提示条）
      - name: Admin UI usability (93)
        run: python tests/test_1917_ui.py
"""
if step_old in y:
    y = y.replace(step_old, step_new, 1)
else:
    print("CI MISS step")
compat_old = "          python tests/test_1916_exts_resume_migrate.py\n"
compat_new = compat_old + "          python tests/test_1917_ui.py\n"
if compat_old in y:
    y = y.replace(compat_old, compat_new, 1)
else:
    print("CI MISS compat")
CI.write_text(y, encoding="utf-8")
print("ci.yml ok")

# ---------------------------------------------------------------- RELEASE
RELEASE.write_text("""# 唯识科技SFTP 1.9.17 · 管理台可用性

本版是 1.9.3 审查意见里「管理台可用性」这一批（#51 - #57）的落地版本，**不改数据库结构、不改服务端协议、
不改配置文件格式**，覆盖安装即完成升级，客户端无感。

## 本版做了什么

| 审查意见 | 内容 |
| --- | --- |
| #51 | 手机 / 平板布局：860 像素以下侧栏收成抽屉（☰ / `Esc` / 点导航收起），顶栏吸顶、表单单列、操作条吸底、宽表格区域内滚动 |
| #52 | 表格工具：列设置、表头三态排序（数值 / 日期 / 中文）、拖拽列宽，13 处表格接入，设置存浏览器本地 |
| #53 | 常用筛选：账号管理与审计日志可把当前筛选存成命名预设（≤12 条），一键重查 |
| #54 | 全局快速搜索：`Ctrl + K` 或 `/` 聚焦，搜账号 / 账号组 / 页面，`↑↓ / Enter / Esc` 操作 |
| #55 | 保存设置后直接告诉你「改了几项、哪个服务需要重启、或全部即时生效」，需重启时写审计 |
| #56 | 71 项配置的「管什么 + 推荐值 + 生效方式」对照表，放在系统设置页底部，可按键名搜索 |
| #57 | 统一提示条：成功 / 失败 / 注意 / 说明分级配色与自动消失，**失败不自动消失**，可手动关闭、支持读屏 |

## 升级注意

- 覆盖安装即可，无需迁移数据库，SFTP / FTP 客户端连接方式不变。
- 表格列偏好与筛选预设保存在浏览器本地，换电脑不同步，清理浏览器数据会恢复默认。
- RDP 会话窗口较窄时也会进入移动布局（分界 860 像素），把窗口拉宽即恢复，属预期行为。

## 下载

| 文件 | 大小 | SHA-256 |
| --- | --- | --- |
| `WeishiFTP-Setup-1.9.17.exe` | 51,391,753 字节 | `F0C14029E05C6D8C5BA9926D2B02807E334D7AABE6EAE811D6004B32FA785AC6` |
| `WeishiFTP.exe` | 13,190,350 字节 | `1051B192762A461A3DA2D2FEEC604CF7174AE6DBEFB08F482EC0648E6ABC6F8E` |
| `WeishiFTP-Manual-1.9.17.pdf` | 59 页 | — |

安装包已含运行时，目标机不需要另装 Python。安装后管理台默认 `http://127.0.0.1:8080`，SFTP 默认 `2222`。

## 测试

- 新增 `tests/test_1917_ui.py`（93 项）：断点与抽屉脚本、表格工具与 13 处接入、筛选预设、
  快速搜索接口（权限 / 截断）、保存摘要与重启提示、71 项配置元数据完整性、提示条分级。
- 全量回归 `tools/run_tests.py`：**30 个脚本 / 1311 项**，Python 3.8 与 3.13 全部通过。

## 说明书

`docs/唯识科技SFTP-使用说明书-1.9.17.pdf`（59 页，文档版本 V3.1）新增 5.4.9 - 5.4.15 七节，
逐条讲清本版改动怎么用；第 12 章「版本变更记录」已按惯例追加 1.9.17 条目与校验值。
""", encoding="utf-8")
print("RELEASE ok")
