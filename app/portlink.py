# -*- coding: utf-8 -*-
"""2.1.56 端口联动自检：设置值 / 实际监听 / 客户端最近连的端口，摆在一起看。

为什么做这个：62871 / 62872 那次事故，现场只看到「客户端连不上」，要拼出全貌得
翻 ``boot.json``、翻审计、再去问客户端连的是哪个端口。这三样其实都在手上，只是
分散在三个地方。本模块把它们摆到一张小表上，一眼看出是哪一环对不上：

- **设置值**：``settings`` 里 sftp / ftp / web 的 host + port（``db.get_settings()``
  已合并出厂默认值，等于下次重启会用的值）；
- **实际监听**：服务实例**真正绑上去**的 host + port（SFTP/FTP 取 ``status()``，
  管理台取本进程 web server 的 bind）；服务没运行就没有实际监听；
- **客户端最近连的**：最近一次接受连接时，对端连到的**本机端口**——本地端口才是
  客户端填的那个号，对端的源端口每次都变，没有诊断价值。管理台直接用当前这次
  HTTP 请求的 ``SERVER_PORT``，那就是管理员浏览器此刻连着的端口。

口径（写死，别改，改之前先想清楚）：

1. 只读：不改任何设置、不重启任何服务、不写审计、不发告警；
2. 只比对端口号与主机，不做连通性探测（真去连一次会把「还没起来」变成「拒绝连接」，
   在低配 Win7 机器上还会留下超时线程）；
3. 结论只三档：一致（ok）/ 有差异待核对（warn）/ 信息不足（read）——「没客户端连过」
   是信息不足，不是差异，别把它算成故障；
4. 客户端端口是本进程内记的，服务重启后清零，页面上写清「本次启动以来」。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

log = logging.getLogger("portlink")

# 只认这三个协议；键名与 settings 里的前缀一致
PROTOCOLS = ("sftp", "ftp", "web")
LABELS = {"sftp": "SFTP", "ftp": "FTP", "web": "管理台"}
SETTING_HOST = {"sftp": "sftp_host", "ftp": "ftp_host", "web": "web_host"}
SETTING_PORT = {"sftp": "sftp_port", "ftp": "ftp_port", "web": "web_port"}

_LOCK = threading.Lock()
_LAST: dict[str, dict] = {}


def _now_text(ts: float) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, OSError, OverflowError):
        return ""


def _as_port(value) -> int | None:
    """把端口压成整数；压不出来返回 None（不猜、不拿 -1 当哨兵）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if 1 <= value <= 65535 else None
    text = str(value if value is not None else "").strip()
    if not text.isdigit():
        return None
    port = int(text)
    return port if 1 <= port <= 65535 else None


def note(protocol: str, port, ip: str = "") -> None:
    """记下「某协议最近一次接受连接时客户端连到的本机端口」。

    调用点在真正 accept 到连接的线程里，必须极轻、绝不能抛：端口记账失败不该
    影响握手。参数不合法就静默丢掉（诊断信息，不是业务数据）。
    """
    key = str(protocol or "").strip().lower()
    if key not in PROTOCOLS:
        return
    value = _as_port(port)
    if value is None:
        return
    ts = time.time()
    row = {"port": value, "ip": str(ip or "")[:64], "ts": ts, "at": _now_text(ts)}
    try:
        with _LOCK:
            _LAST[key] = row
    except Exception:  # noqa: BLE001 - 记账失败不影响连接
        log.debug("端口联动画记失败 %s=%s", key, port, exc_info=True)


def last(protocol: str) -> dict:
    """最近一次记录（键 port / ip / ts / at）；没记过返回空字典。"""
    key = str(protocol or "").strip().lower()
    with _LOCK:
        row = _LAST.get(key)
    if not row:
        return {}
    return {"port": int(row["port"]), "ip": str(row.get("ip") or ""),
            "ts": float(row.get("ts") or 0), "at": str(row.get("at") or "")}


def reset_for_tests() -> None:
    with _LOCK:
        _LAST.clear()


def _host_text(value) -> str:
    text = "" if value is None else str(value).strip()
    return text or ""


def _pair(host, port) -> str:
    """host:port 的展示串；缺哪个就写哪个，两个都缺返回空串。"""
    h = _host_text(host)
    p = _as_port(port)
    if h and p:
        return "%s:%d" % (h, p)
    if p:
        return ":%d" % p
    return h


def _row(key: str, settings: dict, listening: dict, clients: dict) -> dict:
    label = LABELS[key]
    set_host = _host_text(settings.get(SETTING_HOST[key]))
    set_port = _as_port(settings.get(SETTING_PORT[key]))
    listen = listening.get(key) or {}
    running = bool(listen.get("running"))
    listen_host = _host_text(listen.get("host"))
    listen_port = _as_port(listen.get("port"))
    client = clients.get(key) or {}
    client_port = _as_port(client.get("port"))
    row = {
        "key": key, "label": label,
        "setting": _pair(set_host, set_port),
        "listen": _pair(listen_host, listen_port) if running else "（未运行）",
        "client": ("%d" % client_port) if client_port else "",
        "client_at": str(client.get("at") or ""),
        "client_ip": str(client.get("ip") or "")[:64],
        "level": "ok", "level_text": "一致", "badge": "badge-ok", "note": "",
    }
    if set_port is None:
        row.update({"level": "read", "level_text": "信息不足", "badge": "badge-read",
                    "note": "设置里这一项的端口不是有效端口（%s），保存后服务会拒绝启动"
                            % (settings.get(SETTING_PORT[key]) or "（空）")})
        return row
    if not running:
        row.update({"level": "read", "level_text": "信息不足", "badge": "badge-read",
                    "note": "服务当前没运行，没有实际监听可比；设置值是下次启动会用的值"})
        return row
    if listen_port is None:
        row.update({"level": "read", "level_text": "信息不足", "badge": "badge-read",
                    "note": "服务报「运行中」但取不到实际监听端口，先看服务日志"})
        return row
    if listen_port != set_port:
        row.update({
            "level": "warn", "level_text": "待核对", "badge": "badge-warn",
            "note": "设置值 %d 与实际监听 %d 不一致：常见原因是保存后没重启，或设置被别的"
                    "程序改写。客户端按设置值连会连不上，先确认是谁改的再重启" % (set_port, listen_port),
        })
        return row
    if client_port is None:
        row.update({"level": "read", "level_text": "信息不足", "badge": "badge-read",
                    "note": "本次启动以来还没有客户端连进来，连一次就会记下它连的端口"})
        return row
    if client_port != listen_port:
        row.update({
            "level": "warn", "level_text": "待核对", "badge": "badge-warn",
            "note": "客户端最近一次连的是 %d，现在的监听是 %d：客户端可能还按旧端口在连，"
                    "或改端口后没通知使用方" % (client_port, listen_port),
        })
        return row
    row["note"] = "设置值、实际监听与客户端连接端口一致"
    return row


COVERAGE_TOTAL = len(PROTOCOLS)


def coverage(boot: dict | None = None) -> dict:
    """2.1.57：本次启动的端口记账做完了没有。

    为什么单独立一档：端口是分两段记的（先 SFTP/FTP，后管理台），如果某段服务没
    起来、或还在启动中，那一段根本没报到——**没报到不等于没变化**。以前这种情况
    表上那一行只是「信息不足」，容易被读成「核对过了、没问题」。这里把「记账全不
    全」单独摆出来：全了才说核对完整，缺谁就点名缺谁。

    口径（写死）：
    - ``ok``：三段（SFTP/FTP/管理台）都报到过，核对是完整的；
    - ``warn``：还有段没报到，点名是哪几段，说明可能没起来或还在启动中；
      这条**不影响**三列对照的结论档位，两者是两件事，别合并；
    - ``read``：连本次启动的记账都没读到（``boot.json`` 缺失或还是旧格式），
      无法判断完整不完整——不去猜。

    :param boot: ``heartbeat.read_boot()`` 的结果；省略或取不到按「只知道没读到」处理
    """
    data = boot if isinstance(boot, dict) else {}
    done_raw = data.get("ports_reported")
    pend_raw = data.get("ports_pending")
    has_state = isinstance(done_raw, list) or isinstance(pend_raw, list)
    done: list[str] = []
    if isinstance(done_raw, list):
        for item in done_raw:
            key = str(item or "").strip().lower()
            if key in PROTOCOLS and key not in done:
                done.append(key)
    # 以「已报到」为准反推缺哪几段：boot.json 的 ports_pending 与它同源，但派生
    # 一次更稳（旧版 boot.json 可能只带其中一个键）。
    pending = [k for k in PROTOCOLS if k not in done]
    labels = [LABELS[k] for k in pending]
    base = {
        "keys": pending,
        "labels": labels,
        "pending_count": len(pending),
        "pending_text": "、".join(labels),
        "reported": done,
        "reported_count": len(done),
        "total": COVERAGE_TOTAL,
        "at": str(data.get("ports_at") or ""),
    }
    if not has_state:
        base.update({
            "level": "read", "badge": "badge-read", "label": "核对未知",
            "text": "还没读到本次启动的端口记账（boot.json 缺失或还是旧格式），"
                    "这次核对完整了没有，看不出来。",
        })
        return base
    if pending:
        base.update({
            "level": "warn", "badge": "badge-warn", "label": "核对未完",
            "text": "本次启动的端口核对还没做完：%s 还没报到（那段服务可能没起来，"
                    "或还在启动中）。没报到不等于没变化，别把表里的「一致」当整次启动的结论。"
                    % ("、".join(labels) or "全部段"),
        })
        return base
    base.update({
        "level": "ok", "badge": "badge-ok", "label": "核对完整",
        "text": "本次启动三段端口都已报到，核对是完整的。",
    })
    return base


def check(settings: dict, listening: dict, clients: dict | None = None,
          boot: dict | None = None) -> dict:
    """三列对照，返回 ``rows`` / ``conclusion`` / ``level`` / ``warn`` / ``note``。

    :param settings: ``db.get_settings()``（已合并默认值）
    :param listening: ``{"sftp": {"host":..., "port":..., "running": bool}, ...}``
    :param clients: ``{"sftp": last("sftp"), "ftp": last("ftp"), "web": {"port": 8080}}``；
                    省略时自动取本进程记录（管理台仍然只能由调用方传进来）
    :param boot: ``heartbeat.read_boot()`` 的结果，用来看本次启动的端口记账全不全
                 （2.1.57 的 ``coverage``）；不传就按「没读到记账」处理
    """
    settings = settings or {}
    listening = listening or {}
    clients = clients if clients is not None else {k: last(k) for k in ("sftp", "ftp")}
    rows = [_row(key, settings, listening, clients) for key in PROTOCOLS]
    warn_rows = [r for r in rows if r["level"] == "warn"]
    read_rows = [r for r in rows if r["level"] == "read"]
    if warn_rows:
        level = "warn"
        conclusion = "有 %d 处端口对不上：%s" % (
            len(warn_rows), "、".join(r["label"] for r in warn_rows))
        note = "只做对照，没有改任何设置。改之前先看审计里 port_changed / settings_update " \
               "是谁在什么时间写的，别直接重启了事。"
    elif read_rows:
        level = "read"
        conclusion = "能对上的都一致，另有 %d 项信息不足" % len(read_rows)
        note = "「信息不足」通常是服务没运行或本次启动还没有客户端连过，不代表有问题。"
    else:
        level = "ok"
        conclusion = "设置值、实际监听、客户端连接端口三者一致"
        note = "客户端端口按本次启动以来最近一次连接记录；服务重启后从空开始。"
    return {
        "rows": rows,
        "warn": [r["label"] for r in warn_rows],
        "total_warn": len(warn_rows),
        "total_read": len(read_rows),
        "level": level,
        "conclusion": conclusion,
        "note": note,
        # 2.1.57：本次启动的端口记账全不全，单独一档，不参与上面三档的判定
        "coverage": coverage(boot),
        "checked_at": _now_text(time.time()),
    }


def summary_line(result: dict | None = None, **kwargs) -> str:
    """一行摘要，留给体检页 / 健康日报接线（2.1.59）。

    没传结果就按关键字参数现算一次；算不出来就返回「端口核对：取不到」，
    绝不因为自检模块自己出错而把日报整篇带崩。
    """
    try:
        data = result if isinstance(result, dict) else check(**kwargs)
    except Exception:  # noqa: BLE001
        log.debug("端口联动自检算不出摘要", exc_info=True)
        return "端口核对：取不到"
    if data.get("level") == "ok":
        return "端口核对：一致"
    return "端口核对：%s" % (data.get("conclusion") or "待核对")
