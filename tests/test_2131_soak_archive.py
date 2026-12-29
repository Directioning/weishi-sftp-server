# -*- coding: utf-8 -*-
"""2.1.30 长稳证据归档：`--archive` 把证据整理成可递交目录（manifest + SHA-256）。

为什么单测：归档是把「跑完的证据」交给别人（或半年后的自己）复核的最后一环。
要求：只归档必需三件、结论必须与重算一致、缺证据或样本就拒绝出半份归档。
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

TMP = Path(tempfile.mkdtemp(prefix="wftp2130_"))
os.environ["SFTP_DATA_DIR"] = str(TMP)
FAILS: list[str] = []
COUNT = 0

PLAN = 72 * 3600.0
META = {"planned_seconds": PLAN, "sample_seconds": 60.0, "quota_seconds": 6 * 3600.0,
        "load_threads": 4, "run_id": "run-1", "hours": 72, "version": "2.1.30"}
DONE = {"done": True, "run_id": "run-1", "end_reason": "deadline",
        "planned_seconds": PLAN, "actual_seconds": PLAN}


def ok(name: str, cond: bool, detail: str = "") -> None:
    global COUNT
    COUNT += 1
    if not cond:
        FAILS.append("%s %s" % (name, detail))


def load_longrun():
    spec = importlib.util.spec_from_file_location("wftp_longrun_2131",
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


def make_dir(name: str, samples, quota_rows, with_state=True) -> Path:
    p = TMP / name
    p.mkdir(parents=True, exist_ok=True)
    (p / "soak-samples.jsonl").write_text(
        "\n".join(json.dumps(s) for s in samples) + "\n", encoding="utf-8")
    if with_state:
        (p / "soak-state.json").write_text(json.dumps(
            {"meta": META, "quotas": quota_rows, "scans": {"first": 1.0, "last": 1.1},
             "completion": DONE, "log": {"baseline": 0, "end": 10 * 1024 * 1024,
                                          "growth": 10 * 1024 * 1024},
             "workers": [1, 1, 1, 1], "run_id": "run-1",
             "subject": "WeishiFTP.exe 2.1.30 / 源码运行时"}), encoding="utf-8")
    return p


def main() -> int:
    lr = load_longrun()
    full = rows([float(m) for m in range(0, 4321)])

    # T01 完整证据：归档成功、三件齐、manifest 与重算一致
    src = make_dir("good", full, quotas())
    dest = TMP / "out-good"
    code = lr.archive_evidence(src, dest)
    ok("T01 完整证据归档退出码 0", code == 0, str(code))
    for name in ("soak-state.json", "soak-samples.jsonl", "SOAK-REPORT.md", "manifest.json"):
        ok("T01 归档里有 %s" % name, (dest / name).is_file())
    mf = json.loads((dest / "manifest.json").read_text(encoding="utf-8"))
    ok("T01 判定为通过", mf["verdict"] == "通过", mf["verdict"])
    ok("T01 退出码与判定一致", mf["exit_code"] == 0, str(mf["exit_code"]))
    ok("T01 写清实测对象", "WeishiFTP.exe" in (mf.get("subject") or ""), mf.get("subject"))
    ok("T01 记 run_id 与时长", mf["run_id"] == "run-1" and mf["actual_seconds"] == PLAN, str(mf))
    ok("T01 样本点数为 4321", mf["samples"] == 4321, str(mf["samples"]))
    ok("T01 只归档必需三件（files 三条）", len(mf["files"]) == 3, str(len(mf["files"])))

    import hashlib
    for item in mf["files"]:
        raw = (dest / item["name"]).read_bytes()
        ok("T01 %s 校验和一致" % item["name"],
           item["sha256"] == hashlib.sha256(raw).hexdigest() and item["size"] == len(raw))

    # T02 证据缺口（对账点偏差数值全缺）：照样归档，但判定必须写「证据不足」且退出码 2
    hollow = [{"at": "t", "drift_pct": None, "drift": None, "elapsed_min": i * 360.0}
              for i in range(1, 13)]
    src2 = make_dir("hollow", full, hollow)
    dest2 = TMP / "out-hollow"
    code = lr.archive_evidence(src2, dest2)
    mf2 = json.loads((dest2 / "manifest.json").read_text(encoding="utf-8"))
    ok("T02 缺口证据归档退出码 2", code == 2, str(code))
    ok("T02 manifest 写证据不足", mf2["verdict"] == "证据不足", mf2["verdict"])
    ok("T02 报告里点名缺口",
       "证据不足" in (dest2 / "SOAK-REPORT.md").read_text(encoding="utf-8"))

    # T03 缺必需文件：拒绝归档，不生成半份目录
    src3 = make_dir("nostate", full, quotas(), with_state=False)
    dest3 = TMP / "out-nostate"
    code = lr.archive_evidence(src3, dest3)
    ok("T03 缺 state 拒绝归档", code == 2, str(code))
    ok("T03 不生成半份归档", not (dest3 / "manifest.json").exists())

    # T04 命令行 --archive 可用（与函数同一口径）
    dest4 = TMP / "out-cli"
    code = lr.main(["--data-dir", str(src), "--archive", str(dest4)])
    ok("T04 CLI --archive 退出码 0", code == 0, str(code))
    ok("T04 CLI 也写了 manifest", (dest4 / "manifest.json").is_file())

    # T05 --report 不受归档影响（只读重算仍可用）
    ok("T05 report_only 仍返回 0", lr.report_only(src) == 0)

    print("== 2.1.30 长稳证据归档自测：通过 %d 项，失败 %d 项 ==" % (COUNT - len(FAILS), len(FAILS)))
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
