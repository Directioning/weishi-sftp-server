# -*- coding: utf-8 -*-
"""2.1.2 文档更新：CHANGELOG / ROADMAP / README。"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.1（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.2（2026-12-28）

**开着车也能体检：数据库 quick_check + 审计链复核 + 快照/回收站/未完成上传三方对账**

2.1.1 保证「机器能起来」，这一版回答另一个问题：**起来之后账还是平的吗**。
自用最怕的不是服务挂了，而是服务好好的、数据库已经坏了半个月没人知道。

- **新增 `app/integrity.py`**：一次体检做三件事，全程只读、可重复跑；
- **数据库体检**：`PRAGMA quick_check(3)`（比 `integrity_check` 快一个量级，自用够用），
  结论带耗时；WAL 过大时顺带截断一次检查点；
- **审计链复核**：`verify_audit_chain()` 逐行重算哈希，断链时指出第一处坏行 id
  以及期望值与实际值的前 12 位；
- **三方对账**：版本快照、回收站、未完成上传三类登记与磁盘实际文件核对，分成
  「登记在库、磁盘没有」与「磁盘有、库里没有」两份清单。判定细则：
  - 快照：登记了但文件不存在、或文件大小与登记不一致，都算缺；`.part` 残留不算孤儿；
  - 回收站：只有未还原的登记才应该对应文件，已还原的登记跳过；
  - 未完成上传：只有 `broken` 状态参与对账，磁盘文件比已记字节还小算「写坏或被截断」；
  - 每类清单最多列 200 条，超出只计入计数，避免几千个孤儿把页面撑爆；
- **默认只报告，不动文件**：清理要显式执行——「登记在库、磁盘没有」删登记行，
  「磁盘有、库里没有」移入 `quarantine/integrity-<时间>/`，不直接删，删错了还能找回来；
  清理动作写审计 `integrity_cleanup`；
- **结论存档**：落在 `data/integrity.json`，保留最近 20 份，临时文件 + 原子替换写入；
  每份记录触发方式（manual / daily）、数据库结论、审计链行数、对账清单与耗时；
- **三类告警**：数据库体检未通过 `integrity_fail`（P1）、审计链断开 `audit_chain_broken`（P1）、
  对账偏差 `reconcile_drift`（P2）；恢复正常自动「已恢复」；
- **自愈路径**：数据库体检未通过时，报告里直接带上「最近一份已验真备份」的文件名、
  生成时间与验真时间，配合 2.1.0 的「从备份目录直接恢复」一步到位；
- **每天自动跑一次**：维护任务新增 `integrity_check`（维护任务由 15 项增至 16 项），
  紧跟 `backup_verify`；按自然日去重，跨重启不会重复跑；
- **运行体检页新增「数据完整性对账」卡片**：上次体检时间与耗时、数据库结论、审计链行数、
  四类偏差计数与清单表格；底部「立即体检」「清理偏差」两个按钮
  （`/integrity/run`、`/integrity/cleanup`，后者仅 owner 可点，均需 CSRF）；
- **设置**：新增「完整性对账」分组——「启用完整性体检」「每天自动体检一次」；
- **测试**：新增 `tests/test_212_integrity.py`（72 项）覆盖干净状态、三类各两个方向的偏差、
  误报排除（`.part` / 已还原 / 正在上传）、告警、每日去重、清理与隔离、页面与权限；
- 路由由 122 条增至 124 条，`urlmap` 基线同步重生成。

"""

ROADMAP_TABLE_ANCHOR = "| 2.1.1 | 坏了自己起来：心跳 + 独立看门狗 + 连续崩溃自动降级只读 | 已发布 |"
ROADMAP_TABLE_ROW = "| 2.1.2 | 开着车也能体检：数据库体检 + 审计链复核 + 三方对账 + 隔离清理 | 已发布 |"

ROADMAP_DONE_HEADING = "## 2.1.2 — 开着车也能体检（数据完整性对账）"
ROADMAP_DONE_BODY = """## 2.1.2 — 开着车也能体检（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `app/integrity.py`：`PRAGMA quick_check(3)` + `verify_audit_chain()` + 三方对账（快照 / 回收站 / 未完成上传）；
- 偏差分两类：「登记在库、磁盘没有」「磁盘有、库里没有」，各列清单（每类上限 200 条）；
- 默认只报告；`apply_cleanup()` 才删登记行 / 把孤儿移入 `quarantine/integrity-<时间>/`；
- 结论存 `data/integrity.json`（保留 20 份）；告警 `integrity_fail` P1、`audit_chain_broken` P1、
  `reconcile_drift` P2，恢复自动收回；
- 维护任务加 `integrity_check`（16 项），按自然日去重；
- 运行体检页新增卡片与「立即体检」「清理偏差」两个入口；设置页新增「完整性对账」分组；
- 验收：`tests/test_212_integrity.py`（72 项）全绿，双运行时 56 脚本 / 3117 项 / 0 失败。
"""

NEW_217_SECTION = """## 2.1.7 — 一条命令交出证据（自检报告一键导出）

为什么做：体检结论现在只在页面和 JSON 里。要把「这台机器这两个月到底稳不稳」给别人看
（或半年后的自己看），得手动截图、手动翻日志。

- 一键导出：把完整性体检历史、备份台账、心跳/启动记账、看门狗动作、告警统计
  汇总成一份自包含的 Markdown + 附件包（脱敏：不含账号密码与文件内容）；
- 时间窗选择：最近 7 / 30 / 90 天，缺数据的项明确写「该期间无记录」而不是留空；
- 结论先行：报告第一屏给「稳 / 有隐患 / 需要人看」三档总评与三条最主要证据；
- 验收：`tests/test_217_selfreport.py` 覆盖汇总口径、时间窗、脱敏与三档总评。
"""

README_ANCHOR = "- **坏了自己起来**（2.1.1）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.2（2026-12-28）" in text:
        return "CHANGELOG 已是 2.1.2，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到")
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.2 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    if ROADMAP_TABLE_ROW not in text:
        if ROADMAP_TABLE_ANCHOR not in text:
            raise SystemExit("ROADMAP 表格锚点未找到")
        text = text.replace(ROADMAP_TABLE_ANCHOR, ROADMAP_TABLE_ANCHOR + "\n" + ROADMAP_TABLE_ROW, 1)
        notes.append("已完成表加 2.1.2 行")
    if ROADMAP_DONE_HEADING + "\n" in text:
        start = text.index(ROADMAP_DONE_HEADING + "\n")
        end = text.index("## 2.1.3 —", start)
        text = text[:start] + ROADMAP_DONE_BODY + "\n" + text[end:]
        notes.append("2.1.2 段落标记为已发布")
    if "## 2.1.7 — 一条命令交出证据" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        if anchor not in text:
            raise SystemExit("候选方向锚点未找到")
        text = text.replace(anchor, NEW_217_SECTION + "\n" + anchor, 1)
        notes.append("新增 2.1.7 计划")
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**开着车也能体检**（2.1.2）" in text:
        return "README 已有 2.1.2 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到")
    bullet = (
        "- **开着车也能体检**（2.1.2）：一次体检做三件事——数据库 `quick_check`、审计链逐行重算、"
        "版本快照 / 回收站 / 未完成上传与磁盘三方对账。偏差分「登记在库但磁盘没有」与"
        "「磁盘有但库里没有」两类清单，**默认只报告不动文件**；点「清理偏差」才会删掉丢失文件的登记行，"
        "并把孤儿文件移入 `quarantine/integrity-<时间>/` 而不是直接删除。结论存 `data/integrity.json`，"
        "数据库坏了发 P1、审计链断了发 P1、对账偏差发 P2，恢复后自动收回；数据库体检未通过时报告里直接"
        "给出最近一份已验真备份，配合 2.1.0 一步还原。维护线程每天自动跑一次（维护任务增至 16 项），"
        "「运行体检」页有卡片与「立即体检 / 清理偏差」两个按钮\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.2 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
