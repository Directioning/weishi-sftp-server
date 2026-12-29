# -*- coding: utf-8 -*-
"""2.1.26 备份还原演练自动化（按周在副本上真恢复一遍）。

2.1.0 已经有「备份后对最新一份跑一次验真」的能力，2.1.26 补的是**节奏与覆盖面**：

- 以前只有「备份刚做完」才验真，忙起来没备份就没人验；而且**永远只验最新的那份**，
  最旧那几份（真到回滚时往往会挑它）从建好之后没人碰过，坏了一年也不会有人知道；
- 现在按周（默认 7 天）自动挑 **最新一份 + 最旧一份**（备份多于一份时两份都测）各跑一次
  `backup.drill_restore`：解包到临时目录、查表结构、核对条数、加载主机密钥，全程不碰生产数据；
- 结论写数据目录 `drill_state.json`（每份的通过与否、检查项数、耗时、首个失败项），
  同时写审计 `backup_drill` / `backup_drill_fail`；
- 失败 → P1 `backup_drill_fail`（真出事时恢复不了，和验真失败同档），成功自动「已恢复」；
  超过 `2 × days` 没跑成功过 → P2 `backup_drill_overdue`；
- 总览页 / 健康日报读 `summary()` 拿最近一次结论与「距上次成功多久」。

口径（写死，不随机器变）：
- 「成功」= 本次所有被测备份的 drill 全过；只要有一份不过就算失败，哪怕最新那份是好的；
- 备份超过 `MAX_MB`（默认 1024 MB）的那份跳过并记一条 pending 提示，不算失败也不算成功；
- 备份目录为空时不算失败，只记「还没有备份」并跳过。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import autobackup, backup, database as db
from .config import DATA_DIR

log = logging.getLogger("drill")

ACTOR = "system"
DEFAULT_DAYS = 7
MAX_MB = 1024
LAST_KEY = "backup_drill_last"        # 最近一次成功（或执行）的日期，YYYY-MM-DD
OK_KEY = "backup_drill_last_ok"       # 最近一次结果 "1" / "0"


def state_path() -> Path:
    return Path(DATA_DIR) / "drill_state.json"


def enabled() -> bool:
    try:
        return db.get_setting("backup_drill_enabled", "1") == "1"
    except Exception:  # noqa: BLE001 - 设置读不到按默认开
        return True


def days() -> int:
    try:
        value = int(db.get_setting("backup_drill_days", str(DEFAULT_DAYS)))
    except (TypeError, ValueError):
        value = DEFAULT_DAYS
    return max(1, min(90, value))


def _today(now: datetime | None = None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d")


def _stamp(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def _load() -> dict[str, Any]:
    path = state_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        log.debug("drill.py 读状态文件失败", exc_info=True)
        return {}


def _save(data: dict[str, Any]) -> None:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        log.debug("drill.py 写状态文件失败", exc_info=True)


def due(now: datetime | None = None) -> tuple[bool, str]:
    """今天该不该跑演练。没开、没到间隔、已有备份目录为空都不跑。"""
    if not enabled():
        return False, "还原演练未启用"
    now = now or datetime.now()
    last = (db.get_setting(LAST_KEY, "") or "").strip()
    if last:
        try:
            last_day = datetime.strptime(last, "%Y-%m-%d")
        except ValueError:
            last_day = None
        if last_day:
            # 2.1.27（Muse 复审）：上次没通过时把间隔缩到 1 天，
            # 免得坏备份修好后还要等满一个周期才有机会复验（P1 白挂一周）。
            last_ok = (db.get_setting(OK_KEY, "1") or "1") == "1"
            interval = days() if last_ok else 1
            if (now - last_day).days < interval:
                return False, ("上次演练未通过，%d 天后再复验" % interval if not last_ok
                               else "距上次演练未满 %d 天" % interval)
    if not autobackup.list_backups():
        return False, "备份目录里还没有备份"
    return True, ""


def targets() -> list[dict[str, Any]]:
    """挑要演练的备份：最新一份 + 最旧一份（只有一份时只测它）。"""
    items = autobackup.list_backups()
    if not items:
        return []
    chosen = [items[-1]]
    if len(items) > 1:
        chosen.append(items[0])
    return chosen


def _drill_one(item: dict[str, Any]) -> dict[str, Any]:
    path = Path(item["path"])
    name = path.name
    started = time.time()
    record: dict[str, Any] = {"name": name, "size": int(item.get("size") or 0),
                              "mtime": item.get("mtime", ""), "ok": False, "checks": 0,
                              "seconds": 0.0, "failed_item": "", "detail": "", "skipped": ""}
    size_mb = record["size"] / (1024.0 * 1024.0)
    if size_mb > MAX_MB:
        record["skipped"] = "备份 %.0f MB 超过演练上限 %d MB，跳过（不改动该文件）" % (size_mb, MAX_MB)
        return record
    try:
        blob = path.read_bytes()
    except OSError as exc:
        record["failed_item"] = "读取备份文件"
        record["detail"] = "读取失败：%s" % type(exc).__name__
        record["seconds"] = round(time.time() - started, 2)
        return record
    try:
        result = backup.drill_restore(blob)
    except Exception as exc:  # noqa: BLE001 - 演练异常不该打断维护循环
        record["failed_item"] = "演练执行"
        record["detail"] = "%s: %s" % (type(exc).__name__, exc)
        record["seconds"] = round(time.time() - started, 2)
        return record
    checks = result.get("checks") or []
    bad = [c for c in checks if not c.get("ok")]
    record["ok"] = bool(result.get("ok"))
    record["checks"] = len(checks)
    record["failed_item"] = bad[0].get("item", "") if bad else ""
    record["detail"] = (bad[0].get("detail", "") if bad else "全部检查通过，可直接用于恢复")
    if bad:
        record["detail"] = "%s：%s" % (record["failed_item"], record["detail"])
    record["seconds"] = round(time.time() - started, 2)
    return record


def run(force: bool = False, now: datetime | None = None) -> dict[str, Any]:
    """跑一次周演练。force=True 忽略间隔与开关（手动触发/测试用）。"""
    if not force:
        ok, why = due(now)
        if not ok:
            return {"ok": True, "skipped": True, "reason": why, "headline": why}
    chosen = targets()
    if not chosen:
        return {"ok": True, "skipped": True, "reason": "备份目录里还没有备份",
                "headline": "还没有备份，跳过演练"}
    drilled = [_drill_one(item) for item in chosen]
    tested = [d for d in drilled if not d.get("skipped")]
    skipped = [d for d in drilled if d.get("skipped")]
    ok = all(d.get("ok") for d in tested) if tested else True
    failed = [d for d in tested if not d.get("ok")]
    stamp = _stamp(time.time())
    if tested:
        headline = ("演练 %d 份备份：%s" % (len(tested),
                    "全部通过" if ok else "失败 %d 份（%s）" % (
                        len(failed), "、".join(d["name"] for d in failed))))
    else:
        headline = "本次没有可测的备份（%d 份超过体积上限）" % len(skipped)
    if skipped:
        headline += "；跳过 %d 份（超体积上限）" % len(skipped)
    result = {"ok": ok, "skipped": False, "at": stamp, "date": _today(now),
              "items": drilled, "tested": len(tested), "failed": len(failed),
              "headline": headline}
    _save({"at": stamp, "date": _today(now), "ok": ok, "headline": headline,
           "items": drilled})
    if tested:
        db.set_settings({LAST_KEY: _today(now), OK_KEY: "1" if ok else "0"})
    detail = headline[:380]
    if tested:
        db.audit("backup_drill", username=ACTOR, detail=detail, success=bool(ok))
    if not ok and failed:
        first = failed[0]
        db.audit("backup_drill_fail", username=ACTOR, detail=
                 ("%s：%s" % (first["name"], first.get("detail", "")))[:380], success=False)
    _notify(ok, headline, tested=len(tested))
    log.info("还原演练：%s", headline)
    return result


def _notify(ok: bool, headline: str, tested: int = 0) -> dict[str, Any]:
    """对外告警。tested 为本次真正测过的份数。

    2.1.27（Muse 复审）：一份都没测（全被体积上限跳过 / 备份为空）既不算通过也不算
    失败，此时**不能** resolve 之前的失败告警——那会把从没验证过的情况写成「已恢复」。
    超期判定照旧走，由 overdue 那条 P2 接住。
    """
    from . import alerts
    out: dict[str, Any] = {}
    try:
        if tested <= 0:
            out["fail"] = "untested"
        elif ok:
            alerts.resolve_event("backup_drill_fail", username=ACTOR, detail="还原演练")
            out["fail"] = "resolved"
        else:
            out["fail"] = alerts.notify_event("backup_drill_fail", username=ACTOR,
                                              detail=headline)
        overdue = overdue_state()
        if overdue.get("overdue"):
            out["overdue"] = alerts.notify_event("backup_drill_overdue", username=ACTOR,
                                                 detail=overdue.get("detail", ""))
        else:
            alerts.resolve_event("backup_drill_overdue", username=ACTOR, detail="还原演练")
    except Exception:  # noqa: BLE001 - 告警失败不影响演练结论落盘
        log.debug("drill.py 告警发送失败", exc_info=True)
    return out


def overdue_state(now: datetime | None = None) -> dict[str, Any]:
    """距上次成功的演练过了多久；超过 2 × days 视为过期。"""
    now = now or datetime.now()
    last = (db.get_setting(LAST_KEY, "") or "").strip()
    limit = days() * 2
    if not last:
        # 从未跑过：本地有备份就算过期（有话直说，但不阻断）
        has_backup = bool(autobackup.list_backups())
        return {"overdue": has_backup, "last": "", "days_since": None, "limit": limit,
                "detail": ("备份已存在但从没成功演练过（应每 %d 天一次）" % days())
                if has_backup else "备份目录为空，暂不判定"}
    try:
        last_day = datetime.strptime(last, "%Y-%m-%d")
    except ValueError:
        return {"overdue": False, "last": last, "days_since": None, "limit": limit,
                "detail": "上次演练日期无法解析"}
    gap = (now - last_day).days
    ok_last = (db.get_setting(OK_KEY, "1") or "1") == "1"
    overdue = gap > limit
    return {"overdue": overdue, "last": last, "days_since": gap, "limit": limit,
            "last_ok": ok_last,
            "detail": ("上次成功演练在 %s，已过 %d 天（上限 %d 天）" % (last, gap, limit)
                       if ok_last else
                       "上次演练未通过（%s），已过 %d 天" % (last, gap))}


def summary(now: datetime | None = None) -> dict[str, Any]:
    """给总览页 / 健康日报用的一句话结论 + 明细。"""
    data = _load()
    od = overdue_state(now)
    items = data.get("items") or []
    return {
        "enabled": enabled(),
        "days": days(),
        "at": data.get("at", ""),
        "ok": data.get("ok"),
        "headline": data.get("headline", ""),
        "items": items,
        "tested": len([i for i in items if not i.get("skipped")]),
        "last": od.get("last", ""),
        "days_since": od.get("days_since"),
        "overdue": bool(od.get("overdue")),
        "detail": od.get("detail", ""),
        "available": bool(data),
    }
