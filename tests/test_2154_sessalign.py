# -*- coding: utf-8 -*-
"""2.1.54 回归测试：会话对账（准入排队 / 会话登记 / 会话回收 三来源对齐）。

要点：
- `limits` 的登记 / 注销累计计数必须自洽（登记 − 注销 = 现在在册）；
- 注销不存在的 sid、同一 sid 登记两次都要留痕，且能被对账抓到；
- 排队结局（放行 / 超时 / 取消）按账号记账，`进入 = 放行 + 超时 + 取消 + 在排`；
- 回收台账能回答「同一 sid 是否被回收两次」，对账页把重复点名；
- 对账页只读：GET 200 出页面与 JSON，不清理任何会话。

运行：python tests/test_2154_sessalign.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2154-sessalign-"))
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
from app import limits  # noqa: E402
from app import sessalign  # noqa: E402
from app import sessionreclaim  # noqa: E402


def reset_all() -> None:
    limits.clear()
    limits.reset_admission_stats()
    sessionreclaim.reset_for_tests()


# ---------------------------------------------------------------- [1] 登记 / 注销账
def case_session_counters() -> None:
    print("\n[1] 会话登记与注销的累计计数")
    reset_all()
    limits.register("s1", "SFTP", "alice", 1)
    limits.register("s2", "FTP", "alice", 1)
    limits.register("s3", "SFTP", "bob", 2)
    limits.unregister("s1")
    tot = limits.session_totals()
    check("[1.1] 登记 3 次 / 注销 1 次 / 在册 2 条",
          tot["registered"] == 3 and tot["unregistered"] == 1 and tot["live"] == 2, repr(tot))
    check("[1.2] 按账号明细对得上",
          tot["by_user"].get("alice") == {"registered": 2, "unregistered": 1}
          and tot["by_user"].get("bob") == {"registered": 1, "unregistered": 0}, repr(tot["by_user"]))

    limits.unregister("no-such-sid")
    tot = limits.session_totals()
    check("[1.3] 注销不存在的 sid 计入 unknown_unreg",
          tot["unknown_unreg"] == 1 and tot["live"] == 2, repr(tot))

    limits.register("s2", "FTP", "alice", 1)   # 同一 sid 再登记一次
    tot = limits.session_totals()
    check("[1.4] 同一 sid 重复登记会多记一次登记（账立刻不平）",
          tot["registered"] == 4 and tot["live"] == 2, repr(tot))

    limits.clear()
    tot = limits.session_totals()
    check("[1.5] clear 一并归零，守恒核对从零开始",
          tot["registered"] == 0 and tot["unregistered"] == 0 and tot["live"] == 0
          and tot["unknown_unreg"] == 0 and tot["by_user"] == {}, repr(tot))


# ---------------------------------------------------------------- [2] 排队结局
def case_admission_outcomes() -> None:
    print("\n[2] 排队结局按账号记账")
    reset_all()
    limits.register("a1", "SFTP", "carol", 1)
    ok, why = limits.check_admission("carol", 1, user_limit=1, wait_seconds=0.15)
    check("[2.1] 满员时排队超时被拒", ok is False and "已排队" in why, why)
    adm = limits.admission_stats()
    check("[2.2] 超时计入 rejected",
          adm["rejected"] == 1 and adm["by_user_outcome"]["carol"]["rejected"] == 1, repr(adm))

    ok, why = limits.check_admission("carol", 1, user_limit=1, wait_seconds=5.0,
                                    is_cancelled=lambda: True)
    admin = limits.admission_stats()
    check("[2.3] 排队中客户端断开按取消计（不再排满）",
          ok is False and "取消" in why and admin["cancelled"] == 1, why)
    check("[2.4] 取消计入 by_user_outcome",
          admin["by_user_outcome"]["carol"]["cancelled"] == 1, repr(admin["by_user_outcome"]))

    ok, why = limits.check_admission("carol", 1, user_limit=2, wait_seconds=0.2)
    admin = limits.admission_stats()
    check("[2.5] 有空位时直接放行（不进排队，也不计放行）", ok is True and admin["admitted"] == 0, why)

    # 排上队之后再腾出空位：这一条才算「放行」
    limits.register("a2", "SFTP", "dora", 2)
    box: dict = {}

    def _waiter():
        box["result"] = limits.check_admission("dora", 2, user_limit=1, wait_seconds=3.0)

    import threading
    th = threading.Thread(target=_waiter)
    th.start()
    time.sleep(0.25)
    limits.unregister("a2")     # 腾出空位
    th.join(5)
    admin = limits.admission_stats()
    check("[2.6] 排队等到空位计 admitted",
          box.get("result", (None, ""))[0] is True
          and admin["admitted"] == 1 and admin["by_user_outcome"]["dora"]["admitted"] == 1,
          repr(box.get("result")) + " " + repr(admin["by_user_outcome"]))
    check("[2.7] 排队状态守恒：进入 = 放行 + 超时 + 取消 + 在排",
          admin["entered"] == admin["admitted"] + admin["rejected"] + admin["cancelled"]
          + admin["waiting"], repr({k: admin[k] for k in
                                    ("entered", "admitted", "rejected", "cancelled", "waiting")}))


# ---------------------------------------------------------------- [3] 回收台账
def case_reap_ledger() -> None:
    print("\n[3] 回收台账（重复回收能看出来）")
    reset_all()
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    limits.register("r1", "SFTP", "dave", 1)
    t0 = time.time()
    sessionreclaim.reconcile(now=t0 + 100, min_age=60)
    first = sessionreclaim.reconcile(now=t0 + 130, min_age=60)
    check("[3.1] 连续两轮判走才回收", len(first["reaped"]) == 1, repr(first))
    ledger = sessionreclaim.reaped_ledger()
    check("[3.2] 台账有这一条且字段齐",
          len(ledger) == 1 and ledger[0]["sid"] == "r1"
          and ledger[0]["username"] == "dave" and ledger[0]["count"] == 1, repr(ledger))
    check("[3.3] 台账规模进统计", sessionreclaim.stats()["ledger_size"] == 1, "")

    limits.register("r1", "SFTP", "dave", 1)   # 同 sid 又出现（异常情形）
    sessionreclaim.reconcile(now=t0 + 200, min_age=60)
    sessionreclaim.reconcile(now=t0 + 230, min_age=60)
    st = sessionreclaim.stats()
    check("[3.4] 同一 sid 回收两次计入 reap_dupes", st["reap_dupes"] == 1, repr(st))
    check("[3.5] 台账里该条 count=2",
          sessionreclaim.reaped_ledger()[0]["count"] == 2, repr(sessionreclaim.reaped_ledger()))


# ---------------------------------------------------------------- [4] 两条硬核对
def case_checks() -> None:
    print("\n[4] 对账的两条硬核对")
    reset_all()
    sessionreclaim.unregister_probe("SFTP")
    checks = sessalign.checks()
    check("[4.1] 干净状态四项全过",
          len(checks) == 4 and all(c["level"] == "ok" for c in checks), repr(checks))
    names = [c["name"] for c in checks]
    check("[4.2] 核对项名称固定",
          names == ["排队状态守恒", "会话登记守恒", "回收没有重复计数", "回收后没有重新出现"],
          repr(names))

    limits.register("x1", "SFTP", "erin", 1)
    limits.unregister("ghost")     # 注销一个不存在的 → 账不平
    checks = sessalign.checks()
    row = [c for c in checks if c["name"] == "会话登记守恒"][0]
    check("[4.3] 注销不存在的会话被点名", row["level"] == "warn" and "差" in row["text"], row["text"])

    sessionreclaim.register_probe("SFTP", lambda sid: False)
    t0 = time.time()
    sessionreclaim.reconcile(now=t0 + 100, min_age=60)
    sessionreclaim.reconcile(now=t0 + 130, min_age=60)
    limits.register("x1", "SFTP", "erin", 1)   # 被回收过的 sid 又回来了
    checks = sessalign.checks()
    row = [c for c in checks if c["name"] == "回收后没有重新出现"][0]
    check("[4.4] 回收后又登记被点名", row["level"] == "warn" and "x1" in row["text"], row["text"])


# ---------------------------------------------------------------- [5] 按账号对齐表
def case_rows_and_build() -> None:
    print("\n[5] 按账号对齐表与整页数据")
    reset_all()
    sessionreclaim.unregister_probe("SFTP")
    limits.register("y1", "SFTP", "frank", 1)
    limits.unregister("y1")
    limits.register("y2", "FTP", "frank", 1)
    table = sessalign.rows()
    row = [r for r in table if r["username"] == "frank"][0]
    check("[5.1] 行里登记−注销=在册",
          row["registered"] - row["unregistered"] == row["live"] and row["level"] == "ok", repr(row))
    check("[5.2] 行字段齐（排队三档 + 登记三档 + 回收）",
          all(k in row for k in ("waiting", "admitted", "rejected", "cancelled",
                                 "registered", "unregistered", "live", "reaped", "note")), repr(row))

    limits.unregister("ghost2")
    table = sessalign.rows()
    warn_rows = [r for r in table if r["level"] != "ok"]
    check("[5.3] 不平的账号排前面", not warn_rows or table[0]["level"] != "ok", repr(table[:1]))

    data = sessalign.build()
    check("[5.4] 汇总 warn 与 checks 一致",
          data["warn"] == sum(1 for c in data["checks"] if c["level"] != "ok"), repr(data["warn"]))
    check("[5.5] 有账不平时结论点名", "对不上" in data["conclusion"], data["conclusion"])
    check("[5.6] 页面声明只读", "不自动清理" in data["note"], data["note"])
    line = sessalign.summary_line()
    check("[5.7] 一行摘要前缀", line.startswith("会话对账："), line)


# ---------------------------------------------------------------- [6] 页面接线
def case_web() -> None:
    print("\n[6] 管理台页面与 JSON 接口")
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.web import create_app  # noqa: E402

    db.init_db()
    db.update_admin_password("admin", hash_password("AdminPass12345"))

    class FakeSFTP:
        max_sessions_global = 0

        def status(self):
            return {"running": False, "host": "127.0.0.1", "port": 2222,
                    "fingerprint": "-", "sessions": 0}

        def is_running(self):
            return False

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

    reset_all()
    limits.register("w1", "SFTP", "grace", 1)
    resp = client.get("/sessions-align")
    body = resp.get_data(as_text=True)
    check("[6.2] 对账页 200", resp.status_code == 200, resp.status_code)
    check("[6.3] 页内有标题与三条来源", "会话对账" in body and "两条硬核对" in body
          and "按账号对齐" in body, body[:200])
    check("[6.4] 页内有刚登记的账号", "grace" in body, "")
    check("[6.5] 侧栏有会话对账入口", 'href="/sessions-align"' in body, "")

    resp = client.get("/sessions-align.json")
    data = resp.get_json() or {}
    check("[6.6] JSON 200 且带 checks / rows",
          resp.status_code == 200 and "checks" in data and isinstance(data["rows"], list),
          resp.status_code)

    before = len(limits.snapshot())
    client.get("/sessions-align")
    check("[6.7] 打开对账页不动会话（只读）", len(limits.snapshot()) == before, before)


def main() -> int:
    case_session_counters()
    case_admission_outcomes()
    case_reap_ledger()
    case_checks()
    case_rows_and_build()
    case_web()
    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    if FAIL:
        print("失败项：" + "；".join(_FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
