# -*- coding: utf-8 -*-
"""2.1.5 自检总入口与运维总评（无人值守收口）。

2.1.0 会备份、2.1.1 会自己起来、2.1.2 会体检、2.1.3 会出日报、2.1.4 会退回去。
但「这台机器现在到底能不能放心走」仍要人翻四个页面各看一眼。

这个模块只做一件事：**把五类检查跑一遍，压成一句总评**。

五类检查（全部只读，不改数据、不动文件）：

1. 备份验真：取 2.1.0 备份台账的最新结论（是否有验真、是否过期）；
2. 数据完整性：取 2.1.2 体检的最近结论（数据库 / 审计链 / 对账偏差）；
3. 审计链：现跑一次 `verify_audit_chain()`，不吃缓存结论；
4. 磁盘余量：数据目录所在盘剩余空间与阈值（`min_free_mb`）比较；
5. 授权许可：自用版无授权机制，固定记正常——留着位置，将来要加也在这里。

总评三档：`ok` 全部正常 / `warn` 有需要人看一眼的 / `bad` 需要人处理。
结果存 `data/selfcheck.json`，保留最近 30 次，页面直接读。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from . import backupwatch
from . import database as db
from . import heartbeat
from . import integrity
from . import portlink
from .config import DATA_DIR

log = logging.getLogger("selfcheck")

REPORT_NAME = "selfcheck.json"
REPORT_VERSION = 1
KEEP_RUNS = 30

OK = "ok"
WARN = "warn"
BAD = "bad"
LEVEL_TEXT = {OK: "正常", WARN: "注意", BAD: "异常"}


def report_path() -> Path:
    return Path(DATA_DIR) / REPORT_NAME


def _now_text(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def _load() -> dict[str, Any]:
    path = report_path()
    if not path.exists():
        return {"version": REPORT_VERSION, "runs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 报告坏了不该拦住页面
        log.debug("自检报告读取失败", exc_info=True)
        return {"version": REPORT_VERSION, "runs": []}
    if not isinstance(data, dict):
        return {"version": REPORT_VERSION, "runs": []}
    data.setdefault("version", REPORT_VERSION)
    data.setdefault("runs", [])
    return data


def _save(data: dict[str, Any]) -> None:
    path = report_path()
    runs = list(data.get("runs") or [])[-KEEP_RUNS:]
    data = {"version": REPORT_VERSION, "runs": runs}
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except Exception:  # noqa: BLE001
        log.debug("自检报告写入失败", exc_info=True)


def reset_for_tests() -> None:
    try:
        report_path().unlink()
    except OSError:
        log.debug("reset_for_tests：报告文件不存在")


# ------------------------------------------------------------------ 五类检查
def _item(key: str, name: str, status: str, value: str, hint: str = "",
          detail: Any = None) -> dict[str, Any]:
    return {"key": key, "name": name, "status": status, "status_text": LEVEL_TEXT.get(status, status),
            "value": value, "hint": hint, "detail": detail}


def check_backup() -> dict[str, Any]:
    """备份验真：直接用 2.1.0 台账结论，不重算。"""
    info = backupwatch.summary()
    level = info.get("level") or "off"
    if level == "bad":
        return _item("backup", "备份验真", BAD, info.get("headline", ""),
                     "最新备份没通过验真：去「数据备份」页看失败项，必要时换一份更早的", info)
    if level in ("warn", "off"):
        return _item("backup", "备份验真", WARN, info.get("headline", ""),
                     "备份缺失或过期：先手动做一份，再确认自动备份是否开着", info)
    return _item("backup", "备份验真", OK, info.get("headline", ""), "", info)


def check_integrity() -> dict[str, Any]:
    """数据完整性：取 2.1.2 体检最近结论。"""
    info = integrity.summary()
    if not info.get("available"):
        return _item("integrity", "数据完整性", WARN, "体检还没跑过",
                     "先到「运行体检」页跑一次，否则这项只能算未知", info)
    drift = info.get("drift") or {}
    if not info.get("ok"):
        return _item("integrity", "数据完整性", BAD,
                     "体检未通过（数据库或审计链有问题）",
                     "看体检报告的具体失败项，不要在这个状态下继续升级", info)
    if int(drift.get("total") or 0):
        return _item("integrity", "数据完整性", WARN,
                     "对账有 %d 处偏差（只报告，未处理）" % int(drift.get("total") or 0),
                     "去「运行体检」页看清单，确认后再决定清理方式", info)
    return _item("integrity", "数据完整性", OK,
                 "数据库正常、审计链完整、对账无偏差（%s）" % (info.get("at") or ""), "", info)


def check_audit() -> dict[str, Any]:
    """审计链：现跑一次，不吃缓存。"""
    result = integrity.check_audit()
    checked = int(result.get("checked") or 0)
    if result.get("ok"):
        return _item("audit", "审计链", OK, "逐行复核 %d 条，哈希连续" % checked, "", result)
    return _item("audit", "审计链", BAD, result.get("detail") or "审计链断开",
                 "审计链断开说明有人改过库：先导出备份，再排查从哪一行开始", result)


def check_disk() -> dict[str, Any]:
    """磁盘余量：数据目录所在盘。"""
    threshold = 0
    try:
        threshold = int(db.get_setting("min_free_mb", "2048") or 0)
    except Exception:  # noqa: BLE001
        threshold = 0
    try:
        usage = shutil.disk_usage(str(DATA_DIR))
    except Exception as exc:  # noqa: BLE001
        return _item("disk", "磁盘余量", WARN, "读不到磁盘信息：%s" % exc,
                     "确认数据目录所在的盘还在，或权限是否正常")
    free_mb = int(usage.free / (1024 * 1024))
    detail = {"free_mb": free_mb, "total_mb": int(usage.total / (1024 * 1024)),
              "threshold_mb": threshold, "path": str(DATA_DIR)}
    if threshold and free_mb < threshold:
        return _item("disk", "磁盘余量", BAD, "只剩 %d MB（阈值 %d MB）" % (free_mb, threshold),
                     "先清日志归档与旧快照；低于阈值时写入会被直接拒绝", detail)
    if threshold and free_mb < threshold * 2:
        return _item("disk", "磁盘余量", WARN, "只剩 %d MB（阈值的两倍以内）" % free_mb,
                     "趁现在清理，别等触发写入拒绝", detail)
    return _item("disk", "磁盘余量", OK, "剩余 %d MB（阈值 %s）"
                 % (free_mb, ("%d MB" % threshold) if threshold else "未设"), "", detail)


def check_license() -> dict[str, Any]:
    """授权许可：自用版无授权机制，固定正常。"""
    return _item("license", "授权许可", OK, "自用版无需授权", "",
                 {"required": False})


CHECKS = (check_backup, check_integrity, check_audit, check_disk, check_license)


# ------------------------------------------------------------------ 汇总
def _stability_note() -> dict[str, Any]:
    """把 2.1.1 的稳定信息压成一句附注（不计入五类检查）。"""
    try:
        info = heartbeat.summary()
    except Exception:  # noqa: BLE001
        log.debug("心跳信息读取失败", exc_info=True)
        return {}
    boot = info.get("boot") or {}
    parts = []
    reason = str(boot.get("reason") or "")
    if reason:
        parts.append("启动原因：%s" % reason)
    if info.get("degraded"):
        parts.append("当前处于只读降级")
    crash = int(info.get("crash_streak") or 0)
    if crash:
        parts.append("连续崩溃 %d 次" % crash)
    return {"text": "；".join(parts), "crashed": bool(crash), "degraded": bool(info.get("degraded")),
            "reason": reason, "raw": {"healthy": info.get("healthy"),
                                      "watchdog": info.get("watchdog")}}


def _headline(counts: dict[str, int], note: dict[str, Any],
              ports: dict[str, Any] | None = None) -> tuple[str, str]:
    bad, warn = int(counts.get(BAD) or 0), int(counts.get(WARN) or 0)
    if bad:
        return BAD, "需要处理：%d 项异常，先别走开%s" % (bad, _ports_tail(ports))
    if warn:
        return WARN, "需要看一眼：%d 项注意，其余正常%s" % (warn, _ports_tail(ports))
    tail = ""
    if note.get("crashed"):
        tail = "；上次崩溃已自愈"
    elif note.get("degraded"):
        return WARN, "全部检查正常，但当前处于只读降级%s" % _ports_tail(ports)
    return OK, "全部正常" + tail + _ports_tail(ports)


# ------------------------------------------------------------ 2.1.62 端口附注
def ports_note(boot: dict | None = None) -> dict[str, Any]:
    """2.1.62：把 2.1.57 的「端口核对完整度」压成总评里的一句附注。

    为什么单拎出来：五类检查只看备份、完整性、审计链、磁盘、授权，**没有一项
    管端口**。而总评的「全部正常」很容易被读成「这台机器哪儿都核对过了」——
    实际端口是分两段记的，某段服务没起来就压根没报到，这时「没报到」会被误读
    成「没变化」。这里不改总评档位（2.1.57 已在总览页给过提示，不重复告警），
    只在总评文案尾巴点一句，并且明说「这里的结论不含端口核对」。

    :param boot: ``heartbeat.read_boot()`` 的结果；省略时自己读
    """
    try:
        if boot is None:
            boot = heartbeat.read_boot()
        cov = portlink.coverage(boot)
    except Exception:  # noqa: BLE001 - 附注算不出来不该把总评整个带崩
        log.debug("端口核对附注算不出来", exc_info=True)
        return {}
    if not isinstance(cov, dict):
        return {}
    level = str(cov.get("level") or "")
    labels = str(cov.get("pending_text") or "") or "全部段"
    base = {
        "level": level,
        "label": str(cov.get("label") or ""),
        "pending_text": str(cov.get("pending_text") or ""),
        "at": str(cov.get("at") or ""),
        "text": "",
    }
    if level == "warn":
        base["text"] = ("本次启动的端口核对还没做完：%s 还没报到（那段服务可能没起来或还在启动中）。"
                        "没报到不等于没变化，端口有没有被改过要另外看总览页的「端口留痕时间线」。"
                        % labels)
        return base
    if level == "read":
        base["text"] = ("还没读到本次启动的端口记账（boot.json 缺失或还是旧格式），"
                        "这次端口核对完整了没有看不出来。")
        return base
    return base


def _ports_tail(ports: dict[str, Any] | None) -> str:
    """总评 headline 的端口尾巴；核对完整时不加（不制造噪音）。"""
    if not isinstance(ports, dict):
        return ""
    level = str(ports.get("level") or "")
    if level == "warn":
        return "；但本次启动的端口核对没做完（%s 还没报到），这里的结论不含端口核对" \
               % (str(ports.get("pending_text") or "") or "有段")
    if level == "read":
        return "；端口记账没读到、端口核对未知，这里的结论不含端口核对"
    return ""


def run(trigger: str = "manual") -> dict[str, Any]:
    """跑一遍五类检查并落盘，返回本次报告。"""
    started = time.time()
    items = []
    for func in CHECKS:
        try:
            items.append(func())
        except Exception as exc:  # noqa: BLE001 - 单项炸了不能整份报告没有
            log.exception("自检项执行失败：%s", func.__name__)
            items.append(_item(func.__name__, func.__name__, WARN,
                               "执行失败：%s: %s" % (type(exc).__name__, exc),
                               "这项自己出错了，先看日志再判断"))
    counts = {OK: 0, WARN: 0, BAD: 0}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    note = _stability_note()
    ports = ports_note()
    level, headline_base = _headline(counts, note, None)
    headline = headline_base + _ports_tail(ports)
    report = {
        "at": started,
        "at_text": _now_text(started),
        "trigger": str(trigger or "manual"),
        "items": items,
        "counts": counts,
        "level": level,
        "level_text": LEVEL_TEXT.get(level, level),
        "headline": headline,
        # 2.1.62：不带端口尾巴的原始句 + 当时算的端口附注，页面可拿现算值重拼
        "headline_base": headline_base,
        "ports": ports,
        "note": note,
        "elapsed_ms": int((time.time() - started) * 1000),
    }
    data = _load()
    data["runs"] = list(data.get("runs") or []) + [report]
    _save(data)
    try:
        db.audit("selfcheck", username="system",
                 detail="自检总入口：%s（%s）" % (headline, report["trigger"]))
    except Exception:  # noqa: BLE001
        log.debug("写自检审计失败", exc_info=True)
    return report


def last() -> dict[str, Any]:
    runs = _load().get("runs") or []
    return dict(runs[-1]) if runs else {}


def summary() -> dict[str, Any]:
    """给页面用的一层摘要：最近一次总评 + 五类明细。"""
    report = last()
    if not report:
        return {"available": False, "level": "unknown", "level_text": "未跑过",
                "headline": "还没跑过自检总入口", "headline_base": "",
                "ports": {}, "items": [], "counts": {},
                "at": "", "age_text": ""}
    at = float(report.get("at") or 0)
    headline = report.get("headline", "")
    return {
        "available": True,
        "level": report.get("level", ""),
        "level_text": report.get("level_text", ""),
        "headline": headline,
        # 旧版报告没有 headline_base / ports 两个键，回退不影响读
        "headline_base": report.get("headline_base") or headline,
        "ports": report.get("ports") if isinstance(report.get("ports"), dict) else {},
        "items": report.get("items") or [],
        "counts": report.get("counts") or {},
        "note": report.get("note") or {},
        "at": report.get("at_text", ""),
        "age_text": (("%d 分钟前" % int((time.time() - at) / 60)) if at else "未知"),
        "trigger": report.get("trigger", ""),
    }


def overall() -> dict[str, Any]:
    """状态页总评：优先用最近一次报告，没有就现场算一遍（不落盘）。

    2.1.62：端口附注一律**现算**（端口记账是「本次启动」的状态，落盘报告可能是
    上一次启动时算的，拿旧的来点会把「这次没报到」说成「报到了」）。现算值与落盘
    结论不一致时，按现算的尾巴重拼 headline，并把 ports 换成现算值。
    """
    def _with_ports(info: dict[str, Any]) -> dict[str, Any]:
        ports = ports_note()
        info["ports"] = ports
        base = str(info.get("headline_base") or "")
        if base:
            info["headline"] = base + _ports_tail(ports)
        return info

    info = summary()
    if info.get("available"):
        return _with_ports(info)
    items = []
    for func in CHECKS:
        try:
            items.append(func())
        except Exception:  # noqa: BLE001
            log.debug("总评现场计算失败：%s", func.__name__, exc_info=True)
    counts = {OK: 0, WARN: 0, BAD: 0}
    for item in items:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    note = _stability_note()
    ports = ports_note()
    level, headline_base = _headline(counts, note, None)
    return {"available": False, "level": level, "level_text": LEVEL_TEXT.get(level, level),
            "headline": headline_base + _ports_tail(ports),
            "headline_base": headline_base,
            "ports": ports,
            "items": items, "counts": counts, "note": note,
            "at": _now_text(), "age_text": "现场计算"}
