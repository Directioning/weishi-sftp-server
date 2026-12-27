# -*- coding: utf-8 -*-
"""存储与保留策略（2.0.16）。

三件事：
1. **按账号组的文件保留天数**：到期文件先进回收站（再按回收站自己的保留期真删），全程写审计；
2. **空间分档预警**：账号组用量到 80% / 90% / 100% 分别发 P3 / P2 / P1 告警，回落自动「已恢复」；
3. **只预演不办事**：所有批量动作都先给一份「会动多少文件、能腾多少字节」的预览。

边界与取舍：
- 保留天数 0 表示该组不启用（默认 0，避免升级后突然删客户文件）；
- 只处理普通文件，不碰目录结构；隐藏文件与 `.__` 开头的探针也跳过；
- 回收站关闭时（`recycle_enabled=0`）保留策略不直接删文件，只在结果里报告「被回收站策略拦下」；
- 目录读取失败（权限、占用）只记一条错误，不影响其它组继续跑。
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any

from . import database as db

log = logging.getLogger("retention")

RETENTION_SETTING = "retention_default_days"
DEFAULT_DAYS = 0
MIN_DAYS = 1
MAX_DAYS = 3650

# 空间分档：先命中的档位生效
BANDS = ((100, "P1", "已满"), (90, "P2", "紧张"), (80, "P3", "偏高"))
SKIP_PREFIX = (".__", ".")

CATEGORY = "保留策略到期"
ACTOR = "system"


def default_days() -> int:
    value = db.get_int_setting(RETENTION_SETTING, DEFAULT_DAYS)
    if value <= 0:
        return 0
    return max(MIN_DAYS, min(MAX_DAYS, value))


def group_days(group: dict[str, Any] | None) -> int:
    """组级覆盖优先；组上为 0 表示继承全局默认。"""
    raw = int((group or {}).get("retention_days") or 0)
    if raw > 0:
        return max(MIN_DAYS, min(MAX_DAYS, raw))
    return 0


def effective_days(group: dict[str, Any] | None) -> int:
    days = group_days(group)
    return days if days else default_days()


def _walk_files(root: str):
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith(SKIP_PREFIX):
                continue
            yield os.path.join(base, name)


def expired_files(root: str, days: int, now: float | None = None,
                  limit: int = 0) -> list[dict[str, Any]]:
    """列出超过 days 天没有修改的文件（按 mtime 判定）。"""
    if days <= 0:
        return []
    now = time.time() if now is None else now
    cutoff = now - days * 86400
    out: list[dict[str, Any]] = []
    try:
        for path in _walk_files(root):
            try:
                st = os.stat(path)
            except OSError as exc:
                log.debug("跳过读不到状态的文件 %s：%s", path, exc)
                continue
            if st.st_mtime > cutoff:
                continue
            age = int((now - st.st_mtime) // 86400)
            out.append({"path": path, "size": int(st.st_size), "mtime": st.st_mtime,
                        "age_days": age})
            if limit and len(out) >= limit:
                break
    except OSError as exc:
        log.warning("扫描目录失败 root=%s：%s", root, exc)
    out.sort(key=lambda r: r["mtime"])
    return out


def plan(group: dict[str, Any] | None, now: float | None = None,
         limit: int = 0) -> dict[str, Any]:
    """单个账号组的保留计划（纯计算，不动文件）。"""
    days = effective_days(group)
    root = str((group or {}).get("root_dir") or "")
    info = {"group": (group or {}).get("name", ""), "group_id": (group or {}).get("id", 0),
            "root_dir": root, "days": days, "scanned": 0, "matched": 0, "bytes": 0,
            "files": [], "error": ""}
    if days <= 0:
        info["error"] = "未启用保留策略（天数为 0）"
        return info
    if not root or not os.path.isdir(root):
        info["error"] = "目录不存在或不可读"
        return info
    files = expired_files(root, days, now=now, limit=limit)
    info["scanned"] = 1
    info["matched"] = len(files)
    info["bytes"] = sum(f["size"] for f in files)
    info["files"] = files
    return info


def sweep(now: float | None = None, dry_run: bool = True,
          limit: int = 0) -> dict[str, Any]:
    """按组执行保留策略：到期文件移入回收站。dry_run=True 只统计不动文件。"""
    from . import protection

    recycle_on = db.get_setting("recycle_enabled", "1") == "1"
    groups = db.list_groups()
    result = {"dry_run": bool(dry_run), "recycle_enabled": recycle_on,
              "groups": [], "matched": 0, "moved": 0, "bytes": 0, "blocked": 0, "errors": 0}
    for group in groups:
        item = plan(group, now=now, limit=limit)
        item["moved"] = 0
        item["blocked"] = 0
        if item["matched"] and not dry_run and recycle_on:
            for row in item["files"]:
                rel = os.path.relpath(row["path"], item["root_dir"]).replace("\\", "/")
                vpath = "/" + rel
                ctx = {"username": ACTOR, "ip": ""}
                ok = protection.recycle_file(row["path"], vpath, ctx, CATEGORY)
                if ok:
                    item["moved"] += 1
                    item["bytes"] = item.get("bytes", 0)
                    result["moved"] += 1
                    result["bytes"] += row["size"]
                else:
                    item["blocked"] += 1
                    result["blocked"] += 1
        elif item["matched"] and not recycle_on:
            item["blocked"] = item["matched"]
            result["blocked"] += item["matched"]
        if item["error"] and item["error"].startswith("目录不存在"):
            result["errors"] += 1
        result["matched"] += item["matched"]
        result["groups"].append(item)
    if result["moved"]:
        db.audit("retention_sweep", username=ACTOR,
                 detail=("保留策略到期：移入回收站 %d 个文件，共 %d 字节"
                         % (result["moved"], result["bytes"])))
    return result


def band(pct: float) -> tuple[str, str]:
    """返回 (等级, 文案)；未到 80% 返回 ("", "")。"""
    for threshold, level, text in BANDS:
        if pct >= threshold:
            return level, text
    return "", ""


def usage_row(group: dict[str, Any]) -> dict[str, Any]:
    from . import storage

    quota_mb = int(group.get("quota_mb") or 0)
    used = storage.used_bytes(str(group.get("root_dir") or ""))
    if quota_mb > 0:
        pct = round(used / float(quota_mb * 1024 * 1024) * 100, 1)
    else:
        pct = 0.0
    level, text = band(pct) if quota_mb > 0 else ("", "")
    return {
        "group": group.get("name", ""),
        "group_id": group.get("id", 0),
        "used": used,
        "quota_mb": quota_mb,
        "pct": pct,
        "level": level,
        "text": text,
        "retention_days": effective_days(group),
        "group_days": group_days(group),
    }


def notify_bands(rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """把跨档的账号组发一条告警；回落到 80% 以下发「已恢复」。"""
    from . import alerts

    rows = usage_row_list() if rows is None else rows
    fired = []
    for row in rows:
        if row["quota_mb"] <= 0:
            continue
        if row["level"]:
            detail = "%s 用量 %s%%（%s）" % (row["group"], row["pct"], row["text"])
            alerts.notify_event("storage_band", username=ACTOR, detail=detail,
                                level=row["level"], success=False)
            fired.append(row)
        else:
            alerts.resolve_event("storage_band", username=ACTOR,
                                 detail="账号组「%s」用量回落" % row["group"])
    return fired


def usage_row_list() -> list[dict[str, Any]]:
    return [usage_row(g) for g in db.list_groups()]


def summary() -> dict[str, Any]:
    rows = usage_row_list()
    plans = []
    for group in db.list_groups():
        p = plan(group)
        plans.append({k: v for k, v in p.items() if k != "files"})
    return {
        "default_days": default_days(),
        "groups": rows,
        "plans": plans,
        "total_matched": sum(p["matched"] for p in plans),
        "total_bytes": sum(p["bytes"] for p in plans),
        "at_risk": [r["group"] for r in rows if r["level"]],
    }
