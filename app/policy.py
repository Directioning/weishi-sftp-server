"""网络侧策略的轻量快照：地域过滤与连接日志策略。

设置页保存后不重启服务也要生效，所以这里用 5 秒 TTL 缓存，
既避免每条连接都查一次 SQLite，也不用改服务生命周期。
"""
from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_cache: dict = {"ts": 0.0, "value": None}
_TTL = 5.0


def net() -> dict:
    now = time.time()
    with _lock:
        if _cache["value"] is not None and now - _cache["ts"] < _TTL:
            return _cache["value"]
    from . import database as db
    try:
        mode = (db.get_setting("geo_mode", "off") or "off").strip().lower()
        geo_log = (db.get_setting("geo_log_policy", "summary") or "summary").strip().lower()
        log_conn = (db.get_setting("log_connect", "summary") or "summary").strip().lower()
    except Exception:
        mode, geo_log, log_conn = "off", "summary", "summary"
    if mode not in {"off", "cn", "ip"}:
        mode = "off"
    if geo_log not in {"off", "summary", "all"}:
        geo_log = "summary"
    if log_conn not in {"off", "summary", "all"}:
        log_conn = "summary"
    value = {"geo_mode": mode, "geo_log_policy": geo_log, "log_connect": log_conn}
    with _lock:
        _cache["value"] = value
        _cache["ts"] = now
    return value


def reset() -> None:
    with _lock:
        _cache["value"] = None
        _cache["ts"] = 0.0
