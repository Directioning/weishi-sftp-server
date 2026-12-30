# -*- coding: utf-8 -*-
"""2.1.53 回归测试：设置项自检面板（只读核对，不改设置）。

要点：
- 四组必须齐（并发上限 / 排队时长 / 日志上限 / 保留策略），且每个键都在 DEFAULT_SETTINGS 里；
- 推荐值自身必须落在建议区间内（否则「建议值」和「区间」互相打脸）；
- 区间外给偏差并说明后果，偏小与偏大分别命中不同说明；
- 0 值口径以 config 注释为准（2.1.54 修正）：只有真表示「不限制」的项（单账号并发 /
  全站并发 / 空闲断连）给 0 不算偏差；排队等待 0 等于「立刻拒绝」，必须判偏差；
- 非数字与负数都按偏差处理、不抛异常，且文案分开（无法识别 / 负数）；
- snapshot 的汇总自洽（ok + warn = total），summary_line 直接可引用。

运行：python tests/test_2153_settings_check.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2153-setcheck-"))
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


from app import settingscheck  # noqa: E402
from app.config import DEFAULT_SETTINGS  # noqa: E402


def values_for(**over) -> dict:
    base = dict(DEFAULT_SETTINGS)
    base.update({k: str(v) for k, v in over.items()})
    return base


def row_of(rows, key):
    for row in rows:
        if row["key"] == key:
            return row
    return {}


# ---------------------------------------------------------------- [1] 结构
def case_structure() -> None:
    print("\n[1] 结构与口径：四组齐、键都在默认设置里、建议值在区间内")
    groups = {item["group"] for item in settingscheck.ITEMS}
    check("[1.1] 四组齐全", groups == set(settingscheck.GROUP_ORDER), repr(groups))
    missing = [item["key"] for item in settingscheck.ITEMS if item["key"] not in DEFAULT_SETTINGS]
    check("[1.2] 每个键都在 DEFAULT_SETTINGS 里", missing == [], repr(missing))
    bad = [item["key"] for item in settingscheck.ITEMS
           if not (int(item["low"]) <= int(item["recommend"]) <= int(item["high"]))]
    check("[1.3] 推荐值落在建议区间内", bad == [], repr(bad))
    dupes = [k for k in {i["key"] for i in settingscheck.ITEMS}
             if sum(1 for i in settingscheck.ITEMS if i["key"] == k) > 1]
    check("[1.4] 没有重复键", dupes == [], repr(dupes))
    empty = [i["key"] for i in settingscheck.ITEMS
             if not i.get("low_note") or not i.get("high_note")]
    check("[1.5] 每项都写了偏小/偏大的后果", empty == [], repr(empty))


# ---------------------------------------------------------------- [2] 默认值全绿
def case_defaults_ok() -> None:
    print("\n[2] 按默认设置核对：全部正常")
    rows = settingscheck.check(values_for())
    warns = [row["key"] for row in rows if row["level"] != "ok"]
    check("[2.1] 默认值无偏差", warns == [], repr(warns))
    check("[2.2] 项数等于 ITEMS", len(rows) == len(settingscheck.ITEMS), repr(len(rows)))
    snap = settingscheck.snapshot(values_for())
    check("[2.3] 汇总自洽", snap["ok"] + snap["warn"] == snap["total"], repr(snap))
    check("[2.4] 四组都有明细", len(snap["groups"]) == 4 and
          all(g["rows"] for g in snap["groups"]), repr([len(g["rows"]) for g in snap["groups"]]))
    check("[2.5] 结论文案", "都在建议区间内" in snap["conclusion"], snap["conclusion"])
    check("[2.6] 核对时刻格式", len(snap["checked_at"]) == 19 and "-" in snap["checked_at"],
          snap["checked_at"])


# ---------------------------------------------------------------- [3] 偏大 / 偏小分别命中
def case_out_of_range() -> None:
    print("\n[3] 区间外：偏大与偏小分别给不同后果")
    rows = settingscheck.check(values_for(max_sessions_per_user="50"))
    row = row_of(rows, "max_sessions_per_user")
    check("[3.1] 单账号并发 50 判偏差", row.get("level") == "warn", repr(row))
    check("[3.2] 命中偏大说明", "带宽" in row.get("note", ""), row.get("note", ""))
    rows = settingscheck.check(values_for(max_sessions_per_user="1"))
    check("[3.3] 单账号并发 1 在区间内（区间下界）",
          row_of(rows, "max_sessions_per_user").get("level") == "ok", repr(row_of(rows, "max_sessions_per_user")))
    rows = settingscheck.check(values_for(log_max_mb="8"))
    row = row_of(rows, "log_max_mb")
    check("[3.4] 日志上限 8MB 判偏差", row.get("level") == "warn", repr(row))
    check("[3.5] 命中偏小说明", "上下文" in row.get("note", "") or "滚动" in row.get("note", ""),
          row.get("note", ""))
    rows = settingscheck.check(values_for(log_retention_days="5"))
    check("[3.6] 日志保留 5 天判偏差", row_of(rows, "log_retention_days").get("level") == "warn", "")
    rows = settingscheck.check(values_for(recycle_retention_days="365"))
    check("[3.7] 回收站 365 天判偏差", row_of(rows, "recycle_retention_days").get("level") == "warn", "")


# ---------------------------------------------------------------- [4] 0 值口径
def case_zero_ok() -> None:
    print("\n[4] 0 值口径：只有 config 里真表示「不限制」的项才算 ok")
    rows = settingscheck.check(values_for(idle_timeout="0", admission_wait_seconds="0",
                                          max_sessions_global="0", max_sessions_per_user="0"))
    for key in ("idle_timeout", "max_sessions_global", "max_sessions_per_user"):
        row = row_of(rows, key)
        check("[4] %s 为 0 不算偏差" % key, row.get("level") == "ok", repr(row))
        check("[4] %s 的说明写清「不限制」" % key,
              "不限制" in row.get("note", ""), row.get("note", ""))
    # 2.1.54：排队等待 0 在 config 里是「立刻拒绝」，不是「不限制」，必须判偏差
    row = row_of(rows, "admission_wait_seconds")
    check("[4.5] 排队等待 0 判偏差", row.get("level") == "warn", repr(row))
    check("[4.6] 排队等待 0 的说明写「不排队、立刻拒绝」",
          "不排队" in row.get("note", "") and "立刻拒绝" in row.get("note", ""), row.get("note", ""))
    check("[4.7] 全站上限 0 的说明不拼「设成 0 路」",
          "设成 0" not in row_of(rows, "max_sessions_global").get("note", ""),
          row_of(rows, "max_sessions_global").get("note", ""))


# ---------------------------------------------------------------- [5] 非数字 / 负数
def case_non_numeric() -> None:
    print("\n[5] 非数字与负数当前值：按偏差处理，不抛异常，文案分开")
    rows = settingscheck.check(values_for(max_server_threads="abc"))
    row = row_of(rows, "max_server_threads")
    check("[5.1] 判偏差", row.get("level") == "warn", repr(row))
    check("[5.2] 说明提到「无法识别」", "无法识别" in row.get("note", ""), row.get("note", ""))
    check("[5.3] 当前值原样展示", "abc" in str(row.get("current")), repr(row.get("current")))
    rows = settingscheck.check(values_for(max_server_threads="-5"))
    row = row_of(rows, "max_server_threads")
    check("[5.4] 负数判偏差", row.get("level") == "warn", repr(row))
    check("[5.5] 负数说明写「负数」而不是「无法识别」",
          "负数" in row.get("note", "") and "无法识别" not in row.get("note", ""), row.get("note", ""))


# ---------------------------------------------------------------- [6] 读库路径与一行摘要
def case_db_and_summary() -> None:
    print("\n[6] 不传值时自己读库（库没起来退回默认值）+ 一行摘要")
    sniff = settingscheck.snapshot()
    check("[6.1] 无参也能给出结论", sniff["total"] == len(settingscheck.ITEMS), repr(sniff["total"]))
    line = settingscheck.summary_line(values_for(log_max_mb="8"))
    check("[6.2] 摘要带「设置项自检」", line.startswith("设置项自检："), line)
    check("[6.3] 有偏差时摘要点名键", "log_max_mb" in line, line)
    ok_line = settingscheck.summary_line(values_for())
    check("[6.4] 无偏差时摘要直接给结论", "都在建议区间内" in ok_line, ok_line)


def main() -> int:
    case_structure()
    case_defaults_ok()
    case_out_of_range()
    case_zero_ok()
    case_non_numeric()
    case_db_and_summary()
    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    if FAIL:
        print("失败项：" + "；".join(_FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
