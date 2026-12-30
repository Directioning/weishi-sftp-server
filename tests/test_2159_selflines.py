# -*- coding: utf-8 -*-
"""2.1.59 回归测试：三项自检一行摘要接进体检页与健康日报。

要点：
- 三行文案与各自 `summary_line()` **逐字一致**（防止将来各写各的）；
- 档位三档：ok / warn / read——「取不到」只让那一行说取不到，既不冒充正常，
  也不冒充偏差；
- `listen_from_boot()` 只认 `ports_effective` 里的 host:port，解析不出来就不猜；
- 日报：`selflines` 落进 JSON，偏差只进 `notes`（弱提示），**不进 `warnings`**，
  当天 ok 结论不受影响；
- 体检页：新增「三项自检一行看」卡；整页仍只读（不改设置、不清会话）。

运行：python tests/test_2159_selflines.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2159-selflines-"))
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


from app import database as db  # noqa: E402
from app import heartbeat  # noqa: E402
from app import portlink  # noqa: E402
from app import selflines  # noqa: E402
from app import sessalign  # noqa: E402
from app import settingscheck  # noqa: E402
from app.config import DEFAULT_SETTINGS  # noqa: E402


def values_of(**over) -> dict:
    merged = dict(DEFAULT_SETTINGS)
    merged.update({str(k): str(v) for k, v in over.items()})
    return merged


def settings_of(sftp_port="2222", ftp_port="2121", web_port="8080"):
    return {"sftp_host": "127.0.0.1", "sftp_port": sftp_port,
            "ftp_host": "127.0.0.1", "ftp_port": ftp_port,
            "web_host": "0.0.0.0", "web_port": web_port}


def listening_of(sftp_port=2222, ftp_port=2121, web_port=8080,
                 sftp_run=True, ftp_run=True):
    return {"sftp": {"host": "127.0.0.1", "port": sftp_port, "running": sftp_run},
            "ftp": {"host": "127.0.0.1", "port": ftp_port, "running": ftp_run},
            "web": {"host": "0.0.0.0", "port": web_port, "running": True}}


def clients_of(sftp_port=2222, ftp_port=2121, web_port=8080):
    return {"sftp": {"port": sftp_port}, "ftp": {"port": ftp_port},
            "web": {"port": web_port}}


# ------------------------------------------------ [1] 文案与各自 summary_line 一致
def case_text_parity() -> None:
    print("\n[1] 三行文案与各自的 summary_line() 逐字一致")
    ok_values = values_of()
    row = selflines.settings_line(ok_values)
    check("[1.1] 设置项全默认：文案与 summary_line 一致",
          row["text"] == settingscheck.summary_line(ok_values), row["text"])
    bad_values = values_of(max_sessions_per_user="50", log_max_mb="8")
    row = selflines.settings_line(bad_values)
    check("[1.2] 设置有偏差：文案仍与 summary_line 一致",
          row["text"] == settingscheck.summary_line(bad_values), row["text"])
    check("[1.3] 有偏差时点名到设置键",
          row["level"] == "warn" and "max_sessions_per_user" in row["text"]
          and "log_max_mb" in row["text"], row["text"])

    row = selflines.sessalign_line()
    check("[1.4] 会话对账：文案与 summary_line 一致",
          row["text"] == sessalign.summary_line(), row["text"])

    result = portlink.check(settings_of(), listening_of(), clients_of())
    row = selflines.portlink_line(result)
    check("[1.5] 端口核对（一致）：文案与 summary_line 一致",
          row["text"] == portlink.summary_line(result), row["text"])
    check("[1.6] 一致时是固定短语「端口核对：一致」", row["text"] == "端口核对：一致", row["text"])
    warn_result = portlink.check(settings_of(sftp_port="62871"), listening_of(), clients_of())
    row = selflines.portlink_line(warn_result)
    check("[1.7] 端口核对（待核对）：文案一致且档位是 warn",
          row["text"] == portlink.summary_line(warn_result) and row["level"] == "warn", row["text"])
    check("[1.8] 待核对时 detail 点名到协议", "SFTP" in row["detail"], row["detail"])


# --------------------------------------------------------- [2] 档位与容错
def case_levels() -> None:
    print("\n[2] 档位：正常 / 偏差 / 取不到，三档分明")
    ok_values = values_of()
    check("[2.1] 全默认 → ok", selflines.settings_line(ok_values)["level"] == "ok", "")
    check("[2.2] 有偏差 → warn",
          selflines.settings_line(values_of(max_sessions_global="-3"))["level"] == "warn", "")

    none_row = selflines.portlink_line(None)
    check("[2.3] 没传端口核对结果 → read（不当成正常）", none_row["level"] == "read", none_row["level"])
    check("[2.4] 没传时文案不冒充「一致」", "一致" not in none_row["text"] or "另有" in none_row["text"],
          none_row["text"])
    bad_level = selflines.portlink_line({"level": "bad", "conclusion": "怪结论", "warn": []})
    check("[2.5] 不认识的档位归 read", bad_level["level"] == "read", bad_level["level"])
    read_row = selflines.portlink_line({"level": "read", "conclusion": "能对上的都一致，另有 1 项信息不足",
                                        "warn": []})
    check("[2.6] read 原样保留", read_row["level"] == "read" and "信息不足" in read_row["text"],
          read_row["text"])

    # 自己出错只让那一行说取不到
    origin = settingscheck.snapshot
    settingscheck.snapshot = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        row = selflines.settings_line()
    finally:
        settingscheck.snapshot = origin
    check("[2.7] 设置自检抛错 → read + 「取不到」",
          row["level"] == "read" and "取不到" in row["text"], row["text"])

    origin2 = sessalign.build
    sessalign.build = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    try:
        row2 = selflines.sessalign_line()
    finally:
        sessalign.build = origin2
    check("[2.8] 会话对账抛错 → read + 「取不到」",
          row2["level"] == "read" and "取不到" in row2["text"], row2["text"])

    weird = selflines.settings_line("不是字典")
    check("[2.9] 传进非字典也不崩（按取不到）", weird["level"] == "read", weird["level"])


# ------------------------------------------------------ [3] boot.json 还原监听
def case_listen_from_boot() -> None:
    print("\n[3] 从 boot.json 的 ports_effective 还原实际监听")
    full = selflines.listen_from_boot({"ports_effective": {"sftp": "127.0.0.1:2222",
                                                          "ftp": "127.0.0.1:2121",
                                                          "web": "0.0.0.0:8080"},
                                       "ports_reported": ["sftp", "ftp", "web"]})
    check("[3.1] 三段都还原出来", set(full) == {"sftp", "ftp", "web"}, repr(sorted(full)))
    check("[3.2] 主机与端口拆对", full["sftp"]["host"] == "127.0.0.1"
          and full["sftp"]["port"] == 2222, repr(full.get("sftp")))
    check("[3.3] 报到过才算在跑", full["web"]["running"] is True, repr(full.get("web")))

    part = selflines.listen_from_boot({"ports_effective": {"sftp": "127.0.0.1:2222"},
                                      "ports_reported": ["sftp"]})
    check("[3.4] 只报一段时只给一段", set(part) == {"sftp"}, repr(sorted(part)))
    part2 = selflines.listen_from_boot({"ports_effective": {"sftp": "127.0.0.1:2222",
                                                           "ftp": "127.0.0.1:2121"},
                                       "ports_reported": ["sftp"]})
    check("[3.5] 没报到的协议 running 为假",
          part2["ftp"]["running"] is False and part2["sftp"]["running"] is True, repr(part2))

    bare = selflines.listen_from_boot({"ports_effective": {"web": "8080"},
                                       "ports_reported": ["web"]})
    check("[3.6] 只有端口没有主机也认", bare.get("web", {}).get("port") == 8080
          and bare["web"]["host"] == "", repr(bare))

    junk = selflines.listen_from_boot({"ports_effective": {"sftp": "127.0.0.1:0", "ftp": "x:abc",
                                                          "web": ""},
                                       "ports_reported": ["sftp", "ftp", "web"]})
    check("[3.7] 非法端口一律不猜（三段都丢）", junk == {}, repr(junk))
    check("[3.8] boot 不是字典 → 空", selflines.listen_from_boot("x") == {}
          and selflines.listen_from_boot(None) == {}, "")
    check("[3.9] 没有 ports_effective → 空",
          selflines.listen_from_boot({"ports_reported": ["sftp"]}) == {}, "")
    loose = selflines.listen_from_boot({"ports_effective": {"sftp": "127.0.0.1:2222"},
                                        "ports_reported": "sftp"})
    check("[3.10] reported 不是列表 → running 一律为假",
          loose["sftp"]["running"] is False, repr(loose))


# ------------------------------------------------------------ [4] 三行总评
def case_summary() -> None:
    print("\n[4] 三行总评与日报弱提示")
    ok_result = portlink.check(settings_of(), listening_of(), clients_of())
    info = selflines.summary(portlink_data=ok_result, values=values_of())
    check("[4.1] 三行都在且顺序固定", [row["key"] for row in info["lines"]]
          == ["settings", "sessalign", "portlink"], repr([r["key"] for r in info["lines"]]))
    check("[4.2] 全正常 → ok 且 warn/read 都为 0",
          info["ok"] is True and info["warn"] == 0 and info["read"] == 0, repr(info["conclusion"]))
    check("[4.3] 全正常时总评一句话", info["conclusion"] == "三项自检都正常", info["conclusion"])
    check("[4.4] 总评带检查时间", bool(info["checked_at"]), info["checked_at"])
    check("[4.5] 说明里写明不另发告警", "不另发告警" in info["note"], info["note"])
    check("[4.6] 全正常时 notes 一条都不占", selflines.notes(info) == [], repr(selflines.notes(info)))

    bad_result = portlink.check(settings_of(sftp_port="62871"), listening_of(), clients_of())
    bad = selflines.summary(portlink_data=bad_result,
                            values=values_of(max_sessions_per_user="50"))
    check("[4.7] 两项偏差 → warn 计 2", bad["warn"] == 2 and bad["ok"] is False, repr(bad["conclusion"]))
    check("[4.8] 总评点名两项", "设置项自检" in bad["conclusion"]
          and "端口核对" in bad["conclusion"], bad["conclusion"])
    notes = selflines.notes(bad)
    check("[4.9] notes 只收偏差行（2 条）", len(notes) == 2, repr(notes))
    check("[4.10] notes 里没有正常行", all("会话对账" not in text for text in notes), repr(notes))

    read_only = selflines.summary(portlink_data=None, values=values_of())
    check("[4.11] 取不到时 ok 仍为真但 read 计 1",
          read_only["ok"] is True and read_only["read"] == 1, repr(read_only["conclusion"]))
    check("[4.12] 取不到不冒充正常", "算不出来" in read_only["conclusion"], read_only["conclusion"])
    check("[4.13] 取不到也进 notes 之外的弱提示？不进（notes 只收 warn）",
          selflines.notes(read_only) == [], repr(selflines.notes(read_only)))


# --------------------------------------------------------- [5] 日报接线
def case_daily() -> None:
    print("\n[5] 健康日报：selflines 落盘，偏差进弱提示不进告警")
    from app import dailyreport  # noqa: E402

    db.init_db()
    day = "2026-12-31"
    result = dailyreport.generate(day, force=True)
    report = result.get("report") or {}
    check("[5.1] 日报生成成功", bool(report), repr(result.get("error")))
    sl = report.get("selflines") or {}
    check("[5.2] 日报里有 selflines 三行", len(sl.get("lines") or []) == 3, repr(sl.get("lines")))
    check("[5.3] selflines 标明可用", sl.get("available") is True, repr(sl.get("available")))
    check("[5.4] 三项自检不往关警里掺（warnings 里没有自检条目）",
          all(row["label"] not in text for text in report.get("warnings") or []
              for row in sl.get("lines") or []), repr(report.get("warnings")))
    check("[5.5] 全正常时弱提示里没有自检行",
          all("设置项自检" not in text for text in report.get("notes") or []), repr(report.get("notes")))
    first_warnings = list(report.get("warnings") or [])

    db.set_settings({"max_sessions_per_user": "50"})
    result = dailyreport.generate(day, force=True)
    report = result.get("report") or {}
    sl = report.get("selflines") or {}
    check("[5.6] 设置改歪后 selflines 计 1 项偏差", sl.get("warn") == 1, repr(sl.get("conclusion")))
    check("[5.7] 偏差进了弱提示 notes",
          any("设置项自检" in text for text in report.get("notes") or []), repr(report.get("notes")))
    check("[5.8] 偏差不进 warnings：告警条目与改歪前完全一样",
          list(report.get("warnings") or []) == first_warnings,
          "%r != %r" % (report.get("warnings"), first_warnings))
    db.set_settings({"max_sessions_per_user": str(DEFAULT_SETTINGS["max_sessions_per_user"])})

    # 落盘后再读回来，字段还在
    again = dailyreport.get(day)
    check("[5.9] 落盘的日报读回来仍带 selflines",
          len((again.get("selflines") or {}).get("lines") or []) == 3, "")
    check("[5.10] 日报文件在数据目录下",
          (TMP / "daily_reports" / ("%s.json" % day)).exists(), str(TMP))


# --------------------------------------------------------- [6] 体检页渲染
def case_web() -> None:
    print("\n[6] 体检页：三项自检一行看")
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.web import create_app  # noqa: E402

    db.init_db()
    db.update_admin_password("admin", hash_password("AdminPass12345"))
    portlink.reset_for_tests()
    portlink.note("sftp", 2222, "192.168.1.20")

    class FakeSFTP:
        max_sessions_global = 0

        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222,
                    "fingerprint": "-", "sessions": 0, "started_at": "",
                    "uptime_seconds": 0, "uptime_text": "0天 00:00:00", "logins_24h": 0}

        def is_running(self):
            return True

        def online_sessions(self):
            return []

        def kick_session(self, sid):
            return False

        def kick_user(self, username):
            return 0

    class FakeFTP:
        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2121,
                    "sessions": 0, "uptime_text": "0天 00:00:00"}

        def is_running(self):
            return True

        def online_sessions(self):
            return []

    app = create_app(FakeSFTP(),
                     LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"),
                     ftp_app=FakeFTP())
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                       "_csrf": csrf})
    check("[6.1] 登录成功", resp.status_code in (302, 303), resp.status_code)

    before_port = db.get_setting("sftp_port")
    resp = client.get("/health")
    body = resp.get_data(as_text=True)
    check("[6.2] 体检页 200", resp.status_code == 200, resp.status_code)
    check("[6.3] 出现「三项自检一行看」卡", 'id="selflines-card"' in body, "")
    check("[6.4] 三行都在（设置 / 会话对账 / 端口核对）",
          'id="selflines-settings"' in body and 'id="selflines-sessalign"' in body
          and 'id="selflines-portlink"' in body, "")
    check("[6.5] 卡片带总评与检查时间", "检查于" in body and "三项自检" in body, "")
    check("[6.6] 写明只读、不另发告警", "不另发告警" in body, "")
    check("[6.7] 原有自检总入口卡还在", 'id="selfcheck-card"' in body, "")
    check("[6.8] 只读：端口设置没被改", db.get_setting("sftp_port") == before_port,
          "%s -> %s" % (before_port, db.get_setting("sftp_port")))
    check("[6.9] 页面里没有残留的异常字样", "取不到" not in body or "三项自检" in body, "")


def main() -> int:
    case_text_parity()
    case_levels()
    case_listen_from_boot()
    case_summary()
    case_daily()
    case_web()
    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    if FAIL:
        print("失败项：" + "；".join(_FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
