# -*- coding: utf-8 -*-
"""发版自检套件（2.0.17）。

过去发版靠人肉记忆：版本号改没改全、说明书有没有生成、测试日志是不是双运行时都绿、
dist 里的 exe 与安装包对不对得上，每一步都可能漏。这里把四件事各自做成纯函数，
既能被 `tools/release_preflight.py` 一次跑完，也能被测试逐条断言：

1. 版本一致性：`app/config.py`、`installer.iss`、`version_info.txt`、README 四处；
2. 文档齐备性：CHANGELOG / ROADMAP 有本版本段落，README 指向本版本说明书，
   `docs/` 里说明书 HTML + PDF + `manual-<版本>.pdf` 都在；
3. 回归汇总：解析 `run_tests.py` 的汇总行，要求失败脚本为 0，且可选校验多份日志；
4. 资产清单：`dist/` 下的 exe 与安装包存在、体积与 SHA-256 可算。

本模块只读文件，不改任何东西；返回结构化结果，由调用方决定打印还是退出。
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
import re

log = logging.getLogger("releasekit")

VERSION_RE = re.compile(r'APP_VERSION\s*=\s*"([0-9]+(?:\.[0-9]+)*)"')
ISS_RE = re.compile(r'#define\s+MyAppVersion\s+"([0-9]+(?:\.[0-9]+)*)"')
VI_RE = re.compile(r"filevers=\(([0-9, ]+)\)")
README_VERSION_PATTERNS = (
    (r"img\.shields\.io/badge/version-([0-9.]+)-", "README 版本徽章"),
    (r"%E4%B8%8B%E8%BD%BD-Windows%20%E5%AE%89%E8%A3%85%E5%8C%85%20v([0-9.]+)-", "README 下载徽章"),
    (r"WeishiFTP-Setup-([0-9.]+)\.exe", "README 安装步骤文件名"),
    (r"使用说明书-([0-9.]+)\.pdf", "README 说明书链接"),
)
SUMMARY_RE = re.compile(r"脚本\s*(\d+)\s*个，合计\s*(\d+)\s*项，失败脚本\s*(\d+)\s*个")
BAD_LIST_RE = re.compile(r"失败脚本[:：]\s*(.+)")

REQUIRED_DOCS = ("README.md", "CHANGELOG.md", "ROADMAP.md", "LICENSE",
                 os.path.join("docs", "COMPATIBILITY.md"))
MANUAL_HTML = "唯识科技SFTP-使用说明书-%s.html"
MANUAL_PDF = "唯识科技SFTP-使用说明书-%s.pdf"
MANUAL_PDF_ALIAS = "manual-%s.pdf"


def read_text(path):
    try:
        with io.open(path, encoding="utf-8") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        log.debug("读不到或不是 UTF-8：%s（%s）", path, exc)
        return None


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def parse_version(root):
    """从 app/config.py 取 APP_VERSION，取不到返回 None。"""
    text = read_text(os.path.join(root, "app", "config.py"))
    if not text:
        return None
    m = VERSION_RE.search(text)
    return m.group(1) if m else None


def check_version_consistency(root, version=None):
    """四处版本号是否一致。返回 (problems, details)。"""
    problems = []
    details = []
    ver = version or parse_version(root)
    if not ver:
        return ["app/config.py 里找不到 APP_VERSION"], details
    details.append("app/config.py APP_VERSION = %s" % ver)

    iss = read_text(os.path.join(root, "installer.iss"))
    if iss is None:
        problems.append("installer.iss 读不到")
    else:
        m = ISS_RE.search(iss)
        if not m:
            problems.append("installer.iss 缺少 MyAppVersion")
        elif m.group(1) != ver:
            problems.append("installer.iss MyAppVersion=%s，与 config.py 的 %s 不一致"
                            % (m.group(1), ver))
        else:
            details.append("installer.iss MyAppVersion = %s" % m.group(1))

    vi = read_text(os.path.join(root, "version_info.txt"))
    if vi is None:
        problems.append("version_info.txt 读不到")
    else:
        m = VI_RE.search(vi)
        if not m:
            problems.append("version_info.txt 缺少 filevers")
        else:
            nums = [int(x) for x in m.group(1).split(",") if x.strip()]
            want = [int(x) for x in ver.split(".")]
            want = (want + [0, 0, 0, 0])[:4]
            if nums[:4] != want:
                problems.append("version_info.txt filevers=%s，应为 %s"
                                % (".".join(str(n) for n in nums[:4]),
                                   ".".join(str(n) for n in want)))
            else:
                details.append("version_info.txt filevers 一致")

    readme = read_text(os.path.join(root, "README.md"))
    if readme is None:
        problems.append("README.md 读不到")
    else:
        for pattern, label in README_VERSION_PATTERNS:
            found = re.findall(pattern, readme)
            if not found:
                problems.append("%s 未找到版本号" % label)
                continue
            for item in sorted(set(found)):
                if item != ver:
                    problems.append("%s=%s，与 %s 不一致" % (label, item, ver))
                else:
                    details.append("%s = %s" % (label, item))
    return problems, details


def check_docs(root, version):
    """文档齐备性。返回 (problems, details)。"""
    problems = []
    details = []
    for rel in REQUIRED_DOCS:
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            problems.append("缺少文档 %s" % rel)
        else:
            details.append("有 %s" % rel)

    versioned = (
        (os.path.join("CHANGELOG.md"), "## %s（" % version, "CHANGELOG 有 %s 段落"),
        (os.path.join("ROADMAP.md"), "## %s" % version, "ROADMAP 有 %s 段落"),
    )
    for rel, needle, label in versioned:
        text = read_text(os.path.join(root, rel))
        if text is None:
            continue
        if needle not in text:
            problems.append(label % version + " 缺失")
        else:
            details.append(label % version)

    readme = read_text(os.path.join(root, "README.md")) or ""
    if ("使用说明书-%s.pdf" % version) not in readme:
        problems.append("README 未指向 2.0.x 本版本说明书")
    else:
        details.append("README 指向本版本说明书")

    html = os.path.join(root, "docs", MANUAL_HTML % version)
    pdf = os.path.join(root, "docs", MANUAL_PDF % version)
    alias = os.path.join(root, "docs", MANUAL_PDF_ALIAS % version)
    for path in (html, pdf, alias):
        if not os.path.isfile(path):
            problems.append("缺少 %s" % os.path.basename(path))
        elif os.path.getsize(path) <= 0:
            problems.append("%s 是空文件" % os.path.basename(path))
        else:
            details.append("有 %s（%d 字节）" % (os.path.basename(path), os.path.getsize(path)))
    return problems, details


def parse_test_summary(text):
    """解析 run_tests.py 汇总输出。返回 dict 或 None。"""
    if not text:
        return None
    found = SUMMARY_RE.findall(text)
    if not found:
        return None
    scripts, total, failed = found[-1]
    bad = []
    m = BAD_LIST_RE.search(text)
    if m:
        bad = [x.strip() for x in m.group(1).split(",") if x.strip()]
    return {"scripts": int(scripts), "total": int(total),
            "failed": int(failed), "bad": bad}


def check_test_logs(paths, min_scripts=1, require_zero=True):
    """逐份日志解析汇总行。返回 (problems, details)。"""
    problems = []
    details = []
    if not paths:
        return ["没有提供测试日志"], details
    for path in paths:
        text = read_text(path)
        name = os.path.basename(path)
        if text is None:
            problems.append("%s 读不到" % name)
            continue
        summary = parse_test_summary(text)
        if summary is None:
            problems.append("%s 找不到汇总行" % name)
            continue
        details.append("%s：脚本 %d 个 / %d 项 / 失败 %d 个"
                       % (name, summary["scripts"], summary["total"], summary["failed"]))
        if summary["scripts"] < min_scripts:
            problems.append("%s 只跑了 %d 个脚本（要求 ≥ %d）"
                            % (name, summary["scripts"], min_scripts))
        if require_zero and (summary["failed"] or summary["bad"]):
            problems.append("%s 有失败脚本：%s"
                            % (name, ", ".join(summary["bad"]) or summary["failed"]))
    return problems, details


def asset_rows(dist_dir, version):
    """列出 dist 里的 exe 与安装包及体积、SHA-256。缺失项 size 为 None。"""
    rows = []
    for name in ("WeishiFTP.exe", "WeishiFTP-Setup-%s.exe" % version):
        path = os.path.join(dist_dir, name)
        if not os.path.isfile(path):
            rows.append({"name": name, "size": None, "sha256": None})
            continue
        rows.append({"name": name, "size": os.path.getsize(path),
                     "sha256": sha256_file(path)})
    return rows


def check_assets(dist_dir, version):
    """资产清单：两份产物都要在、体积非空。返回 (problems, details, rows)。"""
    problems = []
    details = []
    rows = asset_rows(dist_dir, version)
    for row in rows:
        if row["size"] is None:
            problems.append("dist 里缺 %s" % row["name"])
            continue
        if row["size"] <= 0:
            problems.append("%s 体积为 0" % row["name"])
            continue
        details.append("%s：%s 字节，%s"
                       % (row["name"], format(row["size"], ","), row["sha256"]))
    return problems, details, rows


def preflight(root, dist_dir=None, logs=None, min_scripts=1):
    """四类检查一次跑完。返回 {'version','ok','problems','sections'}。"""
    version = parse_version(root)
    sections = []
    problems = []
    if version:
        p, d = check_version_consistency(root, version)
        sections.append({"name": "版本一致性", "problems": p, "details": d})
        problems.extend(p)
        p, d = check_docs(root, version)
        sections.append({"name": "文档齐备性", "problems": p, "details": d})
        problems.extend(p)
    else:
        problems.append("app/config.py 里找不到 APP_VERSION")

    if logs:
        p, d = check_test_logs(logs, min_scripts=min_scripts)
        sections.append({"name": "回归汇总", "problems": p, "details": d})
        problems.extend(p)

    if dist_dir and version:
        p, d, rows = check_assets(dist_dir, version)
        sections.append({"name": "资产清单", "problems": p, "details": d, "rows": rows})
        problems.extend(p)

    return {"version": version, "ok": not problems, "problems": problems,
            "sections": sections}


def format_report(report):
    """把 preflight 结果渲染成可直接贴进发版记录的文本。"""
    lines = ["== 发版自检 %s ==" % (report.get("version") or "未知版本")]
    for sec in report.get("sections", []):
        state = "ok" if not sec["problems"] else "FAIL"
        lines.append("[%s] %s" % (state, sec["name"]))
        for item in sec["details"]:
            lines.append("  - %s" % item)
        for item in sec["problems"]:
            lines.append("  ! %s" % item)
    lines.append("结论：%s" % ("通过" if report.get("ok") else "不通过"))
    return "\n".join(lines)
