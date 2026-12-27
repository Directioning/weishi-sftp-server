"""2.0.17 回归测试：发版流程工程化（app/releasekit.py）。

覆盖：APP_VERSION 解析、四处版本一致性（一致 / iss 不一致 / version_info 不一致 / README 徽章过旧）、
文档齐备性（缺文件、CHANGELOG 缺本版本段、ROADMAP 缺本版本段、说明书 HTML/PDF/别名缺失）、
回归汇总解析（正常行、带失败清单、无汇总行、脚本数不足、失败不为 0）、
资产清单（两份产物、缺安装包、体积 0、SHA-256 可复算）、preflight 汇总与报告渲染。

运行：python tests/test_2017_release.py
"""
import io
import os
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from app import releasekit  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def write(path, text):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    with io.open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def write_bytes(path, data):
    folder = os.path.dirname(path)
    if folder and not os.path.isdir(folder):
        os.makedirs(folder)
    with open(path, "wb") as fh:
        fh.write(data)


README_TEMPLATE = (
    "![version](https://img.shields.io/badge/version-@V@-blue)\n"
    "![download](https://img.shields.io/badge/%E4%B8%8B%E8%BD%BD-Windows%20"
    "%E5%AE%89%E8%A3%85%E5%8C%85%20v@V@-green)\n"
    "下载 WeishiFTP-Setup-@V@.exe 安装。\n"
    "[使用说明书](docs/唯识科技SFTP-使用说明书-@V@.pdf)\n"
)

ISS_TEMPLATE = '#define MyAppVersion "%s"\n'
VI_TEMPLATE = "  filevers=(%s),\n"


def make_tree(version="2.0.17", readme_version=None, iss_version=None, vi_version=None):
    root = tempfile.mkdtemp(prefix="sfpt2017-")
    write(os.path.join(root, "app", "config.py"),
          '"""conf"""\nAPP_VERSION = "%s"\n' % version)
    write(os.path.join(root, "installer.iss"), ISS_TEMPLATE % (iss_version or version))
    vi = vi_version or version
    write(os.path.join(root, "version_info.txt"),
          VI_TEMPLATE % ", ".join((vi.split(".") + ["0"] * 4)[:4]))
    write(os.path.join(root, "README.md"),
          README_TEMPLATE.replace("@V@", readme_version or version))
    write(os.path.join(root, "CHANGELOG.md"), "## %s（2026-12-27）\n" % version)
    write(os.path.join(root, "ROADMAP.md"), "## %s — 测试\n" % version)
    write(os.path.join(root, "LICENSE"), "MIT\n")
    write(os.path.join(root, "docs", "COMPATIBILITY.md"), "# 兼容矩阵\n")
    write(os.path.join(root, "docs", "唯识科技SFTP-使用说明书-%s.html" % version), "<html></html>")
    write_bytes(os.path.join(root, "docs", "唯识科技SFTP-使用说明书-%s.pdf" % version), b"%PDF-1.4 x")
    write_bytes(os.path.join(root, "docs", "manual-%s.pdf" % version), b"%PDF-1.4 x")
    return root


def make_dist(version="2.0.17", size=1024, skip_setup=False):
    dist = tempfile.mkdtemp(prefix="sfpt2017dist-")
    write_bytes(os.path.join(dist, "WeishiFTP.exe"), b"E" * size)
    if not skip_setup:
        write_bytes(os.path.join(dist, "WeishiFTP-Setup-%s.exe" % version), b"S" * size)
    return dist


def main():
    # ------------------------------------------------------------------ 1. 版本解析
    root = make_tree()
    ok("解析 APP_VERSION", releasekit.parse_version(root) == "2.0.17",
       releasekit.parse_version(root))
    empty = tempfile.mkdtemp(prefix="sfpt2017e-")
    write(os.path.join(empty, "app", "config.py"), "X = 1\n")
    ok("无 APP_VERSION 返回 None", releasekit.parse_version(empty) is None)
    ok("config.py 不存在返回 None",
       releasekit.parse_version(tempfile.mkdtemp(prefix="sfpt2017n-")) is None)

    # ------------------------------------------------------------------ 2. 版本一致性
    problems, details = releasekit.check_version_consistency(root)
    ok("四处一致时无问题", problems == [], problems)
    ok("一致时记录四处明细", len(details) >= 4, details)

    bad = make_tree(iss_version="2.0.16")
    problems, _ = releasekit.check_version_consistency(bad)
    ok("iss 版本不一致被抓", any("installer.iss" in p for p in problems), problems)

    bad = make_tree(vi_version="2.0.16.0")
    problems, _ = releasekit.check_version_consistency(bad)
    ok("version_info 不一致被抓", any("version_info.txt" in p for p in problems), problems)

    bad = make_tree(readme_version="2.0.16")
    problems, _ = releasekit.check_version_consistency(bad)
    ok("README 徽章过旧被抓", any("README" in p for p in problems), problems)

    bad = make_tree()
    write(os.path.join(bad, "README.md"), "没有版本号\n")
    problems, _ = releasekit.check_version_consistency(bad)
    ok("README 缺版本号被抓", len(problems) >= 4, problems)

    # ------------------------------------------------------------------ 3. 文档齐备性
    problems, details = releasekit.check_docs(root, "2.0.17")
    ok("文档齐全时无问题", problems == [], problems)

    bad = make_tree()
    os.remove(os.path.join(bad, "docs", "COMPATIBILITY.md"))
    problems, _ = releasekit.check_docs(bad, "2.0.17")
    ok("缺 COMPATIBILITY.md 被抓", any("COMPATIBILITY" in p for p in problems), problems)

    bad = make_tree()
    write(os.path.join(bad, "CHANGELOG.md"), "## 2.0.16（2026-12-27）\n")
    problems, _ = releasekit.check_docs(bad, "2.0.17")
    ok("CHANGELOG 缺本版本段被抓", any("CHANGELOG" in p for p in problems), problems)

    bad = make_tree()
    write(os.path.join(bad, "ROADMAP.md"), "## 2.0.16 — 旧\n")
    problems, _ = releasekit.check_docs(bad, "2.0.17")
    ok("ROADMAP 缺本版本段被抓", any("ROADMAP" in p for p in problems), problems)

    bad = make_tree()
    os.remove(os.path.join(bad, "docs", "manual-2.0.17.pdf"))
    problems, _ = releasekit.check_docs(bad, "2.0.17")
    ok("缺 manual 别名 PDF 被抓", any("manual-2.0.17.pdf" in p for p in problems), problems)

    bad = make_tree()
    write_bytes(os.path.join(bad, "docs", "唯识科技SFTP-使用说明书-2.0.17.pdf"), b"")
    problems, _ = releasekit.check_docs(bad, "2.0.17")
    ok("空 PDF 被抓", any("空文件" in p for p in problems), problems)

    # ------------------------------------------------------------------ 4. 回归汇总解析
    text = ("[OK] test_a.py  10 项（脚本汇总）\n"
            "\n脚本 2 个，合计 20 项，失败脚本 0 个\n全部通过\n")
    summary = releasekit.parse_test_summary(text)
    ok("解析汇总行", summary and summary["scripts"] == 2 and summary["total"] == 20,
       summary)
    ok("全绿时 bad 为空", summary and summary["bad"] == [], summary)

    text = ("脚本 3 个，合计 30 项，失败脚本 2 个\n失败脚本：test_a.py, test_b.py\n")
    summary = releasekit.parse_test_summary(text)
    ok("解析失败清单", summary and summary["bad"] == ["test_a.py", "test_b.py"], summary)
    ok("失败数正确", summary and summary["failed"] == 2, summary)

    ok("无汇总行返回 None", releasekit.parse_test_summary("hello") is None)
    ok("空文本返回 None", releasekit.parse_test_summary("") is None)
    ok("取最后一条汇总（多份拼接）",
       releasekit.parse_test_summary("脚本 1 个，合计 5 项，失败脚本 0 个\n"
                                     "脚本 4 个，合计 40 项，失败脚本 0 个")["scripts"] == 4)

    logs = tempfile.mkdtemp(prefix="sfpt2017log-")
    good = os.path.join(logs, "r38.log")
    write(good, "脚本 5 个，合计 50 项，失败脚本 0 个\n")
    write(os.path.join(logs, "r312.log"), "脚本 5 个，合计 50 项，失败脚本 0 个\n")
    problems, details = releasekit.check_test_logs([good, os.path.join(logs, "r312.log")], 5)
    ok("两份日志都绿时通过", problems == [], problems)
    ok("明细含脚本数", any("5 个" in d for d in details), details)

    problems, _ = releasekit.check_test_logs([good], 6)
    ok("脚本数不足被抓", any("5 个脚本" in p for p in problems), problems)

    red = os.path.join(logs, "red.log")
    write(red, "脚本 3 个，合计 30 项，失败脚本 1 个\n失败脚本：test_x.py\n")
    problems, _ = releasekit.check_test_logs([red])
    ok("红日志被抓", any("test_x.py" in p for p in problems), problems)

    problems, _ = releasekit.check_test_logs([os.path.join(logs, "none.log")])
    ok("日志不存在被抓", any("读不到" in p for p in problems), problems)

    problems, _ = releasekit.check_test_logs([])
    ok("没给日志提示", problems == ["没有提供测试日志"], problems)

    # ------------------------------------------------------------------ 5. 资产清单
    dist = make_dist()
    problems, details, rows = releasekit.check_assets(dist, "2.0.17")
    ok("两份产物都在时通过", problems == [], problems)
    ok("返回两行资产", len(rows) == 2, rows)
    ok("体积正确", rows[0]["size"] == 1024, rows)
    import hashlib
    want = hashlib.sha256(b"E" * 1024).hexdigest().upper()
    ok("SHA-256 可复算", rows[0]["sha256"] == want, rows[0]["sha256"])
    ok("明细含体积与哈希", any("1,024 字节" in d for d in details), details)

    dist2 = make_dist(skip_setup=True)
    problems, _, rows2 = releasekit.check_assets(dist2, "2.0.17")
    ok("缺安装包被抓", any("Setup" in p for p in problems), problems)
    ok("缺安装包行 size 为 None", rows2[1]["size"] is None, rows2[1])

    dist3 = make_dist(size=0)
    problems, _, _ = releasekit.check_assets(dist3, "2.0.17")
    ok("体积为 0 被抓", any("体积为 0" in p for p in problems), problems)

    # ------------------------------------------------------------------ 6. preflight 汇总
    dist = make_dist()
    report = releasekit.preflight(root, dist_dir=dist, logs=[good], min_scripts=5)
    ok("preflight 全绿", report["ok"] is True, report.get("problems"))
    ok("preflight 带版本号", report["version"] == "2.0.17", report.get("version"))
    names = [s["name"] for s in report["sections"]]
    ok("四类检查都在", names == ["版本一致性", "文档齐备性", "回归汇总", "资产清单"], names)

    report = releasekit.preflight(root)
    ok("不传日志与 dist 时只跑两类检查", len(report["sections"]) == 2, report["sections"])
    ok("不传日志时仍判定通过", report["ok"] is True, report.get("problems"))

    bad = make_tree(iss_version="2.0.16")
    report = releasekit.preflight(bad, dist_dir=dist, logs=[good])
    ok("任一项失败则整体不通过", report["ok"] is False, report.get("problems"))

    text = releasekit.format_report(report)
    ok("报告含结论行", "结论：" in text, text)
    ok("报告含失败标记", "[FAIL]" in text, text)
    ok("报告含版本号", "2.0.17" in text, text)

    report = releasekit.preflight(root, dist_dir=dist, logs=[good], min_scripts=5)
    text = releasekit.format_report(report)
    ok("全绿报告写通过", "结论：通过" in text, text)

    # ------------------------------------------------------------------ 7. 真实仓库自检
    problems, details = releasekit.check_docs(BASE, releasekit.parse_version(BASE) or "2.0.17")
    ok("真实仓库文档检查无问题", problems == [], problems)
    problems, _ = releasekit.check_version_consistency(BASE)
    ok("真实仓库版本一致", problems == [], problems)

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
