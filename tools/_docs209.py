# -*- coding: utf-8 -*-
"""2.0.9 文档：CHANGELOG 追加 + ROADMAP 标记完成 + README 特性条目 + 页数。"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGES_OLD = "81 页 PDF"
PAGES_NEW = "83 页 PDF"

CHANGELOG_ENTRY = """## 2.0.9（2026-12-27）

**账号与权限批量治理（筛选 → 预览 → 执行 → 可回滚）**

批量套模板以前只能在账号列表里一个个勾，勾错要重来，改完也说不清到底改了谁。
2.0.9 把这件事做成一条闭环：按条件筛账号 → 看差异预览 → 确认执行 → 随时一键回滚。

- **按条件筛一波账号**：账号组、N 天内到期（含已过期）、协议（SFTP / FTP / 两者都没开）、
  并发区间、只看已启用；条件为「且」关系，界面预览与实际执行共用同一套筛选函数，
  不会出现「看到的」和「改到的」不一致。
- **差异预览不写库**：逐账号列出「字段：改前 → 改后」，与模板一致的账号单独标出且不参与执行；
  页头给出「命中 / 会改动 / 无变化」三个数，会改动为 0 时不给执行按钮。
- **批次快照 + 一键回滚**：执行前把每个账号被改字段的旧值存进 `batch_jobs`（新表，结构版本 2 → 3），
  回滚就是把旧值写回；同一批次只能回滚一次，回滚本身也写审计。只改模板覆盖的字段，
  账号组 / 密码 / 公钥 / 备注 / 到期时间都不动。
- **批次审计一条 + CSV 导出**：一次批量只有一条 `batch_apply`（批次号、命中 / 改动 / 失败数），
  明细随快照可查，可按批次导出「用户名、字段、改前值」的 CSV。
- **管理台**：新增「批量治理」页（左侧导航）列出批次与回滚状态，批次详情页看逐账号变更；
  权限模板页加「按模板批量套用」入口。
- **测试**：新增 `tests/test_209_batch.py`（62 项）：筛选六种条件、差异只列真变字段、
  只改差异字段、批次入库、回滚还原、重复回滚拒绝、CSV 与路由接线；
  `test_201_throttle` 的结构版本断言同步改为 3。
- 全量套件 44 个脚本 / 2263 项，Python 3.8.10 与 3.12.10 双运行时全绿。

"""

DONE_209 = """## 2.0.9 — 账号与权限批量治理增强（已发布 2026-12-27）

为什么做：现在有批量导入导出与模板，但「套模板」只能单人操作，改错无法回滚，审计也看不出批量意图。

已完成：按账号组 / 到期天数 / 协议 / 并发区间 / 启用状态筛选后批量套模板（预览与执行共用同一套筛选）、
差异预览（只列真正会变的字段，与模板一致的不执行）、批次快照与一键回滚（`batch_jobs` 表，结构版本升至 3）、
一条 `batch_apply` 批次审计 + 逐账号明细 CSV 导出、「批量治理」页与批次详情页；
`tests/test_209_batch.py`（62 项）。

"""

ENTRY = (
    "- **账号与权限批量治理**（2.0.9）：按账号组 / N 天内到期 / 协议 / 并发区间 / 启用状态筛出一批账号，"
    "先出「字段：改前 → 改后」的差异预览（预览不写库），确认后执行；执行前把每个账号的旧值存成批次快照，"
    "「批量治理」页可按批次一键回滚（同批次只能回滚一次，回滚也写审计），并可导出逐账号明细 CSV；"
    "只改模板覆盖的字段，账号组 / 密码 / 公钥 / 备注不受影响；数据库结构升到 v3（`batch_jobs`）\n"
)
ANCHOR = "- **3.12 打包链**（2.0.2）："


def path(rel):
    return os.path.join(ROOT, rel)


def read(rel):
    with io.open(path(rel), "r", encoding="utf-8") as fh:
        return fh.read()


def write(rel, text):
    with io.open(path(rel), "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def main():
    cl = read("CHANGELOG.md")
    head = "# 更新日志\n\n"
    if "## 2.0.9（" not in cl:
        cl = head + CHANGELOG_ENTRY + cl[len(head):]
        write("CHANGELOG.md", cl)
        print("CHANGELOG 已追加 2.0.9")

    rm = read("ROADMAP.md")
    if "## 2.0.9 — 账号与权限批量治理增强（已发布" not in rm:
        old = "## 2.0.9 — 账号与权限批量治理增强\n"
        if old not in rm:
            print("[失败] ROADMAP 找不到 2.0.9 标题")
            return 1
        rm = rm.replace(old, DONE_209, 1)
    if "| 2.0.9 |" not in rm:
        row_anchor = "| 2.0.8 | 配额与并发一致性：三档判定口径（loose/standard/strict）、原子准入、预留账实可查、配额指标 | 已发布 |"
        if row_anchor not in rm:
            print("[失败] ROADMAP 表格找不到 2.0.8 行")
            return 1
        rm = rm.replace(row_anchor, row_anchor + "\n| 2.0.9 | 账号与权限批量治理：按条件筛选、差异预览、批次快照与一键回滚、批次审计与 CSV | 已发布 |", 1)
    write("ROADMAP.md", rm)
    print("ROADMAP 已更新 2.0.9")

    rd = read("README.md")
    if "账号与权限批量治理**（2.0.9）" not in rd:
        if ANCHOR not in rd:
            print("[失败] README 找不到 3.12 打包链条目")
            return 1
        rd = rd.replace(ANCHOR, ENTRY + ANCHOR, 1)
    rd = rd.replace(PAGES_OLD, PAGES_NEW)
    write("README.md", rd)
    print("README 已更新 2.0.9 条目与页数")
    return 0


if __name__ == "__main__":
    sys.exit(main())
