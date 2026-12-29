# -*- coding: utf-8 -*-
"""Prometheus 文本指标与轻量健康探针（2.0.6）。

两个入口都对监控平台友好、且不暴露敏感信息：

* `render()` → `/metrics`，Prometheus 文本格式（HELP / TYPE + 样本行）；
* `health()` → `/healthz`，只回答「能不能用」，不给账号、路径、密钥等细节。

指标来源全部复用现有模块（会话数取 SFTP/FTP 服务状态、审计积压取
`database.audit_health()`、告警积压取 `alerts.health()`、CPU/内存取
`monitor.METRICS`），不额外维护计数器，避免「指标和页面数字对不上」。
"""
from __future__ import annotations

import threading
import time
from typing import Any

from . import storage
from .config import APP_VERSION

_START = time.time()
MAX_GROUP_DISK_SERIES = 20


def _esc(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _num(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0"
    if number != number or number in (float("inf"), float("-inf")):
        return "0"
    if number == int(number):
        return str(int(number))
    return "%.6g" % number


def _sample(name: str, labels: dict | None = None, value: Any = 1) -> str:
    if labels:
        body = ",".join('%s="%s"' % (key, _esc(val)) for key, val in labels.items())
        return "%s{%s} %s" % (name, body, _num(value))
    return "%s %s" % (name, _num(value))


class _Doc:
    """按 Prometheus 规范拼指标：同名指标只写一次 HELP/TYPE。"""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self._seen: set[str] = set()

    def add(self, name: str, kind: str, help_text: str, samples: list[str]) -> None:
        if not samples:
            return
        if name not in self._seen:
            self._seen.add(name)
            self.lines.append("# HELP %s %s" % (name, _esc(help_text)))
            self.lines.append("# TYPE %s %s" % (name, kind))
        self.lines.extend(samples)


def _server_status(runtime: Any, attr: str) -> dict:
    if runtime is None:
        return {}
    server = getattr(runtime, attr, None)
    if server is None:
        return {}
    try:
        return server.status() or {}
    except Exception:  # noqa: BLE001 - 指标采集不能影响请求
        return {}


def _proc_stats() -> dict:
    """本进程的线程数与自愈重启次数。

    2.1.27 加：长稳验证要盯「线程数是否只增不减」和「看门狗到底重启了几次」，
    以前这两个数只在日志里，压测脚本只能去猜 psutil / wmic 的输出格式。
    这里直接暴露成指标，服务内自己算（不依赖第三方包）。
    """
    out: dict[str, Any] = {"threads": threading.active_count(), "run_count": 0,
                           "restarts": 0, "boot_at": ""}
    try:
        from . import heartbeat
        boot = heartbeat.boot_info() or {}
        out["run_count"] = int(boot.get("run_count") or 0)
        out["boot_at"] = str(boot.get("started_at") or "")
    except Exception:  # noqa: BLE001 - 指标采集不能影响请求
        log.debug("读取启动信息失败", exc_info=True)
    try:
        from . import heartbeat
        record = heartbeat.read_watchdog() or {}
        ledger = record.get("ledger") or []
        out["restarts"] = sum(1 for item in ledger
                              if str((item or {}).get("action") or "") == "restart")
    except Exception:  # noqa: BLE001
        log.debug("读取看门狗台账失败", exc_info=True)
    return out


def collect(runtime: Any = None) -> dict:
    """把各来源的健康/统计信息汇总成一份字典（/metrics 与页面共用）。"""
    from . import alerts, database as db, monitor

    data: dict[str, Any] = {"version": APP_VERSION, "ts": time.time()}
    try:
        data["audit"] = db.audit_health()
    except Exception:  # noqa: BLE001
        data["audit"] = {}
    try:
        data["alerts"] = alerts.health()
    except Exception:  # noqa: BLE001
        data["alerts"] = {}
    try:
        data["system"] = monitor.METRICS.snapshot()
    except Exception:  # noqa: BLE001
        data["system"] = {}
    # 2.1.27：线程数 / 自愈重启次数（长稳报告要的两列）
    data["proc"] = _proc_stats()
    data["sftp"] = _server_status(runtime, "sftp")
    data["ftp"] = _server_status(runtime, "ftp")
    groups = []
    try:
        for group in db.list_groups()[:MAX_GROUP_DISK_SERIES]:
            root = (group.get("root_dir") or "").strip()
            if not root:
                continue
            volume = None
            try:
                volume = monitor.volume_info(root) if hasattr(monitor, "volume_info") else None
            except Exception:  # noqa: BLE001
                volume = None
            groups.append({"name": group.get("name") or "",
                           "free": (volume or {}).get("free", 0),
                           "percent": (volume or {}).get("percent", 0.0)})
    except Exception:  # noqa: BLE001
        groups = []
    data["groups"] = groups
    try:
        with db.connect() as con:
            five_min_ago = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 300))
            row = con.execute(
                "SELECT COUNT(*) AS c FROM audit_logs WHERE success=0 AND ts >= ?",
                (five_min_ago,)).fetchone()
            data["failed_5m"] = row["c"] if row else 0
            row = con.execute("SELECT COUNT(*) AS c FROM audit_logs").fetchone()
            data["audit_total"] = row["c"] if row else 0
    except Exception:  # noqa: BLE001
        data["failed_5m"] = 0
        data["audit_total"] = 0
    # 2.0.11：按账号组维度的会话数 / 限速命中 / 当日上下行（管理员排查「哪个组在吃带宽」用）
    try:
        data["group_stats"] = _group_stats(db)
    except Exception:  # noqa: BLE001
        log.debug("汇总账号组指标失败", exc_info=True)
        data["group_stats"] = []
    return data


def _group_stats(db: Any) -> list[dict[str, Any]]:
    """按账号组汇总会话数、限速命中次数、当日上下行字节。

    数据都来自已经在跑的模块：``limits`` 的会话快照、``sched`` 的令牌桶、
    ``traffic_daily`` 的日流量行；任何一个取不到就跳过该项，不影响其它指标。
    """
    from . import limits, sched

    today = time.strftime("%Y-%m-%d")
    try:
        groups = db.list_groups()
    except Exception:  # noqa: BLE001
        return []
    name_by_id = {int(g["id"]): (g.get("name") or "") for g in groups
                  if g.get("id") is not None}
    sessions = {gid: 0 for gid in name_by_id}
    hits = {gid: 0 for gid in name_by_id}
    up = {gid: 0 for gid in name_by_id}
    down = {gid: 0 for gid in name_by_id}

    try:
        for row in limits.snapshot():
            gid = row.get("group_id")
            if gid in sessions:
                sessions[gid] += 1
    except Exception:  # noqa: BLE001
        log.debug("读取会话快照失败", exc_info=True)

    try:
        for bucket in sched.stats():
            parts = str(bucket.get("name") or "").split(":")
            if len(parts) >= 2 and parts[0] == "group":
                try:
                    gid = int(parts[1])
                except (TypeError, ValueError) as exc:
                    log.debug("令牌桶名字解析不出组 ID：%s", exc)
                    continue
                if gid in hits:
                    hits[gid] += int(bucket.get("throttle_hits") or 0)
    except Exception:  # noqa: BLE001
        log.debug("读取令牌桶失败", exc_info=True)

    try:
        user_group = {u.get("username"): u.get("group_id") for u in db.list_users()}
        for row in db.traffic_rows(today, today):
            gid = user_group.get(row.get("username"))
            if gid in up:
                up[gid] += int(row.get("up_bytes") or 0)
                down[gid] += int(row.get("down_bytes") or 0)
    except Exception:  # noqa: BLE001
        log.debug("读取当日流量失败", exc_info=True)

    return [{"group": name_by_id[gid], "group_id": gid,
             "sessions": sessions[gid], "throttle_hits": hits[gid],
             "upload_bytes": up[gid], "download_bytes": down[gid]}
            for gid in sorted(name_by_id)][:MAX_GROUP_DISK_SERIES]


def render(runtime: Any = None) -> str:
    """生成 Prometheus 文本格式的指标。"""
    data = collect(runtime)
    doc = _Doc()
    system = data.get("system") or {}
    memory = system.get("memory") or {}
    audit = data.get("audit") or {}
    alert = data.get("alerts") or {}
    sftp = data.get("sftp") or {}
    ftp = data.get("ftp") or {}

    doc.add("wftp_up", "gauge", "进程存活（写出样本即为 1）", [_sample("wftp_up", value=1)])
    doc.add("wftp_uptime_seconds", "gauge", "管理进程运行时长（秒）",
            [_sample("wftp_uptime_seconds", value=time.time() - _START)])
    doc.add("wftp_info", "gauge", "版本与运行方式（固定为 1，信息在标签里）", [
        _sample("wftp_info", {"version": data.get("version") or ""}, 1)])

    doc.add("wftp_service_running", "gauge", "各协议服务是否在跑（1 在跑 / 0 停止）", [
        _sample("wftp_service_running", {"service": "sftp"}, 1 if sftp.get("running") else 0),
        _sample("wftp_service_running", {"service": "ftp"}, 1 if ftp.get("running") else 0),
    ])
    doc.add("wftp_sessions", "gauge", "当前在线会话数", [
        _sample("wftp_sessions", {"protocol": "sftp"}, sftp.get("sessions", 0)),
        _sample("wftp_sessions", {"protocol": "ftp"}, ftp.get("sessions", 0)),
    ])
    doc.add("wftp_service_uptime_seconds", "gauge", "各协议服务已运行时长", [
        _sample("wftp_service_uptime_seconds", {"service": "sftp"}, sftp.get("uptime_seconds", 0)),
        _sample("wftp_service_uptime_seconds", {"service": "ftp"}, ftp.get("uptime_seconds", 0)),
    ])

    doc.add("wftp_cpu_percent", "gauge", "进程所在主机 CPU 使用率（%）", [
        _sample("wftp_cpu_percent", value=system.get("cpu_percent", 0))])
    # 2.1.27：线程数与自愈动作（长稳期间盯「线程只增不减」和「重启了几次」）
    proc = data.get("proc") or {}
    doc.add("wftp_threads", "gauge", "管理进程当前线程数",
            [_sample("wftp_threads", value=proc.get("threads", 0))])
    doc.add("wftp_process_run_count", "gauge", "本数据目录累计启动次数（含自愈重启）",
            [_sample("wftp_process_run_count", value=proc.get("run_count", 0))])
    doc.add("wftp_watchdog_restarts_total", "counter", "看门狗执行过的重启次数",
            [_sample("wftp_watchdog_restarts_total", value=proc.get("restarts", 0))])
    doc.add("wftp_memory_used_bytes", "gauge", "主机已用内存（字节）", [
        _sample("wftp_memory_used_bytes", value=memory.get("used", 0))])
    doc.add("wftp_memory_total_bytes", "gauge", "主机内存总量（字节）", [
        _sample("wftp_memory_total_bytes", value=memory.get("total", 0))])

    doc.add("wftp_audit_rows", "gauge", "审计日志总条数",
            [_sample("wftp_audit_rows", value=data.get("audit_total", 0))])
    doc.add("wftp_audit_failed_5m", "gauge", "最近 5 分钟失败的审计事件数",
            [_sample("wftp_audit_failed_5m", value=data.get("failed_5m", 0))])
    doc.add("wftp_audit_spill_pending", "gauge", "还没回读入库的应急文件份数",
            [_sample("wftp_audit_spill_pending", value=audit.get("spill_pending", 0))])
    doc.add("wftp_audit_quarantined_total", "gauge", "被隔离保留的坏记录 / 未恢复文件数",
            [_sample("wftp_audit_quarantined_total", value=audit.get("quarantined", 0))])
    doc.add("wftp_audit_queue_depth", "gauge", "审计写入队列深度",
            [_sample("wftp_audit_queue_depth", value=audit.get("queue_depth", 0))])
    doc.add("wftp_audit_healthy", "gauge", "审计是否全部落账（1 健康 / 0 有积压或落盘失败）",
            [_sample("wftp_audit_healthy", value=1 if audit.get("healthy") else 0)])

    doc.add("wftp_alert_queue_depth", "gauge", "告警发送队列深度",
            [_sample("wftp_alert_queue_depth", value=alert.get("queue_depth", 0))])
    doc.add("wftp_alert_sent_total", "counter", "告警成功发送条数",
            [_sample("wftp_alert_sent_total", value=alert.get("sent", 0))])
    doc.add("wftp_alert_failed_total", "counter", "告警投递失败条数（已进死信）",
            [_sample("wftp_alert_failed_total", value=alert.get("failed", 0))])
    doc.add("wftp_alert_dropped_total", "counter", "队列满被丢弃的告警条数",
            [_sample("wftp_alert_dropped_total", value=alert.get("dropped", 0))])
    doc.add("wftp_alert_merged_total", "counter", "合并窗口内被合并的重复告警条数",
            [_sample("wftp_alert_merged_total", value=alert.get("merged", 0))])
    doc.add("wftp_alert_silenced_total", "counter", "静默期间被抑制的告警条数",
            [_sample("wftp_alert_silenced_total", value=alert.get("silenced", 0))])
    doc.add("wftp_alert_active", "gauge", "尚未恢复的告警数（按等级）", [
        _sample("wftp_alert_active", {"level": "P1"},
                len([a for a in alert.get("active") or [] if a.get("level") == "P1"])),
        _sample("wftp_alert_active", {"level": "P2"},
                len([a for a in alert.get("active") or [] if a.get("level") == "P2"])),
        _sample("wftp_alert_active", {"level": "P3"},
                len([a for a in alert.get("active") or [] if a.get("level") == "P3"])),
    ])
    doc.add("wftp_alert_silenced", "gauge", "当前是否处于静默窗口（1 是 / 0 否）", [
        _sample("wftp_alert_silenced", value=1 if alert.get("silenced_until", 0) > time.time() else 0)])

    # 2.0.8：配额判定计数（按口径分别可见）
    q = storage.stats()
    doc.add("wftp_quota_mode", "gauge", "当前配额判定口径（1 表示生效）", [
        _sample("wftp_quota_mode", {"mode": m}, 1 if q.get("mode") == m else 0)
        for m in storage.MODES])
    doc.add("wftp_quota_rejected_total", "counter", "配额判定拒绝的写入次数",
            [_sample("wftp_quota_rejected_total", value=q.get("rejected", 0))])
    doc.add("wftp_quota_admitted_total", "counter", "配额判定放行的写入次数",
            [_sample("wftp_quota_admitted_total", value=q.get("admitted", 0))])
    doc.add("wftp_quota_loose_allowed_total", "counter", "宽松口径下超额放行的次数",
            [_sample("wftp_quota_loose_allowed_total", value=q.get("loose_allowed", 0))])
    doc.add("wftp_quota_strict_guarded_total", "counter", "严格口径下因统计未完成被拦的次数",
            [_sample("wftp_quota_strict_guarded_total", value=q.get("strict_guarded", 0))])
    doc.add("wftp_group_disk_free_bytes", "gauge", "账号组目录所在盘的剩余空间",
            [_sample("wftp_group_disk_free_bytes", {"group": g.get("name") or ""}, g.get("free", 0))
             for g in data.get("groups") or []])
    doc.add("wftp_group_disk_used_percent", "gauge", "账号组目录所在盘的使用率（%）",
            [_sample("wftp_group_disk_used_percent", {"group": g.get("name") or ""},
                     g.get("percent", 0)) for g in data.get("groups") or []])
    # 2.0.11：按账号组维度的会话 / 限速命中 / 当日上下行
    gstats = data.get("group_stats") or []
    doc.add("wftp_group_sessions", "gauge", "该账号组当前在线会话数",
            [_sample("wftp_group_sessions", {"group": g.get("group") or ""},
                     g.get("sessions", 0)) for g in gstats])
    doc.add("wftp_group_throttle_hits_total", "counter", "该账号组被限速拦住（等待令牌）的累计次数",
            [_sample("wftp_group_throttle_hits_total", {"group": g.get("group") or ""},
                     g.get("throttle_hits", 0)) for g in gstats])
    doc.add("wftp_group_traffic_upload_bytes", "gauge", "该账号组当日累计上传字节",
            [_sample("wftp_group_traffic_upload_bytes", {"group": g.get("group") or ""},
                     g.get("upload_bytes", 0)) for g in gstats])
    doc.add("wftp_group_traffic_download_bytes", "gauge", "该账号组当日累计下载字节",
            [_sample("wftp_group_traffic_download_bytes", {"group": g.get("group") or ""},
                     g.get("download_bytes", 0)) for g in gstats])
    # 2.0.11：阈值本身与是否越线（Grafana 上直接看「哪条红了」）
    try:
        from . import thresholds as _thresholds
        rows = _thresholds.evaluate(data)
    except Exception:  # noqa: BLE001
        log.debug("阈值判定失败", exc_info=True)
        rows = []
    doc.add("wftp_threshold_limit", "gauge", "告警阈值的生效值（0 表示该项不告警）",
            [_sample("wftp_threshold_limit", {"key": r["key"]}, r["limit"]) for r in rows])
    doc.add("wftp_threshold_breached", "gauge", "该阈值当前是否越线（1 越线 / 0 正常）",
            [_sample("wftp_threshold_breached", {"key": r["key"]}, 1 if r["breached"] else 0)
             for r in rows])
    return "\n".join(doc.lines) + "\n"


def health(runtime: Any = None) -> tuple[dict, int]:
    """轻量健康检查：返回 (payload, HTTP 状态码)。

    只用布尔结论与计数，不带账号、路径、IP、密钥；异常态返回 503 让探针摘流量。
    """
    data = collect(runtime)
    audit = data.get("audit") or {}
    alert = data.get("alerts") or {}
    sftp = data.get("sftp") or {}
    ftp = data.get("ftp") or {}
    checks: dict[str, str] = {}

    db_ok = True
    try:
        from . import database as db
        with db.connect() as con:
            con.execute("SELECT 1").fetchone()
    except Exception:  # noqa: BLE001
        db_ok = False
    checks["database"] = "ok" if db_ok else "bad"

    # 只有「应当运行」的服务才参与判定：FTP 默认关闭，关了不算故障
    ftp_expected = sftp_expected = True
    try:
        from . import database as _db
        ftp_expected = (_db.get_setting("ftp_enabled", "0") == "1")
    except Exception:  # noqa: BLE001
        ftp_expected = False
    for name, status, expected in (("sftp", sftp, sftp_expected),
                                   ("ftp", ftp, ftp_expected)):
        if not status and not expected:
            continue
        if not status:
            checks[name] = "bad"
            continue
        if status.get("running"):
            checks[name] = "ok"
        else:
            checks[name] = "bad" if expected else "ok"

    checks["audit"] = "ok" if audit.get("healthy") else "warn"
    checks["alerts"] = "ok" if alert.get("dropped", 0) == 0 else "warn"
    # 2.1.1：只读降级说明「服务活着但不能写」，探针应看到 degraded 而不是全绿
    try:
        from . import heartbeat as _hb
        degrade_state = "degraded" if _hb.degrade_active() else "ok"
        checks["readonly"] = "warn" if degrade_state == "degraded" else "ok"
    except Exception:  # noqa: BLE001 - 探针不能因为读不到标记就报错
        checks["readonly"] = "ok"

    group_disk = data.get("groups") or []
    low = [g for g in group_disk if (g.get("percent") or 0) >= 95]
    checks["disk"] = "warn" if low else "ok"

    if "bad" in checks.values():
        overall = "bad"
    elif "warn" in checks.values():
        overall = "degraded"
    else:
        overall = "ok"
    payload = {
        "status": overall,
        "version": data.get("version"),
        "uptime_seconds": int(time.time() - _START),
        "checks": checks,
    }
    return payload, (503 if overall == "bad" else 200)
