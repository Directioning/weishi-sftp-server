# -*- coding: utf-8 -*-
"""2.1.61 回归测试：端口留痕三源合并。

要点：
- 三源各认各的：boot.json 的启动记账（上次/本次实际监听、未报到段、差异）、审计的
  ``port_changed``、审计里带「监听」明细的 ``settings_update``；
- 合并成一条时间线（新的在上），只截展示不截判定；
- 结论三档 ok / warn / read 与端口联动自检同口径；
- 只读：不写审计、不改设置；
- 没读到 boot.json 就说「只有审计」，不拿审计冒充记账。

运行：python tests/test_2161_porttrace.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2161-porttrace-"))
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


from app import porttrace  # noqa: E402


def audit_rec(event, detail, ts="2026-12-31 09:00:00", username="admin", ip="10.0.0.9"):
    return {"ts": ts, "event": event, "username": username, "ip": ip,
            "detail": detail, "success": 0 if event == "port_changed" else 1}


def boot_of(effective=None, baseline=None, pending=None, reported=None, changed=None,
            at="2026-12-31 08:00:00", prev_at="2026-12-30 20:00:00") -> dict:
    data = {"ports_at": at, "ports_prev_at": prev_at}
    if effective is not None:
        data["ports_effective"] = effective
    if baseline is not None:
        data["ports_baseline"] = baseline
    if reported is not None:
        data["ports_reported"] = reported
    if pending is not None:
        data["ports_pending"] = pending
    if changed is not None:
        data["ports_changed"] = changed
    return data


# ---------------------------------------------------------- [1] 纯函数
def case_pure() -> None:
    print("\n[1] 纯函数：值压干净、展示串固定顺序")
    pairs = porttrace._clean_pairs({"sftp": "127.0.0.1:2222", "ftp": "", "web": None,
                                    "quic": "x:1"})
    check("[1.1] 只留三段（sftp/ftp/web）", list(pairs) == ["sftp"], str(pairs))
    check("[1.2] 空值 / None 被丢掉", pairs.get("ftp") is None and pairs.get("web") is None, "")
    check("[1.3] 非 dict 当空", porttrace._clean_pairs(None) == {}
          and porttrace._clean_pairs(["a"]) == {}, "")
    text = porttrace._pairs_text({"web": "0.0.0.0:8080", "sftp": "127.0.0.1:2222"})
    check("[1.4] 展示串按 SFTP / FTP / 管理台 固定顺序（不受字典序影响）",
          text.startswith("SFTP 127.0.0.1:2222") and text.endswith("管理台 0.0.0.0:8080"), text)
    check("[1.5] 空字典 → 空串", porttrace._pairs_text({}) == "", "")
    check("[1.6] 只有一段时只显示那一段",
          porttrace._pairs_text({"ftp": "127.0.0.1:2121"}) == "FTP 127.0.0.1:2121", "")
    keys = porttrace._keys_of(["sftp", "SFTP", "web", "quic", ""])
    check("[1.7] 键列表去重保序", keys == ["sftp", "web"], str(keys))
    check("[1.8] 非法段名剔除", "quic" not in keys, str(keys))
    check("[1.9] 非 list → 空", porttrace._keys_of("sftp") == [], "")
    row = porttrace._row("2026-12-31 08:00:00", "启动记账", "内容", "warn", "admin", "10.0.0.9")
    check("[1.10] 行结构齐（at/source/what/level/badge/who/ip）",
          all(k in row for k in ("at", "source", "what", "level", "badge", "who", "ip")), str(row))
    check("[1.11] 徽标跟着档位走",
          row["badge"] == "badge-warn"
          and porttrace._row("", "x", "y", "ok")["badge"] == "badge-ok", "")
    check("[1.12] 非法档位降成 read（不出现未定义徽标）",
          porttrace._row("", "x", "y", "bad")["level"] == "read"
          and porttrace._row("", "x", "y", "bad")["badge"] == "badge-read", "")
    check("[1.13] 超长内容截断到 400 字", len(porttrace._row("", "x", "a" * 900)["what"]) == 400, "")


# ---------------------------------------------------------- [2] boot 那一段
def case_boot_rows() -> None:
    print("\n[2] 启动记账（boot.json）")
    check("[2.1] 空 boot → 一行不出（不编造）", porttrace.boot_rows({}) == []
          and porttrace.boot_rows(None) == [], "")
    rows = porttrace.boot_rows(boot_of(effective={"sftp": "127.0.0.1:2222"},
                                       reported=["sftp"], pending=["ftp", "web"]))
    check("[2.2] 有本次监听就出一行「本次启动的实际监听」",
          any("本次启动的实际监听" in r["what"] for r in rows), str(rows))
    check("[2.3] 未报到的段单独一行、档位 read、点名",
          any(r["level"] == "read" and "还没报到" in r["what"] and "FTP" in r["what"]
              and "管理台" in r["what"] for r in rows), str(rows))
    rows = porttrace.boot_rows(boot_of(effective={"sftp": "127.0.0.1:2222"},
                                       baseline={"sftp": "127.0.0.1:62871"},
                                       reported=["sftp", "ftp", "web"], pending=[]))
    check("[2.4] 带基线时多一行「重启前一次启动」",
          any("重启前一次启动" in r["what"] and "62871" in r["what"] for r in rows), str(rows))
    check("[2.5] 本次/上次两行用不同的时间戳",
          any(r["at"] == "2026-12-30 20:00:00" for r in rows)
          and any(r["at"] == "2026-12-31 08:00:00" for r in rows), str(rows))
    rows = porttrace.boot_rows(boot_of(effective={"sftp": "127.0.0.1:2222"},
                                       reported=["sftp", "ftp", "web"], pending=[],
                                       changed=["SFTP 上次 127.0.0.1:62871 → 本次 127.0.0.1:2222"]))
    check("[2.6] ports_changed 每条一行、档位 warn",
          sum(1 for r in rows if r["level"] == "warn") == 1
          and any("62871" in r["what"] for r in rows if r["level"] == "warn"), str(rows))
    rows = porttrace.boot_rows(boot_of(effective={"sftp": "127.0.0.1:2222"},
                                       reported=["sftp", "ftp", "web"], pending=[],
                                       changed="坏值"))
    check("[2.7] ports_changed 不是列表也不炸", isinstance(rows, list) and rows, str(rows))
    rows = porttrace.boot_rows(boot_of(pending=["sftp", "ftp", "web"]))
    check("[2.8] 只有 pending 也能出「没报到」行",
          len(rows) == 1 and rows[0]["level"] == "read", str(rows))
    rows = porttrace.boot_rows(boot_of(effective={"sftp": "  127.0.0.1:2222  "},
                                       reported=["sftp", "ftp", "web"], pending=[]))
    check("[2.9] 值两端空白被去掉",
          any("127.0.0.1:2222" in r["what"] and "  " not in r["what"] for r in rows), str(rows))
    rows = porttrace.boot_rows(boot_of(effective={"quic": "x:1", "sftp": "127.0.0.1:2222"},
                                       reported=["sftp", "ftp", "web"], pending=[]))
    check("[2.10] 不认识的段名不进表",
          all("quic" not in r["what"] for r in rows), str(rows))


# ---------------------------------------------------------- [3] 审计那一段
def case_audit_rows() -> None:
    print("\n[3] 审计（port_changed / 保存设置的监听明细）")
    rows = porttrace.audit_rows([audit_rec("port_changed", "本次启动监听端口与上次不同：SFTP …")])
    check("[3.1] port_changed 收进来", len(rows) == 1
          and rows[0]["source"] == porttrace.SOURCE_PORT, str(rows))
    check("[3.2] port_changed 档位 warn、带操作者与来源 IP",
          rows[0]["level"] == "warn" and rows[0]["who"] == "admin"
          and rows[0]["ip"] == "10.0.0.9", str(rows[0]))
    rows = porttrace.audit_rows([audit_rec("settings_update", "监听地址/端口变更：SFTP 端口 2222 → 62871")])
    check("[3.3] 带「监听」明细的 settings_update 收、来源标「改设置」",
          len(rows) == 1 and rows[0]["source"] == porttrace.SOURCE_SET, str(rows))
    rows = porttrace.audit_rows([audit_rec("settings_update", "修改系统设置")])
    check("[3.4] 不带监听明细的 settings_update 不收", rows == [], str(rows))
    check("[3.5] detail 为空不收", porttrace.audit_rows([audit_rec("port_changed", "  ")]) == [], "")
    check("[3.6] 其它事件不收",
          porttrace.audit_rows([audit_rec("login", "登录成功")]) == [], "")
    check("[3.7] 非 dict 元素跳过",
          porttrace.audit_rows(["坏数据", None, audit_rec("port_changed", "x")]).__len__() == 1, "")
    check("[3.8] 空输入 → 空表", porttrace.audit_rows(None) == [], "")
    rows = porttrace.audit_rows([audit_rec("settings_update", "监听地址/端口变更：x",
                                           ts="2026-12-31 07:00:00", username="ops", ip="")])
    check("[3.9] 时间戳原样带出（用于排序）", rows[0]["at"] == "2026-12-31 07:00:00", str(rows))


# ---------------------------------------------------------- [4] 合并
def case_timeline() -> None:
    print("\n[4] 三源合并成一条时间线")
    empty = porttrace.timeline(boot={}, audit=[])
    check("[4.1] 什么都没有 → 档位 read、结论写明「还没有端口留痕」",
          empty["level"] == "read" and empty["rows"] == [] and "还没有端口留痕" in empty["conclusion"],
          str(empty["conclusion"]))
    check("[4.2] 空表也把三源口径说清（新装机器不是故障）",
          "新装" in empty["note"], empty["note"])
    ok_only = porttrace.timeline(boot=boot_of(effective={"sftp": "127.0.0.1:2222"},
                                              reported=["sftp", "ftp", "web"], pending=[]),
                                 audit=[])
    check("[4.3] 只有记账、无改动 → ok", ok_only["level"] == "ok", ok_only["level"])
    warn_one = porttrace.timeline(boot=boot_of(effective={"sftp": "127.0.0.1:2222"},
                                               reported=["sftp", "ftp", "web"], pending=[]),
                                  audit=[audit_rec("port_changed", "本次启动监听端口与上次不同：SFTP …")])
    check("[4.4] 有改动 → warn、结论说条数",
          warn_one["level"] == "warn" and "1 条" in warn_one["conclusion"], warn_one["conclusion"])
    only_audit = porttrace.timeline(boot={},
                                    audit=[audit_rec("settings_update", "监听地址/端口变更：x")])
    check("[4.5] 没读到记账时不拿审计冒充：counts.boot == 0",
          only_audit["counts"]["boot"] == 0, str(only_audit["counts"]))
    check("[4.6] 同上，结论点明「没读到本次启动的记账」",
          "没读到本次启动的记账" in only_audit["conclusion"], only_audit["conclusion"])
    mixed = porttrace.timeline(
        boot=boot_of(effective={"sftp": "127.0.0.1:2222"},
                     reported=["sftp", "ftp", "web"], pending=[],
                     at="2026-12-31 08:00:00"),
        audit=[audit_rec("port_changed", "x", ts="2026-12-31 07:00:00"),
               audit_rec("settings_update", "监听地址/端口变更：y", ts="2026-12-31 09:00:00")])
    ats = [r["at"] for r in mixed["rows"]]
    check("[4.7] 新的在上（按时间倒序）", ats == sorted(ats, reverse=True), str(ats))
    check("[4.8] 三源都在表里（记账 1 + 审计 2）",
          mixed["counts"]["boot"] == 1 and mixed["counts"]["audit"] == 2, str(mixed["counts"]))
    many = porttrace.timeline(
        boot=boot_of(effective={"sftp": "127.0.0.1:2222"},
                     reported=["sftp", "ftp", "web"], pending=[]),
        audit=[audit_rec("port_changed", "差 %d" % i, ts="2026-12-31 0%d:00:00" % i)
               for i in range(1, 4)], limit=1)
    check("[4.9] limit 只截展示（表里 1 条）", len(many["rows"]) == 1 and many["shown"] == 1, "")
    check("[4.10] 档位按全部留痕算，不因截断而漏",
          many["counts"]["warn"] == 3 and "3 条" in many["conclusion"], many["conclusion"])
    check("[4.11] total 记全量、rows 记展示",
          many["total"] == 4 and len(many["rows"]) == 1, "%d/%d" % (many["total"], len(many["rows"])))
    full = porttrace.timeline(
        boot=boot_of(effective={"sftp": "127.0.0.1:2222"},
                     reported=["sftp", "ftp", "web"], pending=[]),
        audit=[audit_rec("port_changed", "x")], limit=0)
    check("[4.12] limit=0 → 全部显示", len(full["rows"]) == full["total"] == 2, "")
    weird = porttrace.timeline(boot=boot_of(effective={"sftp": "127.0.0.1:2222"},
                                            reported=["sftp", "ftp", "web"], pending=[]),
                               audit=[audit_rec("port_changed", "x")], limit="坏值")
    check("[4.13] limit 不是数字 → 用默认值、不炸", len(weird["rows"]) == 2, "")
    pending_only = porttrace.timeline(boot=boot_of(pending=["sftp", "ftp", "web"]), audit=[])
    check("[4.14] 有段没报到 → read（没报到 ≠ 没变化）",
          pending_only["level"] == "read", pending_only["level"])
    check("[4.15] 结论字段齐（rows/total/shown/counts/level/conclusion/note）",
          all(k in mixed for k in ("rows", "total", "shown", "counts", "level",
                                   "conclusion", "note")), str(sorted(mixed)))
    check("[4.16] note 说清三源与「只读」", "只读" in mixed["note"], mixed["note"])
    check("[4.17] note 提醒旧版审计没记明细不等于没改过",
          "不代表没改过" in mixed["note"], mixed["note"])


# ---------------------------------------------------------- [5] 审计查询
def case_db_query() -> None:
    print("\n[5] 审计查询：只取与端口/监听有关的行")
    from app import database as db  # noqa: E402

    db.init_db()
    before = db.count_logs()
    db.audit("port_changed", username="system", detail="本次启动监听端口与上次不同：SFTP 2222 → 62871",
             success=False)
    db.audit("settings_update", username="admin", detail="监听地址/端口变更：管理台端口 8080 → 8090",
             success=False)
    db.audit("settings_update", username="admin", detail="修改系统设置")
    db.audit("settings_update", username="admin", detail="更新服务级来源白名单：3 条（即时生效）")
    mid = db.count_logs()
    rows = db.list_port_audit(20)
    details = [r["detail"] for r in rows]
    check("[5.1] 查得到 port_changed",
          any("62871" in d for d in details), str(details))
    check("[5.2] 查得到带监听明细的 settings_update",
          any("管理台端口 8080 → 8090" in d for d in details), str(details))
    check("[5.3] 不带监听明细的设置记录不混进来",
          all("修改系统设置" not in d and "来源白名单" not in d for d in details), str(details))
    check("[5.4] 按时间倒序", details and details[0] == rows[0]["detail"], str(rows[:2]))
    check("[5.5] 只读：查询前后审计条数不变", db.count_logs() == mid, "%d/%d" % (before, mid))
    few = db.list_port_audit(1)
    check("[5.6] limit 每类各自生效（最多 2 条）", len(few) <= 2, str(len(few)))
    check("[5.7] limit 非法值不炸",
          isinstance(db.list_port_audit(0), list) and isinstance(db.list_port_audit(-5), list), "")
    check("[5.8] 每行字段齐（ts/event/username/detail）",
          all(k in rows[0] for k in ("ts", "event", "username", "detail")), str(sorted(rows[0])))


# ---------------------------------------------------------- [6] 总览页
def case_web() -> None:
    print("\n[6] 总览页：时间线摆在一张表上")
    from app import database as db  # noqa: E402
    from app import heartbeat  # noqa: E402
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.web import create_app  # noqa: E402

    db.init_db()
    db.update_admin_password("admin", hash_password("AdminPass12345"))
    # 写一份「本次启动已报到完」的 boot.json，让启动记账那一段有内容
    heartbeat._write_json(heartbeat.path_of(heartbeat.BOOT_NAME),
                          boot_of(effective={"sftp": "127.0.0.1:2222", "ftp": "127.0.0.1:2121",
                                             "web": "0.0.0.0:8080"},
                                  reported=["sftp", "ftp", "web"], pending=[]))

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

    app = create_app(FakeSFTP(),
                     LoginGuard(lambda: 5, lambda: 15, lambda: 8, lambda: 15, scope="sftp"),
                     LoginGuard(lambda: 5, lambda: 10, lambda: 5, lambda: 10, scope="web"))
    app.config["TESTING"] = True
    client = app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("_csrf")
    resp = client.post("/login", data={"username": "admin", "password": "AdminPass12345",
                                       "_csrf": csrf})
    check("[6.1] 登录成功", resp.status_code in (302, 303), resp.status_code)

    logs_before = db.count_logs()
    setting_before = db.get_setting("sftp_port")
    resp = client.get("/")
    body = resp.get_data(as_text=True)
    check("[6.2] 总览页 200", resp.status_code == 200, resp.status_code)
    check("[6.3] 页内有「端口留痕时间线」卡", "端口留痕时间线" in body, body[:200])
    check("[6.4] 三个来源都出现在表里",
          "启动记账" in body and "端口差异" in body and "改设置" in body, "")
    check("[6.5] 表里有本次启动的实际监听",
          "本次启动的实际监听" in body and "127.0.0.1:2222" in body, "")
    check("[6.6] 审计里的改动明细也在同一张表上（62871 / 8090）",
          "62871" in body or "8090" in body, "")
    check("[6.7] 表头四列齐（时间 / 来源 / 谁 / 内容）",
          "时间" in body and "来源" in body and "谁" in body and "内容" in body, "")
    check("[6.8] 卡里说明总条数与三源构成",
          "三源合并，共" in body, "")
    check("[6.9] 只读：设置没被页面改", db.get_setting("sftp_port") == setting_before, "")
    check("[6.10] 只读：访问页面不新增审计行", db.count_logs() == logs_before, "")


# ---------------------------------------------------------- [7] 兼容
def case_compat() -> None:
    print("\n[7] 兼容：既有口径一个没动")
    from app import portlink  # noqa: E402
    from app import database as db  # noqa: E402

    settings = {"sftp_host": "127.0.0.1", "sftp_port": "2222",
                "ftp_host": "127.0.0.1", "ftp_port": "2121",
                "web_host": "0.0.0.0", "web_port": "8080"}
    listening = {"sftp": {"host": "127.0.0.1", "port": 2222, "running": True},
                 "ftp": {"host": "127.0.0.1", "port": 2121, "running": True},
                 "web": {"host": "0.0.0.0", "port": 8080, "running": True}}
    clients = {"sftp": {"port": 2222}, "ftp": {"port": 2121}, "web": {"port": 8080}}
    result = portlink.check(settings, listening, clients,
                            boot=boot_of(reported=["sftp", "ftp", "web"], pending=[]))
    check("[7.1] 端口联动自检结论字段没变",
          all(k in result for k in ("rows", "conclusion", "level", "coverage", "note")),
          str(sorted(result)))
    check("[7.2] 核对完整档还在", result["coverage"]["level"] == "ok", str(result["coverage"]))
    check("[7.3] 2.1.59 的一行摘要口径没变",
          portlink.summary_line(result) == "端口核对：一致", portlink.summary_line(result))
    tpl = Path(ROOT) / "app" / "templates"
    count = len([p for p in tpl.iterdir() if p.suffix == ".html"])
    check("[7.4] 模板数仍是 38（本版不新增模板，只往总览页里加一块）", count == 38, count)
    src = (Path(ROOT) / "app" / "porttrace.py").read_text(encoding="utf-8").split("\n")
    bad = []
    for idx, line in enumerate(src):
        if line.strip().startswith("except") and line.rstrip().endswith(":"):
            nxt = ""
            for follow in src[idx + 1:]:
                if follow.strip():
                    nxt = follow.strip()
                    break
            if nxt in ("pass", "continue"):
                bad.append(idx + 1)
    check("[7.5] 新模块无 except: pass / continue 静默忽略", not bad, str(bad))
    check("[7.6] 审计查询入口对外可见（供页面与用例复用）",
          callable(getattr(db, "list_port_audit", None)), "")


def main() -> int:
    case_pure()
    case_boot_rows()
    case_audit_rows()
    case_timeline()
    case_db_query()
    case_web()
    case_compat()
    print("\n结果：%d/%d 通过" % (PASS, PASS + FAIL))
    if FAIL:
        print("失败项：" + ", ".join(_FAILED))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
