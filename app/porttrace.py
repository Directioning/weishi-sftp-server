# -*- coding: utf-8 -*-
"""2.1.61 端口留痕三源合并：把三处各记一半的端口线索摆成一条时间线。

为什么做这个：62871 / 62872 那次事故之后，端口相关的线索越补越多，但散在三处——
``boot.json`` 里记「上次 / 本次实际监听与差异」（2.1.48–2.1.51）、审计里记
``port_changed``（服务自己发现端口变了）、审计里记 ``settings_update`` 的
「监听地址/端口变更：…」（2.1.51 保存设置时留的明细）。真要查「这次启动前后
端口是被谁、在什么时间改的」，得来回翻三个地方、还要自己对时间。

本模块只做**合并与排序**，把三源压成一张表：时间 / 来源 / 谁 / 内容。

口径（写死，改之前先想清楚）：

1. **只读**：不写审计、不改设置、不重启服务、不发告警；页面每次打开现算，不留状态；
2. **三源各认各的**，不互相顶替：boot.json 缺失时就说「只读到审计」，不拿审计
   冒充「本次启动的记账」；
3. ``settings_update`` 只收**带「监听」明细**的那些（2.1.51 起才有）；旧版只写
   「修改系统设置」的记录不入选——那是当时没记明细，不代表没改过，页面上要说清；
4. 结论三档与端口联动自检（2.1.56）同口径：``ok`` 没有改动 / ``warn`` 有改动
   待核对 / ``read`` 信息不足（没读到记账、或有段服务还没报到）；
5. 行数只截展示，不截判定：档位按**全部**留痕算，表里只显示最近若干条。
"""
from __future__ import annotations

import logging

log = logging.getLogger("porttrace")

LABELS = {"sftp": "SFTP", "ftp": "FTP", "web": "管理台"}
KEYS = ("sftp", "ftp", "web")

MAX_ROWS = 40            # 表里最多展示这么多行
AUDIT_MAX = 20           # 每类审计最多取这么多条（调用方查询用）

SOURCE_BOOT = "启动记账"
SOURCE_PORT = "端口差异"
SOURCE_SET = "改设置"

BADGE = {"ok": "badge-ok", "warn": "badge-warn", "read": "badge-read"}


def _clean_pairs(raw) -> dict:
    """把 boot.json 里的 ``{"sftp": "127.0.0.1:2222"}`` 压干净：只留三段、空值丢掉。"""
    out: dict = {}
    if not isinstance(raw, dict):
        return out
    for key in KEYS:
        value = raw.get(key)
        text = "" if value is None else str(value).strip()
        if text:
            out[key] = text[:64]
    return out


def _pairs_text(pairs: dict) -> str:
    if not pairs:
        return ""
    return " / ".join("%s %s" % (LABELS[key], pairs[key]) for key in KEYS if key in pairs)


def _keys_of(raw) -> list:
    """boot.json 里的 ``ports_reported`` / ``ports_pending`` 压成三段以内的键列表。"""
    out: list = []
    if not isinstance(raw, list):
        return out
    for item in raw:
        key = str(item or "").strip().lower()
        if key in KEYS and key not in out:
            out.append(key)
    return out


def _row(at, source: str, what: str, level: str = "ok", who: str = "", ip: str = "") -> dict:
    text = "" if what is None else str(what)
    return {"at": str(at or ""), "source": source, "what": text[:400],
            "level": level if level in BADGE else "read",
            "badge": BADGE.get(level, "badge-read"),
            "who": str(who or "")[:64], "ip": str(ip or "")[:64]}


def boot_rows(boot) -> list:
    """boot.json 那一源：上次实际监听、本次实际监听、本次还没报到的段、本次差异。

    全部键都读不出来时返回空列表（不编造「本次监听」）——调用方据此说「没读到记账」。
    """
    data = boot if isinstance(boot, dict) else {}
    if not data:
        return []
    rows: list = []
    at = str(data.get("ports_at") or "")
    prev_at = str(data.get("ports_prev_at") or "")
    effective = _clean_pairs(data.get("ports_effective"))
    # 只认明写的 baseline。2.1.51 及更早的 boot.json 没有 ports_baseline，那时的
    # ports_effective 代表「上一次」的值；可这份 boot.json 是**本次**启动写的，
    # 里面的 effective 可能是本次刚报到的值——拿它冒充「重启前」会把人带偏，宁可不显示。
    baseline = _clean_pairs(data.get("ports_baseline"))
    reported = _keys_of(data.get("ports_reported"))
    pending = [key for key in KEYS if key not in reported]
    has_state = isinstance(data.get("ports_reported"), list) or isinstance(
        data.get("ports_pending"), list)
    if baseline:
        rows.append(_row(prev_at, SOURCE_BOOT,
                         "重启前一次启动的实际监听：%s" % _pairs_text(baseline)))
    if effective:
        rows.append(_row(at, SOURCE_BOOT,
                         "本次启动的实际监听：%s" % _pairs_text(effective)))
    if has_state and pending:
        rows.append(_row(at, SOURCE_BOOT,
                         "本次启动还没报到：%s（那段服务没起来，或还在启动中）"
                         % "、".join(LABELS[key] for key in pending), "read"))
    changed = data.get("ports_changed")
    for item in (changed if isinstance(changed, list) else []):
        text = str(item or "").strip()
        if text:
            rows.append(_row(at, SOURCE_BOOT, "本次启动与上次不同：" + text, "warn"))
    return rows


def audit_rows(items) -> list:
    """审计那一源：``port_changed`` 全部收，``settings_update`` 只收带「监听」明细的。"""
    rows: list = []
    for rec in (items or []):
        if not isinstance(rec, dict):
            continue
        event = str(rec.get("event") or "").strip()
        detail = str(rec.get("detail") or "").strip()
        if not detail:
            continue
        at = str(rec.get("ts") or "")
        who = str(rec.get("username") or "")
        ip = str(rec.get("ip") or "")
        if event == "port_changed":
            rows.append(_row(at, SOURCE_PORT, detail, "warn", who, ip))
        elif event == "settings_update" and "监听" in detail:
            rows.append(_row(at, SOURCE_SET, detail, "warn", who, ip))
    return rows


def timeline(boot=None, audit=None, limit: int = MAX_ROWS) -> dict:
    """三源合并成一张表（新的在上）。

    :param boot: ``heartbeat.read_boot()`` 的结果；取不到就传 ``{}``
    :param audit: ``db.list_port_audit()`` 的结果（``port_changed`` 与带监听明细的
                  ``settings_update``）
    :param limit: 表里最多显示多少行（判定档位按全部留痕算，不受它影响）
    返回 ``rows`` / ``total`` / ``shown`` / ``counts`` / ``level`` / ``conclusion`` / ``note``
    """
    boot_list = boot_rows(boot)
    audit_list = audit_rows(audit)
    rows = boot_list + audit_list
    try:
        rows.sort(key=lambda row: (row.get("at") or "0"), reverse=True)
    except Exception:  # noqa: BLE001 - 排序出问题也不能把页面带崩
        log.debug("端口留痕排序失败", exc_info=True)
    total = len(rows)
    cap = int(limit) if str(limit).strip().lstrip("-").isdigit() else MAX_ROWS
    shown = rows[:max(1, cap)] if cap > 0 else rows
    warn = sum(1 for row in rows if row["level"] == "warn")
    read = sum(1 for row in rows if row["level"] == "read")
    counts = {"boot": len(boot_list), "audit": len(audit_list),
              "warn": warn, "read": read, "total": total}
    if not rows:
        level, conclusion = "read", "还没有端口留痕"
        note = ("本次启动的端口记账还没读到，审计里也没有端口相关记录（新装或刚清过日志时"
                "是正常的）。等下一次启动报到、或有人改过设置，这里就会有内容。")
    elif not boot_list:
        level = "warn" if warn else "read"
        conclusion = ("只有审计记录，没读到本次启动的记账" if not warn
                      else "审计里有 %d 条端口改动，但没读到本次启动的记账" % warn)
        note = "boot.json 缺失或还是旧格式，本次启动实际监听到什么是空的——不拿审计冒充记账。"
    elif warn:
        level, conclusion = "warn", "有 %d 条端口 / 监听改动，按时间看是谁改的" % warn
        note = ("三源已合并：boot.json 的重启前后监听、审计的 port_changed（服务自己发现端口变了）、"
                "审计的保存设置监听明细。只读，没有改任何设置。")
    else:
        level, conclusion = "ok", "三源都读到了，没有端口改动"
        note = ("三源已合并：boot.json 的重启前后监听、审计的 port_changed、审计的保存设置监听明细。"
                "只读，没有改任何设置。")
    if read and rows and level == "ok":
        level, conclusion = "read", "没有端口改动，但有 %d 条信息不足（看表里的「信息不足」行）" % read
    if audit_list or total:
        note += ("旧版审计只写「修改系统设置」、没带监听明细的那些不在本表内——那是当时没记，"
                 "不代表没改过。")
    return {
        "rows": shown,
        "total": total,
        "shown": len(shown),
        "counts": counts,
        "level": level,
        "conclusion": conclusion,
        "note": note,
    }
