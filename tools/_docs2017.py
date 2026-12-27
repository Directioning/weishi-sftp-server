# -*- coding: utf-8 -*-
"""2.0.17 文档更新：CHANGELOG、ROADMAP、README。"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.0.17（2026-12-27）

**发版自检：四件事一条命令跑完**

发版最容易出的不是代码问题，是流程问题：版本号只改了三处、说明书写好了却忘了放进
`docs/`、测试只跑了 3.8 没跑 3.12、dist 里还躺着上一版安装包。这些过去靠人肉核对，
现在有了 `app/releasekit.py` 与 `tools/release_preflight.py`。

- **版本一致性**：`app/config.py`、`installer.iss`、`version_info.txt`（filevers）、README 四处一次核完，
  README 的徽章 / 安装步骤 / 说明书链接任一写成旧版本都会点名指出；
- **文档齐备性**：README / CHANGELOG / ROADMAP / LICENSE / `docs/COMPATIBILITY.md` 在不在，
  CHANGELOG 与 ROADMAP 有没有本版本段落，本版本说明书 HTML + PDF + `manual-<版本>.pdf` 是否齐全且非空；
- **回归汇总**：解析 `run_tests.py` 的「脚本 N 个，合计 M 项，失败脚本 K 个」，
  可一次校验多份日志（双运行时），失败脚本数不为 0 或脚本数不足都算不通过；
- **资产清单**：`dist/` 里 exe 与安装包的体积、SHA-256 一次算好，缺件或 0 字节直接拦下；
- **一条命令**：`python tools/release_preflight.py --dist dist --logs .ci_data\\a.log .ci_data\\b.log`，
  任一不通过退出码 1，可直接接在发版脚本或 CI 后面；报告文本可直接贴进发版记录；
- **测试**：新增 `tests/test_2017_release.py`（48 项），用临时目录造假仓库覆盖四处不一致、
  文档缺件、汇总行解析、失败清单、资产缺失与 0 字节、preflight 汇总与报告渲染，
  并顺带检查真实仓库的版本一致性与文档齐备；全量 53 个脚本 / 2866 项，3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_DONE = """## 2.0.17 — 发布与回归工程化收尾（已发布 2026-12-27）

为什么做：发版出错多半不是代码，而是流程漏项——版本号少改一处、说明书写了没放进 docs、
只跑了一个运行时、dist 里还是旧安装包。

已完成：新增 `app/releasekit.py`（纯函数，只读文件）与 `tools/release_preflight.py`（一条命令跑完）：
版本一致性（config / installer.iss / version_info / README 四处）、文档齐备性（含本版本说明书三件）、
回归汇总（解析 `run_tests.py` 汇总行，支持多份日志）、资产清单（体积 + SHA-256）；
不通过退出码 1，报告可直接贴进发版记录。`tests/test_2017_release.py`（48 项）。

"""

ROADMAP_NEW = """
## 2.0.53 — 发版自检接入管理台

为什么做：现在只能在命令行跑自检，接手的人还得知道去哪个目录敲哪条命令。

- 页面入口：「系统设置 → 关于」里一键跑自检，结果按四类分组显示通过 / 不通过；
- 版本对比：直连 GitHub Release 列表，标出「本地版本比线上落后几版」；
- 资产校验：输入线上资产体积与 SHA-256，本地自动比对；
- 验收：`tests/test_2053_preflight_ui.py` 覆盖四类结果渲染、落后版本计算与哈希比对。

## 2.0.54 — 回归基线与失败自动定位

为什么做：脚本数涨到五十多个后，只看「失败 2 个」不够，得知道是哪个断言。

- 基线快照：每次全绿时存一份「脚本 → 项数」基线，项数下降即提示「有用例被删」；
- 失败定位：失败脚本自动抓最后一段 traceback 摘要，按文件聚合；
- 趋势：最近 10 次回归的项数与失败数画成小表；
- 验收：`tests/test_2054_regression_baseline.py` 覆盖基线比较、traceback 摘要与趋势行。

## 2.0.55 — 发版说明自动成稿

为什么做：CHANGELOG 与 Release 说明现在是两份手写文本，容易不同步。

- 单一来源：从 CHANGELOG 的本版本段落生成 Release 说明，去掉内部措辞；
- 附件清单：自动附上体积与 SHA-256 表格；
- 校验：发布前比对 Release 说明与 CHANGELOG 段落，差异过大提示确认；
- 验收：`tests/test_2055_release_notes.py` 覆盖段落抽取、表格生成与差异提示。

## 2.0.56 — 说明书章节与版本自动对齐

为什么做：说明书每版要手改标题、版本行、资产校验值、变更记录三处，改漏就露馅。

- 自动对齐：给出版本号与打包体积哈希，自动改写标题 / 版本行 / 校验值 / 变更记录；
- 章节编号：新增小节自动接在上一节之后，编号连续；
- 自检：生成后校验四类锚点是否都已更新，缺一即报错；
- 验收：`tests/test_2056_manual_align.py` 覆盖锚点替换、编号连续与缺锚点报错。

## 2.0.57 — 双运行时一致性抽检

为什么做：3.8 与 3.12 有时表现不同（编码、排序、dict 顺序），只在发版前跑两次全量才发现。

- 抽检清单：挑出对编码与顺序敏感的关键用例（CSV 导出、日志游标、审计链、路径排序）；
- 差异比对：两运行时各跑一遍，输出「项数不同 / 结论不同」的清单；
- 快跑模式：默认只跑抽检清单，发版前再跑全量；
- 验收：`tests/test_2057_runtime_parity.py` 覆盖抽检清单选择、差异比对与快跑模式。

"""

README_ENTRY = """- **发版自检**（2.0.17）：`app/releasekit.py` + `tools/release_preflight.py` 一条命令跑完版本一致性（config / installer.iss / version_info / README）、文档齐备性（含本版本说明书三件）、回归汇总（解析 `run_tests.py` 汇总行，支持双运行时多份日志）、资产清单（体积 + SHA-256），不通过退出码 1
"""


def _read(name):
    with io.open(os.path.join(BASE, name), encoding="utf-8") as fh:
        return fh.read()


def _write(name, text):
    with io.open(os.path.join(BASE, name), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog():
    text = _read("CHANGELOG.md")
    if "## 2.0.17（" in text:
        print("CHANGELOG 已有 2.0.17 段，跳过")
        return
    idx = text.index("## 2.0.16（")
    _write("CHANGELOG.md", text[:idx] + CHANGELOG_ENTRY + text[idx:])
    print("CHANGELOG 已追加 2.0.17 条目")


def update_roadmap():
    text = _read("ROADMAP.md")
    start = text.index("## 2.0.17 — 发布与回归工程化收尾")
    end = text.index("## 2.0.18 — 管理台可及性")
    text = text[:start] + ROADMAP_DONE + text[end:]
    if "## 2.0.53 —" not in text:
        idx = text.index("## 2.1.0（候选方向，未排期）")
        text = text[:idx] + ROADMAP_NEW.strip() + "\n\n" + text[idx:]
    _write("ROADMAP.md", text)
    print("ROADMAP 已标记 2.0.17 完成并补 2.0.53~2.0.57")


def update_readme():
    text = _read("README.md")
    if "**发版自检**（2.0.17）" in text:
        print("README 已有 2.0.17 条目，跳过")
        return
    idx = text.index("- **存储与保留策略**（2.0.16）：")
    _write("README.md", text[:idx] + README_ENTRY + text[idx:])
    print("README 已插入 2.0.17 特性条目")


def main():
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
