# -*- coding: utf-8 -*-
"""2.1.9 回退也能先演练：在副本上跑一遍，主机什么都不动。

2.1.4 已经能自动回退了，但第一次点「回退」的人还是不敢——不知道快照里的库能不能打开、
设置会不会缺项、程序文件对不对得上。

演练做的事：把快照里的设置、数据库、程序文件复制到 `upgrade_snapshots/_drill/` 下的
临时目录，**只在副本上**核对六项，出结论与对比表，然后把副本删掉。真回退的写操作
仍然只有 `upgrade.rollback()` 一条路：演练通过后点「一键转正」才走它。
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import dbmigrate, upgrade
from .config import APP_VERSION, DATA_DIR

log = logging.getLogger("rollback_drill")

OK = "ok"
WARN = "warn"
BAD = "bad"
UNKNOWN = "unknown"
LEVEL_TEXT = {OK: "可以回退", WARN: "能回退，但会缺东西", BAD: "不要回退", UNKNOWN: "无法判断"}

KEEP_RUNS = 30
REPORT_NAME = "rollback_drill.json"
DRILL_DIRNAME = "_drill"


def report_path() -> Path:
    return Path(DATA_DIR) / REPORT_NAME


def drill_root() -> Path:
    return upgrade.snapshot_root() / DRILL_DIRNAME


# ---------------------------------------------------------------- 台账
def _load() -> dict[str, Any]:
    path = report_path()
    if not path.exists():
        return {"version": 1, "runs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.debug("演练台账读不到，按空台账处理")
        return {"version": 1, "runs": []}
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        return {"version": 1, "runs": []}
    return data


def _save(data: dict[str, Any]) -> None:
    path = report_path()
    tmp = path.with_suffix(".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        log.debug("演练台账写入失败", exc_info=True)


def runs(limit: int = KEEP_RUNS) -> list[dict[str, Any]]:
    rows = _load().get("runs") or []
    rows = [r for r in rows if isinstance(r, dict)]
    rows.sort(key=lambda r: str(r.get("at") or ""), reverse=True)
    return rows[:max(1, int(limit))]


# ---------------------------------------------------------------- 单项检查
def _item(name: str, status: str, value: str, hint: str = "") -> dict[str, Any]:
    return {"name": name, "status": status, "status_text": LEVEL_TEXT.get(status, status),
            "value": value, "hint": hint}


def _sha256(path: Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    try:
        with open(str(path), "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 256), b""):
                digest.update(chunk)
    except OSError:
        log.debug("计算哈希失败：%s", path)
        return ""
    return digest.hexdigest().upper()


def _check_settings(copy: Path, meta: dict[str, Any]) -> dict[str, Any]:
    name = upgrade.SETTINGS_NAME
    target = copy / name
    if not target.exists():
        return _item("设置文件", BAD, "快照里没有 " + name,
                     "这个快照不完整：真回退会改不了任何设置，先新建一份快照")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return _item("设置文件", BAD, "解析失败",
                     "%s: %s" % (type(exc).__name__, exc))
    if not isinstance(data, dict) or not data:
        return _item("设置文件", BAD, "内容为空", "设置项为空，回退后服务会退回默认值")
    saved = {str(k): str(v) for k, v in data.items()}
    try:
        from . import database as db
        current = db.get_settings()
    except Exception:  # noqa: BLE001 - 读当前设置失败不该让演练慌
        log.debug("读取当前设置失败", exc_info=True)
        current = {}
    changed = sorted(k for k, v in saved.items() if str(current.get(k, "")) != str(v))
    value = "设置 %d 项，与当前相比会改写 %d 项" % (len(saved), len(changed))
    if changed:
        return _item("设置文件", OK, value, "将改写：" + "、".join(changed[:8]))
    return _item("设置文件", OK, value + "（当前已一致）", "回退后设置不变")


def _check_db(copy: Path, meta: dict[str, Any]) -> dict[str, Any]:
    target = copy / upgrade.DB_NAME
    if not target.exists():
        return _item("数据库副本", WARN, "快照里没有数据库",
                     "2.1.4 之前的快照只存设置：真回退只回到设置，账号与目录数据不变")
    con = None
    try:
        con = sqlite3.connect(str(target))
        con.row_factory = sqlite3.Row
        quick = con.execute("PRAGMA quick_check").fetchone()
        text = str(quick[0]) if quick else ""
        if text.lower() != "ok":
            return _item("数据库副本", BAD, "quick_check 未通过",
                         "副本本身已损坏（%s），回退过去也起不来" % text[:60])
        users = int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        groups = int(con.execute("SELECT COUNT(*) FROM groups").fetchone()[0])
        admins = int(con.execute("SELECT COUNT(*) FROM admins").fetchone()[0])
        audits = int(con.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0])
    except Exception as exc:  # noqa: BLE001
        return _item("数据库副本", BAD, "打不开或读不到表",
                     "%s: %s" % (type(exc).__name__, exc))
    finally:
        if con is not None:
            con.close()
    snap_schema = int(meta.get("schema_current") or 0)
    now_schema = int(dbmigrate.SCHEMA_VERSION)
    value = "账号 %d / 组 %d / 管理员 %d / 审计 %d 行" % (users, groups, admins, audits)
    if admins <= 0:
        return _item("数据库副本", BAD, value, "副本里没有管理员账号，回退过去会登不进去")
    if snap_schema and now_schema and snap_schema > now_schema:
        return _item("数据库副本", BAD, "库 v%d 高于当前程序 v%d" % (snap_schema, now_schema),
                     "程序比库旧，装回去会启动失败；先确认要退到哪个版本")
    if snap_schema and now_schema and snap_schema < now_schema:
        return _item("数据库副本", WARN, "库 v%d，当前程序要求 v%d" % (snap_schema, now_schema),
                     "回退后启动会再迁移一遍（迁移前自动备份）；建议回退同时装回对应版本 exe")
    return _item("数据库副本", OK, value, "结构版本 v%d 与当前程序一致" % (snap_schema or now_schema))


def _check_exe(copy: Path, meta: dict[str, Any]) -> dict[str, Any]:
    target = copy / upgrade.EXE_NAME
    expect = str((meta.get("exe") or {}).get("sha256") or "")
    if not target.exists():
        return _item("程序文件", WARN, "快照里没有 exe",
                     "源码运行或快照未含程序文件：真回退只回设置与库，exe 要自己换")
    size = target.stat().st_size
    if expect:
        got = _sha256(target)
        if got and got != expect:
            return _item("程序文件", BAD, "哈希与快照记录不一致",
                         "副本被改过或不完整；真回退可能换上一个坏 exe")
        return _item("程序文件", OK, "%d 字节，哈希一致" % size, "暂存后可直接替换")
    return _item("程序文件", OK, "%d 字节（快照未记录哈希）" % size, "旧快照没有哈希，按大小判断")


def _check_hostkey() -> dict[str, Any]:
    key = Path(DATA_DIR) / "host_key"
    secret = Path(DATA_DIR) / "secret.key"
    if key.exists() and secret.exists():
        return _item("主机密钥", OK, "主机上 host_key 与 secret.key 都在",
                     "快照本来不含密钥，真回退也沿用主机现有密钥：客户端不用重新信任主机")
    if key.exists():
        return _item("主机密钥", WARN, "缺 secret.key",
                     "审计链校验会失败；回退前先确认密钥是不是被移走了")
    return _item("主机密钥", WARN, "主机上没有 host_key",
                 "回退后服务会重新生成主机密钥，客户端会看到指纹变化")


def _check_disk() -> dict[str, Any]:
    root = upgrade.snapshot_root()
    probe = root
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    try:
        free = int(shutil.disk_usage(str(probe)).free // (1024 * 1024))
    except Exception:  # noqa: BLE001
        return _item("磁盘空间", UNKNOWN, "无法读取", "不影响演练结论，但回退要写文件")
    if free < 256:
        return _item("磁盘空间", WARN, "剩余 %d MB" % free, "回退要暂存设置与库，先清一点空间")
    return _item("磁盘空间", OK, "剩余 %.1f GB" % (free / 1024.0), "够用")


# ---------------------------------------------------------------- 演练
def _evidence(level: str, items: list[dict[str, Any]], row: dict[str, Any]) -> list[str]:
    """永远给三条证据；不够就用中性事实补，不留空。"""
    picks: list[str] = []
    for it in items:
        if it["status"] == level and it["status"] != OK:
            picks.append("%s：%s" % (it["name"], it["value"]))
        if len(picks) >= 3:
            break
    for it in items:
        if len(picks) >= 3:
            break
        if it["status"] == OK and it["value"] not in picks:
            picks.append("%s：%s" % (it["name"], it["value"]))
    fallback = "快照 %s（%s，创建于 %s）" % (row.get("name") or "—", row.get("version") or "—",
                                        row.get("created_at") or "—")
    while len(picks) < 3:
        picks.append(fallback)
    return picks[:3]


def _compare(row: dict[str, Any], stats: dict[str, Any]) -> list[dict[str, str]]:
    rows = [("软件版本", str(row.get("version") or "—"), APP_VERSION),
            ("账号数", str(int(row.get("accounts") or 0)), str(int((stats or {}).get("users") or 0))),
            ("账号组", str(int(row.get("groups") or 0)), str(int((stats or {}).get("groups") or 0))),
            ("库结构", "v%d" % int(row.get("schema_current") or 0),
             "v%d" % int(dbmigrate.SCHEMA_VERSION)),
            ("库大小", str(int((row.get("db") or {}).get("size") or 0)) + " 字节",
             str(int((stats or {}).get("db_size") or 0)) + " 字节")]
    return [{"label": a, "snapshot": b, "current": c} for a, b, c in rows]


def drill(name: str = "", actor: str = "system") -> dict[str, Any]:
    """在副本上演练一次回退，主机不动。返回报告（同时写 `rollback_drill.json`）。"""
    started = time.time()
    row = upgrade.get_snapshot(name) if name else upgrade.latest_snapshot()
    if not row:
        return {"ok": False, "detail": "没有可用快照，先在本页点「创建快照」"}
    src = Path(str(row.get("path") or ""))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    work = drill_root() / ("%s-%s" % (stamp, "".join(
        ch for ch in str(row.get("name") or "") if ch.isalnum() or ch in "-_")[:40]))
    cleanup = False
    items: list[dict[str, Any]] = []
    try:
        work.mkdir(parents=True, exist_ok=True)
        for fname in (upgrade.SETTINGS_NAME, upgrade.DB_NAME, upgrade.EXE_NAME, upgrade.META_NAME):
            source = src / fname
            if source.exists():
                shutil.copy2(str(source), str(work / fname))
        meta = upgrade._meta_of(work) or row
        items = [_check_settings(work, meta), _check_db(work, meta), _check_exe(work, meta),
                 _check_hostkey(), _check_disk()]
    except Exception as exc:  # noqa: BLE001 - 演练失败也要出结论
        log.exception("演练复制快照失败")
        items.append(_item("复制副本", BAD, "复制失败", "%s: %s" % (type(exc).__name__, exc)))
    finally:
        try:
            shutil.rmtree(str(work), ignore_errors=True)
            cleanup = not work.exists()
        except OSError:
            log.debug("清理演练目录失败：%s", work)
    counts = {key: sum(1 for it in items if it["status"] == key) for key in (OK, WARN, BAD, UNKNOWN)}
    level = BAD if counts[BAD] else (WARN if counts[WARN] else (OK if counts[OK] else UNKNOWN))
    try:
        from . import database as db
        stats = db.stats()
    except Exception:  # noqa: BLE001
        log.debug("读取当前统计失败", exc_info=True)
        stats = {}
    report = {"ok": True, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "snapshot": str(row.get("name") or ""), "version": str(row.get("version") or ""),
              "level": level, "level_text": LEVEL_TEXT.get(level, level),
              "ready": not counts[BAD], "counts": counts, "items": items,
              "evidence": _evidence(level, items, row),
              "compare": _compare(row, stats),
              "host_untouched": True, "cleaned": cleanup,
              "elapsed_ms": int((time.time() - started) * 1000),
              "promoted": False, "actor": actor}
    data = _load()
    rows = [r for r in (data.get("runs") or []) if isinstance(r, dict)]
    rows.append({k: report[k] for k in ("at", "snapshot", "version", "level", "level_text",
                                        "ready", "counts", "elapsed_ms", "promoted")})
    data["version"] = 1
    data["runs"] = rows[-KEEP_RUNS:]
    _save(data)
    try:
        from . import database as db
        db.audit("rollback_drill", username=actor,
                 detail="回退演练：快照 %s，%s（正常 %d / 注意 %d / 异常 %d），主机未改动"
                        % (report["snapshot"], report["level_text"], counts[OK],
                           counts[WARN], counts[BAD]), success=not counts[BAD])
    except Exception:  # noqa: BLE001
        log.debug("演练写审计失败", exc_info=True)
    return report


def promote(name: str = "", actor: str = "system") -> dict[str, Any]:
    """一键转正：把演练过的快照提交为真回退（设置 + 暂存 exe + 库排入回退队列）。"""
    row = upgrade.get_snapshot(name) if name else upgrade.latest_snapshot()
    if not row:
        return {"ok": False, "detail": "没有可用快照"}
    snap = str(row.get("name") or "")
    last = next((r for r in runs() if str(r.get("snapshot") or "") == snap), None)
    if not last:
        return {"ok": False, "detail": "这快照还没演练过：先点「演练」看结论，再转正"}
    if not last.get("ready"):
        return {"ok": False, "detail": "上次演练结论是「%s」，先处理清单里的异常项"
                % (last.get("level_text") or "不可用")}
    result = upgrade.rollback(snap, restore_db=True)
    if not result.get("ok"):
        return {"ok": False, "detail": result.get("detail") or "回退失败"}
    data = _load()
    rows = [r for r in (data.get("runs") or []) if isinstance(r, dict)]
    for r in rows:
        if str(r.get("snapshot") or "") == snap and not r.get("promoted"):
            r["promoted"] = True
            r["promoted_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    data["runs"] = rows[-KEEP_RUNS:]
    _save(data)
    try:
        from . import database as db
        db.audit("rollback_drill_promote", username=actor,
                 detail="演练转正：快照 %s，改写设置 %d 项%s"
                        % (snap, len(result.get("changed") or []),
                           "，数据库已排入回退队列" if result.get("db_staged") else ""))
    except Exception:  # noqa: BLE001
        log.debug("转正写审计失败", exc_info=True)
    return {"ok": True, "snapshot": snap, "changed": result.get("changed") or [],
            "exe_staged": result.get("exe_staged") or "", "db_staged": result.get("db_staged") or "",
            "note": result.get("note") or ""}


def summary(limit: int = 5) -> dict[str, Any]:
    rows = runs(limit)
    latest = rows[0] if rows else None
    return {"latest": latest, "recent": rows,
            "drilled": len(_load().get("runs") or []),
            "text": ("上次演练：%s（%s）" % (latest.get("at"), latest.get("level_text"))
                     if latest else "还没演练过")}


def reset_for_tests() -> None:
    path = Path(DATA_DIR) / REPORT_NAME
    try:
        path.unlink()
    except OSError:
        log.debug("reset_for_tests：演练台账不存在或删不掉")
    shutil.rmtree(str(drill_root()), ignore_errors=True)
