# -*- coding: utf-8 -*-
"""2.1.50 回归测试（二）：长稳归档 manifest 与 Release 资产联动核对。

背景（ROADMAP 2.1.50）
----------------------
长稳归档写「测的是哪个 exe（SHA-256 / 版本）」，发版清单 `SHA256SUMS.txt` 写
「这个版本发布的 exe 是哪个 SHA-256」，两处都是人写的、没有任何东西保证指同一个
二进制。`tools/soak_release_check.py` 只做比对：归档自检、实测对象落地、
资产 exe 一致、清单与资产一致、清单与归档一致；退出码 0 / 2（不一致）/ 3（证据不足）。

覆盖点
------
1. `parse_sums`：GNU 风格、BOM、CRLF、`*` 二进制标记、注释、坏行；
2. `load_manifest`：缺文件 / 坏 JSON / 顶层不是对象都给一句人话；
3. 归档自检：文件缺、字节数变、SHA-256 变都能拦住；
4. 实测对象：没有 subject_check、没有 measured_sha256、subject_check 判不通过 → 证据不足；
5. 资产 exe：同一个二进制判 ok、不同判红；版本能读时比版本，读不出来跳过；
6. 清单：exe 行缺失 / 哈希不符 / Setup 版本名不符 → 红；
7. 端到端：全对 → ok（退出码 0），改坏一处 → mismatch（2），缺输入 → insufficient（3）。

运行：python tests/test_2150_archive_release_check.py
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2150-release-"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT))

PASS = 0
FAIL = 0
_FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        _FAILED.append(name)
        print("  [FAIL] %s :: %s" % (name, detail))


from tools import soak_release_check as srl  # noqa: E402

VERSION = "2.1.50"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_archive(root: Path, *, exe_hash: str, version: str = VERSION,
                  subject_ok: bool = True, include_subject: bool = True,
                  poisoned: str = "", extra_subject: dict | None = None) -> Path:
    """造一份结构真实的归档：三件证据 + manifest（字段照 archive_evidence 的写法）。"""
    root.mkdir(parents=True, exist_ok=True)
    files = {
        "soak-state.json": json.dumps({"version": version, "planned_seconds": 259200}, ensure_ascii=False),
        "soak-samples.jsonl": '{"ts": 1}\n{"ts": 2}\n',
        "SOAK-REPORT.md": "# 长稳报告\n判定：通过\n",
    }
    entries = []
    for name, text in files.items():
        raw = text.encode("utf-8")
        entries.append({"name": name, "size": len(raw), "sha256": _sha(raw)})
        if poisoned == name:  # 模拟归档后被改 / 拷贝坏块：磁盘内容变、manifest 记录不变
            raw = raw + b"\n# tampered\n"
        (root / name).write_bytes(raw)
    if poisoned == "missing":
        (root / "SOAK-REPORT.md").unlink()
        entries = [e for e in entries if e["name"] != "SOAK-REPORT.md"]
        entries.append({"name": "SOAK-REPORT.md", "size": 10, "sha256": "0" * 64})
    manifest = {
        "version": version,
        "subject": "exe %s / %s" % (version, exe_hash),
        "subject_check": None,
        "verdict": "通过",
        "exit_code": 0,
        "reason": "",
        "planned_seconds": 259200,
        "actual_seconds": 259200,
        "end_reason": "planned",
        "run_id": "20261230104621-80369070",
        "samples": 2,
        "quota_points": 1,
        "created_at": "2026-12-30 20:00:00",
        "files": entries,
    }
    if include_subject:
        manifest["subject_check"] = {
            "raw": "exe %s" % version,
            "declared_version": version,
            "declared_sha256": exe_hash,
            "declared_exe": r"D:\SFTP\SFTP-Server\dist\WeishiFTP.exe",
            "exe_path": r"D:\SFTP\SFTP-Server\dist\WeishiFTP.exe",
            "exe_source": "参数",
            "runtime_image": "",
            "measured_sha256": exe_hash,
            "measured_size": 19_923_224,
            "measured_version": version,
            "measured": False,
            "ok": subject_ok,
            "problems": [] if subject_ok else ["声明的 SHA-256 与实际运行的 exe 不一致"],
        }
    if extra_subject:
        manifest["subject_check"].update(extra_subject)
    (root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return root


def build_assets(root: Path, exe_bytes: bytes, *, version: str = VERSION,
                 exe_line_hash: str = "", setup_version: str = "",
                 drop_exe_line: bool = False) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "WeishiFTP.exe").write_bytes(exe_bytes)
    exe_hash = _sha(exe_bytes)
    setup = "WeishiFTP-Setup-%s.exe" % (setup_version or version)
    lines = []
    if not drop_exe_line:
        lines.append("%s  WeishiFTP.exe" % (exe_line_hash or exe_hash))
    lines.append("%s  %s" % ("1" * 64, setup))
    lines.append("%s  manual-%s.pdf" % ("2" * 64, version))
    (root / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return root


def case_sums() -> None:
    print("\n[1] parse_sums 解析 GNU 风格清单")
    text = ("\ufeff" + "a" * 64 + "  WeishiFTP.exe\r\n"
            "# 注释行\n"
            "\n"
            + "b" * 64 + " *WeishiFTP-Setup-2.1.50.exe\n"
            "  " + "C" * 64 + "   manual-2.1.50.pdf   \n"
            "这不是哈希  随便写的\n")
    got = srl.parse_sums(text)
    check("解析出三条", len(got["lines"]) == 3, got["lines"])
    check("BOM/CRLF 不影响第一条", got["lines"].get("WeishiFTP.exe") == "a" * 64,
          got["lines"].get("WeishiFTP.exe"))
    check("`*` 二进制标记被剥掉",
          "WeishiFTP-Setup-2.1.50.exe" in got["lines"], list(got["lines"]))
    check("大写哈希统一转小写",
          got["lines"].get("manual-2.1.50.pdf") == "c" * 64, got["lines"].get("manual-2.1.50.pdf"))
    check("坏行进 bad 不抛异常", got["bad"] == ["这不是哈希  随便写的"], got["bad"])
    empty = srl.parse_sums("")
    check("空清单不抛异常", empty["lines"] == {} and empty["bad"] == [], empty)


def case_manifest() -> None:
    print("\n[2] load_manifest 的三种坏情况")
    missing = TMP / "no-manifest"
    missing.mkdir(parents=True, exist_ok=True)
    try:
        srl.load_manifest(missing)
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    check("缺 manifest 报人话", "没有 manifest.json" in raised, raised)

    bad = TMP / "bad-json"
    bad.mkdir(parents=True, exist_ok=True)
    (bad / "manifest.json").write_text("{不是 JSON", encoding="utf-8")
    try:
        srl.load_manifest(bad)
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    check("坏 JSON 报人话", "不是合法 JSON" in raised, raised)

    arr = TMP / "array-manifest"
    arr.mkdir(parents=True, exist_ok=True)
    (arr / "manifest.json").write_text("[1, 2, 3]", encoding="utf-8")
    try:
        srl.load_manifest(arr)
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    check("顶层不是对象时报人话", "顶层不是对象" in raised, raised)


def case_archive_files() -> None:
    print("\n[3] 归档自检拦得住丢文件 / 变字节 / 变哈希")
    exe = b"FAKE-EXE-2.1.50" * 100
    hash_ = _sha(exe)

    good = build_archive(TMP / "arc-good", exe_hash=hash_)
    items = srl.check_archive_files(good, srl.load_manifest(good))
    check("完好归档每件都 ok", all(i["ok"] for i in items), items)
    check("完好归档核到三件", len(items) == 3, len(items))

    short = build_archive(TMP / "arc-missing", exe_hash=hash_, poisoned="missing")
    items = srl.check_archive_files(short, srl.load_manifest(short))
    check("丢了报告文件判红", any(not i["ok"] and "SOAK-REPORT.md" in i["detail"] for i in items), items)

    changed = build_archive(TMP / "arc-changed", exe_hash=hash_, poisoned="soak-samples.jsonl")
    items = srl.check_archive_files(changed, srl.load_manifest(changed))
    check("样本被篡改判红", any(not i["ok"] and "soak-samples" in i["key"] for i in items), items)

    nofiles = TMP / "arc-nofiles"
    nofiles.mkdir(parents=True, exist_ok=True)
    (nofiles / "manifest.json").write_text(json.dumps({"version": VERSION}), encoding="utf-8")
    items = srl.check_archive_files(nofiles, srl.load_manifest(nofiles))
    check("没有 files 段判不通过", items and not items[0]["ok"], items)
    check("没有 files 段算证据不足（hard=False）", items[0]["hard"] is False, items[0])


def case_subject() -> None:
    print("\n[4] 实测对象的三种「证据不足」")
    exe = b"FAKE-EXE" * 50
    hash_ = _sha(exe)

    none_sub = srl.measured_subject(
        {"version": VERSION, "subject_check": None, "files": []})
    check("没有 subject_check 判不落地", none_sub["ok"] is False, none_sub)
    check("理由点明 2.1.44 之前", "2.1.44" in none_sub["why"], none_sub["why"])

    no_hash = srl.measured_subject({"subject_check": {"measured_sha256": "", "ok": True}})
    check("没有实测哈希判不落地", no_hash["ok"] is False, no_hash)
    check("理由点明没有实测 SHA-256", "实测 SHA-256" in no_hash["why"], no_hash["why"])

    not_ok = srl.measured_subject({"subject_check": {"measured_sha256": hash_, "ok": False,
                                                   "problems": ["声明的版本不一致"]}})
    check("subject_check 判不通过时也不落地", not_ok["ok"] is False, not_ok)
    check("把原问题带进理由", "声明的版本不一致" in not_ok["why"], not_ok["why"])

    ok_sub = srl.measured_subject({"subject_check": {"measured_sha256": hash_, "ok": True,
                                                     "measured_version": VERSION}})
    check("落地的实测对象 ok", ok_sub["ok"] is True, ok_sub)
    check("取出实测哈希", ok_sub["sha256"] == hash_, ok_sub["sha256"])
    check("取出实测版本", ok_sub["version"] == VERSION, ok_sub["version"])


def case_exe() -> None:
    print("\n[5] 资产 exe 与归档实测 exe 的比对")
    same = b"FAKE-EXE-SAME" * 60
    sub_same = {"ok": True, "why": "", "sha256": _sha(same), "version": "", "exe": "x"}
    path = TMP / "asset-same.exe"
    path.write_bytes(same)
    items = srl.check_exe(sub_same, path)
    check("同一个二进制判 ok", items[0]["ok"] is True, items)
    check("同二进制说明里带哈希前缀", _sha(same)[:12] in items[0]["detail"], items[0]["detail"])

    other = TMP / "asset-other.exe"
    other.write_bytes(b"FAKE-EXE-OTHER" * 60)
    items = srl.check_exe(sub_same, other)
    check("不同二进制判红", items[0]["ok"] is False, items)
    check("判红算明确矛盾（hard=True）", items[0]["hard"] is True, items[0])

    items = srl.check_exe(sub_same, TMP / "not-exist.exe")
    check("找不到 exe 只是核不到", items[0]["ok"] is False and items[0]["hard"] is False, items[0])

    items = srl.check_exe({"ok": False, "why": "", "sha256": "", "version": "", "exe": ""}, path)
    check("归档没实测哈希时不算矛盾", items[0]["ok"] is False and items[0]["hard"] is False, items[0])

    # 版本比对：拿真解释器当被测文件（它有版本资源），读不到就跳过
    subs = {"ok": True, "why": "", "sha256": srl.sha256(Path(sys.executable)), "version": "9.9.9",
            "exe": sys.executable}
    items = srl.check_exe(subs, Path(sys.executable))
    ver_items = [i for i in items if i["key"] == "asset.exe.version"]
    check("版本项存在", len(ver_items) == 1, items)
    if ver_items and ver_items[0]["ok"]:
        check("版本读不出来时跳过（不算红）", "跳过" in ver_items[0]["detail"], ver_items[0]["detail"])
    else:
        check("版本不一致判红", ver_items and ver_items[0]["hard"] is True, ver_items)


def case_sums_check() -> None:
    print("\n[6] 发版清单三方对齐")
    exe = b"FAKE-EXE-SUMS" * 60
    hash_ = _sha(exe)
    sub = {"ok": True, "why": "", "sha256": hash_, "version": VERSION, "exe": "x"}
    manifest = {"version": VERSION}
    exe_path = TMP / "WeishiFTP.exe"
    exe_path.write_bytes(exe)

    good_sums = srl.parse_sums("%s  WeishiFTP.exe\n%s  WeishiFTP-Setup-%s.exe\n"
                               % (hash_, "1" * 64, VERSION))
    items = srl.check_sums(good_sums, manifest, sub, str(exe_path))
    check("清单全对时每项 ok", all(i["ok"] for i in items), items)
    check("核到 exe / exe.asset / setup 三项", len(items) == 3, len(items))

    wrong = srl.parse_sums("%s  WeishiFTP.exe\n%s  WeishiFTP-Setup-%s.exe\n"
                           % ("f" * 64, "1" * 64, VERSION))
    items = srl.check_sums(wrong, manifest, sub, str(exe_path))
    check("清单哈希与归档不一致判红", any(not i["ok"] and i["key"] == "sums.exe" for i in items), items)

    items = srl.check_sums(srl.parse_sums("%s  WeishiFTP-Setup-2.1.49.exe\n" % ("1" * 64)),
                           manifest, sub, str(exe_path))
    check("缺 exe 行判红", any(not i["ok"] and i["key"] == "sums.exe" for i in items), items)
    check("Setup 版本名不符判红", any(not i["ok"] and i["key"] == "sums.setup" for i in items), items)

    no_setup = srl.parse_sums("%s  WeishiFTP.exe\n" % hash_)
    items = srl.check_sums(no_setup, manifest, sub, str(exe_path))
    check("没有 Setup 行判红", any(not i["ok"] and i["key"] == "sums.setup" for i in items), items)

    bad_line = srl.parse_sums("乱写一行\n%s  WeishiFTP.exe\n%s  WeishiFTP-Setup-%s.exe\n"
                              % (hash_, "1" * 64, VERSION))
    items = srl.check_sums(bad_line, manifest, sub, str(exe_path))
    check("清单里有坏行判红", any(not i["ok"] and i["key"] == "sums.format" for i in items), items)


def case_end_to_end() -> None:
    print("\n[7] 端到端：全对 / 改坏 / 缺输入 三种结论")
    exe = b"FAKE-EXE-E2E" * 80
    hash_ = _sha(exe)
    arc = build_archive(TMP / "e2e-arc", exe_hash=hash_)
    assets = build_assets(TMP / "e2e-assets", exe)
    result = srl.compare(arc, str(assets / "WeishiFTP.exe"), str(assets / "SHA256SUMS.txt"))
    check("全对判 ok", result["level"] == "ok", result["level"])
    check("全对退出码 0", result["exit_code"] == 0, result["exit_code"])
    check("全对文案点明「同一个 exe」", "同一个 exe" in srl.render(result), srl.render(result))

    tampered = build_archive(TMP / "e2e-arc-bad", exe_hash=hash_, poisoned="SOAK-REPORT.md")
    result = srl.compare(tampered, str(assets / "WeishiFTP.exe"), str(assets / "SHA256SUMS.txt"))
    check("归档被改判 mismatch", result["level"] == "mismatch", result["level"])
    check("归档被改退出码 2", result["exit_code"] == 2, result["exit_code"])

    other = build_assets(TMP / "e2e-assets-other", b"ANOTHER-EXE" * 80)
    result = srl.compare(arc, str(other / "WeishiFTP.exe"), str(other / "SHA256SUMS.txt"))
    check("资产是另一个 exe 判 mismatch", result["level"] == "mismatch", result["level"])
    check("说明里点出「不是同一个二进制」",
          any("不是同一个二进制" in i["detail"] for i in result["items"]), result["items"])

    nosub = build_archive(TMP / "e2e-arc-nosub", exe_hash=hash_, include_subject=False)
    result = srl.compare(nosub, str(assets / "WeishiFTP.exe"), str(assets / "SHA256SUMS.txt"))
    check("归档少 subject_check 判 insufficient", result["level"] == "insufficient",
          result["level"])
    check("证据不足退出码 3", result["exit_code"] == 3, result["exit_code"])

    result = srl.compare(arc, "", "")
    check("两个输入都没给判 insufficient", result["level"] == "insufficient", result["level"])
    check("说明里提示跳过比对", any("跳过" in i["detail"] for i in result["items"]), result["items"])

    result = srl.compare(TMP / "not-exist-archive", "", "")
    check("归档目录不存在也不抛异常", result["level"] == "insufficient", result)
    check("目录不存在退出码 3", result["exit_code"] == 3, result["exit_code"])

    result = srl.compare(arc, str(assets / "WeishiFTP.exe"), str(TMP / "no-sums.txt"))
    check("清单文件不存在时按证据不足处理", result["level"] == "insufficient", result["level"])


def case_cli() -> None:
    print("\n[8] CLI 参数与退出码")
    exe = b"FAKE-EXE-CLI" * 80
    hash_ = _sha(exe)
    arc = build_archive(TMP / "cli-arc", exe_hash=hash_)
    assets = build_assets(TMP / "cli-assets", exe)
    code = srl.main(["--archive", str(arc), "--assets", str(assets)])
    check("CLI 全对返回 0", code == 0, code)
    code = srl.main(["--archive", str(arc), "--assets", str(TMP / "cli-none")])
    check("CLI 缺资产返回 3", code == 3, code)
    bad = build_archive(TMP / "cli-arc-bad", exe_hash=hash_, poisoned="soak-state.json")
    code = srl.main(["--archive", str(bad), "--assets", str(assets)])
    check("CLI 归档被改返回 2", code == 2, code)


def case_doc_wired() -> None:
    print("\n[9] 归档工具页脚提示与本文件的接线")
    longrun = (ROOT / "tools" / "longrun.py").read_text(encoding="utf-8")
    check("longrun 归档完提示下一步核对", "soak_release_check" in longrun, "缺少提示")
    roadmap = (ROOT / "ROADMAP.md").read_text(encoding="utf-8")
    check("ROADMAP 里 2.1.50 有正文段落", "## 2.1.50" in roadmap, "缺段落")


def main() -> int:
    case_sums()
    case_manifest()
    case_archive_files()
    case_subject()
    case_exe()
    case_sums_check()
    case_end_to_end()
    case_cli()
    case_doc_wired()
    print("\n==== 2.1.50 (二) 结果：通过 %d 项 / 失败 %d 项 ====" % (PASS, FAIL))
    if _FAILED:
        print("失败项：")
        for name in _FAILED:
            print("  - %s" % name)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
