# -*- coding: utf-8 -*-
"""2.1.5 文档更新：CHANGELOG / ROADMAP / README。"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.4（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.5（2026-12-28）

**无人值守收口：一页运维手册 + 自检总入口 + 状态页一行总评**

四根柱子（备份能还原、坏了自己起来、能体检、能回退）立完之后，缺的是「一张纸告诉半年后的自己
怎么判断它还好不好」。这一版补这一页，并把五类检查压成一个按钮、一句话。

- **新增 `docs/UNATTENDED.md`**：按「每天看一眼 / 出问题先查什么 / 怎么退回昨天」三节写，
  含症状-动作对照（传输全失败、半夜被拉起、备份未验真、对账偏差、只读降级）、
  三种退回路径（自动回退 / 管理台连库回退 / 数据还原）与文件位置表；
- **新增 `app/selfcheck.py`**：五类检查一次跑完——备份验真（取 2.1.0 台账结论）、
  数据完整性（取 2.1.2 体检结论）、审计链（现跑 `verify_audit_chain()`，不吃缓存）、
  磁盘余量（`min_free_mb` 阈值，低于阈值判异常、两倍以内判注意）、授权许可（自用版无需授权，占位）；
- **三档总评**：`ok` 全部正常 / `warn` 需要看一眼 / `bad` 需要处理；
  只读降级会抬成「注意」，崩溃后自愈会写成附注（「上次崩溃已自愈」）；
- **落盘**：`data/selfcheck.json` 保留最近 30 次，临时文件 + 原子替换；跑一次写审计 `selfcheck`；
- **一个按钮**：`POST /selfcheck/run`（新增 1 条路由，基线 124 → 125），跑完按档位 flash 并回体检页；
- **状态页总评**：体检页顶部新增「自检总入口」卡片——总评徽标 + 一句话结论 + 五类明细表
  （检查项 / 结论 / 看到什么 / 要做什么），从没跑过时现场算一遍并注明「这条是现场算的」；
- **测试**：新增 `tests/test_215_unattended.py`（59 项）覆盖手册三节、五类判定与提示、
  三档总评、30 次留存、审计落盘、页面与路由；`tests/test_1918_web_split.py` 路由基线改 125。

"""

ROADMAP_TABLE_ANCHOR = ("| 2.1.4 | 升级能退回去：快照连数据库一起存 + 七项自检 + 失败自动回滚 "
                        "| 已发布 |")
ROADMAP_TABLE_ROW = "| 2.1.5 | 无人值守收口：运维手册 + 自检总入口（五类一次跑完）+ 状态页总评 | 已发布 |"

ROADMAP_DONE_HEADING = "## 2.1.5 — 无人值守收口（一页运维手册 + 自检总入口）"
ROADMAP_DONE_BODY = """## 2.1.5 — 无人值守收口（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `docs/UNATTENDED.md`：每天看一眼 / 出问题先查什么 / 怎么退回昨天三节 + 文件位置表；
- `app/selfcheck.py`：备份验真 / 数据完整性 / 审计链 / 磁盘余量 / 授权许可五类只读检查；
- 三档总评（全部正常 / 需要看一眼 / 需要处理），只读降级抬成注意、崩溃自愈写附注；
- `data/selfcheck.json` 留最近 30 次；跑一次写审计 `selfcheck`；
- `POST /selfcheck/run` 一个按钮跑完（路由基线 125）；体检页顶部总评卡 + 五类明细表；
- 验收：`tests/test_215_unattended.py`（59 项）全绿。
"""

NEW_2110_SECTION = """## 2.1.10 — 日志别把自己吃满（日志与归档自动减肥）

为什么做：2.1.5 把「看一眼」做到一页，但真正让自用机器半夜出事的第一名是磁盘被日志与归档吃满。

- 日志保留从「按条数」细化到「按天 + 按大小」双阈值，任一超限先归档再删，删之前写一条审计；
- 归档卷自动限数（默认留最近 6 卷），旧的先校验 `.sha256` 再删，校验不过只报告不删；
- 体检页加一项「日志与归档占用」，超阈值直接给清理建议，不再等人自己算；
- 验收：`tests/test_2110_log_diet.py` 覆盖双阈值触发顺序、校验不过不删与占用口径。
"""

README_ANCHOR = "- **升级能退回去**（2.1.4）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.5（2026-12-28）" in text:
        return "CHANGELOG 已是 2.1.5，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到")
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.5 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    if ROADMAP_TABLE_ROW not in text:
        if ROADMAP_TABLE_ANCHOR not in text:
            raise SystemExit("ROADMAP 表格锚点未找到")
        text = text.replace(ROADMAP_TABLE_ANCHOR, ROADMAP_TABLE_ANCHOR + "\n" + ROADMAP_TABLE_ROW, 1)
        notes.append("已完成表加 2.1.5 行")
    target = ROADMAP_DONE_HEADING + "\n"
    if target in text:
        start = text.index(target)
        end = text.index("## 2.1.6 —", start)
        text = text[:start] + ROADMAP_DONE_BODY + "\n" + text[end:]
        notes.append("2.1.5 段落标记为已发布")
    if "## 2.1.10 —" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        if anchor not in text:
            raise SystemExit("候选方向锚点未找到")
        text = text.replace(anchor, NEW_2110_SECTION + "\n" + anchor, 1)
        notes.append("新增 2.1.10 计划")
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**无人值守收口**（2.1.5）" in text:
        return "README 已有 2.1.5 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到")
    bullet = (
        "- **无人值守收口**（2.1.5）：新增 `docs/UNATTENDED.md` 一页运维手册（每天看一眼 / 出问题先查什么 / "
        "怎么退回昨天），并把五类检查压成一个按钮——备份验真、数据完整性、审计链（现跑不吃缓存）、"
        "磁盘余量、授权许可（自用无需授权）。总评三档「全部正常 / 需要看一眼 / 需要处理」，只读降级抬成注意、"
        "崩溃自愈写附注；结果存 `data/selfcheck.json` 保留最近 30 次；体检页顶部一张总评卡 + 五类明细表\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.5 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
