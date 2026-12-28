# -*- coding: utf-8 -*-
"""2.1.6 文档更新：CHANGELOG / ROADMAP / README。"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.5（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.6（2026-12-28）

**断电也能对上账：崩溃后两类偏差只报告，修不修你决定**

2.1.1 保证「机器能起来」，但不保证起来之后账是平的。断电或杀进程之后最常见的两种脏状态：
`pending_uploads` 里那条未完成上传指向的文件已经没了；组目录里躺着 `.part` 残片却没人认领。

- **新增 `app/reconcile.py`**，两类偏差各自一条扫描线：
  - **记录说存在、磁盘没有**：`broken` / `running` 的登记，文件不存在或 0 字节，都列出来并写清原因；
  - **磁盘有半截、记录已删**：组目录下的 `.part` / `.tmp` / `.tmp-upload` 残片，库里没有登记的才列；
    扫描有上限（4000 个文件、200 条清单），不会因为组目录太大把启动拖住；
- **默认只报告**：`scan()` 不删记录、不动文件，结论一句话：「账是平的」或「对账有偏差：N 条记录指向
  的文件不见了；M 个残片没人认领」；
- **两种修复动作都可选**：`clean_records()` 只删「文件不见了」的登记行（磁盘一个文件都不动）；
  `adopt_orphans()` 只给残片补一条 `broken` 登记，让它们回到续传 / 清理流程（文件也不动）；
- **崩溃后首次对账**：启动原因不是计划内重启（或连续崩溃 > 0）时，结论里单独标「崩溃后首次对账」，
  即使两类偏差都没有，也让人知道「这次是崩过之后查的」；
- **启动即扫**：`runtime` 在启动自检之后跑一次 `scan(trigger="startup")`，失败只记 debug，不拦启动；
- **页面**：未完成上传页新增「崩溃后一致性对账」卡片——总评、两个清单、三个按钮（现在对账 /
  按记录清理 N / 按磁盘补登记 M），清理与补登记需要 owner 权限；
- **落盘与审计**：`data/reconcile.json` 保留最近 30 次；三类动作分别写 `reconcile_scan` /
  `reconcile_clean` / `reconcile_adopt`；
- **测试**：新增 `tests/test_216_crash_reconcile.py`（37 项）覆盖两类偏差识别、只报告、
  两种修复动作、崩溃标记、30 次留存与审计；`tests/test_1918_web_split.py` 路由基线改 128。

"""

ROADMAP_TABLE_ANCHOR = ("| 2.1.5 | 无人值守收口：运维手册 + 自检总入口（五类一次跑完）+ 状态页总评 "
                        "| 已发布 |")
ROADMAP_TABLE_ROW = "| 2.1.6 | 断电也能对上账：崩溃后两类偏差对账 + 只报告 + 两种可选修复 | 已发布 |"

ROADMAP_DONE_HEADING = "## 2.1.6 — 断电也能对上账（崩溃后的一致性收口）"
ROADMAP_DONE_BODY = """## 2.1.6 — 断电也能对上账（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `app/reconcile.py`：类型一「记录说存在、磁盘没有」、类型二「磁盘有半截、记录已删」；
- 默认只报告不动文件；`clean_records()` 只删登记行、`adopt_orphans()` 只补 broken 登记；
- 崩溃后首次对账在结论里单独标注；启动即扫一次（失败不拦启动）；
- 未完成上传页新增对账卡片与三个按钮；`data/reconcile.json` 留最近 30 次，三类动作写审计；
- 验收：`tests/test_216_crash_reconcile.py`（37 项）全绿，路由基线 128 条。
"""

NEW_2111_SECTION = """## 2.1.11 — 一周一张纸（稳定性趋势，不做看板）

为什么做：日报是一天，自检是一次，但「这两个月到底稳不稳」现在没有便宜答案。

- 按周聚合日报结论、崩溃次数、备份验真失败次数、对账偏差数、磁盘最低余量，压成一行文字 + 一张表；
- 只做文字结论与简单表格，不做图表库、不做 Web 看板，避免为了好看增加维护面；
- 结论三档：稳 / 有隐患 / 需要人看，每档附三条最主要证据；
- 验收：`tests/test_2111_weekly_sheet.py` 覆盖聚合口径、缺数据的「该期间无记录」与三档结论。
"""

README_ANCHOR = "- **无人值守收口**（2.1.5）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.6（2026-12-28）" in text:
        return "CHANGELOG 已是 2.1.6，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到")
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.6 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    if ROADMAP_TABLE_ROW not in text:
        if ROADMAP_TABLE_ANCHOR not in text:
            raise SystemExit("ROADMAP 表格锚点未找到")
        text = text.replace(ROADMAP_TABLE_ANCHOR, ROADMAP_TABLE_ANCHOR + "\n" + ROADMAP_TABLE_ROW, 1)
        notes.append("已完成表加 2.1.6 行")
    target = ROADMAP_DONE_HEADING + "\n"
    if target in text:
        start = text.index(target)
        end = text.index("## 2.1.7 —", start)
        text = text[:start] + ROADMAP_DONE_BODY + "\n" + text[end:]
        notes.append("2.1.6 段落标记为已发布")
    if "## 2.1.11 —" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        if anchor not in text:
            raise SystemExit("候选方向锚点未找到")
        text = text.replace(anchor, NEW_2111_SECTION + "\n" + anchor, 1)
        notes.append("新增 2.1.11 计划")
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**断电也能对上账**（2.1.6）" in text:
        return "README 已有 2.1.6 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到")
    bullet = (
        "- **断电也能对上账**（2.1.6）：崩溃或断电之后扫两类偏差——「记录说存在、磁盘没有」"
        "（`broken`/`running` 登记指向的文件不存在或 0 字节）与「磁盘有半截、记录已删」"
        "（组目录里的 `.part`/`.tmp` 残片、库里没登记）。默认<b>只报告不动文件</b>；"
        "两种修复可选：「按记录清理」只删登记行、「按磁盘补登记」只补一条 broken 登记。"
        "崩溃后首次对账会在结论里单独标出；启动即扫一次，失败不拦启动；"
        "报告存 `data/reconcile.json` 留最近 30 次，三类动作写审计\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.6 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
