# -*- coding: utf-8 -*-
"""2.1.60 回归测试：回收台账跨重启留存。

要点：
- 台账落一份小文件（``reclaim_ledger.json``，上限 200 条）进数据目录，重启后仍可对账；
- 每条记录带「写出它的进程启动时刻」，读回来的标成「重启前」，与「本进程」分开看；
- 只在真回收了会话之后写一次盘；写不进去只记日志，**回收照旧**；
- 文件缺失 / 被改坏 / 格式不对 → 当空台账，不当故障；
- 读回只做一次（防重复合并把回收次数算翻倍）；
- 对账页多一列「记录来自」，并说明台账文件位置与上限；整页仍只读。

运行：python tests/test_2160_recailledger.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="weishi-2160-ledger-"))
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


from app import limits  # noqa: E402
from app import recailledger  # noqa: E402
from app import sessionreclaim  # noqa: E402

LEDGER = TMP / recailledger.LEDGER_NAME


def rec(sid, count=1, last=None, own=None, protocol="sftp", username="u1",
        reason="gone", first=None) -> dict:
    now = last if last is not None else 1700000000.0
    return {"sid": sid, "protocol": protocol, "username": username, "reason": reason,
            "first": first if first is not None else now, "last": now,
            "count": count, "own": own if own is not None else recailledger.BOOT}


def wipe_file() -> None:
    for path in (LEDGER, LEDGER.with_name(LEDGER.name + ".tmp")):
        try:
            path.unlink()
        except OSError:
            pass


def fresh() -> None:
    """回到干净状态：内存台账清空、文件删掉、也不自动读盘。"""
    sessionreclaim.reset_for_tests()
    limits.clear()
    limits.reset_for_tests()
    wipe_file()


# --------------------------------------------------- [1] 台账文件层
def case_storage() -> None:
    print("\n[1] 台账文件：写盘 / 读回 / 坏文件 / 上限")
    fresh()
    info = recailledger.info()
    check("[1.1] 还没有文件时 info.exists 为假", info["exists"] is False, str(info))
    check("[1.2] info 给出文件名与上限",
          info["name"] == "reclaim_ledger.json" and info["max"] == 200, str(info))

    ok = recailledger.save({s["sid"]: s for s in [rec("a"), rec("b", count=3)]})
    check("[1.3] 写盘返回 True", ok is True, "")
    check("[1.4] 文件真的落在数据目录下", LEDGER.exists(), str(LEDGER))
    check("[1.5] info.exists 变真、大小大于 0",
          recailledger.info()["exists"] is True and recailledger.info()["size"] > 0, "")

    back = recailledger.load()
    check("[1.6] 读回两条", sorted(back) == ["a", "b"], str(sorted(back)))
    check("[1.7] 字段原样回来（次数 / 首次 / 最后 / 来源）",
          back["b"]["count"] == 3 and back["b"]["first"] == 1700000000.0
          and back["b"]["last"] == 1700000000.0 and back["b"]["own"] == recailledger.BOOT,
          str(back.get("b")))
    check("[1.8] 协议名统一成大写", back["a"]["protocol"] == "SFTP", str(back.get("a")))

    payload = json.loads(LEDGER.read_text(encoding="utf-8"))
    check("[1.9] 文件带版本与写盘进程时刻",
          payload.get("version") == 1 and float(payload.get("boot") or 0) == recailledger.BOOT,
          str(payload.get("version")))

    # 明显坏掉的记录丢掉
    ok2 = recailledger.save({"": rec(""), "no-last": {"sid": "x", "last": "abc"},
                             "bad": "not-a-dict", "good": rec("good")})
    check("[1.10] 无 sid / 时间非法 / 非字典的记录被丢掉", ok2 is True, "")
    back2 = recailledger.load()
    check("[1.11] 只留下好的那条", sorted(back2) == ["good"], str(sorted(back2)))

    # 字段裁剪
    recailledger.save({"long": rec("long", username="u" * 200, protocol="ftp" * 30,
                                   reason="r" * 100)})
    long_rec = recailledger.load()["long"]
    check("[1.12] 账号 / 协议 / 原因都按上限裁剪",
          len(long_rec["username"]) == 64 and len(long_rec["protocol"]) == 16
          and len(long_rec["reason"]) == 32, str(long_rec))

    # 上限
    many = {"s%d" % i: rec("s%d" % i, last=1700000000.0 + i) for i in range(205)}
    recailledger.save(many)
    kept = recailledger.load()
    check("[1.13] 超过上限按最旧先丢，只留 200 条", len(kept) == 200, str(len(kept)))
    check("[1.14] 丢掉的是最早那 5 条",
          "s0" not in kept and "s4" not in kept and "s5" in kept and "s204" in kept, "")

    # 坏文件
    LEDGER.write_text("这不是 JSON", encoding="utf-8")
    check("[1.15] 文件坏掉时当空台账，不抛异常", recailledger.load() == {}, "")
    LEDGER.write_text("[1, 2, 3]", encoding="utf-8")
    check("[1.16] 文件是个数组也当空台账", recailledger.load() == {}, "")
    LEDGER.write_text(json.dumps({"version": 1, "items": []}), encoding="utf-8")
    check("[1.17] items 不是字典也当空台账", recailledger.load() == {}, "")

    # 写不进去
    blocker = TMP / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    old_dir = recailledger.DATA_DIR
    try:
        recailledger.DATA_DIR = blocker
        check("[1.18] 写不进去时返回 False（不抛）",
              recailledger.save({"a": rec("a")}) is False, "")
    finally:
        recailledger.DATA_DIR = old_dir

    check("[1.19] size_text 是人话", recailledger._size_text(512) == "512 B"
          and recailledger._size_text(2048).endswith("KB"), "")


# --------------------------------------------------- [2] 合并
def case_merge() -> None:
    print("\n[2] 合并：文件里的旧记录怎么进内存台账")
    fresh()
    recailledger.save({"old": rec("old", count=2, last=1700000000.0, own=1.0)})

    store: dict[str, dict] = {}
    result = recailledger.merge_into(store)
    check("[2.1] 空台账合并：载入 1 条", result["loaded"] == 1 and result["merged"] == 1,
          str(result))
    check("[2.2] 记录进了内存台账", "old" in store, str(sorted(store)))
    check("[2.3] 文件里的来源时刻原样保留（仍是上一次进程）",
          store["old"]["own"] == 1.0, str(store["old"].get("own")))

    # 同一 sid：本进程也回收过它一次
    fresh()
    recailledger.save({"old": rec("old", count=2, last=1700000000.0, first=1690000000.0,
                                  own=1.0)})
    store = {"old": {"sid": "old", "protocol": "SFTP", "username": "u1", "reason": "gone",
                     "first": 1700000000.0, "last": 1700000100.0, "count": 1,
                     "own": recailledger.BOOT}}
    result = recailledger.merge_into(store)
    check("[2.4] 同 sid 合并：次数相接（1 + 2）", store["old"]["count"] == 3,
          str(store["old"]))
    check("[2.5] 首次时间取更早的那个", store["old"]["first"] == 1690000000.0,
          str(store["old"]["first"]))
    check("[2.6] 来源改回本进程（这次确实又回收了一次）",
          store["old"]["own"] == recailledger.BOOT, str(store["old"]["own"]))
    check("[2.7] 合并计数对", result["merged"] == 1, str(result))

    # 不同 sid 都保留
    fresh()
    recailledger.save({"a": rec("a"), "b": rec("b")})
    store = {"c": {"sid": "c", "last": 1700000500.0, "count": 1, "own": recailledger.BOOT}}
    recailledger.merge_into(store)
    check("[2.8] 内存里已有的另一条不受影响", sorted(store) == ["a", "b", "c"], str(sorted(store)))

    # 文件不存在
    fresh()
    check("[2.9] 文件不存在时载入 0 条", recailledger.merge_into({})["loaded"] == 0, "")

    # 合并后超上限
    fresh()
    recailledger.save({"s%d" % i: rec("s%d" % i, last=1700000000.0 + i) for i in range(200)})
    store = {"mem": {"sid": "mem", "last": 1700009999.0, "count": 1, "own": recailledger.BOOT}}
    result = recailledger.merge_into(store)
    check("[2.10] 合并后仍守住上限 200 条", len(store) == 200, str(len(store)))
    check("[2.11] 丢掉的是最旧那条", result["trimmed"] == 1 and "s0" not in store,
          str(result))


# --------------------------------------------------- [3] 回收器接线
def case_wiring() -> None:
    print("\n[3] 回收器：启动读一次、来源标记、统计")
    fresh()
    recailledger.save({"old": rec("old", count=2, last=1700000000.0, own=1.0)})

    check("[3.1] reset 之后不自动读盘（用例间不互相串）",
          sessionreclaim.reaped_ledger() == [], str(sessionreclaim.reaped_ledger()))

    # 模拟「进程刚起来」：把读过标记复位
    sessionreclaim._ledger_loaded = False
    items = sessionreclaim.reaped_ledger()
    check("[3.2] 起来后第一次取台账就把文件读回来", len(items) == 1, str(len(items)))
    check("[3.3] 读回来的记录标成「重启前」",
          items[0]["stale"] is True and items[0]["when_text"] == "重启前", str(items[0]))
    check("[3.4] 次数原样（2 次）", items[0]["count"] == 2, str(items[0]["count"]))

    # 再取一次：不能再读盘，否则次数会翻倍
    again = sessionreclaim.reaped_ledger()
    check("[3.5] 再取一次不会重复合并（次数仍是 2）", again[0]["count"] == 2, str(again[0]))

    st = sessionreclaim.stats()
    check("[3.6] 统计里带台账文件状态",
          isinstance(st.get("ledger_file"), dict)
          and st["ledger_file"]["name"] == "reclaim_ledger.json", str(st.get("ledger_file")))
    check("[3.7] 统计里点数出「几条来自重启前」", st["ledger_history"] == 1,
          str(st.get("ledger_history")))
    check("[3.8] 本进程回收数仍然是 0（不拿历史充数）", st["reaped"] == 0, str(st["reaped"]))

    # 本进程新回收的记录不带 stale
    fresh()
    sessionreclaim._reaped_ledger["mine"] = {
        "sid": "mine", "protocol": "SFTP", "username": "u2", "reason": "gone",
        "first": 1700000000.0, "last": 1700000100.0, "count": 1,
        "own": recailledger.BOOT}
    mine = sessionreclaim.reaped_ledger()
    check("[3.9] 本进程回收的记录标成「本进程」",
          mine[0]["stale"] is False and mine[0]["when_text"] == "本进程", str(mine[0]))
    check("[3.10] 历史计数这时是 0", sessionreclaim.stats()["ledger_history"] == 0, "")

    # 强制重读接口
    recailledger.save({"old": rec("old", count=1, last=1700000005.0, own=1.0)})
    res = sessionreclaim.reload_ledger_from_disk()
    check("[3.11] 强制重读接口能再读一次", res["loaded"] == 1, str(res))
    check("[3.12] 重读后历史条数是 1", sessionreclaim.stats()["ledger_history"] == 1, "")


# --------------------------------------------------- [4] 回收后写盘
def _register(sid, proto="SFTP", username="u1", age=300.0):
    limits.register(sid, proto, username, 1)
    with limits._sess_lock:
        if sid in limits._sessions:
            limits._sessions[sid][3] = time.time() - age


def case_reconcile() -> None:
    print("\n[4] 回收一轮之后才写盘；写不进去也不影响回收")
    fresh()

    _register("ghost-1")
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    r1 = sessionreclaim.reconcile()
    check("[4.1] 第一轮只记一笔，不回收", r1["reaped"] == [] and limits.counts()["all"] == 1,
          str(r1))
    check("[4.2] 还没回收过就不写台账文件", not LEDGER.exists(), str(LEDGER))

    r2 = sessionreclaim.reconcile()
    check("[4.3] 第二轮回收掉", len(r2["reaped"]) == 1, str(r2))
    check("[4.4] 回收之后台账文件出现", LEDGER.exists(), str(LEDGER))
    saved = recailledger.load()
    check("[4.5] 文件里就是刚回收的那条", "ghost-1" in saved, str(sorted(saved)))
    check("[4.6] 次数 1、来源是本进程",
          saved["ghost-1"]["count"] == 1 and saved["ghost-1"]["own"] == recailledger.BOOT,
          str(saved.get("ghost-1")))

    # 同一条再被回收一次（模拟再次出现）→ 次数入文件
    _register("ghost-1")
    sessionreclaim.reconcile()
    sessionreclaim.reconcile()
    saved = recailledger.load()
    check("[4.7] 同一 sid 再次被回收 → 文件里的次数变 2",
          saved["ghost-1"]["count"] == 2, str(saved.get("ghost-1")))
    check("[4.8] 内存里也记了重复回收", sessionreclaim.stats()["reap_dupes"] == 1, "")

    # 没有回收的轮次不写盘
    fresh()
    _register("young", age=5.0)
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    sessionreclaim.reconcile()
    check("[4.9] 没有回收的轮次不写盘", not LEDGER.exists(), str(LEDGER))

    # 写不进去：回收照旧
    fresh()
    _register("ghost-2")
    sessionreclaim.register_probe("SFTP", lambda sid: False)
    blocker = TMP / "blocker2.txt"
    blocker.write_text("x", encoding="utf-8")
    old_dir = recailledger.DATA_DIR
    try:
        recailledger.DATA_DIR = blocker
        sessionreclaim.reconcile()
        r = sessionreclaim.reconcile()
    finally:
        recailledger.DATA_DIR = old_dir
    check("[4.10] 台账写不进去，回收照样完成",
          len(r["reaped"]) == 1 and limits.counts()["all"] == 0, str(r))
    check("[4.11] 写不进去时内存台账仍有这条",
          sessionreclaim.reaped_ledger()[0]["sid"] == "ghost-2", "")
    sessionreclaim.unregister_probe("SFTP")


# --------------------------------------------------- [5] 对账页
def case_web() -> None:
    print("\n[5] 会话对账页：记录来自哪一次进程")
    from app.security import LoginGuard, hash_password  # noqa: E402
    from app.web import create_app  # noqa: E402
    from app import database as db  # noqa: E402

    db.init_db()
    db.update_admin_password("admin", hash_password("AdminPass12345"))

    fresh()
    # 一条「重启前」+ 一条「本进程」
    recailledger.save({"hist": rec("hist", count=1, last=1700000000.0, own=1.0)})
    sessionreclaim._ledger_loaded = False
    sessionreclaim.reaped_ledger()          # 触发读回
    sessionreclaim._reaped_ledger["mine"] = {
        "sid": "mine", "protocol": "SFTP", "username": "u2", "reason": "gone",
        "first": 1700000200.0, "last": 1700000200.0, "count": 1,
        "own": recailledger.BOOT}

    class FakeSFTP:
        max_sessions_global = 0

        def status(self):
            return {"running": True, "host": "127.0.0.1", "port": 2222, "fingerprint": "-",
                    "sessions": 0, "started_at": "", "uptime_seconds": 0,
                    "uptime_text": "0天 00:00:00", "logins_24h": 0}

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
            return {"running": True, "host": "127.0.0.1", "port": 2121, "sessions": 0,
                    "uptime_text": "0天 00:00:00"}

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
    check("[5.1] 登录成功", resp.status_code in (302, 303), resp.status_code)

    size_before = LEDGER.stat().st_size
    before = db.get_setting("sftp_port")
    resp = client.get("/sessions-align")
    body = resp.get_data(as_text=True)
    check("[5.2] 对账页 200", resp.status_code == 200, resp.status_code)
    check("[5.3] 台账表多了一列「记录来自」", "记录来自" in body, "")
    check("[5.4] 两条记录的来源分得清（重启前 / 本进程）",
          "重启前" in body and "本进程" in body, "")
    check("[5.5] 页面写明台账已落文件", "台账已落文件" in body, "")
    check("[5.6] 页面上有台账文件名与上限",
          "reclaim_ledger.json" in body and "上限 200 条" in body, "")
    check("[5.7] 徽标写清是「本进程」累计", "条（本进程）" in body, "")
    check("[5.8] 只读：台账文件没被页面改写", LEDGER.stat().st_size == size_before, "")
    check("[5.9] 只读：端口设置没被改", db.get_setting("sftp_port") == before, "")


# --------------------------------------------------- [6] 既有口径没被改
def case_compat() -> None:
    print("\n[6] 兼容：既有字段与 2.1.59 的表述都没被改")
    fresh()
    sessionreclaim._reaped_ledger["x"] = {
        "sid": "x", "protocol": "SFTP", "username": "u1", "reason": "gone",
        "first": 1700000000.0, "last": 1700000000.0, "count": 1, "own": recailledger.BOOT}
    item = sessionreclaim.reaped_ledger()[0]
    check("[6.1] 台账原有字段一个没少",
          all(k in item for k in ("sid", "protocol", "username", "reason",
                                  "first", "last", "count")), str(sorted(item)))
    check("[6.2] 新增的只有「来源」两字段",
          item["stale"] is False and item["when_text"] == "本进程", str(item))

    from app import sessalign  # noqa: E402
    data = sessalign.build(limit=0)
    check("[6.3] 对账页数据里带台账文件信息",
          (data.get("ledger_info") or {}).get("name") == "reclaim_ledger.json", "")
    check("[6.4] 2.1.59 的一行摘要口径没变",
          sessalign.summary_line().startswith("会话对账："), sessalign.summary_line())

    st = sessionreclaim.stats()
    check("[6.5] 回收器统计原有键都在",
          all(k in st for k in ("checks", "reaped", "reasons", "peer_evidence",
                                "ledger_size", "reap_dupes")), str(sorted(st)))
    check("[6.6] 台账上限仍是 200", sessionreclaim._REAPED_LEDGER_MAX == 200, "")


def main() -> int:
    case_storage()
    case_merge()
    case_wiring()
    case_reconcile()
    case_web()
    case_compat()
    print("\n合计 %d 项，失败 %d 项" % (PASS + FAIL, FAIL))
    if FAIL:
        print("失败项：" + "；".join(_FAILED))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
