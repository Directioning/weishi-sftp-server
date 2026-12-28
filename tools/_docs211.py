"""2.1.1 文档更新：CHANGELOG / ROADMAP / README。

跑法（在仓库根执行）：
    python tools/_docs211.py
"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.0（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.1（2026-12-28）

**坏了自己起来：心跳 + 独立看门狗 + 连续崩溃自动降级只读**

2.1.0 解决的是「数据还有救」，这一版解决「机器还活着」。自用时半夜崩了没人拉，
第二天早上才发现昨晚的文件没传到——所以必须让机器自己发现「我死了」并把自己拉起来。

- **心跳**：新增 `app/heartbeat.py`，运行期每 30 秒原子重写 `data/heartbeat.json`
  （pid、版本、启动时刻、运行时长、SFTP/管理台状态、维护轮次）。看门狗只看这个文件的年龄：
  超过阈值（默认 3 分钟，可设）就判定卡死，而不是「正在忙」；
- **启动记账**：每次启动读 `data/boot.json`，判断上次是不是干净退出、撑了多久。
  上次没干净退出且运行不足 5 分钟就再次启动，记一次「连续崩溃」；
  管理台总览直接显示「本次启动原因」，例如
  「看门狗拉起（心跳超时）（上次异常退出（运行 12 秒），连续第 2 次）」；
- **独立看门狗**（新增 `app/watchdog.py`）：进程自己证明不了自己死了，所以由计划任务
  每 5 分钟跑一次 `--watchdog-once`：心跳过期 → 先按心跳里的 pid 强杀（端口还占着的话
  sc start 起不来）→ `sc start WeishiFTP`（或 portable 模式直接跑 exe）→ 记账退出；
  指数退避 5→15→30→60→120→300 秒封顶，避免「起不来就无限狂拉」把机器拖死；
  `sc start` 返回 1056（已在运行但卡死）时自动改为 stop→start；
- **连续崩溃降级只读**：连续 3 次都没撑过 5 分钟 → 写 `data/degraded.flag`，
  管理台拒绝一切写操作（只放行登录与「解除降级」），SFTP/FTP 的上传、删除、改名
  在 `FileService.pre_write` / `delete_file` 统一被拒，读取与下载不受影响；
  同时发 P1 告警 `degraded_mode`；降级不会自己消失，必须由管理员在总览页
  填排查结论后手动解除（解除会清掉崩溃计数，避免下次重启立刻又降级）；
- **每一页都看得见**：只读降级时所有页面顶部挂红色横幅（原因、时间、连续次数、
  下一步该查什么），不会因为换页就「看不见」；
- **总览新增「自愈与看门狗」卡片**：心跳年龄与阈值、本次启动时间与原因、连续崩溃 x/3、
  看门狗累计拉起次数与最近动作，降级时卡片内直接给出解除表单；
- **设置**：新增「自愈与看门狗」分组——「启用看门狗拉起」（默认勾选）、
  「心跳超时阈值（分钟）」（默认 3，夹在 1~720）；设置页同时显示看门狗最近动作；
- **安装与运维**：安装器自动注册计划任务 `WeishiFTP-Watchdog`（每 5 分钟、SYSTEM、最高权限），
  卸载时一并删除；另提供 `tools/install_watchdog_task.py`（`--show` / `--install` / `--remove`
  / `--dry-run`），便携部署也能一键注册；
- **探针**：`/healthz` 增加 `readonly` 检查，降级时整体结论为 `degraded`，
  不会出现「服务在跑但写不了、探针还全绿」；
- **测试**：新增 `tests/test_211_watchdog.py`（105 项）：心跳读写与新鲜度、四种启动场景的
  崩溃计数（首次 / 干净重启 / 快速崩溃 / 长跑后崩溃）、降级触发与解除、看门狗不误拉、
  过期才拉、失败记账、退避序列、异常不外泄、文件服务写入与删除拦截、
  管理台 POST 拦截与解除放行、横幅与页面接线、三个模板可及性；
- 路由由 121 条增至 122 条（新增 `/degrade/clear`），`urlmap` 基线同步重生成。

"""

ROADMAP_TABLE_ANCHOR = ("| 2.1.0 | 备份能真还原：台账 + 自动验真 + 时效告警 + 本地恢复 | 已发布 |")
ROADMAP_TABLE_ROW = ("| 2.1.1 | 坏了自己起来：心跳 + 独立看门狗 + 连续崩溃自动降级只读 | 已发布 |")

ROADMAP_DONE_HEADING = "## 2.1.1 — 坏了自己起来（看门狗与心跳）"
ROADMAP_DONE_BODY = """## 2.1.1 — 坏了自己起来（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- 心跳 `data/heartbeat.json`（30 秒一跳）+ 启动记账 `data/boot.json`（干净退出 / 连续崩溃）；
- 独立看门狗 `app/watchdog.py`：心跳过期 → 强杀 → `sc start`，退避 5/15/30/60/120/300 秒；
- 连续 3 次崩溃自动降级只读：管理台写操作拦（503）、SFTP/FTP 上传删除拒、P1 告警、
  每页红横幅、必须人工解除并留审计；
- 总览「自愈与看门狗」卡片 + 设置页「自愈与看门狗」分组 + 安装器注册计划任务；
- `/healthz` 增加 `readonly` 检查；路由 122 条；
- 验收：`tests/test_211_watchdog.py`（105 项）全绿，双运行时全量 55 脚本 / 3045 项 / 0 失败。
"""

NEW_216_SECTION = """## 2.1.6 — 断电也能对上账（崩溃后的一致性收口）

为什么做：机器崩在半路时，最脏的状态不是「文件没传完」，而是「数据库记录说传完了、
磁盘上却只有半个文件」或者反之。2.1.1 只保证机器能起来，不保证起来之后账是平的。

- 启动时扫描 `pending`（未完成上传）与 `resume`（续传残片）登记，与磁盘实际文件核对；
- 对「记录说存在、磁盘没有」与「磁盘有半截、记录已删」两类偏差生成清单，
  默认只报告、不动文件，提供一键「按记录清理 / 按磁盘补登记」；
- 崩溃次数进入原因说明：如果本次是崩溃后启动，对账结论单独标一条「崩溃后首次对账」；
- 验收：`tests/test_216_crash_reconcile.py` 覆盖两类偏差识别、只报告默认、两种修复动作与审计。
"""

README_ANCHOR = "- **备份能真还原**（2.1.0）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.1（2026-12-28）" in text:
        return "CHANGELOG 已是 2.1.1，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到：" + CHANGELOG_ANCHOR)
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.1 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    if ROADMAP_TABLE_ROW not in text:
        if ROADMAP_TABLE_ANCHOR not in text:
            raise SystemExit("ROADMAP 表格锚点未找到")
        text = text.replace(ROADMAP_TABLE_ANCHOR, ROADMAP_TABLE_ANCHOR + "\n" + ROADMAP_TABLE_ROW, 1)
        notes.append("已完成表加 2.1.1 行")
    if ROADMAP_DONE_HEADING + "\n" in text:
        start = text.index(ROADMAP_DONE_HEADING + "\n")
        end = text.index("## 2.1.2 —", start)
        text = text[:start] + ROADMAP_DONE_BODY + "\n" + text[end:]
        notes.append("2.1.1 段落标记为已发布")
    if "## 2.1.6 — 断电也能对上账" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        if anchor not in text:
            raise SystemExit("ROADMAP 候选方向锚点未找到")
        text = text.replace(anchor, NEW_216_SECTION + "\n" + anchor, 1)
        notes.append("新增 2.1.6 计划")
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**坏了自己起来**（2.1.1）" in text:
        return "README 已有 2.1.1 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到：" + README_ANCHOR)
    bullet = (
        "- **坏了自己起来**（2.1.1）：运行期每 30 秒写一次心跳 `data/heartbeat.json`，"
        "独立的看门狗（计划任务每 5 分钟一次）发现心跳超过阈值没有更新就按 pid 强杀后重新启动服务，"
        "退避 5/15/30/60/120/300 秒封顶，不会狂拉；启动时记账「上次是不是崩溃、连续第几次」，"
        "总览页直接写明「本次启动原因」；连续 3 次都没撑过 5 分钟就自动降级为**只读**——"
        "管理台写操作返回 503、SFTP/FTP 的上传与删除一律拒绝（读取下载照常），"
        "每页顶部挂红色横幅并发 P1 告警，必须管理员填排查结论手动解除；"
        "安装器自动注册 `WeishiFTP-Watchdog` 计划任务，便携部署可用 "
        "`tools/install_watchdog_task.py --install` 注册\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.1 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
