# -*- coding: utf-8 -*-
"""2.1.27 长稳验证器与线程/重启指标的自测（不进压测，只验逻辑）。

长稳本身要跑 72 小时，没法放进回归；但「判据算法会不会判错」必须能测：
这里把 longrun 的两个纯函数（evaluate / walk_bytes / parse_metric）和
metrics 新增的线程/重启指标都钉住——判据写错一位，等于整个验证白跑。
"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

TMP = Path(tempfile.mkdtemp(prefix="wftp2127_"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
FAILS: list[str] = []
COUNT = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if not cond:
        FAILS.append("%s %s" % (name, detail))


def load_longrun():
    """按路径加载 tools/longrun.py（它不是包，不能直接 import）。"""
    spec = importlib.util.spec_from_file_location("wftp_longrun",
                                                  str(BASE / "tools" / "longrun.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sample(minute: int, rss: float, threads: float, restarts: float = 0.0,
           ok_n: int = 10, fail_n: int = 0, run_count: float = 1.0) -> dict:
    return {"at": "2026-12-29 00:00:00", "elapsed_min": minute, "rss_mb": rss,
            "threads": threads, "restarts": restarts, "run_count": run_count,
            "sessions": 4, "ok": ok_n, "fail": fail_n, "bytes_up": 0, "bytes_down": 0}


def main() -> int:
    lr = load_longrun()

    # 1) 判据表与文档口径一致
    keys = [c["key"] for c in lr.CRITERIA]
    for need in ("restarts", "thread_growth", "rss_growth_pct", "quota_drift_pct",
                 "error_rate_pct", "scan_growth", "log_growth_mb", "missing_ops"):
        ok("判据含 %s" % need, need in keys, str(keys))
    doc = (BASE / "docs" / "SOAK-2.1.27.md").read_text(encoding="utf-8")
    for text in ("≤ 1%", "≤ 0.5%", "≤ 1.5×", "4 条独立 SFTP 连接", "每 6 小时"):
        ok("判据文档写清「%s」" % text, text in doc)

    # 2) 健康数据应判「通过」
    good = [sample(m, 120.0, 18.0) for m in range(0, 300, 5)]
    good[-1]["rss_mb"] = 130.0
    healthy = lr.evaluate(good, [{"drift_pct": 0.2, "drift": 1024, "at": "t"}],
                          {"first": 1.0, "last": 1.1}, 5 * lr.MB,
                          {"ok": 500, "fail": 1})
    ok("健康数据判通过", healthy["verdict"] == "通过", str(healthy["verdict"]))
    ok("健康数据 8 条判据全绿", len(healthy["checks"]) == len(lr.CRITERIA),
       str(len(healthy["checks"])))

    # 3) 内存持续上涨必须判不通过（+40%）
    leak = [sample(m, 120.0 + m, 18.0) for m in range(0, 300, 5)]
    bad = lr.evaluate(leak, [{"drift_pct": 0.2, "drift": 0}], {"first": 1.0, "last": 1.0},
                      1 * lr.MB, {"ok": 500, "fail": 0})
    ok("内存上涨判未通过", bad["verdict"] == "未通过", str(bad["verdict"]))
    ok("内存上涨条目本身为红", [c for c in bad["checks"]
                              if c["key"] == "rss_growth_pct"][0]["ok"] is False)

    # 4) 线程只增不减（+10）
    threads_bad = [sample(m, 120.0, 18.0 + m / 20.0) for m in range(0, 300, 5)]
    res = lr.evaluate(threads_bad, [], {"first": 1.0, "last": 1.0}, 0, {"ok": 100, "fail": 0})
    ok("线程增长超标判未通过", res["verdict"] == "未通过", str(res["verdict"]))

    # 5) 重启过一次就必须红
    restarted = [sample(m, 120.0, 18.0, restarts=1.0, run_count=2.0)
                 for m in range(0, 300, 5)]
    res = lr.evaluate(restarted, [], {"first": 1.0, "last": 1.0}, 0, {"ok": 100, "fail": 0})
    ok("重启一次判未通过", res["verdict"] == "未通过", str(res["verdict"]))

    # 6) 失败率超标
    res = lr.evaluate(good, [], {"first": 1.0, "last": 1.0}, 0, {"ok": 99, "fail": 5})
    ok("失败率 4.8% 判未通过", res["verdict"] == "未通过", str(res["verdict"]))
    ok("失败率阈值边界（100 成功 1 失败通过）",
       lr.evaluate(good, [], {"first": 1.0, "last": 1.0}, 0,
                   {"ok": 1000, "fail": 1})["verdict"] == "通过")

    # 7) 扫描退化和日志膨胀
    res = lr.evaluate(good, [], {"first": 1.0, "last": 2.0}, 0, {"ok": 100, "fail": 0})
    ok("扫描慢一倍判未通过", res["verdict"] == "未通过", str(res["verdict"]))
    ok("扫描 1.4 倍仍通过",
       lr.evaluate(good, [], {"first": 1.0, "last": 1.4}, 0,
                   {"ok": 100, "fail": 0})["verdict"] == "通过")
    ok("日志 400 MB 判未通过",
       lr.evaluate(good, [], {"first": 1.0, "last": 1.0}, 400 * lr.MB,
                   {"ok": 100, "fail": 0})["verdict"] == "未通过")

    # 8) 空负载：跑起来但没有操作，等于没验
    res = lr.evaluate(good, [], {"first": 1.0, "last": 1.0}, 0, {"ok": 0, "fail": 0})
    ok("零操作判未通过", res["verdict"] == "未通过", str(res["verdict"]))

    # 9) 无采样
    ok("无采样判未通过", lr.evaluate([], [], {}, 0, {})["verdict"] == "未通过")

    # 10) 配额偏差：1% 边界
    ok("偏差 3% 判未通过",
       lr.evaluate(good, [{"drift_pct": 3.0, "drift": 1024}], {"first": 1, "last": 1}, 0,
                   {"ok": 10, "fail": 0})["verdict"] == "未通过")
    ok("偏差 0.9% 判通过",
       lr.evaluate(good, [{"drift_pct": 0.9, "drift": 1024}], {"first": 1, "last": 1}, 0,
                   {"ok": 10, "fail": 0})["verdict"] == "通过")

    # 11) walk_bytes 独立数一遍
    folder = TMP / "walk"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "a.bin").write_bytes(b"x" * 1024)
    sub = folder / "sub"
    sub.mkdir()
    (sub / "b.bin").write_bytes(b"y" * 2048)
    ok("walk_bytes 累计到字节", lr.walk_bytes(folder) == 3072, str(lr.walk_bytes(folder)))
    ok("walk_bytes 空目录为 0", lr.walk_bytes(TMP / "nothing") == 0)

    # 12) parse_metric
    text = "# HELP wftp_threads x\n# TYPE wftp_threads gauge\nwftp_threads 21\n" \
           'wftp_sessions{protocol="sftp"} 3\n'
    ok("parse_metric 无标签取值", lr.parse_metric(text, "wftp_threads") == 21.0)
    ok("parse_metric 带标签取值", lr.parse_metric(text, "wftp_sessions") == 3.0)
    ok("parse_metric 缺失返回 None", lr.parse_metric(text, "wftp_nope") is None)

    # 13) 报告渲染含关键列
    rep = lr.render_report({"version": "2.1.27", "hours": 72, "load_threads": 4,
                            "file_mb": 4, "sample_seconds": 60, "started": "2026-12-29"},
                           healthy, good, [{"at": "t", "cached": 1024, "disk": 1024,
                                            "drift": 0, "drift_pct": 0.0}],
                           {"first": 1.0, "last": 1.0})
    for token in ("长稳验证报告", "判据", "配额口径对账", "结论"):
        ok("报告含「%s」" % token, token in rep)

    # 14) 采样读取：进程内存取数不抛异常（值允许为 None）
    mem = lr.process_rss_mb(os.getpid())
    ok("process_rss_mb 不抛异常", mem is None or mem > 0, str(mem))

    # 15) metrics 暴露线程数与重启次数
    from app import metrics, heartbeat
    data = metrics.collect(None)
    ok("collect 含 proc 段", isinstance(data.get("proc"), dict), str(type(data.get("proc"))))
    ok("proc 有线程数", int(data["proc"].get("threads") or 0) >= 1, str(data["proc"]))
    rendered = metrics.render(None)
    for name in ("wftp_threads", "wftp_watchdog_restarts_total", "wftp_process_run_count"):
        ok("/metrics 含 %s" % name, name in rendered)
    heartbeat.begin_start("自测")
    boot = heartbeat.boot_info()
    ok("启动次数可读", int(boot.get("run_count") or 0) >= 1, str(boot.get("run_count")))
    ok("重启次数默认 0", int(metrics._proc_stats().get("restarts") or 0) == 0)

    # 16) 报告只读模式：旧 state 没有完成标志，2.1.28 起只能判「未完成」（退出码 2）
    state_dir = TMP / "report"
    state_dir.mkdir(parents=True, exist_ok=True)
    import json
    (state_dir / "soak-state.json").write_text(json.dumps(
        {"meta": {"version": "2.1.27", "hours": 1, "load_threads": 4, "file_mb": 4,
                  "sample_seconds": 60, "started": "2026-12-29"},
         "quotas": [], "scans": {"first": 1.0, "last": 1.0}}), encoding="utf-8")
    (state_dir / "soak-samples.jsonl").write_text(
        "\n".join(json.dumps(s) for s in good) + "\n", encoding="utf-8")
    code = lr.report_only(state_dir)
    ok("report_only 旧 state 返回 2（未完成）", code == 2, str(code))
    ok("report_only 落报告文件", (state_dir / "SOAK-REPORT.md").exists())

    print("== 2.1.27 长稳验证器自测：通过 %d 项，失败 %d 项 ==" % (COUNT - len(FAILS), len(FAILS)))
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
