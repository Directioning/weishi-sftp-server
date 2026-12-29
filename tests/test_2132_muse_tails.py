# -*- coding: utf-8 -*-
"""2.1.31 长稳证据二轮收紧：首末窗口比例门槛 + 归档遇到坏证据给 2 不给异常。

来自 Muse 复审 2.1.29/2.1.30 的两个尾巴：
1) counters_present / load_windows_present 原先只看首窗/末窗「任一值存在」，
   中间几千行全空也能判通过；现统一为窗口有值比例 ≥90%（与 threads/RSS 一致）。
2) archive_evidence 遇到坏 JSON、样本行缺键会抛异常；现改为打印人话返回 2，
   并且目标目录非空时拒绝归档，避免旧文件混进归档、不进 manifest。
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

TMP = Path(tempfile.mkdtemp(prefix="wftp2132_"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
FAILS: list[str] = []
COUNT = 0

PLAN = 72 * 3600.0
META = {"planned_seconds": PLAN, "sample_seconds": 60.0, "quota_seconds": 6 * 3600.0,
        "load_threads": 4, "run_id": "run-1", "hours": 72, "version": "2.1.31"}
DONE = {"done": True, "run_id": "run-1", "end_reason": "deadline",
        "planned_seconds": PLAN, "actual_seconds": PLAN}


def ok(name: str, cond: bool, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if not cond:
        FAILS.append("%s %s" % (name, detail))


def load_longrun():
    spec = importlib.util.spec_from_file_location("wftp_longrun_2132",
                                                  str(BASE / "tools" / "longrun.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rows(minutes):
    return [{"at": "2026-12-29 00:00:00", "elapsed_min": m, "run_id": "run-1",
             "rss_mb": 120.0, "threads": 18.0, "restarts": 0.0, "run_count": 1.0,
             "sessions": 4, "ok": 100 + m, "fail": 0} for m in minutes]


def quotas(count=12):
    return [{"at": "t", "drift_pct": 0.1, "drift": 1024, "elapsed_min": i * 360.0}
            for i in range(1, count + 1)]


def write_dir(name: str, samples, quota_rows=None, with_state=True, state_text=None) -> Path:
    p = TMP / name
    p.mkdir(parents=True, exist_ok=True)
    (p / "soak-samples.jsonl").write_text(
        "\n".join(json.dumps(s) for s in samples) + "\n", encoding="utf-8")
    if with_state:
        text = state_text if state_text is not None else json.dumps(
            {"meta": META, "quotas": quota_rows if quota_rows is not None else quotas(),
             "scans": {"first": 1.0, "last": 1.1},
             "completion": DONE, "log": {"baseline": 0, "end": 10 * 1024 * 1024,
                                          "growth": 10 * 1024 * 1024},
             "workers": [1, 1, 1, 1], "run_id": "run-1",
             "subject": "WeishiFTP.exe 2.1.31 / 源码运行时"})
        (p / "soak-state.json").write_text(text, encoding="utf-8")
    return p


def keys_failed(result) -> list:
    """证据类检查挂在 result["evidence"]（八项阈值才在 result["checks"]）。"""
    return [c["key"] for c in result["evidence"] if not c["ok"]]


def main() -> int:
    lr = load_longrun()
    full = rows([float(m) for m in range(0, 4321)])

    # T01 完整证据仍判通过（防收紧过度）
    src = write_dir("good", full)
    code = lr.archive_evidence(src, TMP / "out-good")
    ok("T01 完整证据归档退出码 0", code == 0, str(code))
    mf = json.loads((TMP / "out-good" / "manifest.json").read_text(encoding="utf-8"))
    ok("T01 判定仍为通过", mf["verdict"] == "通过", mf["verdict"])

    # T02 计数只在首末行有值、中间全空：必须判证据不足，并点名两项
    hollow = rows([float(m) for m in range(0, 4321)])
    for item in hollow[1:-1]:
        item["restarts"] = None
        item["run_count"] = None
        item["ok"] = None
        item["fail"] = None
    src2 = write_dir("counters-hollow", hollow)
    code = lr.archive_evidence(src2, TMP / "out-hollow")
    mf2 = json.loads((TMP / "out-hollow" / "manifest.json").read_text(encoding="utf-8"))
    ok("T02 计数中段全空判证据不足", mf2["verdict"] == "证据不足", mf2["verdict"])
    ok("T02 退出码 2", code == 2, str(code))
    report = (TMP / "out-hollow" / "SOAK-REPORT.md").read_text(encoding="utf-8")
    ok("T02 报告点名重启/启动计数缺口",
       "重启/启动计数可核验" in report and "首窗 2% / 末窗 2% 有值" in report)
    ok("T02 报告给出首末窗口比例", "首窗 2% / 末窗 2%" in report)
    ok("T02 报告点名负载计数缺口", "负载成功/失败计数首末可核验" in report)

    # T03 比例门槛：89% 不过、95% 过（首窗与末窗各测一次）
    def with_ratio(filled_ratio: float) -> list:
        data = rows([float(m) for m in range(0, 4321)])
        head_fill = int(60 * filled_ratio)
        for index, item in enumerate(data[:60]):
            if index >= head_fill:
                item["restarts"] = None
                item["run_count"] = None
                item["ok"] = None
                item["fail"] = None
        return data

    data89 = with_ratio(0.85)
    result89 = lr.judge(META, data89, quotas(), {"first": 1.0, "last": 1.1},
                        10 * 1024 * 1024, {"ok": 4000, "fail": 0, "workers": [1, 1, 1, 1]}, DONE,
                        {"baseline": 0, "end": 10 * 1024 * 1024,
                         "growth": 10 * 1024 * 1024})
    bad89 = keys_failed(result89)
    ok("T03 首窗 85% 有值不通过 counters_present", "counters_present" in bad89, str(bad89))
    ok("T03 首窗 85% 有值不通过 load_windows_present", "load_windows_present" in bad89)

    data95 = with_ratio(0.95)
    result95 = lr.judge(META, data95, quotas(), {"first": 1.0, "last": 1.1},
                        10 * 1024 * 1024, {"ok": 4000, "fail": 0, "workers": [1, 1, 1, 1]}, DONE,
                        {"baseline": 0, "end": 10 * 1024 * 1024,
                         "growth": 10 * 1024 * 1024})
    ok("T03 首窗 95% 有值 counters_present 过", "counters_present" not in keys_failed(result95),
       str(keys_failed(result95)))
    ok("T03 首窗 95% 有值仍判通过", result95["verdict"] == "通过", result95["verdict"])

    # T04 state 坏 JSON：返回 2、不建目录、不抛异常
    src4 = write_dir("badjson", full, state_text='{"meta": {"planned_seconds": 7200,')
    dest4 = TMP / "out-badjson"
    code = lr.archive_evidence(src4, dest4)
    ok("T04 state 坏 JSON 返回 2", code == 2, str(code))
    ok("T04 坏 JSON 不建归档目录", not dest4.exists())
    ok("T04 _load_evidence 给 ValueError",
       _expect_value_error(lr, src4))

    # T05 样本末行缺 ok/fail 键：返回 2，不抛 KeyError
    missing_last = rows([float(m) for m in range(0, 4321)])
    missing_last[-1].pop("ok")
    missing_last[-1].pop("fail")
    src5 = write_dir("missing-key", missing_last)
    dest5 = TMP / "out-missing-key"
    code = lr.archive_evidence(src5, dest5)
    ok("T05 末行缺键返回 2", code == 2, str(code))
    ok("T05 末行缺键不留 manifest", not (dest5 / "manifest.json").exists())

    # T06 样本行不是对象（写了个数字）：返回 2
    p6 = TMP / "notobject"
    p6.mkdir(parents=True, exist_ok=True)
    (p6 / "soak-state.json").write_text(json.dumps({"meta": META, "quotas": quotas()}),
                                        encoding="utf-8")
    (p6 / "soak-samples.jsonl").write_text("123\n", encoding="utf-8")
    code = lr.archive_evidence(p6, TMP / "out-notobject")
    ok("T06 样本行非对象返回 2", code == 2, str(code))

    # T07 目标目录非空：拒绝，旧文件不动，不写 manifest
    dest7 = TMP / "out-nonempty"
    dest7.mkdir(parents=True, exist_ok=True)
    (dest7 / "old-note.txt").write_text("上一轮别的证据", encoding="utf-8")
    code = lr.archive_evidence(src, dest7)
    ok("T07 目标目录非空拒绝归档", code == 2, str(code))
    ok("T07 旧文件原样保留", (dest7 / "old-note.txt").is_file())
    ok("T07 不写 manifest", not (dest7 / "manifest.json").exists())
    ok("T07 不落 SOAK-REPORT", not (dest7 / "SOAK-REPORT.md").exists())

    # T08 目录存在但为空：照常归档（不误伤 mkdir 过的空目录）
    dest8 = TMP / "out-empty-dir"
    dest8.mkdir(parents=True, exist_ok=True)
    code = lr.archive_evidence(src, dest8)
    ok("T08 空目录照常归档", code == 0, str(code))
    ok("T08 空目录写了 manifest", (dest8 / "manifest.json").is_file())

    print("== 2.1.31 长稳证据二轮收紧自测：通过 %d 项，失败 %d 项 ==" % (COUNT - len(FAILS), len(FAILS)))
    for item in FAILS:
        print("  [FAIL] %s" % item)
    return 0 if not FAILS else 1


def _expect_value_error(lr, data_dir: Path) -> bool:
    try:
        lr._load_evidence(data_dir)
    except ValueError:
        return True
    except Exception:   # 别的异常都算没达到「给人话」的要求
        return False
    return False


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        raise SystemExit(1)
