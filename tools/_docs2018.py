# -*- coding: utf-8 -*-
"""2.0.18 文档更新：CHANGELOG、ROADMAP、README。"""
from __future__ import annotations

import io
import os
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CHANGELOG_ENTRY = """## 2.0.18（2026-12-27）

**管理台可及性：键盘能走完，读屏能念清**

以前只有鼠标顺畅：焦点停在隐藏的侧栏里没人管、一串表格横向溢出但 Tab 键跳不进去、
表单里十几个输入框读屏全念「编辑框」、表头不带 `scope` 读屏分不清行列。
这一版把这些都补上，并且把「是否达标」变成可跑的审计。

- **跳到主内容**：页面首个可聚焦元素是「跳到主要内容」，直指 `id="main"` 的主区，不用每页 Tab 过侧栏；
- **焦点可见**：链接与可横向滚动的表格容器补 `:focus-visible` 描边；`prefers-reduced-motion` 下关闭动画；
- **表格**：284 个表头补 `scope="col"`；`a11y.js` 在渲染后把「真的溢出」的表格容器标成可聚焦区域
  （`tabindex="0"` + `role="region"` + 带卡片标题的可读名称），键盘能横向滚动；
- **表单**：给没有标签的输入框补 29 处 `aria-label`；运行时兜底——有 `<label>` 就用标签文字，
  没有就退用 `placeholder`，读屏不再统一念「编辑框」；两个表单重复的 `id`（`password` / `code`）改名；
- **行内操作**：表格操作按钮的读屏名称补上所在行账号（「删除：zhangsan」），不再是一排同名「删除」；
- **对比度**：成功色 `#07936b` 在面板上只有 3.89:1，调到 `#0a8666` 后 4.55:1，过 AA；
  新增 `app/a11y.py` 直接从 `style.css` 的变量表取色对逐对验 AA（浅色 9 对 + 深色 4 对，全通过）；
- **审计**：`audit_page()` 覆盖 lang、跳过链接、`#main`、图片 alt、控件可访问名称、按钮文字、
  表头 scope、重复 id；片段模板自动跳过骨架三项，不误报；
- **测试**：新增 `tests/test_2018_a11y.py`（60 项）：对比度公式（黑白 21:1、同色 1:1、短写十六进制）、
  CSS 变量解析与 13 对色值达 AA、九类结构问题各造一个反例、片段与整页模式差异、全部 36 个模板 0 问题、
  base 骨架与 `a11y.js` 接线；全量 53 个脚本 / 2843 项，3.8.10 与 3.12.10 双运行时全绿。

"""

ROADMAP_DONE = """## 2.0.18 — 管理台可及性（键盘与读屏）（已发布 2026-12-27）

为什么做：只有鼠标顺——焦点停不住、溢出的表格 Tab 进不去、读屏把输入框统一念成「编辑框」、
表头不带 scope 分不清行列。

已完成：新增跳到主内容链接与 `#main` 地标、`:focus-visible` 描边、`prefers-reduced-motion` 降级；
284 个表头补 `scope="col"`，`app/static/a11y.js` 让溢出表格容器可聚焦可滚动、行内按钮读屏名称带账号；
29 处输入框补 `aria-label`，运行时按标签文字 / placeholder 兜底，重复 id 改名；
成功色 `#07936b` → `#0a8666`（3.89 → 4.55:1）；
新增 `app/a11y.py`（对比度计算 + 从 CSS 变量取色对 + 页面结构审计），全部 36 个模板审计 0 问题。
`tests/test_2018_a11y.py`（60 项）。

"""

ROADMAP_NEW = """
## 2.0.58 — 可及性回归到每个页面

为什么做：2.0.18 只审了模板静态结构，真实渲染后的 DOM（尤其带数据的表格与筛选区）没审过。

- 渲染后审计：用测试客户端把每个页面拉下来，跑同一套 `audit_page()`，要求 0 问题；
- 状态覆盖：空列表、满列表、告警页、错误页各审一次；
- 差异提示：新增页面没接骨架（lang / skip-link / #main）时直接失败；
- 验收：`tests/test_2058_a11y_rendered.py` 覆盖页面清单、三种数据状态与骨架检查。

## 2.0.59 — 键盘全流程走查

为什么做：单键能用不等于全流程能用——弹窗关了焦点回不去、筛选后焦点丢了。

- 焦点回位：关闭弹窗 / 折叠面板后焦点回到触发元素；
- 顺序合理：筛选区 → 表格 → 操作按钮的 Tab 顺序与视觉顺序一致；
- 快捷键清单：把 Ctrl+K、`/`、Esc 等整理成一页说明，页面内可查；
- 验收：`tests/test_2059_keyboard_flow.py` 覆盖焦点回位、Tab 顺序与快捷键清单。

## 2.0.60 — 读屏文案统一

为什么做：现在按钮与状态文案是拼出来的，读屏念出来常常缺主谓。

- 文案表：空状态、加载中、失败、成功四类固定文案集中到一处，页面只引用不手写；
- 状态播报：异步结果统一走 `aria-live`，避免连续三次刷新念三遍；
- 图标替代：纯图标按钮必须有可读名称，缺了构建期就报错；
- 验收：`tests/test_2060_screenreader_copy.py` 覆盖文案集中、播报去重与图标按钮检查。

## 2.0.61 — 高对比模式与字号放大

为什么做：客户机房大屏与老花眼管理员都反馈字太小、对比不够。

- 字号档位：三档（标准 / 大 / 特大），只改根字号，布局用相对单位自适应；
- 高对比：额外一套变量（纯黑底 / 纯白字），对比度全部 ≥ 7:1；
- 持久化：跟随账号保存，登录即生效；
- 验收：`tests/test_2061_contrast_scale.py` 覆盖三档字号、高对比色对全 ≥ 7:1 与偏好持久化。

## 2.0.62 — 可及性说明与自检入口

为什么做：客户做等保 / 无障碍评估时会问「你们符合哪条」，现在只能口头答。

- 说明文档：`docs/ACCESSIBILITY.md` 列 WCAG 2.1 AA 对照项与已知限制；
- 自检入口：「系统设置 → 关于」一键跑模板审计与对比度检查，结果按项显示；
- 版本留痕：每次发版记录审计结论（问题数 / 色对数）；
- 验收：`tests/test_2062_a11y_doc.py` 覆盖文档对照项、页面入口与审计结论写入。

"""

README_ENTRY = """- **管理台可及性**（2.0.18）：跳到主内容链接与 `#main` 地标、`:focus-visible` 焦点描边、`prefers-reduced-motion` 降级；284 个表头补 `scope="col"`，`a11y.js` 让溢出表格可聚焦可滚动、行内按钮读屏名称带账号；29 处输入框补 `aria-label` 并按标签 / placeholder 兜底；成功色提到 4.55:1 过 AA；新增 `app/a11y.py`（对比度计算 + CSS 变量取色 + 页面结构审计），36 个模板审计 0 问题
"""


def _read(name):
    with io.open(os.path.join(BASE, name), encoding="utf-8") as fh:
        return fh.read()


def _write(name, text):
    with io.open(os.path.join(BASE, name), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def update_changelog():
    text = _read("CHANGELOG.md")
    if "## 2.0.18（" in text:
        print("CHANGELOG 已有 2.0.18 段，跳过")
        return
    idx = text.index("## 2.0.17（")
    _write("CHANGELOG.md", text[:idx] + CHANGELOG_ENTRY + text[idx:])
    print("CHANGELOG 已追加 2.0.18 条目")


def update_roadmap():
    text = _read("ROADMAP.md")
    start = text.index("## 2.0.18 — 管理台可及性")
    end = text.index("## 2.0.19 —")
    text = text[:start] + ROADMAP_DONE + text[end:]
    if "## 2.0.58 —" not in text:
        idx = text.index("## 2.1.0（候选方向，未排期）")
        text = text[:idx] + ROADMAP_NEW.strip() + "\n\n" + text[idx:]
    _write("ROADMAP.md", text)
    print("ROADMAP 已标记 2.0.18 完成并补 2.0.58~2.0.62")


def update_readme():
    text = _read("README.md")
    if "**管理台可及性**（2.0.18）" in text:
        print("README 已有 2.0.18 条目，跳过")
        return
    idx = text.index("- **发版自检**（2.0.17）：")
    _write("README.md", text[:idx] + README_ENTRY + text[idx:])
    print("README 已插入 2.0.18 特性条目")


def main():
    update_changelog()
    update_roadmap()
    update_readme()
    return 0


if __name__ == "__main__":
    sys.exit(main())
