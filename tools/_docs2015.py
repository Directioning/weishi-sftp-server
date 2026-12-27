# -*- coding: utf-8 -*-
"""2.0.15 文档更新：CHANGELOG、ROADMAP、README（特性条目 + 兼容矩阵链接）。"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.0.15（2026-12-27）

**传输诊断与客户端兼容：把「连不上 / 传一半断 / 速度上不去」拆成可执行的六步**

现场报障最怕三种说法：连不上、传到一半断了、速度上不去。过去只能让客户描述一遍，
再翻服务端日志猜。本版把这三件事变成可以自己跑的诊断。

- **六步一键诊断**：给定账号 + 协议，实际执行「建立连接 → 账号认证 → 列出目录 → 上传小文件 →
  下载回来比对 → 删除测试文件」，每步单独判定通过 / 失败 / 跳过；某一步失败后，
  依赖它的后续步骤标为「跳过」而不是继续瞎试，避免用「列目录失败」去解释「上传失败」。
- **失败就给建议**：六步各有一套针对性建议（端口与防火墙 / 白名单与封禁 / 目录与权限位 /
  配额与扩展名 / 扫描隔离 / 回收站保护期），结论直接写成「卡在第几步、该去哪个页面看」。
- **慢速四类归因**：把会话的慢速原因分成「限速命中 / 磁盘慢 / 杀软扫描 / 网络重传」，
  各自带判据与处理建议，互不解释；小文件写入慢只报杀软，不再误报磁盘慢。
- **探针即用即删**：只写入 30 字节的 `.__diag_probe.txt`，跑完立即删除；密码只用于这一次连接，
  不写库、不落日志，审计只记账号、地址、端口、目录与结论（`transfer_diag`）。
- **客户端兼容矩阵**：新增 `docs/COMPATIBILITY.md`，对 WinSCP / FileZilla / Windows 资源管理器 /
  curl / lftp 逐个列出连接、密码与密钥认证、列目录、上传下载、断点续传的支持情况，
  并记下四个已确认的坑（资源管理器不支持续传、FileZilla 自动重试吞错误、WinSCP 保留时间戳、
  curl `-C -` 只对下载有效）。
- **测试**：新增 `tests/test_2015_diag.py`（56 项）：六步全绿、六种失败分支与跳过规则、
  建议文案不串味、慢速四类归因互斥（含小文件不误报磁盘）、协议类型与端口探测、页面与导航接线、
  空账号提交不 500、兼容矩阵文档内容。全量套件 50 个脚本 / 2661 项，3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_DONE = """## 2.0.15 — 传输诊断与客户端兼容（已发布 2026-12-27）

为什么做：现场「连不上、传一半断、速度上不去」三类问题，过去只能翻服务端日志猜。

已完成：新增 `app/diagrun.py` 与「传输诊断」页——给定账号 + 协议实际跑
「连接 → 认证 → 列目录 → 上传 → 下载比对 → 删除」六步，失败即停并给针对性建议，
后续依赖步骤标记跳过；慢速按「限速命中 / 磁盘慢 / 杀软扫描 / 网络重传」四类归因（判据互斥）；
探针 30 字节、跑完即删，密码不落库不落日志，审计只记结论；
新增 `docs/COMPATIBILITY.md` 客户端兼容矩阵（WinSCP / FileZilla / 资源管理器 / curl / lftp）
与四类已确认的坑。`tests/test_2015_diag.py`（56 项）。

"""

ROADMAP_NEW = """
## 2.0.43 — 诊断结果留存与对比

为什么做：2.0.15 的诊断结果只活在那一次页面里，客户回「上次还能传，现在不行」时无从对比。

- 结果留存：每次诊断落一条可回看的记录（时间、账号、六步结果、结论摘要），保留天数可配；
- 历史对比：同一账号前后两次诊断并排，标出「哪一步从通过变成失败」；
- 一键带走：把诊断记录与脱敏诊断包合成一份发给厂家；
- 验收：`tests/test_2043_diag_history.py` 覆盖留存、对比差异与导出内容。

## 2.0.44 — 客户端配置一键生成

为什么做：兼容矩阵讲了「支持什么」，但客户还是不会填 WinSCP / FileZilla 的那几个框。

- 配置向导：按账号与协议生成连接参数清单（主机、端口、协议、认证方式、起始目录、字符集）；
- 导出文件：生成 WinSCP 会话 ini 片段与 FileZilla 站点 XML，不含密码；
- 常见错配提醒：如「资源管理器不支持续传，别指望断点续传」写在生成页上；
- 验收：`tests/test_2044_client_config.py` 覆盖参数生成、两种导出格式与敏感字段缺失。

## 2.0.45 — 诊断的自动巡检与趋势

为什么做：等客户报障才发现端口不通，成本已经付出去了。

- 定时自检：维护任务里按可配间隔对「本机端口 + 管理台登录 + 存储目录可写」做轻量探测；
- 趋势记录：把每次探测结果与耗时存下来，页面上看「最近 7 天是否出现抖动」；
- 告警联动：连续失败 N 次按 2.0.6 的等级规则发告警，恢复发「已恢复」；
- 验收：`tests/test_2045_auto_probe.py` 覆盖间隔控制、连续失败告警与趋势聚合。

## 2.0.46 — 传输失败的错误码归一

为什么做：同一种失败，SFTP 报 `Permission denied`、FTP 报 `550`、资源管理器报「无法访问」，
现场对不上号。

- 错误码归一：把三类协议的错误映射成统一枚举（权限 / 配额 / 路径不存在 / 名称冲突 / 服务不可用）；
- 原文保留：归一后的枚举旁边始终保留服务端原始错误，避免「翻译丢了细节」；
- 页面呈现：审计日志与诊断结果都显示「枚举 + 原文」两列；
- 验收：`tests/test_2046_error_map.py` 覆盖映射表、原文保留与页面两列展示。

## 2.0.47 — 并发与限速的可视化解释

为什么做：客户看到「排队 12 秒」不理解为什么，只当服务端慢。

- 排队解释：会话详情里写明「当前并发 X / 上限 Y，第 Z 位排队，已等 N 秒」；
- 限速解释：给出「本次限速 U KB/s，预计剩余时间」而不是只有一个速度数字；
- 审计补充：排队超阈值（可配）时写一条事件，便于事后回答「为什么那天特别慢」；
- 验收：`tests/test_2047_queue_explain.py` 覆盖排队位次、预计剩余时间与阈值事件。

"""

README_ENTRY = """- **传输诊断与客户端兼容**（2.0.15）：新增「传输诊断」页，给定账号 + 协议实际跑「连接 → 认证 → 列目录 → 上传 → 下载比对 → 删除」六步，失败即停并给出针对性建议（端口/防火墙、白名单/封禁、目录/权限位、配额/扩展名、扫描隔离、回收站保护期），后续依赖步骤标记跳过；慢速按「限速命中 / 磁盘慢 / 杀软扫描 / 网络重传」四类归因，判据互斥；探针仅 30 字节、跑完即删，密码不落库不落日志；新增 [客户端兼容矩阵](docs/COMPATIBILITY.md)，覆盖 WinSCP / FileZilla / 资源管理器 / curl / lftp 与断点续传支持情况
"""


def update_changelog() -> None:
    path = os.path.join(BASE, "CHANGELOG.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "## 2.0.15（" in text:
        print("CHANGELOG 已有 2.0.15 段，跳过")
        return
    idx = text.index("## 2.0.14（")
    text = text[:idx] + CHANGELOG_ENTRY + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("CHANGELOG 已追加 2.0.15 条目")


def update_roadmap() -> None:
    path = os.path.join(BASE, "ROADMAP.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    start = text.index("## 2.0.15 — 传输诊断与客户端兼容")
    end = text.index("## 2.0.16 — 存储与保留策略")
    text = text[:start] + ROADMAP_DONE + text[end:]
    if "## 2.0.43 —" not in text:
        idx = text.index("## 2.1.0（候选方向，未排期）")
        text = text[:idx] + ROADMAP_NEW.strip() + "\n\n" + text[idx:]
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("ROADMAP 已标记 2.0.15 完成并补 2.0.43~2.0.47")


def update_readme() -> None:
    path = os.path.join(BASE, "README.md")
    with io.open(path, encoding="utf-8") as fh:
        text = fh.read()
    if "**传输诊断与客户端兼容**（2.0.15）" in text:
        print("README 已有 2.0.15 条目，跳过")
        return
    idx = text.index("- **账号生命周期自动化**（2.0.14）：")
    text = text[:idx] + README_ENTRY + text[idx:]
    marker = "🔒 [安全策略](SECURITY.md)"
    if marker in text and "COMPATIBILITY.md" not in text.split("\n")[20]:
        text = text.replace(marker, "🧩 [客户端兼容矩阵](docs/COMPATIBILITY.md) · " + marker, 1)
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print("README 已插入 2.0.15 特性条目与兼容矩阵链接")


def main() -> int:
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
