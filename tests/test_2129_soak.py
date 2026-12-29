# -*- coding: utf-8 -*-
"""2.1.28 长稳验收入口（先验证据、再验阈值）的自测。

背景：2.1.27 的 `evaluate()` 只算八项阈值，不看「有没有跑满、证据齐不齐」。
于是只跑 10 分钟、遥测全空、对账点为零的合成数据也会被判「通过」——
Codex 的 2.1.27 长稳补充审查把这条列成 P0。这里按 T01~T12 把新入口钉住：
没有跑满只能是「未完成」，缺证据只能是「证据不足」，两者都不许出现「通过」。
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

TMP = Path(tempfile.mkdtemp(prefix="wftp2129_"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
FAILS: list[str] = []
COUNT = 0

PLAN = 72 * 3600.0
QUOTA = 6 * 3600.0
META = {"planned_seconds": PLAN, "sample_seconds": 60.0, "quota_seconds": QUOTA,
        "load_threads": 4, "run_id": "run-1", "hours": 72, "file_mb": 4}
DONE = {"done": True, "run_id": "run-1", "end_reason": "deadline",
        "planned_seconds": PLAN, "actual_seconds": PLAN}
LOG = {"baseline": 0, "end": 10 * 1024 * 1024, "growth": 10 * 1024 * 1024}
STATS = {"ok": 5000, "fail": 1, "workers": [100, 100, 100, 100]}
SCANS = {"first": 1.0, "last": 1.1}


def ok(name: str, cond: bool, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if not cond:
        FAILS.append("%s %s" % (name, detail))


def load_longrun():
    spec = importlib.util.spec_from_file_location("wftp_longrun",
                                                  str(BASE / "tools" / "longrun.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rows(minutes, nil: bool = False, run_id: str = "run-1") -> list:
    return [{"at": "2026-12-29 00:00:00", "elapsed_min": m, "run_id": run_id,
             "rss_mb": None if nil else 120.0, "threads": None if nil else 18.0,
             "restarts": None if nil else 0.0, "run_count": None if nil else 1.0,
             "sessions": 4, "ok": 100 + m, "fail": 0} for m in minutes]


def quotas(count: int = 12, shift: float = 0.0) -> list:
    return [{"at": "t", "drift_pct": 0.1, "drift": 1024, "elapsed_min": i * 6 * 60 + shift}
            for i in range(1, count + 1)]


def main() -> int:
    lr = load_longrun()
    minutes = [float(m) for m in range(0, 4321)]
    full = rows(minutes)
    short = rows([float(m) for m in range(0, 600, 5)])

    # T01 72h 配置只采 10 分钟：未完成、非零退出、报告写实际时长
    r = lr.judge(META, short, [], {}, 0, {"ok": 110, "fail": 0, "workers": [1, 1, 1, 1]},
                 dict(DONE, done=False, end_reason="interrupt", actual_seconds=600.0), {})
    ok("T01 十分钟数据判未完成", r["verdict"] == "未完成", r["verdict"])
    ok("T01 退出码非 0", lr.verdict_exit_code("未完成") != 0)
    rep = lr.render_report(dict(META, version="2.1.28"), r, short, [], {})
    ok("T01 报告写明未完成", "未完成" in rep)
    ok("T01 报告不出现「72 小时通过」", "通过**" not in rep.replace("未通过", ""))

    # T02 Ctrl+C：已获得指标都正常，但结论仍是未完成，且保留结束原因
    r = lr.judge(META, full, quotas(), SCANS, 10 * 1024 * 1024, STATS,
                 dict(DONE, done=False, end_reason="interrupt"), LOG)
    ok("T02 中断判未完成", r["verdict"] == "未完成", r["verdict"])
    ok("T02 结束原因可读", "人工中断" in r["reason"], r["reason"])

    # T03 71h59m、点数够但没到点：未完成
    nearly = rows([float(m) for m in range(0, 4319)])
    r = lr.judge(META, nearly, quotas(), SCANS, 10 * 1024 * 1024, STATS,
                 dict(DONE, done=False, actual_seconds=71 * 3600 + 59 * 60, end_reason="deadline"),
                 LOG)
    ok("T03 差一分钟判未完成", r["verdict"] == "未完成", r["verdict"])

    # T04 满 72h 但缺点 / 复制同一时点凑数：证据不足
    r = lr.judge(META, full, quotas(count=11), SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T04 缺一个对账点判证据不足", r["verdict"] == "证据不足", r["verdict"])
    dup = [dict(q, elapsed_min=360.0) for q in quotas(count=12)]
    r = lr.judge(META, full, dup, SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T04 同一时点复制凑数判证据不足", r["verdict"] == "证据不足", r["verdict"])

    # T05 满 72h 但首末窗口遥测全 None：证据不足，且不能说「重启 0」
    r = lr.judge(META, rows(minutes, nil=True), quotas(), SCANS, 0, STATS, DONE, LOG)
    ok("T05 遥测缺失判证据不足", r["verdict"] == "证据不足", r["verdict"])
    gap = [c for c in r["evidence"] if c["key"] in ("threads_windows", "rss_windows",
                                                    "counters_present")]
    ok("T05 遥测缺口被点名", any(not c["ok"] for c in gap), str(gap))

    # T06 缺首末扫描 / 日志基线
    r = lr.judge(META, full, quotas(), {}, 10 * 1024 * 1024, STATS, DONE, {"baseline": 0})
    ok("T06 缺扫描判证据不足", r["verdict"] == "证据不足", r["verdict"])
    r = lr.judge(META, full, quotas(), SCANS, 10 * 1024 * 1024, STATS, DONE, {})
    ok("T06 缺日志窗口判证据不足", r["verdict"] == "证据不足", r["verdict"])

    # T07 采样断档 / 混入别的 run_id / 计数回退
    holed = [s for s in full if s["elapsed_min"] < 2000 or s["elapsed_min"] > 2400]
    r = lr.judge(META, holed, quotas(), SCANS, 10 * 1024 * 1024, STATS,
                 dict(DONE, actual_seconds=PLAN - 600.0), LOG)
    ok("T07 长断档判证据不足或未完成", r["verdict"] in ("证据不足", "未完成"), r["verdict"])
    mixed = [dict(s, run_id="run-2") if s["elapsed_min"] > 3000 else s for s in full]
    r = lr.judge(META, mixed, quotas(), SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T07 混入别的 run_id 判证据不足", r["verdict"] == "证据不足", r["verdict"])
    back = [dict(s, ok=100 - int(s["elapsed_min"])) for s in full[:100]] + full[100:]
    r = lr.judge(META, back, quotas(), SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T07 计数回退判证据不足", r["verdict"] == "证据不足", r["verdict"])

    # T08 证据齐全、八项全绿：通过、退出码 0、退出状态与现场一致
    r = lr.judge(META, full, quotas(), SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T08 完整证据判通过", r["verdict"] == "通过", r["verdict"])
    ok("T08 通过退出码 0", lr.verdict_exit_code("通过") == 0)
    ok("T08 验收资格全绿", all(c["ok"] for c in r["evidence"]),
       str([c["key"] for c in r["evidence"] if not c["ok"]]))

    # T09 证据齐全后逐项注入超标：未通过，且对应判据点名
    cases = [
        ("restarts", [dict(s, restarts=1.0, run_count=2.0) for s in full], SCANS,
         10 * 1024 * 1024, dict(STATS, ok=500, fail=0)),
        ("thread_growth", [dict(s, threads=25.0) if s["elapsed_min"] > PLAN / 60 - 60 else s
                           for s in full], SCANS, 10 * 1024 * 1024, STATS),
        ("rss_growth_pct", [dict(s, rss_mb=200.0) if s["elapsed_min"] > PLAN / 60 - 60 else s
                            for s in full], SCANS, 10 * 1024 * 1024, STATS),
        ("quota_drift_pct", full, SCANS, 10 * 1024 * 1024, STATS),
        ("error_rate_pct", full, SCANS, 10 * 1024 * 1024, {"ok": 99, "fail": 5,
                                                           "workers": [1, 1, 1, 1]}),
        ("scan_growth", full, {"first": 1.0, "last": 2.0}, 10 * 1024 * 1024, STATS),
        ("log_growth_mb", full, SCANS, 400 * 1024 * 1024, STATS),
        ("missing_ops", full, SCANS, 0, {"ok": 0, "fail": 0, "workers": [1, 1, 1, 1]}),
    ]
    for key, samples, scans, log_growth, stats in cases:
        qs = quotas() if key != "quota_drift_pct" else [{"drift_pct": 3.0, "drift": 5 * 1024 * 1024,
                                                        "elapsed_min": i * 360} for i in range(1, 13)]
        r = lr.judge(META, samples, qs, scans, log_growth, stats, DONE, LOG)
        ok("T09 %s 超标判未通过" % key, r["verdict"] == "未通过", r["verdict"])
        ok("T09 %s 判据点名" % key, any(c["key"] == key and not c["ok"] for c in r["checks"]),
           str([c["key"] for c in r["checks"] if not c["ok"]]))
    ok("T09 未通过退出码 1", lr.verdict_exit_code("未通过") == 1)

    # T10 边界包含等号：线程 +6、RSS +15%、配额恰 1% 且 ≤4MB 都算通过
    edge = [dict(s, threads=24.0) if s["elapsed_min"] > PLAN / 60 - 60 else s for s in full]
    r = lr.judge(META, edge, quotas(), SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T10 线程 +6 判通过", r["verdict"] == "通过", str([c for c in r["checks"] if not c["ok"]]))
    edge_rss = [dict(s, rss_mb=138.0) if s["elapsed_min"] > PLAN / 60 - 60 else s for s in full]
    r = lr.judge(META, edge_rss, quotas(), SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T10 内存 +15% 判通过", r["verdict"] == "通过", str([c for c in r["checks"] if not c["ok"]]))
    edge_q = [{"drift_pct": 1.0, "drift": 4 * 1024 * 1024, "elapsed_min": i * 360}
              for i in range(1, 13)]
    r = lr.judge(META, full, edge_q, SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T10 配额恰 1%/4MB 判通过", r["verdict"] == "通过", str([c for c in r["checks"] if not c["ok"]]))

    # T11 0.05h 冒烟：标成「短跑」，不许冒充 72 小时通过
    smoke_meta = dict(META, planned_seconds=180.0, hours=0.05)
    r = lr.judge(smoke_meta, rows([0.0, 1.0, 2.0, 3.0]), [], {},
                 0, {"ok": 50, "fail": 0, "workers": [1, 1, 1, 1]},
                 dict(DONE, planned_seconds=180.0, actual_seconds=181.0), {})
    ok("T11 冒烟判短跑", r["verdict"] == "短跑", r["verdict"])
    ok("T11 冒烟写明不算 72 小时", "72 小时" in r["reason"], r["reason"])

    # T12 report_only：归档证据稳定；旧 state 缺完成标志不判通过
    p = TMP / "good"
    p.mkdir(parents=True, exist_ok=True)
    (p / "soak-state.json").write_text(json.dumps(
        {"meta": META, "quotas": quotas(), "scans": SCANS, "completion": DONE,
         "log": LOG, "run_id": "run-1", "workers": [1, 1, 1, 1]}), encoding="utf-8")
    (p / "soak-samples.jsonl").write_text(
        "\n".join(json.dumps(s) for s in full) + "\n", encoding="utf-8")
    (p / "logs").mkdir()
    (p / "logs" / "server.log").write_text("x" * (500 * 1024 * 1024 // 1000), encoding="utf-8")
    code = lr.report_only(p)
    ok("T12 归档证据重算仍是 0（通过）", code == 0, str(code))
    ok("T12 只用归档日志，不现读目录",
       "10.0 MB" in (p / "SOAK-REPORT.md").read_text(encoding="utf-8"))

    old = TMP / "legacy"
    old.mkdir(parents=True, exist_ok=True)
    (old / "soak-state.json").write_text(json.dumps(
        {"done": False, "meta": META, "quotas": [], "scans": SCANS}), encoding="utf-8")
    (old / "soak-samples.jsonl").write_text(
        "\n".join(json.dumps(s) for s in short) + "\n", encoding="utf-8")
    code = lr.report_only(old)
    ok("T12 旧 state 不判通过", code == 2, str(code))
    ok("T12 旧 state 结论未完成",
       "未完成" in (old / "SOAK-REPORT.md").read_text(encoding="utf-8"))

    # 其他：状态文件写入原子、退出码四态
    ok("退出码：未完成 2", lr.verdict_exit_code("未完成") == 2)
    ok("退出码：证据不足 2", lr.verdict_exit_code("证据不足") == 2)
    ok("退出码：短跑 0", lr.verdict_exit_code("短跑") == 0)
    ok("evaluate 仍保持八项纯函数",
       len(lr.evaluate(full, quotas(), SCANS, 0, STATS)["checks"]) == len(lr.CRITERIA))

    # T13~T15：Muse 2.1.28 复审探针——三处「字段被挖空仍判通过」的反例
    # T13 对账点时间齐全、偏差数值全缺 → 证据不足
    hollow = [{"at": "t", "drift_pct": None, "drift": None, "elapsed_min": i * 360.0}
              for i in range(1, 13)]
    r = lr.judge(META, full, hollow, SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T13 对账数值缺失判证据不足", r["verdict"] == "证据不足", r["verdict"])
    ok("T13 点名 quota_values",
       any(c["key"] == "quota_values" and not c["ok"] for c in r["evidence"]), "")

    # T14 中段 elapsed_min 大面积缺失 → 证据不足
    broken = [dict(s) for s in full]
    for s in broken[200:-200]:
        s["elapsed_min"] = None
    r = lr.judge(META, broken, quotas(), SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T14 时间戳中段缺失判证据不足", r["verdict"] == "证据不足", r["verdict"])
    ok("T14 点名 samples_elapsed",
       any(c["key"] == "samples_elapsed" and not c["ok"] for c in r["evidence"]), "")

    # T15 run_id 半数缺失 + 首窗计数全缺 → 证据不足
    mixed = [dict(s) for s in full]
    for i, s in enumerate(mixed):
        if i % 2 == 0:
            s["run_id"] = None
    for s in mixed[:60]:
        s["restarts"] = None
        s["run_count"] = None
        s["ok"] = None
        s["fail"] = None
    r = lr.judge(META, mixed, quotas(), SCANS, 10 * 1024 * 1024, STATS, DONE, LOG)
    ok("T15 run_id 缺失混入判证据不足", r["verdict"] == "证据不足", r["verdict"])
    ok("T15 点名 run_id_single 与计数",
       any(c["key"] == "run_id_single" and not c["ok"] for c in r["evidence"])
       and any(c["key"] in ("counters_present", "load_windows_present") and not c["ok"]
               for c in r["evidence"]), "")

    # T16 单点配额判定由 or 收紧为 and（≤1% 且 ≤4MB）
    tight = lr.quota_check(TMP)
    ok("T16 单点 ok 口径为 and", isinstance(tight.get("ok"), bool)
       and tight["ok"] == (abs(tight["drift"]) <= lr.QUOTA_TOLERANCE_BYTES
                           and tight["drift_pct"] <= 1.0), str(tight))

    print("== 2.1.28 长稳验收入口自测：通过 %d 项，失败 %d 项 ==" % (COUNT - len(FAILS), len(FAILS)))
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
