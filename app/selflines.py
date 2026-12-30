# -*- coding: utf-8 -*-
"""2.1.59 三项自检的一行摘要：接进体检页与健康日报。

2.1.53 的设置项自检、2.1.54 的会话对账、2.1.56 的端口核对，各自都有 ``summary_line()``，
但以前没有统一出口：要看这三件事得分别打开三个页面，日报里更是一个字都没有。
结果就是「设置被改歪了」「账对不上」「端口对不上」这三类最容易被忽视的问题，
只有主动去翻页面才看得到。

本模块只做汇总，**不新增判据、不新增告警**：

- 三行：设置项自检 / 会话对账 / 端口核对，每行一句话（文案与各自的 ``summary_line()``
  完全一致，用例逐条比对，防止将来各写各的）；
- 每行一个档位：``ok``（正常）/ ``warn``（点名了）/ ``read``（这一项本次算不出来，
  不去猜，也不当成问题）；
- 进日报时只放**弱提示**一列（``notes``），**不进 ``warnings``**——也就是说这三项
  不改变当天日报的 ok 结论。它们本来就只是「值得看一眼」，不是故障。

只读：不修设置、不清会话、不改端口、不写库、不写文件；任何一项自己出错都只让那一行
变成「取不到」，不会把整个体检页或整篇日报带崩。
"""
from __future__ import annotations

import logging
from datetime import datetime

log = logging.getLogger("selflines")

ORDER = ("settings", "sessalign", "portlink")
LABELS = {"settings": "设置项自检", "sessalign": "会话对账", "portlink": "端口核对"}
BADGES = {"ok": "badge-ok", "warn": "badge-warn", "read": "badge-read"}
PROTOCOLS = ("sftp", "ftp", "web")


def _row(key: str, text: str, level: str, detail: str = "") -> dict:
    """一行结论。``detail`` 是点名到的具体项（设置键 / 核对名 / 协议名），没有就空串。"""
    return {"key": key, "label": LABELS[key], "text": str(text or ""),
            "level": level, "badge": BADGES.get(level, "badge-read"),
            "detail": str(detail or "")}


def settings_line(values: dict | None = None) -> dict:
    """设置项自检（2.1.53）：13 项当前值 vs 建议区间，偏差时点名到设置键。"""
    try:
        from . import settingscheck
        snap = settingscheck.snapshot(values)
        keys = [str(item.get("key")) for item in (snap.get("items") or [])
                if item.get("level") != "ok"]
        text = "设置项自检：%s" % (snap.get("conclusion") or "取不到结论")
        if keys:
            text += "（%s）" % "、".join(keys)
        return _row("settings", text, "warn" if keys else "ok", "、".join(keys))
    except Exception:  # noqa: BLE001 - 自检自己出错只让这一行变成「取不到」
        log.debug("设置项自检摘要算不出", exc_info=True)
        return _row("settings", "设置项自检：取不到", "read")


def sessalign_line(now=None) -> dict:
    """会话对账（2.1.54）：三条来源两条硬核对，对不上时点名到核对项。"""
    try:
        from . import sessalign
        data = sessalign.build(now=now, limit=0)
        names = [str(item.get("name")) for item in (data.get("checks") or [])
                 if item.get("level") != "ok"]
        text = "会话对账：%s" % (data.get("conclusion") or "取不到结论")
        if names:
            text += "（%s）" % "、".join(names)
        return _row("sessalign", text, "warn" if names else "ok", "、".join(names))
    except Exception:  # noqa: BLE001
        log.debug("会话对账摘要算不出", exc_info=True)
        return _row("sessalign", "会话对账：取不到", "read")


def portlink_line(result: dict | None = None) -> dict:
    """端口核对（2.1.56）：传 ``portlink.check()`` 的结果；没传就只报「取不到」。"""
    try:
        from . import portlink
        data = result if isinstance(result, dict) else None
        level = str((data or {}).get("level") or "")
        if level not in ("ok", "warn", "read"):
            level = "read"
        return _row("portlink", portlink.summary_line(data), level,
                    "、".join(str(name) for name in (data or {}).get("warn") or []))
    except Exception:  # noqa: BLE001
        log.debug("端口核对摘要算不出", exc_info=True)
        return _row("portlink", "端口核对：取不到", "read")


def listen_from_boot(boot: dict | None = None) -> dict:
    """把 ``boot.json`` 记下的实际监听（``ports_effective``）还原成 ``check()`` 要的形状。

    日报跑在维护线程里，没有请求上下文、也拿不到服务实例的 ``status()``；本次启动
    实际监听的地址端口只有 ``boot.json`` 这一处有。解析不出来就不猜：那一协议直接
    不出现，``check()`` 会按「服务没运行」给「信息不足」。
    """
    data = boot if isinstance(boot, dict) else {}
    effective = data.get("ports_effective")
    if not isinstance(effective, dict):
        return {}
    reported = data.get("ports_reported")
    done = {str(k).strip().lower() for k in reported if str(k)} \
        if isinstance(reported, list) else set()
    out: dict = {}
    for proto in PROTOCOLS:
        text = str(effective.get(proto) or "").strip()
        if not text:
            continue
        host, _, port_text = text.rpartition(":")
        if not port_text.isdigit():
            continue
        port = int(port_text)
        if not 1 <= port <= 65535:
            continue
        out[proto] = {"host": host or "", "port": port, "running": proto in done}
    return out


def portlink_result(settings: dict | None = None, listening: dict | None = None,
                    clients: dict | None = None, boot: dict | None = None) -> dict | None:
    """算一次端口核对；算不出来返回 ``None``（那一行就只报「取不到」）。"""
    try:
        from . import portlink
        return portlink.check(settings or {}, listening or {}, clients, boot=boot or {})
    except Exception:  # noqa: BLE001
        log.debug("端口联动自检算不出来", exc_info=True)
        return None


def summary(portlink_data: dict | None = None, values: dict | None = None,
            now=None) -> dict:
    """体检页与日报共用的一份：三行 + 一句总评。

    ``portlink_data`` 请传 ``portlink.check()`` 的结果（体检页有请求上下文，能拿到
    管理台客户端端口）；日报侧用 ``portlink_result(boot=...)`` 现算或直接不传。
    """
    rows = [settings_line(values), sessalign_line(now), portlink_line(portlink_data)]
    warn_rows = [row for row in rows if row["level"] == "warn"]
    read_rows = [row for row in rows if row["level"] == "read"]
    ts = now or datetime.now()
    if warn_rows:
        conclusion = "%d 项需要看一眼：%s" % (
            len(warn_rows), "、".join(row["label"] for row in warn_rows))
    elif read_rows:
        conclusion = "能看的都正常，另有 %d 项本次算不出来" % len(read_rows)
    else:
        conclusion = "三项自检都正常"
    return {
        "lines": rows,
        "warn": len(warn_rows),
        "read": len(read_rows),
        "ok": not warn_rows,
        "conclusion": conclusion,
        "checked_at": ts.strftime("%Y-%m-%d %H:%M:%S"),
        "note": "三项都只读：不修设置、不清理会话、不改端口；偏差只在这里点名，不另发告警。",
    }


def notes(info: dict | None = None) -> list[str]:
    """给日报用的弱提示：只取点名了的那几行，全正常时一条都不占。"""
    data = info if isinstance(info, dict) else summary()
    out = []
    for row in data.get("lines") or []:
        if row.get("level") == "warn":
            out.append(str(row.get("text") or "")[:120])
    return out


def for_page(sftp_status: dict | None = None, ftp_status: dict | None = None,
             web_host: str = "", web_port=None, boot: dict | None = None) -> dict:
    """体检页入口：用服务实例的实时状态算端口核对，再汇总三行。

    调用方（体检页）手上正好有 SFTP / FTP 的 ``status()`` 与本请求的 ``SERVER_PORT``，
    等于「实际监听」与「管理台客户端端口」都是真的，不用去读 ``boot.json`` 猜。
    """
    sftp = sftp_status if isinstance(sftp_status, dict) else {}
    ftp = ftp_status if isinstance(ftp_status, dict) else {}
    try:
        from . import portlink
        clients = {"sftp": portlink.last("sftp"), "ftp": portlink.last("ftp"),
                   "web": {"port": web_port}}
    except Exception:  # noqa: BLE001
        log.debug("读取客户端端口记录失败", exc_info=True)
        clients = {}
    listening = {
        "sftp": {"host": sftp.get("host"), "port": sftp.get("port"),
                 "running": bool(sftp.get("running"))},
        "ftp": {"host": ftp.get("host"), "port": ftp.get("port"),
                "running": bool(ftp.get("running"))},
        "web": {"host": web_host, "port": web_port, "running": True},
    }
    try:
        from . import database as db
        settings = db.get_settings()
    except Exception:  # noqa: BLE001
        log.debug("读取设置失败（端口核对按取不到处理）", exc_info=True)
        settings = {}
    data = portlink_result(settings, listening, clients, boot)
    return summary(portlink_data=data)
