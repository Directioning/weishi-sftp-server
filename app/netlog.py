"""连接类事件降噪：同一来源按小时聚合，避免扫描器把审计日志刷爆。

策略（对应设置项 log_connect / geo_log_policy）：
- `all`     ：每条原始记录照旧写入；
- `summary` ：同一来源每小时第一条照常记原始事件，窗口内后续只计数，
              窗口翻页时补一条 `*_summary` 汇总（默认）；
- `off`     ：不记录。

窗口是"懒翻页"：下一条同来源事件到来时结算上一小时。所以一个来源只来过一次时，
日志里就是那一条原始记录，不会凭空多出汇总。
"""
from __future__ import annotations

import threading
import time

from . import database as db

WINDOW_SEC = 3600

_lock = threading.Lock()
_buckets: dict[tuple[str, str], dict] = {}

_KINDS = {
    "connect": ("connect", "connect_summary", "FTP 连接建立", "1 小时内新建连接 {n} 次（均未登录或已断开）"),
    "geo_block": ("geo_block", "geo_block_summary", "来源地域限制，连接已拒绝",
                  "1 小时内按地域拒绝 {n} 次"),
}


def _write(event: str, ip: str, detail: str) -> None:
    try:
        db.audit_async(event, username="", ip=ip, path="", detail=detail, success=True)
    except Exception:  # 审计失败不能影响连接处理
        pass


def note(kind: str, ip: str, policy: str, detail: str = "") -> None:
    meta = _KINDS.get(kind)
    if not meta:
        return
    event, summary_event, default_detail, summary_tpl = meta
    policy = (policy or "summary").strip().lower()
    if policy == "off":
        return
    detail = detail or default_detail
    if policy == "all":
        _write(event, ip, detail)
        return

    now = time.time()
    key = (kind, ip)
    flush: list[tuple[str, int]] = []
    first = False
    with _lock:
        bucket = _buckets.get(key)
        if bucket is None or now - bucket["start"] >= WINDOW_SEC:
            if bucket is not None and bucket["count"] > 1:
                flush.append((ip, bucket["count"]))
            _buckets[key] = {"start": now, "count": 1}
            first = True
        else:
            bucket["count"] += 1
    if first:
        _write(event, ip, detail)
    for item_ip, count in flush:
        _write(summary_event, item_ip, summary_tpl.format(n=count))


def flush_all() -> None:
    """服务停止前把未结算的聚合写入审计。"""
    with _lock:
        pending = [(k, v["count"]) for k, v in _buckets.items() if v["count"] > 1]
        _buckets.clear()
    for (kind, ip), count in pending:
        meta = _KINDS.get(kind)
        if meta:
            _write(meta[1], ip, meta[3].format(n=count))


def reset() -> None:
    with _lock:
        _buckets.clear()
