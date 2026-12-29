"""安全告警出口：Webhook 与 SMTP 邮件，异步发送、分级、合并、静默与投递留痕。

2.0.6（对应第三方 v2.0 复核意见「告警只有发出去，没有分级与抑制」）：
  * 告警分级 P1 / P2 / P3，可按最低等级过滤；
  * 同源重复告警在合并窗口内只发一条，并累计次数；
  * 全站静默 N 分钟（维护窗口用），静默期间只计数不发送；
  * 条件恢复时发一条「已恢复」通知，带上持续时长与累计次数；
  * 每条告警的投递结果写 `data/alert_trace.jsonl`，全部通道失败写 `alert_dead_letter.jsonl`。
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import logging
import queue
import smtplib
import socket
import threading
import time
from email.message import EmailMessage

from .config import DATA_DIR

log = logging.getLogger("alerts")

ALERT_EVENTS = {
    "ip_ban": "IP 被封禁",
    "account_lock": "账号被锁定",
    "bulk_alert": "批量破坏性操作",
    "permanent_ban": "加入永久封禁池",
    "firewall_check": "防火墙封禁校验失败",
    "login_denied_summary": "高频重复认证拒绝",
    "service_down": "服务停止或启动失败",
    "disk_low": "磁盘剩余空间不足",
    "auto_backup_fail": "自动备份失败",
    "audit_unhealthy": "审计未落账告警",
    # 2.0.11：告警自身积压（发送通道卡住时由阈值检查触发）
    "alert_backlog": "告警发送积压",
    # 2.0.14：账号即将到期（P3 提示，同一账号每轮提醒只发一次）
    "account_expiring": "账号即将到期",
    # 2.0.16：账号组用量跨 80/90/100% 分档（等级随档位 P3/P2/P1）
    "storage_band": "账号组空间超阈值",
    # 2.1.0：备份时效与可恢复性（自用时最要紧的两件事）
    "backup_stale": "备份长时间未更新",
    "backup_verify_fail": "备份验真未通过",
    # 2.1.21：备份只在本机，从没拷到别处（机器坏了就一起没）
    "backup_offsite": "备份没有异地留档",
    # 2.1.26：按周在副本上真恢复一遍的演练（最旧一份也测，别只测最新的）
    "backup_drill_fail": "还原演练未通过（备份可能恢复不了）",
    "backup_drill_overdue": "还原演练长时间没跑成功",
    # 2.1.1：连续崩溃后自动降级只读（必须人工解除）
    "degraded_mode": "系统进入只读降级",
    # 2.1.2：数据完整性（数据库体检 / 审计链 / 三方对账）
    "integrity_fail": "数据库完整性体检未通过",
    "audit_chain_broken": "审计链校验断开",
    "reconcile_drift": "数据对账发现偏差",
    # 2.1.14：看门狗判定整机故障（盘满等），主动停手等人处理
    "watchdog_host_fault": "看门狗判定整机故障，暂停自动拉起",
    # 2.1.15：未知原因反复拉起仍未恢复，看门狗停手等人排查
    "watchdog_restart_limit": "看门狗暂停自动拉起（未知原因超重试上限）",
}

# 2.0.6：告警分级。P1 需要立刻处理，P2 当天处理，P3 记录观察。
SEVERITY = {
    "account_lock": "P1",
    "bulk_alert": "P1",
    "firewall_check": "P1",
    "service_down": "P1",
    "ip_ban": "P2",
    "disk_low": "P2",
    "auto_backup_fail": "P2",
    "audit_unhealthy": "P2",
    "permanent_ban": "P3",
    "login_denied_summary": "P3",
    "alert_backlog": "P3",
    "account_expiring": "P3",
    "storage_band": "P2",
    "backup_stale": "P2",
    "backup_verify_fail": "P1",
    # 2.1.21：备份本身可用、只是没拷到别处，属于「该安排但没到今天不行」，P2
    "backup_offsite": "P2",
    # 2.1.26：演练失败意味着「真出事时恢复不了」，与验真失败同档 P1；
    # 长期没跑成功则先是「没人替你验证过」，P2 提醒
    "backup_drill_fail": "P1",
    "backup_drill_overdue": "P2",
    # 2.1.1：只读降级意味着有人必须到机器前面看，属于最急的一档
    "degraded_mode": "P1",
    # 2.1.2：数据库坏了、审计链断了都是 P1；对账偏差先报告，属 P2
    "integrity_fail": "P1",
    "audit_chain_broken": "P1",
    "reconcile_drift": "P2",
    # 2.1.14：看门狗停手说明机器层面要人看一眼（盘满等），与只读降级同档
    "watchdog_host_fault": "P1",
    # 2.1.15：反复拉起都不回来，等同「需要人来看」，同档 P1
    "watchdog_restart_limit": "P1",
}
LEVEL_ORDER = {"P1": 1, "P2": 2, "P3": 3}
LEVEL_TEXT = {"P1": "P1 紧急", "P2": "P2 重要", "P3": "P3 提示"}

# 1.9.10（审查意见 #17）：队列必须有上限，出口故障时宁可丢最旧的告警也不无限吃内存
ALERT_QUEUE_MAX = 200
ALERT_RETRY = 2
TRACE_NAME = "alert_trace.jsonl"
DEAD_NAME = "alert_dead_letter.jsonl"
TRACE_KEEP = 1000

_queue: "queue.Queue[dict | None]" = queue.Queue(maxsize=ALERT_QUEUE_MAX)
_thread: threading.Thread | None = None
_thread_lock = threading.Lock()
_rate_lock = threading.Lock()
_stat_lock = threading.Lock()
_last_sent: dict[str, float] = {}
_active: dict[str, dict] = {}
# 2.1.29（Muse 复审）：静默期内被压掉的告警不再「压完就没了」。
# 这里按 key 记待补发条目，静默窗口结束后第一次有告警进出时补发一次（累计条数合并成一条）。
_pending_resend: dict[str, dict] = {}
PENDING_MAX = 50
_silence_until = 0.0
_silence_reason = ""
_stats = {"sent": 0, "failed": 0, "dropped": 0, "merged": 0, "retried": 0,
          "filtered": 0, "silenced": 0, "recovered": 0, "skipped": 0, "bypassed": 0,
          "resent": 0,
          "last_error": "", "last_error_at": 0.0}


def _bump(name: str, delta: int = 1) -> None:
    with _stat_lock:
        _stats[name] = _stats.get(name, 0) + delta


def level_of(event: str) -> str:
    return SEVERITY.get(event, "P3")


def health() -> dict:
    """告警出口状态：队列深度、各级计数、静默窗口与当前未恢复的告警。"""
    with _stat_lock:
        snapshot = dict(_stats)
        active = []
        for value in _active.values():
            item = dict(value)
            item["first_text"] = time.strftime("%Y-%m-%d %H:%M:%S",
                                               time.localtime(item.get("first_ts") or time.time()))
            active.append(item)
        until = _silence_until
        reason = _silence_reason
    snapshot["queue_depth"] = _queue.qsize()
    snapshot["queue_max"] = ALERT_QUEUE_MAX
    snapshot["pending_resend"] = len(_pending_resend)
    snapshot["silenced_until"] = until
    snapshot["silenced_text"] = (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(until))
                                if until > time.time() else "")
    snapshot["silence_reason"] = reason
    snapshot["active"] = sorted(active, key=lambda item: LEVEL_ORDER.get(item.get("level"), 9))
    snapshot["active_count"] = len(active)
    snapshot["p1_active"] = len([a for a in active if a.get("level") == "P1"])
    snapshot["healthy"] = snapshot["dropped"] == 0 and snapshot["p1_active"] == 0
    return snapshot


def reset_for_tests() -> None:
    global _silence_until, _silence_reason
    with _stat_lock:
        for key in ("sent", "failed", "dropped", "merged", "retried", "filtered",
                    "silenced", "recovered", "skipped", "bypassed", "resent"):
            _stats[key] = 0
        _stats["last_error"] = ""
        _stats["last_error_at"] = 0.0
        _active.clear()
        _pending_resend.clear()
        _silence_until = 0.0
        _silence_reason = ""
    with _rate_lock:
        _last_sent.clear()


# ---------------------------------------------------------------- 静默与恢复

def silence(minutes: int, reason: str = "") -> float:
    """全站静默 N 分钟（0 表示立即恢复发送）；返回静默截止时间戳。"""
    global _silence_until, _silence_reason
    minutes = max(0, int(minutes))
    until = time.time() + minutes * 60 if minutes else 0.0
    with _stat_lock:
        _silence_until = until
        _silence_reason = (reason or "")[:100] if minutes else ""
    if minutes:
        log.warning("告警出口已静默 %s 分钟（原因：%s）", minutes, reason or "-")
    else:
        log.warning("告警出口静默已解除")
    return until


def silenced_until() -> float:
    with _stat_lock:
        return _silence_until


def is_silenced(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    with _stat_lock:
        return _silence_until > now


def pending_resend_count() -> int:
    """静默期内被压下、等着静默结束后补发的条目数。"""
    with _stat_lock:
        return len(_pending_resend)


def _remember_pending(payload: dict) -> None:
    """静默期内被压下的告警记一条待补发：同 key 合并计数，超上限丢最老的。"""
    key = payload.get("key") or ""
    if not key:
        return
    now = payload.get("ts") or time.time()
    with _stat_lock:
        item = _pending_resend.get(key)
        if item:
            item["count"] = int(item.get("count") or 1) + 1
            item["last_ts"] = now
            return
        if len(_pending_resend) >= PENDING_MAX:
            oldest = min(_pending_resend.items(), key=lambda kv: kv[1].get("first_ts") or 0.0)
            _pending_resend.pop(oldest[0], None)
        _pending_resend[key] = {"payload": dict(payload), "count": 1,
                                "first_ts": now, "last_ts": now}


def flush_pending(now: float | None = None) -> list[str]:
    """静默窗口结束后补发待发条目（每 key 只补一次，累计条数写进明细）。

    返回实际补发的 key 列表。仍在静默窗口、或队列满时不动，留待下一轮。
    """
    now = time.time() if now is None else now
    if is_silenced(now):
        return []
    with _stat_lock:
        pending = list(_pending_resend.items())
        _pending_resend.clear()
        dropped_back = 0
    flushed: list[str] = []
    for key, item in pending:
        payload = dict(item.get("payload") or {})
        count = int(item.get("count") or 1)
        detail = payload.get("detail") or ""
        if count > 1:
            detail = ("%s（静默期内累计 %d 条）" % (detail, count)) if detail \
                else ("静默期内累计 %d 条" % count)
        payload.update({"detail": detail[:200], "count": count, "ts": now, "resend": True})
        _ensure_thread()
        try:
            _queue.put_nowait(payload)
        except queue.Full:
            with _stat_lock:
                _pending_resend.setdefault(key, item)
                dropped_back += 1
            continue
        with _stat_lock:
            _active[key] = {
                "key": key, "event": payload.get("event"), "level": payload.get("level"),
                "username": payload.get("username") or "", "ip": payload.get("ip") or "",
                "detail": (payload.get("detail") or "")[:200], "count": count,
                "first_ts": item.get("first_ts") or now, "last_ts": now, "queued": True,
            }
        with _rate_lock:
            _last_sent[key] = now
        _bump("resent")
        flushed.append(key)
    if dropped_back:
        _bump("dropped", dropped_back)
    return flushed


def active_alerts() -> list[dict]:
    with _stat_lock:
        return [dict(value) for value in _active.values()]


def resolve_event(event: str, username: str = "", ip: str = "", detail: str = "") -> bool:
    """条件恢复时调用：把对应告警标记为已恢复，并发一条恢复通知。

    返回 True 表示确实有一条活动告警被恢复。
    """
    key = f"{event}:{ip}:{(detail or '')[:40]}"
    with _stat_lock:
        item = _active.pop(key, None)
    if not item:
        return False
    now = time.time()
    _bump("recovered")
    _ensure_thread()
    try:
        _queue.put_nowait({
            "event": event, "username": username or item.get("username") or "",
            "ip": ip, "detail": detail, "success": True,
            "level": item.get("level") or level_of(event),
            "recovery": True, "count": item.get("count") or 1,
            "duration": max(0, int(now - (item.get("first_ts") or now))),
            "ts": now,
        })
    except queue.Full:
        _bump("dropped")
    return True


# ---------------------------------------------------------------- 投递留痕

def _trace_path():
    return DATA_DIR / TRACE_NAME


def _dead_path():
    return DATA_DIR / DEAD_NAME


def _append_jsonl(path, entry: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        log.debug("alerts 写投递留痕失败 path=%s", path, exc_info=True)


def trace(limit: int = 50) -> list[dict]:
    """最近的告警投递记录（最新的在前）。"""
    path = _trace_path()
    if not path.exists():
        return []
    limit = max(1, min(int(limit), 500))
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()[-limit:]
    except OSError:
        return []
    items = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except ValueError:
            log.debug("告警留痕有一行无法解析，已跳过：%s", line[:80])
    items.reverse()
    return items


def dead_letters(limit: int = 20) -> list[dict]:
    """投递彻底失败的告警（可人工重发）。"""
    path = _dead_path()
    if not path.exists():
        return []
    limit = max(1, min(int(limit), 200))
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()[-limit:]
    except OSError:
        return []
    items = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            items.append(json.loads(line))
        except ValueError:
            log.debug("告警留痕有一行无法解析，已跳过：%s", line[:80])
    items.reverse()
    return items


def _trim_trace() -> None:
    path = _trace_path()
    try:
        if path.stat().st_size > 512 * 1024:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()[-TRACE_KEEP:]
            with open(path, "w", encoding="utf-8") as fh:
                fh.writelines(lines)
    except OSError:
        log.debug("alerts 修剪投递留痕失败", exc_info=True)


# ---------------------------------------------------------------- 发送

def _ensure_thread() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    with _thread_lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, name="alert-sender", daemon=True)
            _thread.start()


def _min_level() -> str:
    try:
        from . import database as db
        value = (db.get_setting("alert_min_severity") or "P3").strip().upper()
    except Exception:  # noqa: BLE001
        return "P3"
    return value if value in LEVEL_ORDER else "P3"


def p1_bypass_silence() -> bool:
    """静默窗口内是否仍放行 P1（2.0.11，默认关闭）。"""
    try:
        from . import database as db
        return (db.get_setting("alert_p1_bypass_silence") or "0").strip() == "1"
    except Exception:  # noqa: BLE001
        return False


def rota_members() -> list[str]:
    """值班轮值表（换行 / 逗号 / 分号分隔，去重保序）。"""
    try:
        from . import database as db
        raw = db.get_setting("alert_rota_members") or ""
    except Exception:  # noqa: BLE001
        return []
    out: list[str] = []
    for piece in raw.replace(",", "\n").replace(";", "\n").splitlines():
        addr = piece.strip()
        if addr and addr not in out:
            out.append(addr)
    return out


def rota_enabled() -> bool:
    try:
        from . import database as db
        return (db.get_setting("alert_rota_enabled") or "0").strip() == "1"
    except Exception:  # noqa: BLE001
        return False


def rota_slot(iso_week: int | None = None) -> int:
    """当前值班人在轮值表里的下标（按 ISO 周推进，偏移量可调）。"""
    members = rota_members()
    if not members:
        return -1
    if iso_week is None:
        iso_week = _iso_week()
    try:
        from . import database as db
        offset = int(db.get_setting("alert_rota_offset") or 0)
    except Exception:  # noqa: BLE001
        offset = 0
    return (int(iso_week) + offset) % len(members)


def _iso_week() -> int:
    today = datetime.date.today()
    return int(today.isocalendar()[1])


def duty_recipient() -> str:
    """当前值班邮箱；没开轮值或轮值表为空时返回空串（调用方回落原收件人）。"""
    if not rota_enabled():
        return ""
    members = rota_members()
    if not members:
        return ""
    idx = rota_slot()
    return members[idx] if 0 <= idx < len(members) else ""


def rota_info() -> dict:
    """页面用：轮值是否启用、成员数、本周值班人、下周值班人。"""
    members = rota_members()
    enabled = rota_enabled() and bool(members)
    idx = rota_slot() if members else -1
    nxt = members[(idx + 1) % len(members)] if (members and idx >= 0) else ""
    return {
        "enabled": enabled, "members": len(members), "duty": members[idx] if idx >= 0 else "",
        "next": nxt, "slot": idx, "week": _iso_week(), "p1_bypass": p1_bypass_silence(),
    }


def notify_event(event: str, username: str = "", ip: str = "", detail: str = "",
                 success: bool = True, level: str | None = None) -> str:
    """投一条告警。返回处置结果（2.1.24 起不再返回 None）。

    返回值语义（调用方可以据此判断「到底有没有机会送达」）：
    - ``queued``   已进发送队列，后台线程会发送并在失败时重试；
    - ``merged``   同源告警 5 分钟内已发过一条，本次并入计数（视为已覆盖）；
    - ``filtered`` 低于当前最低等级，被配置过滤（有意为之）；
    - ``silenced`` 处于静默窗口且不绕过（有意为之）；
    - ``dropped``  队列满，本条丢弃（**没送达**，调用方应下轮重试）；
    - ``ignored``  事件未登记或无需告警（不构成告警）。
    """
    if event not in ALERT_EVENTS:
        return "ignored"
    if event == "firewall_check" and success:
        return "ignored"
    level = (level or level_of(event)).upper()
    if level not in LEVEL_ORDER:
        level = level_of(event)
    if LEVEL_ORDER[level] > LEVEL_ORDER[_min_level()]:
        _bump("filtered")
        return "filtered"
    if is_silenced():
        # 2.0.11：P1 是否绕过静默可配。默认不绕过（与 2.0.6 行为一致），
        # 打开后维护窗口里仍会把紧急告警发出去，避免半夜关键故障被静默吃掉。
        if level == "P1" and p1_bypass_silence():
            _bump("bypassed")
        else:
            _bump("silenced")
            # 2.1.29：静默期内压下的告警记待补发，静默结束后补一次，不再「压完就没了」。
            _remember_pending({
                "event": event, "username": username, "ip": ip, "detail": detail,
                "success": success, "level": level,
                "key": f"{event}:{ip}:{(detail or '')[:40]}", "ts": time.time(), "count": 1,
            })
            return "silenced"
    else:
        # 静默已经结束：先把这一轮之前被压下的条目补发掉（每 key 只补一次）
        if pending_resend_count():
            flush_pending()
    key = f"{event}:{ip}:{(detail or '')[:40]}"
    now = time.time()
    try:
        from . import database as db
        interval = max(30, db.get_int_setting("alert_min_interval", 300))
    except Exception:  # noqa: BLE001
        interval = 300
    # 2.1.27（Muse 复审）：merged 只在「同源确有一条已经入队」时才成立。
    # 2.1.24 的写法是入队之前就置 _last_sent 与 _active，队列满 dropped 后不回滚，
    # 于是下一轮重试同一条 P1 会命中同源合并返回 merged，被 _counts_as_done 当成
    # 已处理——从未入队的告警就此静默丢失。现在这两个记号只在入队成功后落。
    with _rate_lock:
        last = _last_sent.get(key, 0.0)
        item = _active.get(key)
        can_merge = bool(item) and bool(item.get("queued")) and (now - last) < interval
    if can_merge:
        # 同源重复告警合并计数，不再堆进队列
        _bump("merged")
        with _stat_lock:
            item = _active.get(key)
            if item:
                item["count"] = int(item.get("count") or 1) + 1
                item["last_ts"] = now
        return "merged"
    with _stat_lock:
        _active[key] = {
            "key": key, "event": event, "level": level, "username": username, "ip": ip,
            "detail": (detail or "")[:200], "count": 1, "first_ts": now, "last_ts": now,
            "queued": False,
        }
    _ensure_thread()
    try:
        _queue.put_nowait({"event": event, "username": username, "ip": ip, "detail": detail,
                           "success": success, "level": level, "key": key, "count": 1,
                           "ts": now})
    except queue.Full:
        # 没入队就不算发过：把这次建的台账条目撤掉（若并发线程已入队成功则保留）
        with _stat_lock:
            if not (_active.get(key) or {}).get("queued"):
                _active.pop(key, None)
        _bump("dropped")
        with _stat_lock:
            dropped = _stats["dropped"]
        if dropped <= 5 or dropped % 50 == 0:
            log.error("告警队列已满(%s)，本次告警被丢弃，累计 %s 条",
                      ALERT_QUEUE_MAX, dropped)
        return "dropped"
    with _stat_lock:
        item = _active.get(key)
        if item:
            item["queued"] = True
    with _rate_lock:
        _last_sent[key] = now
    return "queued"


def _handle(item: dict) -> None:
    """处理一条告警：重试发送 → 成功记轨迹，彻底失败记死信（单测也走这里）。"""
    last_exc: Exception | None = None
    result: dict = {}
    for attempt in range(ALERT_RETRY + 1):
        try:
            result = _send_all(item)
            if result.get("failed"):
                raise RuntimeError("；".join(result["failed"])[:200])
            last_exc = None
            break
        except Exception as exc:  # noqa: BLE001 - 发送失败要重试并留痕
            last_exc = exc
            if attempt < ALERT_RETRY:
                _bump("retried")
                time.sleep(min(15, 5 * (attempt + 1)))
    entry = {
        "ts": time.time(),
        "ts_text": time.strftime("%Y-%m-%d %H:%M:%S"),
        "event": item.get("event"), "level": item.get("level") or level_of(item["event"]),
        "ip": item.get("ip") or "", "username": item.get("username") or "",
        "detail": (item.get("detail") or "")[:200],
        "recovery": bool(item.get("recovery")),
        "channels": result.get("channels") or {},
        "attempts": ALERT_RETRY + 1 if last_exc else 1,
    }
    if last_exc is not None:
        _bump("failed")
        with _stat_lock:
            _stats["last_error"] = str(last_exc)[:200]
            _stats["last_error_at"] = time.time()
        entry["ok"] = False
        entry["error"] = str(last_exc)[:200]
        _append_jsonl(_dead_path(), entry)
        log.exception("发送安全告警失败（已重试 %s 次）", ALERT_RETRY)
    elif result.get("skipped"):
        _bump("skipped")
        entry["ok"] = False
        entry["error"] = "未配置 Webhook 或邮件通道"
    else:
        _bump("sent")
        entry["ok"] = True
    _append_jsonl(_trace_path(), entry)
    _trim_trace()


def _worker() -> None:
    while True:
        item = _queue.get()
        try:
            if item is None:
                return
            _handle(item)
        finally:
            _queue.task_done()


def _text(item: dict) -> str:
    title = ALERT_EVENTS.get(item["event"], item["event"])
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(item["ts"]))
    level = LEVEL_TEXT.get(item.get("level") or level_of(item["event"]), "P3 提示")
    if item.get("recovery"):
        head = f"[唯识科技SFTP][{level}] {title}（已恢复）"
        extra = (f"持续：{item.get('duration') or 0} 秒\n"
                 f"期间合并次数：{item.get('count') or 1}\n")
    else:
        head = f"[唯识科技SFTP][{level}] {title}"
        extra = f"累计次数：{item.get('count') or 1}\n"
    return (f"{head}\n"
            f"时间：{ts}\n主机：{socket.gethostname()}\n"
            f"账号：{item.get('username') or '-'}\n来源 IP：{item.get('ip') or '-'}\n"
            f"{extra}"
            f"详情：{item.get('detail') or '-'}")


def _send_all(item: dict) -> dict:
    """发往所有已配置通道，返回 {"channels": {...}, "failed": [...], "skipped": bool}。"""
    try:
        from . import database as db
        cfg = db.get_settings()
    except Exception:  # noqa: BLE001
        return {"channels": {}, "failed": ["读取配置失败"], "skipped": False}
    text = _text(item)
    payload = {
        "event": item["event"], "title": ALERT_EVENTS.get(item["event"], item["event"]),
        "level": item.get("level") or level_of(item["event"]),
        "recovery": bool(item.get("recovery")), "count": item.get("count") or 1,
        "host": socket.gethostname(), "ts": int(item["ts"]),
        "username": item.get("username") or "", "ip": item.get("ip") or "",
        "detail": item.get("detail") or "",
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    channels: dict[str, str] = {}
    failed: list[str] = []
    configured = 0
    url = (cfg.get("alert_webhook_url") or "").strip()
    if url:
        configured += 1
        try:
            from urllib.request import Request, urlopen
            headers = {"Content-Type": "application/json; charset=utf-8",
                       "User-Agent": "WeishiFTP-Alert/1.0"}
            secret = (cfg.get("alert_webhook_secret") or "").strip()
            if secret:
                headers["X-Weishi-Signature"] = "sha256=" + hmac.new(
                    secret.encode(), body, hashlib.sha256).hexdigest()
            req = Request(url, data=body, headers=headers, method="POST")
            with urlopen(req, timeout=8) as resp:
                resp.read(4096)
            channels["webhook"] = "ok"
            log.info("Webhook 告警已发送 event=%s", item["event"])
        except Exception as exc:  # noqa: BLE001
            channels["webhook"] = "error: %s" % str(exc)[:120]
            failed.append("webhook：%s" % str(exc)[:120])
            log.warning("Webhook 告警发送失败：%s", exc)

    host = (cfg.get("alert_smtp_host") or "").strip()
    # 2.0.11：开了值班轮值就发给本周值班人（多个邮箱仍按逗号拆分发送）；
    # 没开或轮值表为空时沿用 alert_smtp_to，行为与 2.0.6 一致。
    to_addr = (duty_recipient() or (cfg.get("alert_smtp_to") or "")).strip()
    if host and to_addr:
        configured += 1
        try:
            msg = EmailMessage()
            msg["Subject"] = "[唯识科技SFTP]%s %s" % (
                "[%s]" % LEVEL_TEXT.get(item.get("level") or level_of(item["event"]), ""),
                ALERT_EVENTS.get(item['event'], item['event'])
                + ("（已恢复）" if item.get("recovery") else ""))
            msg["From"] = (cfg.get("alert_smtp_user") or "weishi@localhost").strip()
            msg["To"] = to_addr
            msg.set_content(text)
            port = int(cfg.get("alert_smtp_port") or 587)
            mode = (cfg.get("alert_smtp_tls") or "starttls").lower()
            if port == 465 or mode == "ssl":
                server = smtplib.SMTP_SSL(host, port, timeout=10)
            else:
                server = smtplib.SMTP(host, port, timeout=10)
                if mode == "starttls":
                    server.starttls()
            user = (cfg.get("alert_smtp_user") or "").strip()
            pwd = cfg.get("alert_smtp_password") or ""
            if user:
                server.login(user, pwd)
            server.send_message(msg)
            server.quit()
            channels["smtp"] = "ok"
            log.info("邮件告警已发送 event=%s", item["event"])
        except Exception as exc:  # noqa: BLE001
            channels["smtp"] = "error: %s" % str(exc)[:120]
            failed.append("smtp：%s" % str(exc)[:120])
            log.warning("邮件告警发送失败：%s", exc)
    return {"channels": channels, "failed": failed, "skipped": configured == 0}


def test_alert() -> tuple[bool, str]:
    try:
        from . import database as db
        cfg = db.get_settings()
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if not (cfg.get("alert_webhook_url") or "").strip() and not (
            (cfg.get("alert_smtp_host") or "").strip() and (cfg.get("alert_smtp_to") or "").strip()):
        return False, "尚未配置 Webhook 或邮件收件人"
    item = {"event": "bulk_alert", "username": "test", "ip": "127.0.0.1",
            "detail": "管理台测试告警", "success": False, "level": "P1",
            "count": 1, "ts": time.time()}
    try:
        result = _send_all(item)
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)
    if result.get("failed"):
        return False, "；".join(result["failed"])
    return True, "测试告警已提交发送"
