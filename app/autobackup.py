"""每日自动备份（1.9.6 / 审查意见 #46）。

原来只有「手动点一下生成并下载备份」。定时备份做的是同一件事，只是没人点就永远不会发生：
数据库或配置一旦损坏，没有可回退的副本。这里在维护循环里加一个每日任务：

- 到设定的小时后，当天第一次维护轮次执行一次备份（跨重启靠数据目录里的日期标记，不会重复跑）；
- 备份文件落在数据目录 `backups\\`（可改），文件名 `WeishiFTP-backup-<时间>-key.wftpbackup`；
- 2.1.14：自动备份改成**本机密钥加密的信封包**（`-key`）——DEK 随机、KEK 由
  `secret.key` 派生、`secret.key` 不进包，单独把包拷走解不开，同机恢复不用口令；
- 只保留最近 N 份，超出自动删除最旧的；
- 成功与失败都写审计（`auto_backup` / `auto_backup_fail`），失败信息同时进维护状态。
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any

from . import backup, database as db
from .config import DATA_DIR

log = logging.getLogger("autobackup")

DEFAULT_KEEP = 7
LAST_RUN_KEY = "auto_backup_last"


def backup_dir() -> Path:
    name = (db.get_setting("auto_backup_dir", "backups") or "backups").strip()
    return DATA_DIR / name


def list_backups() -> list[dict[str, Any]]:
    folder = backup_dir()
    if not folder.exists():
        return []
    items = []
    for path in sorted(folder.glob(f"*{backup.SUFFIX}")):
        try:
            stat = path.stat()
        except OSError:
            log.debug("autobackup.py:40 except OSError:", exc_info=True)
            continue
        items.append({"name": path.name, "path": str(path), "size": stat.st_size,
                      "mtime": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")})
    return items


def prune(keep: int | None = None) -> int:
    keep = max(1, int(keep if keep is not None else
                    db.get_int_setting("auto_backup_keep", DEFAULT_KEEP)))
    items = list_backups()
    removed = 0
    for item in items[:-keep] if len(items) > keep else []:
        try:
            Path(item["path"]).unlink()
            removed += 1
        except OSError:
            log.warning("删除旧备份失败：%s", item["path"])
    return removed


def due(now: datetime | None = None) -> tuple[bool, str]:
    """今天该不该跑：开关关着、没到点、今天已经跑过都不跑。"""
    if db.get_setting("auto_backup_enabled", "1") != "1":
        return False, "自动备份未启用"
    now = now or datetime.now()
    hour = max(0, min(23, db.get_int_setting("auto_backup_hour", 3)))
    if now.hour < hour:
        return False, f"未到每日 {hour}:00"
    last = (db.get_setting(LAST_RUN_KEY, "") or "").strip()
    if last == now.strftime("%Y-%m-%d"):
        return False, "今天已备份"
    return True, ""


def run_backup(force: bool = False) -> dict[str, Any]:
    """执行一次自动备份，返回结果摘要。force=True 忽略时间与日期判断。"""
    if not force:
        ok, why = due()
        if not ok:
            return {"ok": True, "skipped": True, "reason": why}
    folder = backup_dir()
    folder.mkdir(parents=True, exist_ok=True)
    name = backup.backup_filename(mode="key")
    target = folder / name
    # 1.9.6：手动「立即执行」与定时备份可能落在同一秒，文件名只精确到秒，
    # 直接写会覆盖上一份（等于备份份数永远为 1），这里补序号避免自吞。
    stem, suffix = Path(name).stem, Path(name).suffix
    index = 1
    while target.exists():
        index += 1
        target = folder / f"{stem}-{index}{suffix}"
    name = target.name
    try:
        blob, manifest = backup.create_backup(envelope=True)
        target.write_bytes(blob)
        removed = prune()
        db.set_settings({LAST_RUN_KEY: datetime.now().strftime("%Y-%m-%d")})
        detail = (f"自动备份 {name}（{len(blob)} 字节，本机密钥加密，"
                  f"{manifest.get('counts', {}).get('users', '?')} 个账号），"
                  f"清理旧备份 {removed} 份")
        db.audit("auto_backup", username="system", detail=detail[:400])
        log.info(detail)
        return {"ok": True, "file": str(target), "size": len(blob), "removed": removed}
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}"[:200]
        db.audit("auto_backup_fail", username="system", detail=f"自动备份失败：{msg}",
                 success=False)
        log.error("自动备份失败：%s", msg)
        return {"ok": False, "error": msg}
