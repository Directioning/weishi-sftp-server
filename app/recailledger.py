"""回收台账跨重启留存（2.1.60）。

2.1.54 的回收台账只活在内存里：服务一重启，对账页「最近回收的会话」就清空，
「那条幽灵会话到底被回收过几次、按什么原因回收的」再也查不到——而这恰恰是
隔几天回头看时最想知道的事。

本版把台账落一份小文件进数据目录（``reclaim_ledger.json``，上限 200 条）：

- 进程起来后第一次取台账时读回来，对账页与日报的口径一个字没改，只是里面
  还带着上一次进程回收过的记录；
- 每条记录带「写出它的进程启动时刻」，读回来的那些标成「重启前」，页面能
  分清「本进程回收的」与「重启前回收的」——两件事不能混算；
- 只在真回收了会话之后写一次盘（一轮最多一次），写不进去只记日志，
  **绝不影响回收本身**；
- 文件缺失 / 被改坏 / 权限不对：当空台账，下次回收时重建，不当故障报。

设计上不引入新依赖、不改数据库结构：台账丢了真正要紧的回收照旧，只是少一份历史。
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from .config import DATA_DIR

log = logging.getLogger("recailledger")

LEDGER_NAME = "reclaim_ledger.json"
LEDGER_VERSION = 1
MAX_ITEMS = 200
# 本进程启动时刻：模块第一次被导入的时刻就是本进程的起点。写进每条记录，
# 读回来时与它不同，就说明这条是上一个进程写的。
BOOT = time.time()


def ledger_path() -> Path:
    return DATA_DIR / LEDGER_NAME


def boot_mark() -> float:
    return BOOT


def _size_text(size: int) -> str:
    if size >= 1024 * 1024:
        return "%.1f MB" % (size / 1024.0 / 1024.0)
    if size >= 1024:
        return "%.1f KB" % (size / 1024.0)
    return "%d B" % size


def _clip(value: Any, limit: int) -> str:
    try:
        text = str(value or "")
    except Exception:  # noqa: BLE001 - 奇怪的 __str__ 也不能让台账崩
        return ""
    return text[:limit]


def _clean(rec: Any) -> dict | None:
    """把一条记录收敛成只含台账需要的字段；明显坏掉的返回 None（丢掉）。"""
    if not isinstance(rec, dict):
        return None
    sid = _clip(rec.get("sid"), 64).strip()
    if not sid:
        return None
    try:
        last = float(rec.get("last") or 0)
    except (TypeError, ValueError):
        return None
    if last <= 0:
        # 没有回收时间就排不了序，留着只会在页面里乱插一条
        return None
    try:
        first = float(rec.get("first") or last)
    except (TypeError, ValueError):
        first = last
    try:
        count = int(rec.get("count") or 1)
    except (TypeError, ValueError):
        count = 1
    try:
        own = float(rec.get("own") or 0)
    except (TypeError, ValueError):
        own = 0.0
    return {"sid": sid,
            "protocol": _clip(rec.get("protocol"), 16).upper(),
            "username": _clip(rec.get("username"), 64),
            "reason": _clip(rec.get("reason"), 32),
            "first": first, "last": last, "count": max(1, count), "own": own}


def load() -> dict[str, dict]:
    """读台账文件。不存在 / 坏了 / 格式不对都返回空字典，不抛异常。"""
    path = ledger_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        log.warning("回收台账文件解析失败，按空台账处理：%s", path)
        return {}
    if not isinstance(data, dict):
        return {}
    items = data.get("items")
    if not isinstance(items, dict):
        return {}
    out: dict[str, dict] = {}
    for key, rec in items.items():
        clean = _clean(rec)
        if clean is not None:
            out[clean["sid"]] = clean
    return out


def trim(store: dict[str, dict], limit: int = MAX_ITEMS) -> int:
    """超出上限时按「最后回收时间」最旧的先丢，返回丢掉几条。"""
    if not isinstance(store, dict):
        return 0
    keep = max(1, int(limit or MAX_ITEMS))
    dropped = 0
    while len(store) > keep:
        oldest = min(store.items(), key=lambda kv: float((kv[1] or {}).get("last") or 0))
        store.pop(oldest[0], None)
        dropped += 1
    return dropped


def save(items: dict[str, dict], boot: float | None = None) -> bool:
    """把台账整体写盘（先写临时文件再替换）。写不进去返回 False，绝不抛。"""
    path = ledger_path()
    payload: dict[str, Any] = {"version": LEDGER_VERSION, "boot": float(boot or BOOT),
                               "saved_at": time.time(), "items": {}}
    try:
        for _sid, rec in (items or {}).items():
            clean = _clean(rec)
            if clean is not None:
                payload["items"][clean["sid"]] = clean
        # 写盘前也守一次上限：调用方传进来多少都只留最近 200 条，文件不会越写越大
        trim(payload["items"])
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except (OSError, ValueError):
        log.warning("回收台账写盘失败（不影响回收）：%s", path)
        return False
    return True


def merge_into(store: dict, boot: float | None = None) -> dict:
    """把文件里的记录合进内存台账 store（sid → 记录）。

    合同一条 sid 时：次数相接、首次时间取更早，但「来源」仍算本进程——
    本进程确实又回收过它一次，这一点不能因为文件里有旧记录就被抹掉。
    """
    own = float(boot or BOOT)
    result = {"loaded": 0, "merged": 0, "trimmed": 0}
    try:
        saved = load()
    except Exception:  # noqa: BLE001 - 读台账失败不能影响回收与页面
        log.debug("读回收台账失败", exc_info=True)
        return result
    result["loaded"] = len(saved)
    if not isinstance(store, dict):
        return result
    for sid, rec in saved.items():
        cur = store.get(sid)
        if not isinstance(cur, dict):
            store[sid] = dict(rec)
            result["merged"] += 1
            continue
        try:
            cur["count"] = max(1, int(cur.get("count") or 1)) + max(1, int(rec.get("count") or 1))
        except (TypeError, ValueError):
            cur["count"] = max(1, int(rec.get("count") or 1))
        try:
            cur_first = float(cur.get("first") or 0) or float(rec.get("first") or 0)
            rec_first = float(rec.get("first") or 0) or cur_first
        except (TypeError, ValueError):
            cur_first = rec_first = rec["first"]
        cur["first"] = min(cur_first, rec_first)
        cur["own"] = own
        result["merged"] += 1
    result["trimmed"] = trim(store)
    return result


def info() -> dict:
    """台账文件状态（页面上一句话说明用）。"""
    path = ledger_path()
    try:
        st = path.stat()
        exists, size = True, int(st.st_size)
    except OSError:
        exists, size = False, 0
    return {"name": LEDGER_NAME, "path": str(path), "exists": exists,
            "size": size, "size_text": _size_text(size), "max": MAX_ITEMS,
            "boot": BOOT}
