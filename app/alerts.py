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

_queue: "queue.Queue[dict | None]" = queue.Queue()
_thread: threading.Thread | None = None
_thread_lock = threading.Lock()
_rate_lock = threading.Lock()
_last_sent: dict[str, float] = {}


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
                return
            _last_sent[key] = now
    except Exception:
        pass
    _ensure_thread()
    _queue.put({"event": event, "username": username, "ip": ip, "detail": detail,
                "success": success, "ts": time.time()})


def _worker() -> None:
    while True:
        item = _queue.get()
        try:
            if item is None:
                return
            _send_all(item)
        except Exception:
            log.exception("发送安全告警失败")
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
