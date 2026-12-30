# -*- coding: utf-8 -*-
"""2.1.54（ROADMAP）：会话回收与准入排队的联动核对。

现场最难查的一类问题不是「报错」，而是「账对不上」：明明没人连却提示并发已满、
排队取消的会话到底有没有留下残留、同一条会话会不会被算了两次。这三件事分别发生在
三个地方，各自有各自的计数，以前没人把它们摆到一张表上：

1. **准入排队**（`app/limits.py`）：进入 / 放行 / 超时 / 取消 / 正在排队；
2. **会话登记**（`app/limits.py`）：累计登记 / 累计注销 / 现在还在；
3. **会话回收**（`app/sessionreclaim.py`）：按什么原因回收了多少条、最近回收了哪几条。

本模块只做两件事：**对齐陈列** + **两条硬核对**。

两条硬核对都只报事实、不做推断：

- **守恒**：`进入 = 放行 + 超时 + 取消 + 在排`，`累计登记 − 累计注销 = 现在还在`。
  前者不平说明排队状态机有一次出口没走完；后者不平说明有人注销了根本不存在的会话
  （或同一 sid 登记了两次，把并发名额算重）。
- **重复**：同一 sid 被回收两次，或被回收过却仍然出现在登记表里。sid 是每条连接
  生成的，理论上不会复用，出现就说明账本里真有重复条目。

口径说明（为什么只做这两条）：稳定性优先，任何「根据计数推断出幽灵会话并自动清理」
的做法都可能误伤正在握手或正在传输的会话；2.1.38 的回收器已经负责清理，这里只负责
让人一眼看出来对不对。
"""
from __future__ import annotations

from datetime import datetime

from . import limits, recailledger, sessionreclaim

# 对账表最多列多少行（按问题优先、其次按活跃度排序）
ROW_LIMIT = 60


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _check(name: str, level: str, text: str, **extra) -> dict:
    row = {"name": name, "level": level, "text": text}
    row.update(extra)
    return row


def checks(adm: dict | None = None, sess: dict | None = None,
           rec: dict | None = None, live_sids=None, ledger=None) -> list[dict]:
    """两条硬核对：状态守恒 + 重复计数。只报事实，判 level=ok / warn。"""
    adm = limits.admission_stats() if adm is None else adm
    sess = limits.session_totals() if sess is None else sess
    rec = sessionreclaim.stats() if rec is None else rec
    if live_sids is None:
        live_sids = [str(item.get("sid")) for item in limits.snapshot()]
    if ledger is None:
        ledger = sessionreclaim.reaped_ledger(limit=200)

    out: list[dict] = []

    entered = _int(adm.get("entered"))
    waiting = _int(adm.get("waiting"))
    exited = _int(adm.get("admitted")) + _int(adm.get("rejected")) + _int(adm.get("cancelled"))
    diff = entered - exited - waiting
    out.append(_check(
        "排队状态守恒",
        "ok" if diff == 0 else "warn",
        ("进入 %d = 放行 %d + 超时 %d + 取消 %d + 在排 %d"
         % (entered, _int(adm.get("admitted")), _int(adm.get("rejected")),
            _int(adm.get("cancelled")), waiting))
        if diff == 0 else
        ("进入 %d ≠ 放行+超时+取消+在排 = %d，差 %d 条：有一次排队的出口没走完，"
         "翻「准入排队」日志对一下" % (entered, exited + waiting, diff)),
        entered=entered, exited=exited, waiting=waiting, diff=diff))

    reg, unreg, live = _int(sess.get("registered")), _int(sess.get("unregistered")), \
        _int(sess.get("live"))
    unknown = _int(sess.get("unknown_unreg"))
    sess_diff = reg - unreg - live
    detail = "累计登记 %d − 累计注销 %d = %d，现在在册 %d" % (reg, unreg, reg - unreg, live)
    if sess_diff or unknown:
        detail += "；其中 %d 次注销的是已经不存在的会话（重复注销会放掉别人的名额）" % unknown
    out.append(_check(
        "会话登记守恒", "ok" if sess_diff == 0 else "warn",
        detail if sess_diff == 0 else (detail + "，差 %d 条账不平" % sess_diff),
        registered=reg, unregistered=unreg, live=live, diff=sess_diff,
        unknown_unreg=unknown))

    dupes = _int(rec.get("reap_dupes"))
    out.append(_check(
        "回收没有重复计数",
        "ok" if dupes == 0 else "warn",
        "回收台账里没有同一 sid 被回收两次" if dupes == 0 else
        ("回收台账里同一 sid 被回收了 %d 次（sid 每条连接唯一，出现即重复）" % dupes),
        reap_dupes=dupes))

    live_set = {str(s) for s in live_sids}
    again = sorted({str(item.get("sid")) for item in ledger} & live_set)
    out.append(_check(
        "回收后没有重新出现",
        "ok" if not again else "warn",
        "被回收的会话都没有回到登记表" if not again else
        ("被回收过的 sid 又出现在登记表里：%s" % "、".join(again[:5])),
        sids=again[:20]))
    return out


def rows(adm: dict | None = None, sess: dict | None = None,
         rec: dict | None = None, limit: int = ROW_LIMIT) -> list[dict]:
    """按账号把三条来源摊成一张表；没有账号归属的计数只进汇总，不编造行。"""
    adm = limits.admission_stats() if adm is None else adm
    sess = limits.session_totals() if sess is None else sess
    if rec is None:
        rec = sessionreclaim.stats()
    ledger = sessionreclaim.reaped_ledger(limit=200)

    live_by_user: dict[str, int] = {}
    for item in limits.snapshot():
        user = str(item.get("username") or "")
        live_by_user[user] = live_by_user.get(user, 0) + 1
    reaped_by_user: dict[str, int] = {}
    for item in ledger:
        user = str(item.get("username") or "")
        reaped_by_user[user] = reaped_by_user.get(user, 0) + 1

    adm_out = adm.get("by_user_outcome") or {}
    adm_wait = adm.get("by_user") or {}
    sess_users = sess.get("by_user") or {}

    names = sorted({str(u) for u in list(adm_out) + list(adm_wait) + list(sess_users)
                    + list(live_by_user) + list(reaped_by_user) if str(u)})
    out: list[dict] = []
    for name in names:
        oc = adm_out.get(name) or {}
        sr = sess_users.get(name) or {}
        registered = _int(sr.get("registered"))
        unregistered = _int(sr.get("unregistered"))
        live = _int(live_by_user.get(name))
        balance = registered - unregistered - live
        row = {
            "username": name,
            "waiting": _int(adm_wait.get(name)),
            "admitted": _int(oc.get("admitted")),
            "rejected": _int(oc.get("rejected")),
            "cancelled": _int(oc.get("cancelled")),
            "registered": registered,
            "unregistered": unregistered,
            "live": live,
            "reaped": _int(reaped_by_user.get(name)),
            "level": "ok" if balance == 0 else "warn",
        }
        row["note"] = ("登记−注销=在册，对得上" if balance == 0
                       else "登记 %d − 注销 %d ≠ 在册 %d，差 %d 条"
                            % (registered, unregistered, live, balance))
        out.append(row)
    # 有问题的账号排前面，其次按活跃度（登记 + 排队），最后按名字
    out.sort(key=lambda r: (0 if r["level"] != "ok" else 1,
                            -(r["registered"] + r["admitted"] + r["waiting"]), r["username"]))
    limit = max(0, int(limit or 0))
    return out[:limit] if limit else out


def build(now=None, limit: int = ROW_LIMIT) -> dict:
    """整页数据：三条来源汇总 + 每条核对 + 每账号对齐表。"""
    adm = limits.admission_stats()
    sess = limits.session_totals()
    rec = sessionreclaim.stats()
    ledger = sessionreclaim.reaped_ledger(limit=50)
    live_sids = [str(item.get("sid")) for item in limits.snapshot()]
    check_rows = checks(adm=adm, sess=sess, rec=rec, live_sids=live_sids,
                        ledger=sessionreclaim.reaped_ledger(limit=200))
    warn = sum(1 for row in check_rows if row["level"] != "ok")
    table = rows(adm=adm, sess=sess, rec=rec, limit=limit)
    ts = now or datetime.now()
    return {
        "adm": adm,
        "sess": sess,
        "rec": rec,
        "ledger": ledger,
        # 2.1.60：台账已落文件，页面要能说清「存在哪、多大、上限多少」
        "ledger_info": recailledger.info(),
        "checks": check_rows,
        "rows": table,
        "warn": warn,
        "total_checks": len(check_rows),
        "checked_at": ts.strftime("%Y-%m-%d %H:%M:%S"),
        "conclusion": ("三条来源对得上（%d 项核对全过）" % len(check_rows)) if not warn else
                      ("%d 项核对对不上（共 %d 项），看下面点名的那条" % (warn, len(check_rows))),
        "note": "本页只做对齐与两条硬核对，不自动清理任何会话；清理仍由会话回收器负责。",
    }


def summary_line(now=None) -> str:
    """一行字，给日报 / 体检页引用（2.1.59 再接线）。"""
    data = build(now=now, limit=0)
    if not data["warn"]:
        return "会话对账：%s" % data["conclusion"]
    names = [row["name"] for row in data["checks"] if row["level"] != "ok"]
    return "会话对账：%s（%s）" % (data["conclusion"], "、".join(names))
