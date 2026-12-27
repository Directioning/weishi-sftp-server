# -*- coding: utf-8 -*-
"""2.0.8 文档：CHANGELOG 追加 + ROADMAP 标记完成并补后续 5 个小版本。"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(rel):
    with io.open(os.path.join(ROOT, rel), "r", encoding="utf-8") as fh:
        return fh.read()


def write(rel, text):
    with io.open(os.path.join(ROOT, rel), "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


CHANGELOG_ENTRY = """## 2.0.8（2026-12-27）

**配额与并发一致性（三档口径 + 原子准入）**

以前配额是「先查后写」两步：两个上传各自查到还有余量，一起把配额写爆；FTP 与 SFTP 同时写同一账号更是各算各的。
2.0.8 把「判定」和「预留」合成一次原子操作，并把判定口径做成可配置的三档。

- **三档配额口径**（设置 → 配额与并发 → 配额判定口径，改动即时生效）：
  `loose` 宽松（超额只告警放行，审计留痕）、`standard` 标准（默认，与 1.9.8 起行为完全一致）、
  `strict` 严格（用量统计还没扫完就直接拒绝写入，杜绝统计滞后导致的写超）。库里存的值就是运行时生效值，
  重启后按库里的设置恢复，非法值自动回落 `standard`。
- **原子准入** `storage.admit()`：一次锁内完成「算出含本块的 in-flight 字节 → 按模式判定 → 通过即登记预留」。
  SFTP 与 FTP 写入路径都改成「写前 `admit` + 写成功 `commit`」，并发上传不再各自看到旧用量。
- **账实分离可查**：预留从 `token → [root, used]` 改成 `root / used / reserved` 三段，
  新增 `reserve()` / `release()` / `commit()`（`add_upload` 保留为兼容别名）与 `describe_reservations()`；
  `pending()` 统计「已写 + 已预留」，管理台与 `/api/status` 看到的在途量是真实在途量。
- **指标**：新增 `wftp_quota_mode{mode}`（三档各一条，生效为 1）、`wftp_quota_admitted_total`、
  `wftp_quota_rejected_total`、`wftp_quota_loose_allowed_total`、`wftp_quota_strict_guarded_total`，
  哪个口径在拦、拦了多少次，监控平台上直接可见。
- **顺带修掉 2.0.6 的遗留缺陷**：`alert_min_severity` 与 `metrics_token` 当时只加了界面和说明，
  保存逻辑没接上（改了不生效）；本次一并接入校验与保存，非法等级 / 超长 token 直接拒绝并提示。
- **测试**：新增 `tests/test_208_quota.py`（66 项）：三档切换与回落、原子准入、
  4 个 1.5MB 并发只有一个放行、预留账实、strict 拦未完成统计、loose 超额放行并计数、
  指标与设置页/保存路由接线、SFTP/FTP 写入路径断言。
- 全量套件 43 个脚本 / 2200 项，Python 3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_ROADMAP = {
    "| 2.0.6 | 可观测性与告警分级：Prometheus 指标、真实健康探针、P1/P2/P3 + 静默 / 合并 / 恢复、投递轨迹与死信 | 已发布 |":
    "| 2.0.6 | 可观测性与告警分级：Prometheus 指标、真实健康探针、P1/P2/P3 + 静默 / 合并 / 恢复、投递轨迹与死信 | 已发布 |\n"
    "| 2.0.7 | 依赖分层与 CI 双轨：五层 requirements、现场锁文件、打包后冒烟、CI 三条独立作业 | 已发布 |\n"
    "| 2.0.8 | 配额与并发一致性：三档判定口径（loose/standard/strict）、原子准入、预留账实可查、配额指标 | 已发布 |",
}

DONE_208 = """## 2.0.8 — 配额与并发一致性（已发布 2026-12-27）

为什么做：配额检查与写入不是原子操作，FTP 与 SFTP 同时写同一账号时可能双超；
严格配额模式下还会出现「已写入但配额没扣」。

已完成：配额口径三档可配（`quota_mode` = loose / standard / strict，保存即生效、启动按库里恢复）、
`storage.admit()` 原子准入（判定与预留一次完成，SFTP/FTP 写入路径统一改为 admit + commit）、
预留账实（`reserve` / `commit` / `release` / `pending` / `describe_reservations`）、
`wftp_quota_mode` 等 5 条配额指标、顺带补上 2.0.6 漏接的 `alert_min_severity` / `metrics_token` 保存校验；
`tests/test_208_quota.py`（66 项）。原计划里的「跨协议并发专项」与「管理台已用/预留/可用三数展示」
只完成了判定侧与接口侧，界面展示挪进 2.0.11 的观测二期一起做。

"""

NEXT_FIVE = """## 2.0.13 — 审计检索与留痕增强

为什么做：审计能按条件查、能导出，但「谁在什么时候查了什么、导出了多少条」本身没有留痕，
合规审计时说不清「查看日志这件事」有没有被滥用。

- 查询留痕：审计检索 / 导出 / 报表下载都写一条 `audit_query` 事件（操作人、条件摘要、命中条数、耗时）；
- 只读管理员：新增「审计只读」角色，能查能导不能改，配合留痕满足「最小权限 + 可追溯」；
- 检索提速：为 `ts` / `username` / `action` 建复合索引，百万行量级下首屏查询控制在 2 秒内；
- 验收：`tests/test_2013_audit_query.py` 覆盖留痕字段完整、只读角色越权被拒、索引存在与查询耗时基线。

## 2.0.14 — 账号生命周期自动化

为什么做：现在账号到期只能靠人工清理，离职、临时项目账号忘记停用是真实风险。

- 到期策略：到期前 N 天开始提醒（站内 + 邮件），到期当天自动停用（不删数据，可恢复）；
- 空置账号识别：按「最近登录时间 + 最近传输时间」列出长期不用的账号，支持一键批量停用；
- 生命周期审计：停用/恢复/删除都进审计，并带上触发原因（到期 / 空置 / 手动）；
- 验收：`tests/test_2014_lifecycle.py` 覆盖到期计算边界（当天/跨时区）、停用后不可登录但数据保留、空置判定。

## 2.0.15 — 传输诊断与客户端兼容

为什么做：现场「连不上、传一半断、速度上不去」三类问题，现在只能翻服务端日志猜。

- 一键诊断：给定账号 + 协议，实际跑一次连接、认证、列目录、上传小文件、下载、删除，逐步给出结果与建议；
- 兼容矩阵：记录客户端（WinSCP / FileZilla / 资源管理器 / curl / lftp）实测结果，README 附对照表；
- 慢速归因：把「限速命中 / 磁盘慢 / 杀软扫描 / 网络重传」四类原因在会话详情里分开呈现；
- 验收：`tests/test_2015_diag.py` 覆盖六步诊断的每一步成功/失败分支、原因归因不串味。

## 2.0.16 — 存储与保留策略

为什么做：空间只增不减，客户问「能不能只留 90 天的东西」时只能手工删。

- 保留策略：按账号组配置「文件保留天数」，到期文件先进回收站（默认再留 7 天）再真删，全程写审计；
- 回收站：管理台可查看/还原/彻底清理，支持按账号组配额；
- 空间预警：账号组用量到 80% / 90% / 100% 分档告警（复用 2.0.11 的可配阈值）；
- 验收：`tests/test_2016_retention.py` 覆盖到期计算、回收站还原、真删只删一次、预警分档。

## 2.0.17 — 发布与回归工程化收尾

为什么做：2.0.x 一路发下来，发版脚本、说明书生成、回归套件各自为政，接手的人得口口相传。

- 一条命令发版：bump 版本、跑双运行时全量、打包、冒烟、出说明书、一致性校验、推 GitHub、发 Release 串成一条链；
- 回归分层：把全量套件按「秒级 / 分钟级」拆两档，日常改动跑快档，发版跑全量；
- 文档同步检查：README / ROADMAP / CHANGELOG / 说明书版本号与页数不一致时发版直接失败；
- 验收：`tests/test_2017_release.py` 覆盖发版链各步顺序、失败即停、快档覆盖核心功能、文档一致性校验。

"""


def main():
    cl = read("CHANGELOG.md")
    if "## 2.0.8（" in cl:
        print("CHANGELOG 已有 2.0.8，跳过")
    else:
        head = "# 更新日志\n\n"
        assert cl.startswith(head), cl[:30]
        cl = head + CHANGELOG_ENTRY + cl[len(head):]
        write("CHANGELOG.md", cl)
        print("CHANGELOG 已追加 2.0.8")

    rm = read("ROADMAP.md")
    for old, new in ROADMAP_ROADMAP.items():
        if old in rm:
            rm = rm.replace(old, new, 1)
    if "## 2.0.8 — 配额与并发一致性（已发布" not in rm:
        marker = "## 2.0.8 — 配额与并发一致性\n"
        if marker not in rm:
            print("[失败] ROADMAP 找不到 2.0.8 小节标题")
            return 1
        rm = rm.replace(marker, DONE_208, 1)
    if "## 2.0.13" not in rm:
        tail = "## 2.1.0（候选方向，未排期）"
        if tail not in rm:
            print("[失败] ROADMAP 找不到 2.1.0 段")
            return 1
        rm = rm.replace(tail, NEXT_FIVE + tail, 1)
    write("ROADMAP.md", rm)
    print("ROADMAP 已更新（2.0.8 完成 + 2.0.13~2.0.17 计划）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
