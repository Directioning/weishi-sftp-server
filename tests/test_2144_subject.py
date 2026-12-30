# -*- coding: utf-8 -*-
"""2.1.44 长稳实测对象交叉核对：`--subject` 声明 vs 实际跑的 exe。

为什么单测：`--subject` 以前是一句自由文本，谁都能写「exe 2.1.28 / <sha256>」，
实际跑的可能还是上一版那个 exe——报告看着有对象，实际没法核。
本版把「声明」与「实测」放在一起对：对不上就判证据不足，不拿旧 exe 交新版本证据；
老证据（2.1.44 之前没有这一项）照旧放行，不追溯判红。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

TMP = Path(tempfile.mkdtemp(prefix="wftp2144_"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
FAILS: list[str] = []
COUNT = 0

PLAN = 72 * 3600.0
META = {"planned_seconds": PLAN, "sample_seconds": 60.0, "quota_seconds": 6 * 3600.0,
        "load_threads": 4, "run_id": "run-1", "hours": 72, "version": "2.1.44"}
DONE = {"done": True, "run_id": "run-1", "end_reason": "deadline",
        "planned_seconds": PLAN, "actual_seconds": PLAN}


def ok(name: str, cond: bool, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if not cond:
        FAILS.append("%s %s" % (name, detail))


def load_longrun():
    spec = importlib.util.spec_from_file_location("wftp_longrun_2144",
                                                  str(BASE / "tools" / "longrun.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rows(minutes):
    return [{"at": "2026-12-30 00:00:00", "elapsed_min": m, "run_id": "run-1",
             "rss_mb": 120.0, "threads": 18.0, "restarts": 0.0, "run_count": 1.0,
             "sessions": 4, "ok": 100 + m, "fail": 0} for m in minutes]


def quotas(count=12):
    return [{"at": "t", "drift_pct": 0.1, "drift": 1024, "elapsed_min": i * 360.0}
            for i in range(1, count + 1)]


def make_fake_exe(name: str, payload: bytes) -> Path:
    path = TMP / name
    path.write_bytes(payload)
    return path


def make_dir(name: str, samples, quota_rows, check=None, raw_check=None) -> Path:
    p = TMP / name
    p.mkdir(parents=True, exist_ok=True)
    (p / "soak-samples.jsonl").write_text(
        "\n".join(json.dumps(s) for s in samples) + "\n", encoding="utf-8")
    state = {"meta": META, "quotas": quota_rows, "scans": {"first": 1.0, "last": 1.1},
             "completion": DONE, "log": {"baseline": 0, "end": 10 * 1024 * 1024,
                                         "growth": 10 * 1024 * 1024},
             "workers": [1, 1, 1, 1], "run_id": "run-1",
             "subject": "WeishiFTP.exe 2.1.44 / 源码运行时"}
    if check is not None:
        state["subject_check"] = check
    if raw_check is not None:
        state["subject_check"] = raw_check
    (p / "soak-state.json").write_text(json.dumps(state), encoding="utf-8")
    return p


def main() -> int:
    lr = load_longrun()
    fake = make_fake_exe("WeishiFTP-2.1.44.exe", b"fake-exe-body-2144")
    fake_hash = hashlib.sha256(fake.read_bytes()).hexdigest()

    # T01 parse_subject：版本 / SHA-256 / exe 路径都能抽出来
    parsed = lr.parse_subject("exe 2.1.44 / %s 路径 D:\\Program Files\\WeishiFTP\\WeishiFTP.exe"
                              % fake_hash)
    ok("T01 抽出版本", parsed["version"] == "2.1.44", parsed["version"])
    ok("T01 抽出 SHA-256", parsed["sha256"] == fake_hash, parsed["sha256"])
    ok("T01 抽出 exe 路径（含空格全等，2.1.45 起不再只判后缀）",
       parsed["exe"] == "D:\\Program Files\\WeishiFTP\\WeishiFTP.exe", parsed["exe"])
    empty = lr.parse_subject("打包版")
    ok("T01 抽不到就给空串（不猜）",
       empty["version"] == "" and empty["sha256"] == "" and empty["exe"] == "", str(empty))

    # T02 file_sha256 与 hashlib 一致
    ok("T02 文件 SHA-256 算法一致", lr.file_sha256(fake) == fake_hash)

    # T03 声明 SHA-256 与实际一致 → 通过
    good = lr.subject_check("exe 2.1.44 / %s" % fake_hash, exe_path=str(fake))
    ok("T03 声明与实测一致判定通过", good["ok"] is True, str(good.get("problems")))
    ok("T03 记下实测 SHA-256", good["measured_sha256"] == fake_hash)
    ok("T03 标注来源", good["exe_source"] == "参数", good["exe_source"])

    # T04 声明 SHA-256 与实际不一致 → 不通过（核心：旧 exe 交新版本证据）
    bad = lr.subject_check("exe 2.1.44 / %s" % ("0" * 64), exe_path=str(fake))
    ok("T04 哈希不一致判不通过", bad["ok"] is False)
    ok("T04 原因写得清", any("不一致" in p for p in bad["problems"]), str(bad["problems"]))

    # T05 声明了 exe 路径但文件不存在 → 不通过（声明不实）
    ghost = lr.subject_check("exe 2.1.44 / D:\\不存在\\WeishiFTP.exe", exe_path=str(fake))
    ok("T05 声明路径不存在判不通过", ghost["ok"] is False)
    ok("T05 原因点名路径", any("不存在" in p for p in ghost["problems"]), str(ghost["problems"]))

    # T06 没写 SHA-256，但能摸到 exe → 实测补录，不算错
    fill = lr.subject_check("exe 2.1.44", exe_path=str(fake))
    ok("T06 未声明哈希仍判通过", fill["ok"] is True, str(fill.get("problems")))
    ok("T06 实测值补进证据", fill["measured_sha256"] == fake_hash and fill["measured"] is True)
    ok("T06 补录有标识", "实测补录" in lr.subject_text(fill), lr.subject_text(fill))

    # T07 声明了 SHA-256 却一个 exe 都摸不到 → 无法核对，按不通过
    lonely = lr.subject_check("exe 2.1.44 / %s" % fake_hash)
    ok("T07 摸不到 exe 判不通过", lonely["ok"] is False)
    ok("T07 原因写「无法核对」", any("无法核对" in p for p in lonely["problems"]))

    # T08 声明版本与 exe 版本：普通文件读不到版本资源 → 不臆判不符
    ok("T08 读不到 exe 版本时不判错", fill["measured_version"] == "" and fill["ok"] is True)

    # T09 subject_text 对空值 / 老证据给「未记录」，不抛异常
    ok("T09 空核对渲染不抛异常", "未记录" in lr.subject_text(None))
    ok("T09 坏类型渲染不抛异常", "未记录" in lr.subject_text("写成字符串了"))

    # T10 老证据（没有 subject_check）照旧放行：完整证据仍判通过
    full = rows([float(m) for m in range(0, 4321)])
    old_dir = make_dir("old", full, quotas())
    data = lr._load_evidence(old_dir)
    ok("T10 老证据判定仍是「通过」", data["result"]["verdict"] == "通过",
       data["result"]["verdict"])
    item = next(c for c in data["result"]["evidence"] if c["key"] == "subject_verifiable")
    ok("T10 老证据该项记为「未记录」并放行", item["ok"] is True and "未记录" in item["actual"],
       item["actual"])

    # T11 新证据核对得上 → 仍判通过
    new_dir = make_dir("new", full, quotas(), check=good)
    data2 = lr._load_evidence(new_dir)
    ok("T11 核对得上仍判「通过」", data2["result"]["verdict"] == "通过", data2["result"]["verdict"])
    item2 = next(c for c in data2["result"]["evidence"] if c["key"] == "subject_verifiable")
    ok("T11 该项 actual 带 exe 与哈希", "SHA-256" in item2["actual"], item2["actual"])

    # T12 新证据核对不上 → 证据不足，退出码 2（跑满也不给「通过」）
    bad_dir = make_dir("bad", full, quotas(), check=bad)
    data3 = lr._load_evidence(bad_dir)
    ok("T12 核对不上判「证据不足」", data3["result"]["verdict"] == "证据不足",
       data3["result"]["verdict"])
    ok("T12 退出码 2", lr.verdict_exit_code(data3["result"]["verdict"]) == 2)
    ok("T12 原因点到实测对象", "实测对象可核验" in (data3["result"]["reason"] or ""),
       data3["result"]["reason"] or "")

    # T13 归档 manifest 带 subject_check，且判定与重算一致
    dest = TMP / "out-2144"
    code = lr.archive_evidence(new_dir, dest)
    mf = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    ok("T13 归档退出码 0", code == 0, str(code))
    ok("T13 manifest 带 subject_check", isinstance(mf.get("subject_check"), dict))
    ok("T13 manifest 写清 exe 与哈希",
       mf["subject_check"]["measured_sha256"] == fake_hash
       and fake.name in mf["subject_check"]["exe_path"], str(mf["subject_check"]))
    ok("T13 报告里也写明对象核对",
       "对象核对" in (dest / "SOAK-REPORT.md").read_text(encoding="utf-8"))

    # T14 归档核对不上的证据：照样出归档，但判定证据不足、退出码 2
    dest_bad = TMP / "out-2144-bad"
    code = lr.archive_evidence(bad_dir, dest_bad)
    mf_bad = json.loads((dest_bad / "manifest.json").read_text(encoding="utf-8"))
    ok("T14 不通过证据退出码 2", code == 2, str(code))
    ok("T14 manifest 判定证据不足", mf_bad["verdict"] == "证据不足", mf_bad["verdict"])

    # T15 subject_check 写成字符串 = 坏证据（人话报错，不 AttributeError）
    bad_type = make_dir("badtype", full, quotas(), raw_check="写成字符串了")
    try:
        lr._load_evidence(bad_type)
        ok("T15 坏类型应抛 ValueError", False)
    except ValueError as exc:
        ok("T15 坏类型抛 ValueError 且写字段名", "subject_check" in str(exc), str(exc))

    # T16 起跑开关：默认必须拒绝起跑，允许起跑的开关要显式给且会标红
    src = (BASE / "tools" / "longrun.py").read_text(encoding="utf-8")
    ok("T16 有 --allow-subject-mismatch 开关",
       'add_argument("--allow-subject-mismatch", action="store_true"' in src)
    ok("T16 默认拒绝起跑（不带开关时 return 2）",
       'if not getattr(args, "allow_subject_mismatch", False):' in src)
    ok("T16 默认值确实是关",
       'getattr(args, "allow_subject_mismatch", False)' in src
       and '--allow-subject-mismatch' in src)

    print("== 2.1.44 实测对象核对自测：通过 %d 项，失败 %d 项 ==" % (COUNT - len(FAILS), len(FAILS)))
    for item in FAILS:
        print("  [FAIL] %s" % item)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
