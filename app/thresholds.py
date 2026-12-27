# -*- coding: utf-8 -*-
"""2.0.11（可观测性二期）：告警阈值集中管理、按账号组指标、值班轮值。

为什么单独一层
--------------
2.0.6 把指标和告警分级做出来之后，现场剩下三个具体问题：

1. **阈值写死在代码里**：磁盘「低于 2 GB」，审计积压、认证失败率、告警队列深度这几个
   客户真正关心的量根本没有阈值，改一个数要改代码重打包；
2. **指标只到全站**：一个账号组把带宽吃满、组内会话数暴涨，`/metrics` 上看不出来；
3. **告警只发一个固定收件人**：值班换人要改配置，P1 半夜被静默窗口挡住也没人知道。

这一层只做三件事，且都保持「没配就沿用原行为」：

* ``ITEMS`` 描述四个阈值（磁盘余量 / 审计积压 / 5 分钟认证失败 / 告警队列深度），
  值存在 ``settings`` 表里（键 ``threshold_*``），``get()`` 负责夹取范围，``evaluate()``
  用现有模块的实时数字判是否越线，``check_and_notify()`` 越线发告警、恢复发「已恢复」；
* 按账号组的会话数 / 限速命中 / 当日上下行由 ``metrics.collect()`` 汇总成 ``group_stats``，
  ``render()`` 输出成三组 ``wftp_group_*`` 指标；
* 值班轮值（``alert_rota_*``）与 P1 绕过静默（``alert_p1_bypass_silence``）在 ``alerts``
  里生效：轮值表为空时用原收件人，开关没开时静默仍拦所有等级。
"""
from __future__ import annotations

import logging
import time
from typing import Any

from . import database as db

log = logging.getLogger("thresholds")

# key -> 说明。（key 同时是 settings 里的 "threshold_<key>"）
ITEMS: dict[str, dict[str, Any]] = {
    "disk_free_mb": {
        "label": "账号组磁盘剩余下限",
        "setting": "threshold_disk_free_mb",
        "default": 2048, "minimum": 0, "maximum": 1048576, "unit": "MB", "level": "P2", "compare": "lt",
        "event": "disk_low",
        "hint": "任意账号组目录所在盘剩余低于该值即告警；0 表示不告警。",
    },
    "audit_pending": {
        "label": "审计未落账积压",
        "setting": "threshold_audit_pending",
        "default": 500, "minimum": 0, "maximum": 1000000, "unit": "条", "level": "P2", "compare": "gt",
        "event": "audit_unhealthy",
        "hint": "待补写条数超过该值告警；短时抖动属正常，建议不低于 200。",
    },
    "auth_fail_5m": {
        "label": "5 分钟认证失败次数",
        "setting": "threshold_auth_fail_5m",
        "default": 50, "minimum": 0, "maximum": 1000000, "unit": "次", "level": "P3", "compare": "gt",
        "event": "login_denied_summary",
        "hint": "窗口内失败事件数超过该值提示，通常意味着有人在爆破；0 表示不告警。",
    },
    "alert_queue": {
        "label": "告警队列深度",
        "setting": "threshold_alert_queue",
        "default": 50, "minimum": 0, "maximum": 200, "unit": "条", "level": "P3", "compare": "gt",
        "event": "alert_backlog",
        "hint": "发送队列积压超过该值提示，多半是 Webhook / SMTP 通道出了问题。",
    },
}

ORDER = ("disk_free_mb", "audit_pending", "auth_fail_5m", "alert_queue")


def get(name: str) -> int:
    """读一个阈值的当前生效值（范围夹取；读不到用默认值）。"""
    item = ITEMS.get(name)
    if not item:
        return 0
    try:
        raw = db.get_setting(item["setting"], str(item["default"]))
        value = int(str(raw).strip() or item["default"])
    except (TypeError, ValueError):
        value = int(item["default"])
    except Exception:  # noqa: BLE001 - 库不可用时不阻塞告警判定
        log.debug("读取阈值失败 %s", name, exc_info=True)
        value = int(item["default"])
    return max(int(item["minimum"]), min(int(item["maximum"]), value))


def values() -> dict[str, int]:
    return {name: get(name) for name in ORDER}


def describe() -> list[dict[str, Any]]:
    """页面 / 说明书用：每个阈值的名称、生效值、范围、等级与说明。"""
    rows = []
    for name in ORDER:
        item = ITEMS[name]
        rows.append({
            "key": name, "label": item["label"], "setting": item["setting"],
            "value": get(name), "default": item["default"],
            "minimum": item["minimum"], "maximum": item["maximum"],
            "unit": item["unit"], "level": item["level"], "level_text": "%s" % item["level"],
            "hint": item["hint"],
        })
    return rows


def _text(value: Any, unit: str) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "未知"
    if unit == "MB" and number >= 1024:
        return "%.1f GB" % (number / 1024.0)
    if number == int(number):
        return "%d %s" % (int(number), unit)
    return "%.1f %s" % (number, unit)


def _readings(metrics_data: dict[str, Any] | None = None) -> dict[str, Any]:
    """取四个阈值对应的实时数字；取不到给 None（判为未知，不当成越线）。"""
    data = metrics_data
    if data is None:
        try:
            from . import metrics as _metrics
            data = _metrics.collect()
        except Exception:  # noqa: BLE001
            log.debug("采集指标失败", exc_info=True)
            data = {}
    out: dict[str, Any] = {}

    groups = data.get("groups") or []
    frees = [float(g.get("free") or 0) for g in groups if (g.get("free") or 0) > 0]
    out["disk_free_mb"] = (min(frees) / (1024.0 * 1024.0)) if frees else None

    audit = data.get("audit") or {}
    pending = audit.get("pending")
    if pending is None:
        pending = (int(audit.get("spill_pending") or 0) + int(audit.get("queue_depth") or 0))
    out["audit_pending"] = int(pending or 0)

    if data.get("failed_5m") is None:
        out["auth_fail_5m"] = None
    else:
        out["auth_fail_5m"] = int(data.get("failed_5m") or 0)

    alerts = data.get("alerts") or {}
    out["alert_queue"] = int(alerts.get("queue_depth") or 0)
    return out


def evaluate(metrics_data: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """四个阈值的判定结果（每项带 breached），页面与告警共用同一份结论。"""
    readings = _readings(metrics_data)
    rows = []
    for name in ORDER:
        item = ITEMS[name]
        limit = get(name)
        value = readings.get(name)
        if value is None or limit <= 0:
            breached = False
        elif item.get("compare") == "lt":
            # 磁盘余量是「低于门限算异常」，其余三项是「高于门限算异常」
            breached = float(value) < float(limit)
        else:
            breached = float(value) > float(limit)
        rows.append({
            "key": name, "label": item["label"], "level": item["level"],
            "event": item["event"], "unit": item["unit"], "limit": limit,
            "value": value,
            "value_text": _text(value, item["unit"]) if value is not None else "未知",
            "limit_text": _text(limit, item["unit"]),
            "enabled": limit > 0,
            "breached": breached,
            "hint": item["hint"],
        })
    return rows


def _detail(name: str) -> str:
    return "阈值告警：%s" % ITEMS[name]["label"]


def check_and_notify(metrics_data: dict[str, Any] | None = None) -> dict[str, Any]:
    """跑一遍阈值判定：越线发告警、恢复发「已恢复」。返回判定与动作摘要。

    供维护任务和「可观测性」页的「立即检查」按钮调用；重复调用是幂等的——
    同源告警在抑制窗口内会合并，而不是每次刷一条。
    """
    from . import alerts as _alerts

    rows = evaluate(metrics_data)
    raised: list[str] = []
    resolved: list[str] = []
    for row in rows:
        name = row["key"]
        detail = _detail(name)
        if row["breached"]:
            _alerts.notify_event(row["event"], detail=detail, success=False,
                                 level=row["level"])
            raised.append(name)
        elif row["value"] is not None and row["enabled"]:
            if _alerts.resolve_event(row["event"], detail=detail):
                resolved.append(name)
    if raised or resolved:
        log.info("阈值检查：越线 %s，恢复 %s", raised or "无", resolved or "无")
    return {"rows": rows, "raised": raised, "resolved": resolved,
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S")}
