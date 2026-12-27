# -*- coding: utf-8 -*-
"""管理台可及性审计（2.0.18）。

键盘与读屏用户能不能用，不能靠感觉，得能逐条数出来。这里放三块纯函数：

1. 颜色对比度：`contrast_ratio()` 按 WCAG 相对亮度公式算，`check_pairs()` 拿设计里的
   「文字色 / 背景色」对子逐对判 AA（正文 4.5:1，大字与图形 3:1）；
2. 页面结构：`audit_page()` 检查 lang、跳到主内容的链接、`#main` 地标、图片 alt、
   表单控件是否有可访问名称、按钮有无文字、表格表头 scope、重复 id；
3. 模板体检：`audit_templates()` 把整个模板目录过一遍，返回按文件聚合的问题。

审计只读，不改任何模板；发现问题由调用方决定修哪一端。
"""
from __future__ import annotations

import io
import os
import re

HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
TAG_INPUT_RE = re.compile(r"<input\b([^>]*)>", re.I)
TAG_SELECT_RE = re.compile(r"<select\b([^>]*)>", re.I)
TAG_TEXTAREA_RE = re.compile(r"<textarea\b([^>]*)>", re.I)
TAG_IMG_RE = re.compile(r"<img\b([^>]*)>", re.I)
TAG_BUTTON_RE = re.compile(r"<button\b([^>]*)>(.*?)</button>", re.I | re.S)
TAG_LABEL_RE = re.compile(r"<label\b([^>]*)>(.*?)</label>", re.I | re.S)
TAG_TH_RE = re.compile(r"<th\b([^>]*)>", re.I)
TAG_ID_RE = re.compile(r'\bid="([^"]+)"')
ATTR_RE = re.compile(r'([a-zA-Z_:-]+)\s*=\s*"([^"]*)"')

# AA 门槛：正文 4.5，大字 / 图形 3.0
AA_TEXT = 4.5
AA_LARGE = 3.0

# 浅色主题里真正生效的一对（style.css 第二套变量，行 305 起）与深色主题关键对
CONTRAST_PAIRS = (
    ("正文 / 面板", "#111827", "#ffffff", AA_TEXT),
    ("次要文字 / 面板", "#667085", "#ffffff", AA_TEXT),
    ("次要文字 / 页面底色", "#667085", "#f5f7fb", AA_TEXT),
    ("表格正文 / 面板", "#344054", "#ffffff", AA_TEXT),
    ("品牌色文字 / 面板", "#4353e8", "#ffffff", AA_TEXT),
    ("危险色文字 / 面板", "#d92d20", "#ffffff", AA_TEXT),
    ("成功色文字 / 面板", "#0a8666", "#ffffff", AA_TEXT),
    ("提醒色文字 / 面板", "#b25e09", "#ffffff", AA_TEXT),
    ("链接蓝 / 面板", "#175cd3", "#ffffff", AA_TEXT),
    ("白字 / 品牌按钮", "#ffffff", "#4353e8", AA_TEXT),
    ("深色正文 / 深色面板", "#e6ebf5", "#161d2d", AA_TEXT),
    ("深色次要文字 / 深色面板", "#93a0b8", "#161d2d", AA_TEXT),
)

TOKEN_RE = re.compile(r"--([a-z0-9-]+)\s*:\s*(#[0-9a-fA-F]{3,6})")

# 每项：(名称, 前景 token 或 #hex, 背景 token 或 #hex, 门槛)
LIGHT_SPECS = (
    ("正文 / 面板", "text", "panel", AA_TEXT),
    ("次要文字 / 面板", "muted", "panel", AA_TEXT),
    ("次要文字 / 页面底色", "muted", "bg", AA_TEXT),
    ("品牌色文字 / 面板", "brand", "panel", AA_TEXT),
    ("危险色文字 / 面板", "red", "panel", AA_TEXT),
    ("成功色文字 / 面板", "green", "panel", AA_TEXT),
    ("提醒色文字 / 面板", "amber", "panel", AA_TEXT),
    ("链接蓝 / 面板", "blue", "panel", AA_TEXT),
    ("白字 / 品牌按钮", "#ffffff", "brand", AA_TEXT),
)
DARK_SPECS = (
    ("深色正文 / 深色面板", "text", "panel", AA_TEXT),
    ("深色次要文字 / 深色面板", "muted", "panel", AA_TEXT),
    ("深色品牌字 / 深色面板", "brand", "panel", AA_LARGE),
    ("深色链接 / 深色面板", "blue", "panel", AA_LARGE),
)


def parse_palette(css_text, marker):
    """从 CSS 里取出以 marker 开头的那一段变量表。找不到返回空字典。"""
    idx = css_text.find(marker)
    if idx < 0:
        return {}
    end = css_text.find("}", idx)
    block = css_text[idx:end if end > 0 else len(css_text)]
    palette = {}
    for m in TOKEN_RE.finditer(block):
        palette[m.group(1)] = m.group(2)
    return palette


def pairs_from_css(css_text, light_marker="--bg:#f5f7fb", dark_marker="--bg:#0f1523"):
    """按真实 CSS 变量拼出要检查的颜色对，避免「审计用的色值」和「页面用的色值」两张皮。"""
    light = parse_palette(css_text, light_marker)
    dark = parse_palette(css_text, dark_marker)
    pairs = []
    for scope, palette, specs in (("light", light, LIGHT_SPECS),
                                  ("dark", dark, DARK_SPECS)):
        for name, fg, bg, need in specs:
            fg_value = fg if fg.startswith("#") else palette.get(fg)
            bg_value = bg if bg.startswith("#") else palette.get(bg)
            if not fg_value or not bg_value:
                pairs.append((name + "（%s 变量缺失）" % scope, "#000000", "#000000", 99.0))
                continue
            pairs.append((name, fg_value, bg_value, need))
    return pairs


def parse_hex(value):
    """把 #abc / #aabbcc 解析成 (r, g, b)。格式不对返回 None。"""
    if not value or not HEX_RE.match(value.strip()):
        return None
    text = value.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))


def relative_luminance(rgb):
    """WCAG 相对亮度。"""
    chans = []
    for part in rgb:
        c = part / 255.0
        chans.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
    r, g, b = chans
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(fg, bg):
    """两色的对比度（1~21）。任一侧解析失败返回 None。"""
    a = parse_hex(fg)
    b = parse_hex(bg)
    if not a or not b:
        return None
    la = relative_luminance(a)
    lb = relative_luminance(b)
    hi, lo = (la, lb) if la >= lb else (lb, la)
    return (hi + 0.05) / (lo + 0.05)


def check_pairs(pairs=None, minimum=None):
    """逐对判 AA。返回 (problems, rows)，rows 每行含名称、比值、门槛、是否通过。"""
    pairs = pairs or CONTRAST_PAIRS
    rows = []
    problems = []
    for name, fg, bg, need in pairs:
        ratio = contrast_ratio(fg, bg)
        limit = minimum if minimum is not None else need
        if ratio is None:
            problems.append("%s：颜色解析失败（%s / %s）" % (name, fg, bg))
            rows.append({"name": name, "fg": fg, "bg": bg, "ratio": None,
                         "need": limit, "ok": False})
            continue
        passed = ratio >= limit
        rows.append({"name": name, "fg": fg, "bg": bg, "ratio": ratio,
                     "need": limit, "ok": passed})
        if not passed:
            problems.append("%s：%.2f:1 低于 %.1f:1" % (name, ratio, limit))
    return problems, rows


def _attrs(text):
    return {k.lower(): v for k, v in ATTR_RE.findall(text or "")}


def _accessible_name(attrs):
    for key in ("aria-label", "aria-labelledby"):
        if attrs.get(key):
            return attrs[key]
    return ""


def _label_spans(html):
    """返回 [(for_id, start, end)]，用于判断控件是否被 label 包住。"""
    spans = []
    for m in TAG_LABEL_RE.finditer(html):
        attrs = _attrs(m.group(1))
        spans.append((attrs.get("for", ""), m.start(), m.end()))
    return spans


def _inside_label(pos, spans):
    return any(start <= pos < end for _fid, start, end in spans)


def audit_page(html, name="page", full_page=None):
    """审计一段页面 HTML。返回问题列表（字符串）。

    `full_page=None` 时自动判断：含 `<html` 才算整页，否则按片段处理，
    跳过 lang / 跳转链接 / #main 三项（片段由 base.html 提供这些骨架）。
    """
    problems = []
    if full_page is None:
        full_page = bool(re.search(r"<html\b", html, re.I))

    if full_page:
        if not re.search(r"<html\b[^>]*\blang=", html, re.I):
            problems.append("缺少 <html lang>")

        if 'class="skip-link"' not in html and "class='skip-link'" not in html:
            problems.append("缺少跳到主内容的链接（class=skip-link）")
        elif 'href="#main"' not in html:
            problems.append("跳转链接未指向 #main")

        if not re.search(r'<main\b[^>]*\bid="main"', html, re.I):
            problems.append("主内容区缺少 id=main")

    spans = _label_spans(html)
    label_for = set(fid for fid, _s, _e in spans if fid)

    for m in TAG_INPUT_RE.finditer(html):
        attrs = _attrs(m.group(1))
        if (attrs.get("type") or "").lower() == "hidden":
            continue
        if _accessible_name(attrs):
            continue
        ident = attrs.get("id", "")
        if ident and ident in label_for:
            continue
        if _inside_label(m.start(), spans):
            continue
        problems.append("输入框缺少可访问名称：%s" % (m.group(0)[:80]))

    for regex, label in ((TAG_SELECT_RE, "下拉框"), (TAG_TEXTAREA_RE, "多行输入")):
        for m in regex.finditer(html):
            attrs = _attrs(m.group(1))
            if _accessible_name(attrs):
                continue
            ident = attrs.get("id", "")
            if ident and ident in label_for:
                continue
            if _inside_label(m.start(), spans):
                continue
            problems.append("%s缺少可访问名称：%s" % (label, m.group(0)[:80]))

    for m in TAG_IMG_RE.finditer(html):
        attrs = _attrs(m.group(1))
        if "alt" not in attrs:
            problems.append("图片缺少 alt：%s" % m.group(0)[:80])

    for m in TAG_BUTTON_RE.finditer(html):
        attrs = _attrs(m.group(1))
        if _accessible_name(attrs):
            continue
        inner = re.sub(r"<[^>]+>", "", m.group(2))
        inner = re.sub(r"\{\{.*?\}\}", "x", inner, flags=re.S)
        inner = re.sub(r"\{%.*?%\}", "", inner, flags=re.S).strip()
        if not inner:
            problems.append("按钮没有文字也没有 aria-label：%s" % m.group(0)[:60])

    heads = TAG_TH_RE.findall(html)
    if heads:
        missing = [h for h in heads if "scope=" not in h]
        if missing:
            problems.append("%d 个表头缺少 scope" % len(missing))

    seen = {}
    for ident in TAG_ID_RE.findall(html):
        seen[ident] = seen.get(ident, 0) + 1
    for ident, count in sorted(seen.items()):
        if count > 1:
            problems.append("id 重复：%s（%d 次）" % (ident, count))

    return ["%s：%s" % (name, p) for p in problems]


def audit_templates(folder):
    """把模板目录里所有 .html 过一遍。返回 (problems, files_checked)。"""
    problems = []
    files = []
    if not os.path.isdir(folder):
        return ["模板目录不存在：%s" % folder], 0
    for entry in sorted(os.listdir(folder)):
        if not entry.endswith(".html"):
            continue
        path = os.path.join(folder, entry)
        files.append(entry)
        try:
            with io.open(path, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError) as exc:
            problems.append("%s：读不到（%s）" % (entry, exc))
            continue
        problems.extend(audit_page(text, entry))
    return problems, len(files)


def format_report(rows, problems):
    """把对比度行渲染成可贴进发版记录的文本。"""
    lines = ["对比度检查（AA：正文 4.5:1）"]
    for row in rows:
        ratio = "解析失败" if row["ratio"] is None else "%.2f:1" % row["ratio"]
        lines.append("  [%s] %-18s %s 需 %.1f" % (
            "ok" if row["ok"] else "FAIL", row["name"], ratio, row["need"]))
    if problems:
        lines.append("问题 %d 条" % len(problems))
    return "\n".join(lines)
