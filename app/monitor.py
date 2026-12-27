"""服务器资源与磁盘容量采集。

不依赖 psutil：Windows 用 kernel32 / GlobalMemoryStatusEx，Linux 读取 /proc。
磁盘增量保存在 SQLite，按盘符与天/周/月/年聚合。
"""
from __future__ import annotations

import logging
import ctypes
import os
import shutil
import string
import sys
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from . import database as db

log = logging.getLogger("monitor")

GIB = 1024 ** 3
MIB = 1024 ** 2
LOW_SPACE_BYTES = 10 * GIB
STORAGE_INTERVAL = 15 * 60
STORAGE_RETENTION_DAYS = 400
DRIVE_COLORS = ["#4353e8", "#0e9384", "#f79009", "#7a5af8", "#12b76a", "#e04f16"]


# ---------------------------------------------------------------- 容量

def _drive_of(path: str) -> str:
    try:
        value = os.path.abspath(path)
    except (OSError, ValueError):
        return ""
    drive = os.path.splitdrive(value)[0].upper()
    if drive.startswith("\\"):  # UNC 路径没有盘符
        return ""
    return drive


def format_bytes(value: float, digits: int = 1) -> str:
    size = float(max(0, value or 0))
    if size >= 1024 ** 4:
        return f"{size / 1024 ** 4:.{digits}f} TB"
    if size >= GIB:
        gib = size / GIB
        return f"{gib:.0f} GB" if gib >= 100 else f"{gib:.{digits}f} GB"
    if size >= MIB:
        return f"{size / MIB:.{digits}f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{int(size)} B"


def volume_info(path: str) -> dict[str, Any] | None:
    drive = _drive_of(path)
    if not drive:
        return None
    try:
        usage = shutil.disk_usage(path if os.path.exists(path) else drive + "\\")
    except (OSError, ValueError):
        return None
    free = int(usage.free)
    total = int(usage.total)
    used = int(usage.used)
    free_percent = (free / total * 100) if total else 0.0
    return {
        "drive": drive,
        "total": total,
        "used": used,
        "free": free,
        "total_text": format_bytes(total),
        "used_text": format_bytes(used),
        "free_text": format_bytes(free),
        "free_gib": round(free / GIB, 1),
        "used_percent": round((used / total * 100) if total else 0.0, 1),
        "free_percent": round(free_percent, 1),
        "low": free < LOW_SPACE_BYTES,
    }


def local_drives() -> list[dict[str, Any]]:
    """只采集本地固定磁盘；跳过光驱、未就绪的可移动盘与网络盘。"""
    seen: list[str] = []
    if os.name == "nt":
        get_type = kernel32().GetDriveTypeW
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if not os.path.exists(root):
                continue
            if get_type(ctypes.c_wchar_p(root)) != 3:  # DRIVE_FIXED
                continue
            seen.append(letter)
    else:
        seen = ["/"]

    items: list[dict[str, Any]] = []
    for item in seen:
        if item == "/":
            path = "/"
            drive = "/"
        else:
            path = item + ":\\"
            drive = item + ":"
        info = volume_info(path) if item != "/" else _unix_volume(path)
        if info:
            info["drive"] = drive
            items.append({"name": drive, "path": path, "volume": info})
    return items


def _unix_volume(path: str) -> dict[str, Any] | None:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return None
    return {
        "drive": "/",
        "total": int(usage.total), "used": int(usage.used), "free": int(usage.free),
        "total_text": format_bytes(usage.total), "used_text": format_bytes(usage.used),
        "free_text": format_bytes(usage.free),
        "free_gib": round(usage.free / GIB, 1),
        "used_percent": round(usage.used / usage.total * 100 if usage.total else 0, 1),
        "free_percent": round(usage.free / usage.total * 100 if usage.total else 0, 1),
        "low": False,
    }


# ---------------------------------------------------------------- CPU / 内存

_KERNEL32 = None
_WIN_CPU_READY = False


def kernel32():
    global _KERNEL32
    if _KERNEL32 is None:
        _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    return _KERNEL32


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_ulong),
                ("dwHighDateTime", ctypes.c_ulong)]


def _filetime_value(value: _FILETIME) -> int:
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


def _windows_cpu_times() -> tuple[int, int]:
    """返回 (idle, total)，单位 100ns；kernel 时间已包含 idle。"""
    global _WIN_CPU_READY
    idle = _FILETIME()
    kernel = _FILETIME()
    user = _FILETIME()
    api = kernel32().GetSystemTimes
    if not _WIN_CPU_READY:
        api.argtypes = [ctypes.POINTER(_FILETIME)] * 3
        api.restype = ctypes.c_int
        _WIN_CPU_READY = True
    if not api(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        raise OSError("GetSystemTimes failed")
    return _filetime_value(idle), _filetime_value(kernel) + _filetime_value(user)


def _linux_cpu_times() -> tuple[int, int]:
    with open("/proc/stat", "r", encoding="ascii", errors="ignore") as fh:
        parts = fh.readline().split()
    values = [int(v) for v in parts[1:9]]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    return idle, sum(values)


def cpu_times() -> tuple[int, int]:
    if os.name == "nt":
        return _windows_cpu_times()
    return _linux_cpu_times()


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def memory_info() -> dict[str, Any]:
    if os.name == "nt":
        status = _MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        api = kernel32().GlobalMemoryStatusEx
        api.argtypes = [ctypes.POINTER(_MEMORYSTATUSEX)]
        api.restype = ctypes.c_int
        if not api(ctypes.byref(status)):
            raise OSError("GlobalMemoryStatusEx failed")
        total = int(status.ullTotalPhys)
        free = int(status.ullAvailPhys)
        percent = float(status.dwMemoryLoad)
    else:
        total = free = 0
        with open("/proc/meminfo", "r", encoding="ascii", errors="ignore") as fh:
            values: dict[str, int] = {}
            for line in fh:
                key, _, rest = line.partition(":")
                values[key] = int(rest.strip().split()[0]) * 1024
        total = values.get("MemTotal", 0)
        free = values.get("MemAvailable", values.get("MemFree", 0))
        percent = (1 - free / total) * 100 if total else 0.0
    used = max(0, total - free)
    return {
        "total": total, "used": used, "free": free,
        "total_text": format_bytes(total), "used_text": format_bytes(used),
        "free_text": format_bytes(free),
        "percent": round(max(0.0, min(100.0, percent)), 1),
    }


class SystemMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_times: tuple[int, int] | None = None
        self._value: dict[str, Any] = {
            "cpu_percent": 0.0, "cpu_cores": os.cpu_count() or 1,
            "memory": memory_info(), "sampled_at": time.time(),
            "sampled_text": datetime.now().strftime("%H:%M:%S"),
        }
        self._thread: threading.Thread | None = None

    def sample(self) -> dict[str, Any]:
        current = cpu_times()
        memory = memory_info()
        with self._lock:
            percent = 0.0
            if self._last_times:
                idle_delta = max(0, current[0] - self._last_times[0])
                total_delta = max(1, current[1] - self._last_times[1])
                percent = max(0.0, min(100.0, 100.0 * (1.0 - idle_delta / total_delta)))
            self._last_times = current
            self._value = {
                "cpu_percent": round(percent, 1),
                "cpu_cores": os.cpu_count() or 1,
                "memory": memory,
                "sampled_at": time.time(),
                "sampled_text": datetime.now().strftime("%H:%M:%S"),
            }
            return dict(self._value)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._value)

    def start(self, interval: float = 2.0) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, args=(interval,),
                                        name="system-metrics", daemon=True)
        self._thread.start()

    def _loop(self, interval: float) -> None:
        while True:
            try:
                self.sample()
            except Exception:
                log.debug("monitor.py:271 except Exception:", exc_info=True)
            time.sleep(interval)


METRICS = SystemMetrics()


# ---------------------------------------------------------------- 磁盘采样

class StorageSampler:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.last_sample_at = 0
        self._last_prune_day = ""
        self._thread: threading.Thread | None = None

    def sample(self, force: bool = False) -> int:
        now = int(time.time())
        with self._lock:
            if not force and now - self.last_sample_at < STORAGE_INTERVAL:
                return 0
            rows = []
            for item in local_drives():
                volume = item.get("volume") or {}
                if not volume:
                    continue
                rows.append({
                    "drive": volume["drive"], "sampled_at": now,
                    "total": volume["total"], "used": volume["used"],
                    "free": volume["free"],
                })
            db.add_storage_samples(rows)
            today = datetime.fromtimestamp(now).strftime("%Y-%m-%d")
            if today != self._last_prune_day:
                db.prune_storage_samples(STORAGE_RETENTION_DAYS)
                self._last_prune_day = today
            self.last_sample_at = now
            return len(rows)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="storage-sampler", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            try:
                self.sample()
            except Exception:
                log.debug("monitor.py:321 except Exception:", exc_info=True)
            time.sleep(60)


STORAGE = StorageSampler()


# ---------------------------------------------------------------- 增量聚合

RANGE_META = {
    "day": {"label": "每天", "count": 14, "unit": "天"},
    "week": {"label": "每周", "count": 12, "unit": "周"},
    "month": {"label": "每月", "count": 12, "unit": "个月"},
    "year": {"label": "全年", "count": 5, "unit": "年"},
}


def _period_key(kind: str, value: datetime):
    if kind == "day":
        return value.date()
    if kind == "week":
        return (value - timedelta(days=value.weekday())).date()
    if kind == "month":
        return (value.year, value.month)
    return value.year


def _periods(kind: str, now: datetime) -> list[dict[str, Any]]:
    meta = RANGE_META[kind]
    count = meta["count"]
    today = now.date()
    items: list[dict[str, Any]] = []
    if kind == "day":
        for offset in range(count - 1, -1, -1):
            day = today - timedelta(days=offset)
            items.append({"key": day, "label": day.strftime("%m-%d"),
                          "title": day.strftime("%Y-%m-%d")})
    elif kind == "week":
        monday = today - timedelta(days=today.weekday())
        for offset in range(count - 1, -1, -1):
            start = monday - timedelta(weeks=offset)
            end = start + timedelta(days=6)
            items.append({"key": start, "label": start.strftime("%m-%d"),
                          "title": f"{start:%Y-%m-%d} ~ {end:%m-%d}"})
    elif kind == "month":
        year, month = now.year, now.month
        for offset in range(count - 1, -1, -1):
            total = year * 12 + (month - 1) - offset
            y, m = total // 12, total % 12 + 1
            items.append({"key": (y, m), "label": f"{y}-{m:02d}", "title": f"{y}年{m}月"})
    else:
        for offset in range(count - 1, -1, -1):
            year = now.year - offset
            items.append({"key": year, "label": str(year), "title": f"{year}年"})
    return items


def _range_start(kind: str, now: datetime) -> datetime:
    if kind == "day":
        return datetime.combine(now.date() - timedelta(days=RANGE_META[kind]["count"] - 1),
                                datetime.min.time())
    if kind == "week":
        monday = now.date() - timedelta(days=now.weekday())
        return datetime.combine(monday - timedelta(weeks=RANGE_META[kind]["count"] - 1),
                                datetime.min.time())
    if kind == "month":
        total = now.year * 12 + now.month - 1 - (RANGE_META[kind]["count"] - 1)
        return datetime(total // 12, total % 12 + 1, 1)
    return datetime(now.year - (RANGE_META[kind]["count"] - 1), 1, 1)


def build_storage_history(kind: str = "day", now: datetime | None = None) -> dict[str, Any]:
    if kind not in RANGE_META:
        kind = "day"
    now = now or datetime.now()
    periods = _periods(kind, now)
    since = int(_range_start(kind, now).timestamp())
    rows = db.storage_samples(since)

    for index, period in enumerate(periods):
        period["by_drive"] = {}
        period["delta_bytes"] = None
        period["delta_mb"] = None
        period["used_mb"] = None
        period["sample_count"] = 0
    period_map = {p["key"]: p for p in periods}
    drives: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        moment = datetime.fromtimestamp(int(row["sampled_at"]))
        key = _period_key(kind, moment)
        period = period_map.get(key)
        if period is None:
            continue
        period["by_drive"].setdefault(row["drive"], []).append(row)
        drives.setdefault(row["drive"], []).append(row)

    live = {item["volume"]["drive"]: item["volume"] for item in local_drives()}
    all_drives = sorted(set(drives) | set(live), key=lambda d: d.upper())
    payload_drives = []
    for order, drive in enumerate(all_drives):
        points = []
        prev_end = None
        for period in periods:
            samples = period["by_drive"].get(drive, [])
            if not samples:
                points.append({"label": period["label"], "title": period["title"],
                               "delta_mb": None, "used_mb": None, "samples": 0})
                continue
            samples.sort(key=lambda s: s["sampled_at"])
            first = samples[0]
            last = samples[-1]
            if prev_end is None and len(samples) < 2:
                delta = None
            else:
                base = int(prev_end["used"]) if prev_end is not None else int(first["used"])
                delta = int(last["used"]) - base
            prev_end = last
            points.append({
                "label": period["label"], "title": period["title"],
                "delta_bytes": delta, "delta_mb": (round(delta / MIB, 1)
                                                   if delta is not None else None),
                "used_mb": round(int(last["used"]) / MIB, 1),
                "samples": len(samples),
            })
        usable = [p for p in points if p["delta_mb"] is not None]
        total_mb = round(sum(p["delta_mb"] for p in usable), 1) if usable else None
        current = live.get(drive)
        if current:
            total = current["total"]
            used = current["used"]
            free = current["free"]
            total_text = current["total_text"]
            used_text = current["used_text"]
            free_text = current["free_text"]
            free_percent = current["free_percent"]
            low = current["low"]
        else:
            last_sample = drives.get(drive, [])[-1] if drives.get(drive) else None
            total = used = free = 0
            total_text = used_text = free_text = "—"
            free_percent = 0.0
            low = False
            if last_sample:
                total = int(last_sample["total"])
                used = int(last_sample["used"])
                free = int(last_sample["free"])
                total_text, used_text, free_text = (format_bytes(total), format_bytes(used),
                                                    format_bytes(free))
                free_percent = round(free / total * 100, 1) if total else 0.0
        payload_drives.append({
            "drive": drive, "color": DRIVE_COLORS[order % len(DRIVE_COLORS)],
            "total": total, "used": used, "free": free,
            "total_text": total_text, "used_text": used_text, "free_text": free_text,
            "free_percent": free_percent, "low": low,
            "period_total_mb": total_mb, "points": points,
            "has_history": bool(usable),
        })
    return {
        "range": kind, "range_label": RANGE_META[kind]["label"],
        "unit": "MB", "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "drives": payload_drives,
    }


def start_samples() -> None:
    """服务启动时立即采一次，再启动 2 秒/15 分钟两个后台采样线程。"""
    try:
        STORAGE.sample(force=True)
    except Exception:
        log.debug("monitor.py:490 except Exception:", exc_info=True)
    METRICS.start()
    STORAGE.start()
