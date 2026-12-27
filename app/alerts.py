"""安全告警出口：Webhook 与 SMTP 邮件，异步发送并做频率抑制。"""
from __future__ import annotations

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

log = logging.getLogger("alerts")

ALERT_EVENTS = {
    "ip_ban": "IP 被封禁",
    "account_lock": "账号被锁定",
    "bulk_alert": "批量破坏性操作",
    "permanent_ban": "加入永久封禁池",
    "firewall_check": "防火墙封禁校验失败",
    "login_denied_summary": "高频重复认证拒绝",
}

# 1.9.10（审查意见 #17）：队列必须有上限，出口故障时宁可丢最旧的告警也不无限吃内存
ALERT_QUEUE_MAX = 200
ALERT_RETRY = 2
_queue: "queue.Queue[dict | None]" = queue.Queue(maxsize=ALERT_QUEUE_MAX)
_thread: threading.Thread | None = None
_thread_lock = threading.Lock()
_rate_lock = threading.Lock()
_stat_lock = threading.Lock()
_last_sent: dict[str, float] = {}
_stats = {"sent": 0, "failed": 0, "dropped": 0, "merged": 0, "retried": 0,
          "last_error": "", "last_error_at": 0.0}


def _bump(name: str, delta: int = 1) -> None:
    with _stat_lock:
        _stats[name] = _stats.get(name, 0) + delta


def health() -> dict:
    """告警出口状态：队列深度、已发/失败/丢弃/合并次数与最近错误。"""
    with _stat_lock:
        snapshot = dict(_stats)
    snapshot["queue_depth"] = _queue.qsize()
    snapshot["queue_max"] = ALERT_QUEUE_MAX
    snapshot["healthy"] = snapshot["dropped"] == 0
    return snapshot


def reset_for_tests() -> None:
    with _stat_lock:
        for key in ("sent", "failed", "dropped", "merged", "retried"):
            _stats[key] = 0
        _stats["last_error"] = ""
        _stats["last_error_at"] = 0.0
    with _rate_lock:
        _last_sent.clear()


def _ensure_thread() -> None:
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    with _thread_lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_worker, name="alert-sender", daemon=True)
            _thread.start()


def notify_event(event: str, username: str = "", ip: str = "", detail: str = "",
                 success: bool = True) -> None:
    if event not in ALERT_EVENTS:
        return
    if event == "firewall_check" and success:
        return
    try:
        from . import database as db
        interval = max(30, db.get_int_setting("alert_min_interval", 300))
        key = f"{event}:{ip}:{detail[:40]}"
        now = time.time()
        with _rate_lock:
            if now - _last_sent.get(key, 0) < interval:
                # 同源重复告警合并计数，不再堆进队列
                _bump("merged")
                return
            _last_sent[key] = now
    except Exception:
        log.debug("alerts.py:91 except Exception:", exc_info=True)
    _ensure_thread()
    try:
        _queue.put_nowait({"event": event, "username": username, "ip": ip, "detail": detail,
                           "success": success, "ts": time.time()})
    except queue.Full:
        _bump("dropped")
        with _stat_lock:
            dropped = _stats["dropped"]
        if dropped <= 5 or dropped % 50 == 0:
            log.error("告警队列已满(%s)，本次告警被丢弃，累计 %s 条",
                      ALERT_QUEUE_MAX, dropped)


def _worker() -> None:
    while True:
        item = _queue.get()
        try:
            if item is None:
                return
            last_exc: Exception | None = None
            for attempt in range(ALERT_RETRY + 1):
                try:
                    _send_all(item)
                    _bump("sent")
                    last_exc = None
                    break
                except Exception as exc:  # noqa: BLE001 - 发送失败要重试并留痕
                    last_exc = exc
                    if attempt < ALERT_RETRY:
                        _bump("retried")
                        time.sleep(min(15, 5 * (attempt + 1)))
            if last_exc is not None:
                _bump("failed")
                with _stat_lock:
                    _stats["last_error"] = str(last_exc)[:200]
                    _stats["last_error_at"] = time.time()
                log.exception("发送安全告警失败（已重试 %s 次）", ALERT_RETRY)
        finally:
            _queue.task_done()


def _text(item: dict) -> str:
    title = ALERT_EVENTS.get(item["event"], item["event"])
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(item["ts"]))
    return (f"[唯识科技SFTP] {title}\n"
            f"时间：{ts}\n主机：{socket.gethostname()}\n"
            f"账号：{item.get('username') or '-'}\n来源 IP：{item.get('ip') or '-'}\n"
            f"详情：{item.get('detail') or '-'}")


def _send_all(item: dict) -> None:
    try:
        from . import database as db
        cfg = db.get_settings()
    except Exception:
        return
    text = _text(item)
    payload = {
        "event": item["event"], "title": ALERT_EVENTS.get(item["event"], item["event"]),
        "host": socket.gethostname(), "ts": int(item["ts"]),
        "username": item.get("username") or "", "ip": item.get("ip") or "",
        "detail": item.get("detail") or "",
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    url = (cfg.get("alert_webhook_url") or "").strip()
    if url:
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
            log.info("Webhook 告警已发送 event=%s", item["event"])
        except Exception as exc:
            log.warning("Webhook 告警发送失败：%s", exc)

    host = (cfg.get("alert_smtp_host") or "").strip()
    to_addr = (cfg.get("alert_smtp_to") or "").strip()
    if host and to_addr:
        try:
            msg = EmailMessage()
            msg["Subject"] = f"[唯识科技SFTP] {ALERT_EVENTS.get(item['event'], item['event'])}"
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
            log.info("邮件告警已发送 event=%s", item["event"])
        except Exception as exc:
            log.warning("邮件告警发送失败：%s", exc)


def test_alert() -> tuple[bool, str]:
    try:
        from . import database as db
        cfg = db.get_settings()
    except Exception as exc:
        return False, str(exc)
    if not (cfg.get("alert_webhook_url") or "").strip() and not (
            (cfg.get("alert_smtp_host") or "").strip() and (cfg.get("alert_smtp_to") or "").strip()):
        return False, "尚未配置 Webhook 或邮件收件人"
    item = {"event": "bulk_alert", "username": "test", "ip": "127.0.0.1",
            "detail": "管理台测试告警", "success": False, "ts": time.time()}
    try:
        _send_all(item)
        return True, "测试告警已提交发送"
    except Exception as exc:
        return False, str(exc)
