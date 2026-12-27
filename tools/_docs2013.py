# -*- coding: utf-8 -*-
"""2.0.13 文档更新：CHANGELOG 追加条目、ROADMAP 标记完成并补五个新计划、README 加特性条目。

用法（仓库根目录）：
    python tools/_docs2013.py
"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.0.13（2026-12-27）

**审计检索与留痕增强：查日志这件事本身也要被记下来**

审计能按条件查、能导出，但「谁在什么时候查了什么、导出了多少条」自己不留痕，
合规审计时说不清「查看日志」有没有被滥用；按账号 / 按事件筛到百万行时也还没有专属索引。

- **查询留痕**：审计检索、CSV 导出、报表下载都写一条 `audit_query` 事件，
  内容为「操作人 + 条件摘要 + 命中条数 + 耗时」，导出额外标格式、下载额外标文件名与大小；
  留痕失败只记 debug 日志，绝不影响检索与下载本身。
- **只读审计员可读范围补齐**：确认已有的 `auditor` 角色本就只能查、不能改（清空 / 清理 / 设置页一律 403），
  本版把「报表页与报表下载」「可观测性」「健康检查」纳入其可读范围——查、导、看报表三件事齐了，
  写操作仍然全部拒绝。
- **检索提速**：新增 `idx_audit_user_ts`（账号 + 时间）与 `idx_audit_action_ts`（事件 + 时间）
  两条复合索引，结构版本 3 → 4，升级时自动建索引并做迁移前备份；
  万级测试数据下按账号首屏查询稳定在毫秒级。
- **附带修掉一个真 Bug**：报表页「投递轨迹」模板里 `|join(...)[:200]` 的切片写法在 Jinja 下
  是语法错误，之前只要打开报表页就会 500——现已改为先连接再切片。
- **测试**：新增 `tests/test_2013_audit_query.py`（30 项）：结构版本与两条索引存在、
  按账号检索走索引而非全表扫、检索 / 导出 / 下载三处留痕字段完整、审计员三项可读两项越权被拒、
  万级数据首屏耗时基线；同步更新 `test_201_throttle.py` 的结构版本断言。
  全量套件 48 个脚本 / 2534 项，Python 3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_DONE = """## 2.0.13 — 审计检索与留痕增强（已发布 2026-12-27）

为什么做：审计能查能导，但「查看日志」这件事本身没有留痕，合规上说不清有没有被滥用；
百万行量级下按账号 / 按事件筛选也还没有专属索引。

已完成：检索、CSV 导出、报表下载三处都写 `audit_query`（操作人 + 条件摘要 + 命中条数 + 耗时，
导出标格式、下载标文件名与大小，留痕失败不影响业务本身）；确认只读审计员只能查不能改，
并把报表页 / 报表下载 / 可观测性 / 健康检查纳入其可读范围；新增
`idx_audit_user_ts`（账号 + 时间）与 `idx_audit_action_ts`（事件 + 时间）两条复合索引，
结构版本 3 → 4 并自动迁移；顺手修掉报表页投递轨迹模板的 Jinja 切片语法错误。
`tests/test_2013_audit_query.py`（30 项）。

"""

ROADMAP_NEW = """
## 2.0.33 — 审计留痕的留存与检索面板

为什么做：2.0.13 开始记 `audit_query`，但「谁查得最多、哪些条件最常被用」还没有地方看，
留痕本身也需要一份保留策略。

- 检索面板：按管理员统计检索 / 导出 / 下载次数与命中量，列出最常用的筛选组合；
- 留痕保留：`audit_query` 单独可配保留天数（默认 180），到期随日志保留策略一起清理；
- 异常提示：同一管理员短时间内高频导出（可配阈值）时给一条 P3 提示；
- 验收：`tests/test_2033_query_panel.py` 覆盖统计聚合、保留策略与高频导出提示。

## 2.0.34 — 审计导出格式扩展

为什么做：现在只有 CSV，客户要归档成可长期保存的格式时还得自己转。

- 多格式：CSV 之外支持 JSONL（逐行、可流式）与带校验清单的 ZIP 包（内含 SHA256SUMS）；
- 校验回读：导入 ZIP 时校验清单与行哈希，坏行单独列出不整包失败；
- 验收：`tests/test_2034_export_format.py` 覆盖三种格式产出、清单校验与坏行隔离。

## 2.0.35 — 账号组目录配额与回收联动

为什么做：配额满了只能拒传，管理员看不到「哪些文件占了配额、删了能腾多少」。

- 占用明细：按账号组列出目录占用与最大文件清单，标注「删除可释放」；
- 回收联动：把文件移入回收站后立即刷新配额占用，避免「删了还是满」的错觉；
- 验收：`tests/test_2035_quota_reclaim.py` 覆盖占用统计、回收后配额刷新与页面展示。

## 2.0.36 — 服务自检与一键修

为什么做：现场故障清单（端口占用、目录权限、证书过期、磁盘余量）散在各页，排障要挨个点。

- 一键自检：把 2.0.10 的升级后五项自检扩展成「端口 / 目录可写 / 证书有效期 / 库完整性 / 磁盘 / 服务状态」六项；
- 一键修：能自动处理的（重建缺失目录、清理过期残片、重开监听）给按钮，不能的给明确步骤；
- 验收：`tests/test_2036_selfcheck.py` 覆盖六项判定、可修项执行与不可修项提示。

## 2.0.37 — 传输协议扩展预研：WebDAV 只读

为什么做：2.1.0 的候选方向里 WebDAV / S3 最受现场关注，先用只读网关验证权限模型能否复用。

- 只读 WebDAV：复用现有账号 / 权限位 / 白名单，仅开放 PROPFIND 与 GET；
- 权限一致：账号组目录映射与 SFTP 完全一致，越界一律 403 并写审计；
- 验收：`tests/test_2037_webdav.py` 覆盖目录列举、单文件读取、越权拒绝与审计留痕。

"""

README_ENTRY = """- **审计检索与留痕增强**（2.0.13）：审计检索、CSV 导出、报表下载三处都写 `audit_query` 留痕（操作人 + 条件摘要 + 命中条数 + 耗时，导出标格式、下载标文件名与大小）；只读审计员 `auditor` 只能查不能改，并补齐报表页 / 报表下载 / 可观测性 / 健康检查的可读范围；新增 `idx_audit_user_ts`（账号 + 时间）与 `idx_audit_action_ts`（事件 + 时间）复合索引，结构版本升到 4 并自动迁移，万级数据下按账号首屏查询毫秒级；顺手修掉报表页投递轨迹模板的 Jinja 切片语法错误
"""


def update_changelog() -> None:
    path = os.path.join(BASE, "CHANGELOG.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "## 2.0.13（" in text:
        print("CHANGELOG 已有 2.0.13 段，跳过")
        return
    marker = "## 2.0.12（"
    idx = text.index(marker)
    text = text[:idx] + CHANGELOG_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("CHANGELOG 已追加 2.0.13 条目")


def update_roadmap() -> None:
    path = os.path.join(BASE, "ROADMAP.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index("## 2.0.13 — 审计检索与留痕增强")
    end = text.index("## 2.0.14 — 账号生命周期自动化")
    text = text[:start] + ROADMAP_DONE + text[end:]
    if "## 2.0.33 —" not in text:
        anchor = "## 2.1.0（候选方向，未排期）"
        idx = text.index(anchor)
        text = text[:idx] + ROADMAP_NEW.strip() + "\n\n" + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("ROADMAP 已标记 2.0.13 完成并补 2.0.33~2.0.37")


def update_readme() -> None:
    path = os.path.join(BASE, "README.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "**审计检索与留痕增强**（2.0.13）" in text:
        print("README 已有 2.0.13 条目，跳过")
        return
    marker = "- **传输可靠性与断点续传二期**（2.0.12）："
    idx = text.index(marker)
    text = text[:idx] + README_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("README 已插入 2.0.13 特性条目")


def main() -> int:
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
