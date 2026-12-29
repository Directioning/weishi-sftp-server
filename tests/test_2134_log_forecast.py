# -*- coding: utf-8 -*-
"""2.1.34 日志打满预测 + 长稳完成标志守卫。

两块内容：
A. `app/logdiet.py` 新增 `forecast()`：按 `log_growth.jsonl` 采样算「几天打满」，
   样本不足（<2 条 / 跨度 <6 小时）明说不预测，不外推、不填 0。
B. `tools/longrun.py` 的 `completion.done` 加布尔守卫（Muse 复审 2.1.32 提的尾巴）：
   写成字符串 "false" 以前会被 bool() 当成真 → 判「通过」；现在按坏证据返回 2。

运行：python tests/test_2134_log_forecast.py
"""
import importlib.util
import json
import os
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.join(BASE, ".ci_data", "t2134_" + str(int(time.time())))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import logdiet  # noqa: E402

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


def load_longrun():
    path = os.path.join(BASE, "tools", "longrun.py")
    spec = importlib.util.spec_from_file_location("longrun_2134", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


MB = 1024 * 1024
T0 = 1_790_000_000.0


def main():
    # ---------------------------------------------------- A. 打满预测（纯函数）
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=10 * MB, samples=[], now=T0)
    ok("没有采样时不预测", fc["state"] == "no_sample", str(fc))
    ok("没有采样时 days_left 是 None 不是 0", fc["days_left"] is None, str(fc))
    ok("没有采样时文字说明占多少", "当前日志占" in fc["text"] and "暂不预测" in fc["text"], fc["text"])

    one = [{"t": T0, "bytes": 5 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=10 * MB, samples=one, now=T0)
    ok("只有一条采样同样不预测", fc["state"] == "no_sample", str(fc))

    short = [{"t": T0, "bytes": 10 * MB}, {"t": T0 + 2 * 3600, "bytes": 12 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=12 * MB, samples=short, now=T0)
    ok("跨度不足 6 小时不预测", fc["state"] == "short_span", str(fc))
    ok("跨度不足时文字点名 6 小时", "6 小时" in fc["text"], fc["text"])

    # 一天涨 20 MB，剩 256-100=156 MB → 约 7.8 天
    grow = [{"t": T0, "bytes": 100 * MB}, {"t": T0 + 86400, "bytes": 120 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=100 * MB, samples=grow, now=T0)
    ok("能算出每天增长量", fc["per_day"] is not None and abs(fc["per_day"] - 20 * MB) < 1024,
       str(fc["per_day"]))
    ok("能算出几天打满", fc["days_left"] is not None and abs(fc["days_left"] - 7.8) < 0.2,
       str(fc["days_left"]))
    ok("文字里带「预计 … 天打满」", "预计" in fc["text"] and "天打满" in fc["text"], fc["text"])
    ok("7.8 天算「还没到警戒线」", fc["state"] == "ok", fc["state"])

    flat = [{"t": T0, "bytes": 100 * MB}, {"t": T0 + 86400, "bytes": 100 * MB - 1024}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=100 * MB, samples=flat, now=T0)
    ok("没有增长时不编日期", fc["state"] == "flat" and fc["days_left"] is None, str(fc))

    shrink = [{"t": T0, "bytes": 120 * MB}, {"t": T0 + 86400, "bytes": 60 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=60 * MB, samples=shrink, now=T0)
    ok("日志变小（刚轮转过）不当作负增长外推", fc["state"] == "flat", str(fc))

    far = [{"t": T0, "bytes": 1 * MB}, {"t": T0 + 86400, "bytes": 1 * MB + 1024 * 256}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=1 * MB, samples=far, now=T0)
    ok("一天只涨 0.25 KB 时判一年打不满", fc["state"] == "far", str(fc))
    ok("一年打不满时 days_left 给出大数或空", fc["days_left"] is None or fc["days_left"] > 365,
       str(fc["days_left"]))

    over = [{"t": T0, "bytes": 200 * MB}, {"t": T0 + 86400, "bytes": 300 * MB}]
    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=300 * MB, samples=over, now=T0)
    ok("已超上限时优先说超限", fc["state"] == "over" and "上限" in fc["text"], fc["text"])
    ok("已超上限时不编 days_left", fc["days_left"] is None, str(fc["days_left"]))

    # ---------------------------------------------------- A2. 采样写入与节流
    logdiet.reset_for_tests()
    for name in ("log_growth.jsonl", "log_growth.tmp"):
        try:
            os.unlink(os.path.join(DATA, name))
        except OSError:
            pass
    ok("第一条采样会写入", logdiet.note_sample(1024, now=T0) is True, "")
    ok("采样文件已落盘", os.path.exists(logdiet.sample_path()), str(logdiet.sample_path()))
    ok("一小时内第二条被节流", logdiet.note_sample(2048, now=T0 + 600) is False, "")
    ok("过一小时且体积变了才写入", logdiet.note_sample(4096, now=T0 + 4000) is True, "")
    ok("刚写完一小时内再写被节流", logdiet.note_sample(8192, now=T0 + 4100) is False, "")
    ok("过一小时但体积没变也被节流", logdiet.note_sample(4096, now=T0 + 8000) is False, "")
    rows = logdiet._read_samples()
    ok("读回两条采样", len(rows) == 2, str(rows))
    ok("采样只存时间与字节", set(rows[1].keys()) == {"t", "bytes"}, str(rows[1]))

    fc = logdiet.forecast(limit_bytes=256 * MB, current_bytes=4096, samples=None, now=T0)
    ok("真实采样跨度不足时按实际给结论", fc["state"] in ("short_span", "flat", "no_sample"), str(fc))
    ok("forecast 的 text 一定非空", bool(fc["text"]), fc["text"])

    # ---------------------------------------------------- A3. 接进 usage
    with open(os.path.join(DATA, "app.log"), "w", encoding="utf-8") as fh:
        fh.write("x" * (3 * 1024 * 1024))
    u = logdiet.usage()
    ok("usage 带 forecast 字段", isinstance(u.get("forecast"), dict), str(type(u.get("forecast"))))
    ok("usage 带 forecast_text", bool(u.get("forecast_text")), str(u.get("forecast_text")))
    ok("usage 的 forecast 说的是文件日志", "当前日志占" in u["forecast_text"], u["forecast_text"])

    # ---------------------------------------------------- B. completion.done 守卫
    longrun = load_longrun()
    base = {
        "meta": {"version": "2.1.31", "planned_seconds": 259200, "interval_seconds": 21600},
        "completion": {"done": True, "actual_seconds": 259200, "end_reason": "deadline"},
        "quotas": [{"elapsed_min": 360, "drift_pct": 0.5} for _ in range(12)],
        "scans": {"first": 100, "last": 101},
        "log": {"growth": 1},
        "workers": [1, 2, 3],
        "load_errors": [],
    }

    def write_state(payload):
        d = os.path.join(DATA, "soak_" + str(int(time.time() * 1000)))
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "soak-state.json"), "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        lines = []
        for i in range(1, 13):
            lines.append({"elapsed_min": i * 360, "rss_mb": 120, "threads": 40,
                          "cpu_pct": 5, "ok": 100, "fail": 0})
        with open(os.path.join(d, "soak-samples.jsonl"), "w", encoding="utf-8") as fh:
            for row in lines:
                fh.write(json.dumps(row) + "\n")
        return d

    d = write_state(base)
    data = longrun._load_evidence(longrun.Path(d))
    ok("正常 true 能读出结论", data["result"]["verdict"] in ("通过", "证据不足", "未通过", "未完成"),
       str(data["result"]["verdict"]))

    bad = json.loads(json.dumps(base))
    bad["completion"]["done"] = "false"
    d = write_state(bad)
    try:
        longrun._load_evidence(longrun.Path(d))
        ok("done 写成字符串时应报错", False, "没报错")
    except ValueError as exc:
        ok("done 写成字符串时按坏证据报错", "completion.done" in str(exc), str(exc))

    bad["completion"]["done"] = 1
    d = write_state(bad)
    try:
        longrun._load_evidence(longrun.Path(d))
        ok("done 写成 1 时应报错", False, "没报错")
    except ValueError as exc:
        ok("done 写成 1 也按坏证据报错（不当真）", "completion.done" in str(exc), str(exc))

    bad = json.loads(json.dumps(base))
    bad["completion"]["done"] = False
    d = write_state(bad)
    try:
        data = longrun._load_evidence(longrun.Path(d))
        ok("正常的 false 不报错（按未完成处理）", True, "")
        ok("false 时结论不是「通过」", data["result"]["verdict"] != "通过",
           str(data["result"]["verdict"]))
    except ValueError as exc:
        ok("正常的 false 不该报错", False, str(exc))

    print("== 2.1.34 日志打满预测 + 完成标志守卫自测：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
