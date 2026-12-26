"""实时传输登记表（1.9.7 / 审查意见 #41）。

SFTP 与 FTP 每打开一个文件、每次读写都调用这里，管理台总览据此显示
「正在传输的文件 / 进度 / 速度 / 预计剩余」。全部是内存态、按会话线程写入，
不落库、不参与审计（审计仍在传输结束时写一条）。

设计取舍：
- 只保留 `MAX_ITEMS` 条，超出直接丢最旧的，避免长时间卡死时内存无限增长；
- 速度用最近几秒的增量做滑动估计，而不是总量除以总时长，这样中途变慢能立刻反映；
- `snapshot()` 只返回 60 秒内还有更新的条目，客户端异常断线留下的僵尸条目会自然消失。
"""
from __future__ import annotations

import threading
import time
from typing import Any

MAX_ITEMS = 400
STALE_SECONDS = 60.0
SPEED_WINDOW = 4.0
_lock = threading.Lock()
_items: dict[int, dict[str, Any]] = {}
_seq = 0


def reset_for_tests() -> None:
    global _seq
    with _lock:
        _items.clear()
        _seq = 0


def start(username: str, ip: str, protocol: str, path: str, direction: str,
          total: int = 0, limit_kbps: int = 0) -> int:
    """登记一个进行中的传输，返回句柄 id；direction 为 upload/download。"""
    global _seq
    now = time.time()
    with _lock:
        _seq += 1
        tid = _seq
        _items[tid] = {
            "id": tid, "username": username or "-", "ip": ip or "-",
            "protocol": protocol, "path": path, "direction": direction,
            "total": max(0, int(total or 0)), "done": 0,
            "limit_kbps": max(0, int(limit_kbps or 0)),
            "started": now, "updated": now, "state": "running",
            "_marks": [(now, 0)],
        }
        if len(_items) > MAX_ITEMS:
            for old in sorted(_items, key=lambda k: _items[k]["started"])[:len(_items) - MAX_ITEMS]:
                _items.pop(old, None)
    return tid


def update(tid: int, delta: int) -> None:
    """累计已传输字节（增量）。"""
    if not tid or delta <= 0:
        return
    now = time.time()
    with _lock:
        item = _items.get(tid)
        if not item:
            return
        item["done"] += int(delta)
        item["updated"] = now
        marks = item["_marks"]
        marks.append((now, item["done"]))
        while len(marks) > 2 and now - marks[0][0] > SPEED_WINDOW:
            marks.pop(0)


def set_total(tid: int, total: int) -> None:
    with _lock:
        item = _items.get(tid)
        if item and total and total > 0:
            item["total"] = int(total)


def finish(tid: int, state: str = "done") -> None:
    if not tid:
        return
    with _lock:
        item = _items.get(tid)
        if not item:
            return
        item["state"] = state
        item["updated"] = time.time()
        item["_marks"] = []


def cancel(tid: int) -> None:
    finish(tid, "failed")


def _speed_kbps(item: dict[str, Any]) -> float:
    marks = item.get("_marks") or []
    if len(marks) < 2:
        return 0.0
    (t0, b0), (t1, b1) = marks[0], marks[-1]
    span = t1 - t0
    if span <= 0.05:
        return 0.0
    return max(0.0, (b1 - b0) / span / 1024.0)


def _speed_text(kbps: float) -> str:
    if kbps >= 1024:
        return "%.1f MB/s" % (kbps / 1024.0)
    return "%.0f KB/s" % kbps


def _size_text(value: int) -> str:
    value = int(value or 0)
    if value >= 1024 ** 3:
        return "%.2f GB" % (value / 1024.0 ** 3)
    if value >= 1024 ** 2:
        return "%.1f MB" % (value / 1024.0 ** 2)
    if value >= 1024:
        return "%.0f KB" % (value / 1024.0)
    return "%d B" % value


def _eta_text(kbps: float, remain: int) -> str:
    if kbps <= 0 or remain <= 0:
        return "—"
    seconds = int(remain / (kbps * 1024.0))
    if seconds >= 3600:
        return "约 %d 小时 %d 分" % (seconds // 3600, (seconds % 3600) // 60)
    if seconds >= 60:
        return "约 %d 分 %d 秒" % (seconds // 60, seconds % 60)
    return "约 %d 秒" % max(1, seconds)


def snapshot(include_finished: bool = False) -> list[dict[str, Any]]:
    """按开始时间倒序返回仍在进行中的传输，附带速度、进度与预计剩余。"""
    now = time.time()
    out: list[dict[str, Any]] = []
    with _lock:
        for item in _items.values():
            running = item["state"] == "running"
            if not include_finished and not running:
                continue
            if running and now - item["updated"] > STALE_SECONDS:
                continue
            kbps = _speed_kbps(item) if running else 0.0
            done, total = int(item["done"]), int(item["total"])
            percent = round(done * 100.0 / total, 1) if total else None
            out.append({
                "id": item["id"], "username": item["username"], "ip": item["ip"],
                "protocol": item["protocol"], "direction": item["direction"],
                "path": item["path"], "done": done, "total": total,
                "percent": percent, "speed_kbps": round(kbps, 1),
                "speed_text": _speed_text(kbps), "done_text": _size_text(done),
                "total_text": _size_text(total) if total else "未知",
                "eta_text": _eta_text(kbps, total - done) if total else "—",
                "elapsed_text": _elapsed_text(now - item["started"]),
                "state": item["state"], "limit_kbps": item["limit_kbps"],
            })
    out.sort(key=lambda x: (x["state"] != "running", -x["id"]))
    return out


def _elapsed_text(seconds: float) -> str:
    seconds = int(max(0, seconds))
    if seconds >= 3600:
        return "%d 小时 %d 分" % (seconds // 3600, (seconds % 3600) // 60)
    if seconds >= 60:
        return "%d 分 %d 秒" % (seconds // 60, seconds % 60)
    return "%d 秒" % seconds


def summary() -> dict[str, Any]:
    items = snapshot()
    up = sum(i["speed_kbps"] for i in items if i["direction"] == "upload")
    down = sum(i["speed_kbps"] for i in items if i["direction"] == "download")
    return {"count": len(items), "upload_kbps": round(up, 1),
            "download_kbps": round(down, 1),
            "upload_text": _speed_text(up), "download_text": _speed_text(down)}


class Throttle:
    """单文件限速器：按 kbps 控制节奏，只在超出预算时 sleep 差额。

    用法：`th = Throttle(kbps)`，每传完一块调 `th.wait(nbytes)`。
    不限速（kbps<=0）时是空操作，调用开销只有一次判断。
    """

    def __init__(self, kbps: int = 0):
        self.kbps = max(0, int(kbps or 0))
        self.sent = 0
        self._t0 = time.monotonic()

    def wait(self, nbytes: int) -> None:
        if self.kbps <= 0 or nbytes <= 0:
            return
        self.sent += int(nbytes)
        expect = self.sent / (self.kbps * 1024.0)
        actual = time.monotonic() - self._t0
        if expect > actual:
            # 一次最多睡 0.5 秒，避免长 sleep 让客户端以为连接卡死
            time.sleep(min(0.5, expect - actual))
