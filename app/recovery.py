# -*- coding: utf-8 -*-
"""1.9.20（审查意见 #68）：启动自检与故障恢复报告。

管三件事，都在服务启动时跑一次，任何一项出问题都不阻断启动（可用性优先）：

1. 数据库自检：``PRAGMA quick_check`` 是否通过；不通过时报告最近可用备份的位置，
   由运维用 ``python -m app.dbmigrate rollback`` 或备份恢复处理，不自动覆盖主库；
2. 磁盘余量：数据目录剩余空间低于「最小可用空间」阈值时记一条 warn 级告警；
3. 结构版本：主库结构版本与程序要求不一致时提示（迁移失败会自动回滚，见 dbmigrate）。

结果落两处：日志（严重问题走 ERROR/WARNING，正常走 INFO）与 ``settings.last_recovery``
（JSON，诊断包页面直接展示）。只有「有值得说的事」时写一条审计，避免每台机器天天刷。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
from typing import Any

from . import database as db
from . import dbmigrate
from .config import DATA_DIR

log = logging.getLogger("recovery")

SETTING_KEY = "last_recovery"


def _free_mb(path: str) -> int:
    try:
        return int(shutil.disk_usage(path).free / (1024 * 1024))
    except Exception:  # noqa: BLE001
        log.debug("读取剩余空间失败 path=%s", path, exc_info=True)
        return -1


def integrity_check() -> dict[str, Any]:
    """快检主库完整性，返回 {"ok", "detail", "at"}。"""
    try:
        with db.connect() as con:
            rows = con.execute("PRAGMA quick_check").fetchall()
        detail = "; ".join(str(r[0]) for r in rows)[:300]
        ok = bool(rows) and str(rows[0][0]).lower() == "ok"
        return {"ok": ok, "detail": detail, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    except Exception as exc:  # noqa: BLE001 - 库损坏时这里就会抛
        return {"ok": False, "detail": "%s: %s" % (type(exc).__name__, exc),
                "at": time.strftime("%Y-%m-%d %H:%M:%S")}


def latest_backup() -> str:
    """最近一份可用的库备份（迁移前备份目录与自动备份目录都看）。"""
    candidates: list[str] = []
    for folder in (dbmigrate.BACKUP_DIR, DATA_DIR / "backups", DATA_DIR):
        try:
            if not folder.exists():
                continue
            for name in os.listdir(folder):
                low = name.lower()
                if (low.endswith(".sqlite3") or low.endswith(".db") or low.endswith(".zip")) \
                        and ("db" in low or "backup" in low):
                    candidates.append(str(folder / name))
        except Exception:  # noqa: BLE001
            log.debug("扫描备份目录失败 folder=%s", folder, exc_info=True)
    if not candidates:
        return ""
    return max(candidates, key=lambda p: os.path.getmtime(p))


def startup_check(interrupted: int = 0) -> dict[str, Any]:
    """启动自检；返回报告 dict 并写入 settings.last_recovery。"""
    report: dict[str, Any] = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "interrupted_uploads": int(interrupted or 0),
        "issues": [],
    }
    check = integrity_check()
    report["db_ok"] = check["ok"]
    report["db_detail"] = check["detail"]
    if not check["ok"]:
        backup = latest_backup()
        report["issues"].append("数据库自检未通过：%s" % check["detail"])
        report["backup_hint"] = backup
        log.error("数据库自检未通过：%s（最近备份：%s）", check["detail"], backup or "无")

    try:
        min_free = db.get_int_setting("min_free_mb", 2048)
    except Exception:  # noqa: BLE001
        min_free = 2048
    free = _free_mb(str(DATA_DIR))
    report["free_mb"] = free
    report["min_free_mb"] = min_free
    if free >= 0 and min_free > 0 and free < min_free:
        report["issues"].append("数据目录剩余 %d MB，低于最小可用空间 %d MB" % (free, min_free))
        log.warning("数据目录剩余空间不足：%d MB < %d MB", free, min_free)

    try:
        mig = dbmigrate.status()
        report["schema_version"] = mig.get("current", 0)
        report["schema_target"] = mig.get("target", 0)
        if mig.get("exists") and mig.get("pending"):
            report["issues"].append("结构版本落后：库 v%d / 程序 v%d（待执行 %s）"
                                    % (mig.get("current", 0), mig.get("target", 0),
                                       mig.get("pending")))
    except Exception:  # noqa: BLE001
        log.debug("读取结构版本失败", exc_info=True)

    if report["interrupted_uploads"]:
        report["issues"].append("%d 条上传在上次退出时未完成，已标记为可续传"
                                % report["interrupted_uploads"])

    report["ok"] = not report["issues"]
    try:
        db.set_settings({SETTING_KEY: json.dumps(report, ensure_ascii=False)})
    except Exception:  # noqa: BLE001 - 写不进设置不影响启动
        log.debug("写入启动自检结果失败", exc_info=True)
    if report["issues"]:
        try:
            db.audit("startup_recovery", username="system",
                     detail="; ".join(report["issues"])[:800], success=bool(report["db_ok"]))
        except Exception:  # noqa: BLE001
            log.debug("写启动自检审计失败", exc_info=True)
    else:
        log.info("启动自检通过：数据库正常，剩余 %d MB，结构 v%s",
                 free, report.get("schema_version"))
    return report


def last_report() -> dict[str, Any]:
    """读上一次启动自检结果；没有记录时返回空 dict。"""
    try:
        raw = db.get_setting(SETTING_KEY, "")
    except Exception:  # noqa: BLE001
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        log.debug("启动自检记录不是合法 JSON", exc_info=True)
        return {}
    return data if isinstance(data, dict) else {}
