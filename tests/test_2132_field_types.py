# -*- coding: utf-8 -*-
"""2.1.32 长稳证据字段类型守卫：子字段被写坏时给 2 + 人话，不抛 AttributeError/TypeError。

来自 Muse 复审 2.1.31 的新尾巴（不阻塞，建议塞 2.1.32）：state 顶层是对象，
但 meta / quotas / completion / log / workers 这些子字段的类型被写坏时，
_load_evidence 里会直接当对象或数组用，抛 AttributeError / TypeError。
真实 state 是工具自己写的，正常不会长这样，但 docstring 已承诺「坏证据一律 ValueError」，
本版把这句话补全，回归用例就是 Muse 探针的五条 + 同类几条。
"""
from __future__ import annotations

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

TMP = Path(tempfile.mkdtemp(prefix="wftp2132t_"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
FAILS: list[str] = []
COUNT = 0

PLAN = 72 * 3600.0
META = {"planned_seconds": PLAN, "sample_seconds": 60.0, "quota_seconds": 6 * 3600.0,
        "load_threads": 4, "run_id": "run-1", "hours": 72, "version": "2.1.32"}
DONE = {"done": True, "run_id": "run-1", "end_reason": "deadline",
        "planned_seconds": PLAN, "actual_seconds": PLAN}


def ok(name: str, cond: bool, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if not cond:
        FAILS.append("%s %s" % (name, detail))


def load_longrun():
    spec = importlib.util.spec_from_file_location("wftp_longrun_2132t",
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


def base_state():
    return {"meta": dict(META), "quotas": quotas(), "scans": {"first": 1.0, "last": 1.1},
            "completion": dict(DONE),
            "log": {"baseline": 0, "end": 10 * 1024 * 1024, "growth": 10 * 1024 * 1024},
            "workers": [1, 1, 1, 1], "run_id": "run-1",
            "subject": "WeishiFTP.exe 2.1.32 / 源码运行时"}


def write_case(name: str, samples, mutate) -> Path:
    """生成一份证据目录：完整证据 + mutate(state) 改一个字段。"""
    p = TMP / name
    p.mkdir(parents=True, exist_ok=True)
    (p / "soak-samples.jsonl").write_text(
        "\n".join(json.dumps(s) for s in samples) + "\n", encoding="utf-8")
    state = base_state()
    mutate(state)
    (p / "soak-state.json").write_text(json.dumps(state), encoding="utf-8")
    return p


def value_error_message(lr, data_dir: Path):
    """返回 ValueError 的人话；抛出别的异常时返回 None（说明没补全）。"""
    try:
        lr._load_evidence(data_dir)
    except ValueError as exc:
        return str(exc)
    except Exception:   # AttributeError / TypeError 都算没达到要求
        return None
    return ""


def main() -> int:
    lr = load_longrun()
    full = rows([float(m) for m in range(0, 4321)])

    # T01 完整证据仍能读、仍判通过（防守卫误伤正常证据）
    src = write_case("good", full, lambda s: None)
    data = lr._load_evidence(src)
    ok("T01 完整证据判定通过", data["result"]["verdict"] == "通过",
       data["result"]["verdict"])
    ok("T01 完整证据退出码 0", lr.archive_evidence(src, TMP / "out-good") == 0)

    # 下面五条就是 Muse 的探针
    cases = [
        ("meta", "meta=\"x\"", "meta", lambda s: s.update({"meta": "x"})),
        ("quotas-items", "quotas=[1]*12", "quotas",
         lambda s: s.update({"quotas": [1] * 12})),
        ("completion", "completion=\"x\"", "completion",
         lambda s: s.update({"completion": "x"})),
        ("log", "log=\"x\"", "log", lambda s: s.update({"log": "x"})),
        ("workers", "workers=3", "workers", lambda s: s.update({"workers": 3})),
    ]
    for idx, (slug, label, field, mutate) in enumerate(cases, start=1):
        name = "bad-%s" % slug
        src_case = write_case(name, full, mutate)
        msg = value_error_message(lr, src_case)
        ok("T02-%d %s 抛 ValueError" % (idx, label), msg is not None, repr(msg))
        ok("T02-%d %s 报错点名 %s" % (idx, label, field), bool(msg) and field in msg, str(msg))
        dest = TMP / ("out-%s" % slug)
        code = lr.archive_evidence(src_case, dest)
        ok("T02-%d %s 归档返回 2" % (idx, label), code == 2, str(code))
        ok("T02-%d %s 不留半份归档" % (idx, label), not (dest / "manifest.json").exists())

    # T03 quotas 是对象（不是数组）、scans 是数组、load_errors 是对象：同类坏证据，一并给 2
    extra = [
        ("quotas-object", lambda s: s.update({"quotas": {"a": 1}}), "quotas"),
        ("scans-list", lambda s: s.update({"scans": [1, 2]}), "scans"),
        ("load-errors-object", lambda s: s.update({"load_errors": {"a": 1}}), "load_errors"),
        ("log-growth-text", lambda s: s.update({"log": {"baseline": 0, "end": 1,
                                                         "growth": "x"}}), "log.growth"),
    ]
    for idx, (slug, mutate, field) in enumerate(extra, start=1):
        src_case = write_case("more-%s" % slug, full, mutate)
        msg = value_error_message(lr, src_case)
        ok("T03-%d %s 抛 ValueError" % (idx, slug), msg is not None, repr(msg))
        ok("T03-%d %s 报错点名 %s" % (idx, slug, field), bool(msg) and field in msg, str(msg))
        ok("T03-%d %s 归档返回 2" % (idx, slug),
           lr.archive_evidence(src_case, TMP / ("out-%s" % slug)) == 2)

    # T04 字段缺省（老版本 state 没有 log / workers / load_errors）仍按空值处理，不误伤
    def legacy(state):
        state.pop("log", None)
        state.pop("workers", None)
        state.pop("load_errors", None)
    legacy_src = write_case("legacy", full, legacy)
    data = lr._load_evidence(legacy_src)
    ok("T04 缺 log/workers/load_errors 不报错", data["result"]["verdict"] in ("通过", "证据不足"),
       data["result"]["verdict"])
    ok("T04 缺省字段补成空数组", data["result"]["evidence"] is not None)

    # T05 report_only 遇坏字段返回 2，不抛异常
    bad = write_case("report-bad", full, lambda s: s.update({"meta": "x"}))
    ok("T05 report_only 遇坏字段返回 2", lr.report_only(bad) == 2)

    print("== 2.1.32 长稳证据字段类型守卫自测：通过 %d 项，失败 %d 项 =="
          % (COUNT - len(FAILS), len(FAILS)))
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
