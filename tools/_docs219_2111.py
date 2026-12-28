# -*- coding: utf-8 -*-
"""2.1.9 / 2.1.10 / 2.1.11 文档更新：CHANGELOG / ROADMAP / README。"""
from __future__ import annotations

import io
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ANCHOR = "## 2.1.8（2026-12-28）"

CHANGELOG_SECTION = """## 2.1.11（2026-12-28）

**一周一张纸：稳定性趋势，不做看板**

- **新增 `app/weeklysheet.py`**：按自然周聚合五样东西——日报正常 / 注意 / 异常天数、崩溃与重启次数
  （审计里的 crash / service_down / watchdog 事件）、备份验真失败次数、对账偏差处数、磁盘最低余量；
- **一行结论 + 一张表**：`build()` 给三档结论与一句人话，`render_markdown()` 出标题、结论、三条证据与
  逐周表；**不引入图表库、不做 Web 看板**，避免为了好看增加维护面；
- **缺数据的周写「该期间无记录」**：`recorded=False`，既不参与结论，也不让整体判成「稳」；
- **证据永远三条**：不够就用「日报异常 0 天」「磁盘最低余量」这类中性事实补；
- **页面**：「运行体检」页新增「一周一张纸」卡片，直接给档位、结论与证据；
- **测试**：新增 `tests/test_2111_weekly_sheet.py`（33 项）覆盖聚合口径、缺数据文案、三档结论、
  证据三条、Markdown 结构，并断言源码里没有图表库。

## 2.1.10（2026-12-28）

**日志别把自己吃满：日志与归档自动减肥**

- **新增 `app/logdiet.py`**：维护线程里的 `prune_logs` 从「只按天数删审计行」升级为双阈值——
  文件日志超过 `log_max_mb` 就轮转进 `archive\\` 并写 `.sha256`；审计日志先按 `log_retention_days`
  删，再按 `audit_max_mb`（文本列长度估算）从最旧的行删；
- **归档卷限数**：只留最近 `log_keep_volumes` 卷；**淘汰前核对 `.sha256`，对不上只报告不删**，宁可占空间也别丢证据；
- **删之前写审计**：每次减肥写 `log_diet`（轮转几个、淘汰几卷、未删几卷、删了多少行、占用前后），台账 `data/log_diet.json` 留 30 次；
- **体检页加一项「日志与归档占用」**：日志文件 / 归档卷 / 审计估算字节三行 + 合计 + 一句建议，超阈值直接给清理建议；
- **设置项**：新增 `log_max_mb`（默认 256）、`audit_max_mb`（默认 128）、`log_keep_volumes`（默认 6），管理台可改；
- **测试**：新增 `tests/test_2110_log_diet.py`（35 项）覆盖占用口径、轮转与 `.sha256`、卷限数、
  校验不过不删、审计双阈值顺序与台账审计。

## 2.1.9（2026-12-28）

**回退也能先演练：在副本上跑一遍，主机什么都不动**

- **新增 `app/rollback_drill.py`**：把快照里的设置、数据库、程序文件复制到 `upgrade_snapshots/_drill/` 的临时目录，
  **只在副本上**核对五项——设置能否解析（会改写几项）、库能否打开（`quick_check` + 账号 / 管理员 / 审计行数 + 结构版本）、
  exe 哈希是否与快照记录一致、主机密钥是否在位、磁盘够不够；结论出完副本自动删除；
- **三档结论**：缺设置、库里没有管理员、库结构高于当前程序、哈希对不上 → **不要回退**；
  无 exe / 无 host_key / 磁盘偏紧 → **能回退但会缺东西**；全好 → **可以回退**；
- **对比表**：版本、账号数、账号组、库结构、库大小，一眼看出回退后会变成什么样；
- **台账独立**：`data/rollback_drill.json` 记最近 30 次演练，与升级台账分开，不会把演练算成事故；
- **一键转正**：演练通过后点「转正」，直接按这份快照真回退（设置写回 + exe 暂存 + 库排入回退队列），台账里标 `promoted`；
  没演练过或演练没通过都拒绝转正；
- **页面**：升级向导页新增「先演练再回退」卡片，可选快照、看上次结论、一键转正；
- **测试**：新增 `tests/test_219_rollback_drill.py`（36 项）覆盖演练不动主机、六项口径、三档结论、
  对比表、台账独立、转正门槛与转正后真改设置；路由基线 130→132。

"""

ROADMAP_ROWS = (
    ("| 2.1.8 | 日报与体检结论合并单页导出（单页 HTML 可打印 + Markdown，断点续打） | 已发布 |",
     "| 2.1.9 | 回退先演练：副本上核对五项 + 三档结论 + 一键转正 | 已发布 |"),
    ("| 2.1.9 | 回退先演练：副本上核对五项 + 三档结论 + 一键转正 | 已发布 |",
     "| 2.1.9 | 回退先演练：副本上核对五项 + 三档结论 + 一键转正 | 已发布 |\n"
     "| 2.1.10 | 日志与归档自动减肥（按天 + 按大小双阈值，归档卷校验后淘汰） | 已发布 |"),
    ("| 2.1.10 | 日志与归档自动减肥（按天 + 按大小双阈值，归档卷校验后淘汰） | 已发布 |",
     "| 2.1.10 | 日志与归档自动减肥（按天 + 按大小双阈值，归档卷校验后淘汰） | 已发布 |\n"
     "| 2.1.11 | 一周一张纸：稳定性趋势（文字 + 表格，不做看板） | 已发布 |"),
)

DONE = {
    "## 2.1.9 — ": """## 2.1.9 — 回退也能先演练（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `app/rollback_drill.py`：快照复制到 `_drill/` 临时目录，只在副本上核对设置 / 库 / exe 哈希 / 主机密钥 / 磁盘；
- 三档结论：不要回退 / 能回退但会缺东西 / 可以回退；副本核完即删，主机一个字节都不动；
- 对比表（版本、账号、组、库结构、库大小）+ 每次演练进 `data/rollback_drill.json`（与升级台账分开）；
- 一键转正：演练通过才允许，走 `upgrade.rollback()`；未演练或未通过都拒绝；
- `POST /upgrade/drill` 与 `POST /upgrade/drill/promote`（路由 130→132）；
- 验收：`tests/test_219_rollback_drill.py`（36 项）全绿。
""",
    "## 2.1.10 — ": """## 2.1.10 — 日志别把自己吃满（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `app/logdiet.py`：文件日志超 `log_max_mb` 轮转进 `archive\\` 并写 `.sha256`；
- 归档卷只留 `log_keep_volumes` 卷，**淘汰前核对校验值，对不上只报告不删**；
- 审计日志双阈值：先按天数、再按估算字节；每次减肥写 `log_diet` 审计与 `data/log_diet.json` 台账（30 次）；
- 体检页新增「日志与归档占用」卡片（三行明细 + 合计 + 建议）；
- 新增设置 `log_max_mb` / `audit_max_mb` / `log_keep_volumes`；
- 验收：`tests/test_2110_log_diet.py`（35 项）全绿。
""",
    "## 2.1.11 — ": """## 2.1.11 — 一周一张纸（已发布 2026-12-28）

已落地（详细说明见 CHANGELOG）：

- `app/weeklysheet.py`：按自然周聚合日报结论、崩溃/重启、备份验真失败、对账偏差、磁盘最低余量；
- 一行结论 + 三档 + 三条证据 + 逐周表；缺数据的周写「该期间无记录」且不判「稳」；
- 只做文字与表格，**不引入图表库、不做 Web 看板**；
- 体检页新增「一周一张纸」卡片；
- 验收：`tests/test_2111_weekly_sheet.py`（33 项）全绿。
""",
}

README_ANCHOR = "- **一张纸交出去就能看懂**（2.1.8）："


def _read(path: str) -> str:
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _write(path: str, text: str) -> None:
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog() -> str:
    path = os.path.join(ROOT, "CHANGELOG.md")
    text = _read(path)
    if "## 2.1.9（2026-12-28）" in text:
        return "CHANGELOG 已有 2.1.9，跳过"
    if CHANGELOG_ANCHOR not in text:
        raise SystemExit("CHANGELOG 锚点未找到")
    text = text.replace(CHANGELOG_ANCHOR, CHANGELOG_SECTION + CHANGELOG_ANCHOR, 1)
    _write(path, text)
    return "CHANGELOG 已插入 2.1.9 / 2.1.10 / 2.1.11 段落"


def update_roadmap() -> str:
    path = os.path.join(ROOT, "ROADMAP.md")
    text = _read(path)
    notes = []
    for anchor, new in ROADMAP_ROWS:
        if new.split("\n")[-1] not in text:
            if anchor not in text:
                raise SystemExit("ROADMAP 表格锚点未找到：%s" % anchor[:40])
            text = text.replace(anchor, new, 1)
            notes.append("已完成表补一行")
    for heading, body in DONE.items():
        start = text.find(heading)
        if start < 0:
            notes.append("%s 段落没找到" % heading.strip())
            continue
        end = text.find("\n## ", start + 3)
        old = text[start:end if end > 0 else len(text)]
        if "（已发布 2026-12-28）" in old.split("\n")[0]:
            continue
        text = text[:start] + body + text[end if end > 0 else len(text):]
        notes.append("%s 标记为已发布" % heading.strip())
    _write(path, text)
    return "ROADMAP：" + ("；".join(notes) if notes else "无需改动")


def update_readme() -> str:
    path = os.path.join(ROOT, "README.md")
    text = _read(path)
    if "**一周一张纸**（2.1.11）" in text:
        return "README 已有 2.1.9-2.1.11 条目"
    if README_ANCHOR not in text:
        raise SystemExit("README 锚点未找到")
    bullet = (
        "- **一周一张纸**（2.1.11）：按自然周聚合日报结论、崩溃/重启、备份验真失败、对账偏差与磁盘最低余量，"
        "压成一行结论 + 三条证据 + 一张逐周表。缺数据的周写「该期间无记录」且不判「稳」；"
        "只做文字与表格，**不引入图表库、不做看板**\n"
        "- **日志别把自己吃满**（2.1.10）：文件日志超阈值轮转进 `archive\\` 并写 `.sha256`，归档卷只留最近 N 卷、"
        "**淘汰前校验、对不上只报告不删**；审计日志按天 + 按估算大小双阈值清理，每次减肥写 `log_diet` 审计；"
        "体检页加「日志与归档占用」卡片\n"
        "- **回退也能先演练**（2.1.9）：把快照复制到 `_drill/` 临时目录，只在副本上核对设置 / 库 / exe 哈希 / "
        "主机密钥 / 磁盘，给三档结论与对比表，**主机一个字节都不动**；演练通过才能「一键转正」真回退；"
        "演练台账与升级台账分开，不会把演练算成事故\n"
    )
    text = text.replace(README_ANCHOR, bullet + README_ANCHOR, 1)
    _write(path, text)
    return "README 已加 2.1.9-2.1.11 特性条目"


def main() -> int:
    for step in (update_changelog, update_roadmap, update_readme):
        print(step())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
