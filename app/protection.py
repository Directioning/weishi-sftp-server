"""防护增强：删除回收站、覆盖前版本快照、上传 Defender 扫描。"""
from __future__ import annotations

import hashlib
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import database as db
from .config import DATA_DIR

log = logging.getLogger("protection")
_recycle_root = DATA_DIR / "recycle"
_version_root = DATA_DIR / "versions"
_quarantine_root = DATA_DIR / "quarantine"
_scan_queue: "queue.Queue[tuple[str, str, dict] | None]" = queue.Queue()
_scan_thread: threading.Thread | None = None
_scan_lock = threading.Lock()


def _safe_name(name: str) -> str:
    return "".join(ch for ch in name if ch.isalnum() or ch in "._-")[:120] or "file"


def _ctx_user(ctx: dict | None) -> str:
    return str((ctx or {}).get("username") or "")


def recycle_file(real_path: str, vpath: str, ctx: dict | None, reason: str = "delete") -> bool:
    """删除前把文件移入回收站；目录、超大文件或关闭功能时跳过。"""
    try:
        if db.get_setting("recycle_enabled", "1") != "1":
            return False
        if not os.path.isfile(real_path):
            return False
        max_mb = db.get_int_setting("recycle_single_max_mb", 2048)
        size = os.path.getsize(real_path)
        if max_mb > 0 and size > max_mb * 1024 * 1024:
            return False
        _recycle_root.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        token = os.urandom(4).hex()
        name = _safe_name(os.path.basename(real_path))
        stored = _recycle_root / f"{stamp}-{token}-{name}"
        shutil.move(real_path, str(stored))
        db.add_recycle_item(vpath, os.path.basename(real_path), "file", size, reason,
                            _ctx_user(ctx), str(stored))
        db.audit("recycle", username=_ctx_user(ctx), ip=(ctx or {}).get("ip", ""),
                 path=vpath, detail=f"删除前移入回收站：{reason}")
        return True
    except Exception as exc:
        log.warning("移入回收站失败 path=%s：%s", real_path, exc)
        return False


def restore_recycle(item_id: int, root: str) -> tuple[bool, str]:
    item = db.get_recycle_item(item_id)
    if not item or item.get("restored_at"):
        return False, "回收站记录不存在或已恢复"
    stored = Path(str(item.get("stored_path") or ""))
    if not stored.exists():
        return False, "回收站文件已丢失"
    target = Path(root) / str(item["original_path"]).lstrip("/")
    if target.exists():
        return False, "原位置已存在同名文件，未覆盖"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(stored), str(target))
        db.mark_recycle_restored(item_id)
        db.audit("recycle_restore", username="admin", path=str(item["original_path"]),
                 detail="从回收站恢复")
        return True, "已恢复到原位置"
    except Exception as exc:
        return False, f"恢复失败：{exc}"


def purge_recycle() -> int:
    days = db.get_int_setting("recycle_retention_days", 30)
    cutoff = time.time() - max(1, days) * 86400
    removed = 0
    for item in db.list_recycle(1000):
        try:
            stored = Path(str(item.get("stored_path") or ""))
            created = time.mktime(time.strptime(str(item.get("created_at")), "%Y-%m-%d %H:%M:%S"))
            if created < cutoff:
                if stored.exists():
                    stored.unlink()
                db.delete_recycle_item(int(item["id"]))
                removed += 1
        except Exception:
            log.debug("protection.py:95 except Exception:", exc_info=True)
            continue
    return removed


class VersionBackupError(RuntimeError):
    """严格模式下旧版本备份失败：调用方必须拒绝覆盖，而不是照旧写下去。"""


def _version_dir(group_id: object, vpath: str) -> Path:
    """版本目录按账号组隔离：versions/g{group_id}/<虚拟路径的父目录>。

    1.9.4 之前只按虚拟路径落盘，两个组有同名文件（比如都是 /a/report.xlsx）时
    会混在同一个目录里，保留数量互相顶掉，清理时还会把别组的版本删掉。
    旧目录（versions/<vpath>）保持原样只读，不做自动迁移，避免升级时误动历史数据。
    """
    rel = str(vpath).strip("/")
    if ".." in rel.split("/"):
        raise VersionBackupError("虚拟路径非法")
    gid = str(group_id or "").strip() or "nogroup"
    gid = _safe_name(gid)
    return _version_root / f"g{gid}" / Path(rel).parent


def _version_tag(group_id: object, vpath: str) -> str:
    """同组内按“完整虚拟路径”算稳定标签，区分同名不同目录/前缀相同的文件。

    1.9.8（对应审查意见 07）：以前用文件名前 120 字符做 glob 前缀，
    ``a`` 的快照清理会误匹配 ``a.b`` 的快照，超长文件名截断后还会互相顶掉。
    标签用组 ID + 完整虚拟路径的哈希，前缀相似的文件互不影响。
    """
    gid = str(group_id or "").strip() or "nogroup"
    rel = str(vpath).strip("/")
    digest = hashlib.sha1(f"{gid}\x00{rel}".encode("utf-8")).hexdigest()
    return digest[:12]


_version_seq_lock = threading.Lock()
_version_seq = 0


def _next_version_seq() -> int:
    """进程内单调序号：同一秒内的多次快照也能按创建顺序区分。"""
    global _version_seq
    with _version_seq_lock:
        _version_seq += 1
        return _version_seq % 100000


def _snapshot_sort_key(path: Path) -> tuple[str, int]:
    """按快照创建时间排序（文件名里的时间戳 + 序号），不看源文件 mtime。

    1.9.8（对应审查意见 04）：``copy2`` 保留源文件 mtime，之前按 mtime 排序会
    把“源文件较旧的新快照”排到后面先删掉，正好删了刚建的版本。
    """
    parts = path.name.strip(".").split("-")
    # .{tag}-{YYYYmmdd}-{HHMMSS}-{seq}-{rand}.bak
    if len(parts) >= 5:
        stamp = parts[1] + parts[2]
        try:
            seq = int(parts[3])
        except ValueError:
            seq = 0
        return stamp, seq
    try:
        return time.strftime("%Y%m%d%H%M%S", time.localtime(path.stat().st_mtime)), 0
    except OSError:
        return "", 0


def _sha256_file(path: str | Path, limit_mb: int = 4096) -> str:
    """流式计算 SHA-256；超过大小上限返回空串（界面显示“未计算”）。"""
    try:
        size = os.path.getsize(str(path))
        if limit_mb > 0 and size > limit_mb * 1024 * 1024:
            return ""
        digest = hashlib.sha256()
        with open(str(path), "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ""


def _copy_with_hash(src: str, dst: str) -> tuple[int, str]:
    """边复制边算 SHA-256（2.1.20 / 审查 P1-4）。

    原来先 ``shutil.copy2`` 再 ``_sha256_file``：同一个文件读两遍。4 GB 的老文件
    在慢盘上等于复制两倍时间，客户端 open() 一直等着，容易撞上写超时。
    现在一次遍历同时落盘与出摘要，复制时间回到 1 倍。
    返回 (字节数, sha256 十六进制)。``copystat`` 保留 mtime，版本排序仍按原时间。
    """
    digest = hashlib.sha256()
    total = 0
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while True:
            chunk = fin.read(1024 * 1024)
            if not chunk:
                break
            fout.write(chunk)
            digest.update(chunk)
            total += len(chunk)
        fout.flush()
        os.fsync(fout.fileno())
    shutil.copystat(src, dst)
    return total, digest.hexdigest()


def version_snapshot(real_path: str, vpath: str, ctx: dict | None) -> bool:
    """覆盖已有文件前保留旧版本，最多保留 version_keep 份。

    返回值：True=已备份；False=无需备份（功能关闭 / 不是普通文件）。
    备份失败时：普通模式写一条 version_backup_fail 审计并返回 False（照旧覆盖）；
    严格模式（设置 version_strict=1）抛 VersionBackupError，由调用方拒绝覆盖。
    """
    if not os.path.isfile(real_path):
        return False
    if db.get_setting("version_backup", "1") != "1":
        return False
    try:
        keep = max(1, db.get_int_setting("version_keep", 10))
        target_dir = _version_dir((ctx or {}).get("group_id"), vpath)
        target_dir.mkdir(parents=True, exist_ok=True)
        tag = _version_tag((ctx or {}).get("group_id"), vpath)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        seq = _next_version_seq()
        target = target_dir / f".{tag}-{stamp}-{seq:05d}-{os.urandom(3).hex()}.bak"
        # 先写临时文件再原子改名：中断留下的半截文件不会被当成可用版本
        tmp = target.with_name(target.name + ".part")
        # 2.1.20（P1-4）：超大文件不做同步整份复制——那会把客户端的写入卡住几分钟。
        # 阈值可在设置里改（snapshot_max_mb，0 表示不限）；跳过时一定留审计，
        # 严格模式下按「备份失败」处理，拒绝覆盖。
        max_mb = db.get_int_setting("snapshot_max_mb", 2048)
        old_size = os.path.getsize(real_path)
        if max_mb > 0 and old_size > max_mb * 1024 * 1024:
            strict = db.get_setting("version_strict", "0") == "1"
            msg = ("旧文件 %.1f MB 超过版本快照上限 %d MB，已跳过备份"
                   % (old_size / 1048576.0, max_mb))
            log.warning("跳过超大文件版本快照 path=%s %s", vpath, msg)
            try:
                db.audit("version_skip_large", username=_ctx_user(ctx),
                         ip=(ctx or {}).get("ip", ""), path=str(vpath), success=False,
                         detail=msg + ("（严格模式：拒绝覆盖）" if strict else ""))
            except Exception:
                log.debug("记录 version_skip_large 审计失败", exc_info=True)
            if strict:
                raise VersionBackupError("旧版本超过快照上限，已拒绝覆盖：%s" % msg)
            return False
        copied, digest = _copy_with_hash(real_path, tmp)
        os.replace(tmp, target)
        # 1.9.9：登记到数据库，管理台才能列出、下载、恢复、清理
        try:
            db.add_version_snapshot((ctx or {}).get("group_id"), str(vpath), str(target),
                                    copied, digest, _ctx_user(ctx))
        except Exception:
            log.warning("登记版本快照失败 path=%s", vpath, exc_info=True)
        items = sorted(target_dir.glob(f".{tag}-*.bak"), key=_snapshot_sort_key, reverse=True)
        dropped = [str(old) for old in items[keep:]]
        for old in items[keep:]:
            try:
                old.unlink()
            except OSError:
                log.debug("protection.py:215 except OSError:", exc_info=True)
        if dropped:
            try:
                db.prune_version_snapshots(dropped)
            except Exception:
                log.debug("清理版本登记失败", exc_info=True)
        # 清理中断残留的分片文件（超过 1 小时仍未改名的视为孤儿）
        cutoff = time.time() - 3600
        for part in target_dir.glob(f".{tag}-*.bak.part"):
            try:
                if part.stat().st_mtime < cutoff:
                    part.unlink()
            except OSError:
                log.debug("protection.py:228 except OSError:", exc_info=True)
        return True
    except Exception as exc:
        strict = db.get_setting("version_strict", "0") == "1"
        log.error("版本快照失败 path=%s strict=%s：%s", real_path, strict, exc)
        try:
            db.audit("version_backup_fail", username=_ctx_user(ctx),
                     ip=(ctx or {}).get("ip", ""), path=str(vpath), success=False,
                     detail=("覆盖被拒绝（严格模式）：" if strict else "已按普通模式继续覆盖：")
                            + str(exc)[:180])
        except Exception:
            log.debug("记录 version_backup_fail 审计失败", exc_info=True)
        if strict:
            raise VersionBackupError(f"旧版本备份失败，已拒绝覆盖：{exc}")
        return False


# ---------------------------------------------------------------- 1.9.9 版本历史

def human_size(size: int) -> str:
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def human_time(stamp: str) -> str:
    return str(stamp or "")


def list_versions(group_id: object = "", keyword: str = "", limit: int = 200) -> list[dict]:
    """列出登记过的快照；文件已丢失的标记 ``missing``，不静默当成可用版本。"""
    rows = db.list_version_snapshots(str(group_id or ""), keyword, limit)
    out: list[dict] = []
    for row in rows:
        stored = Path(str(row.get("stored_path") or ""))
        exists = stored.is_file()
        size = int(row.get("size") or 0)
        if exists:
            try:
                size = stored.stat().st_size
            except OSError:
                exists = False
        group_name = ""
        gid = str(row.get("group_id") or "")
        if gid.isdigit():
            grp = db.get_group(int(gid))
            group_name = str(grp["name"]) if grp else ""
        out.append({
            "id": int(row["id"]),
            "group_id": gid,
            "group_name": group_name or ("未分组" if not gid else f"组 {gid}"),
            "vpath": str(row.get("vpath") or ""),
            "name": os.path.basename(str(row.get("vpath") or "")),
            "size": size,
            "size_text": human_size(size),
            "sha256": str(row.get("sha256") or ""),
            "username": str(row.get("username") or ""),
            "created_at": human_time(str(row.get("created_at") or "")),
            "exists": exists,
        })
    return out


def _group_root(group_id: object) -> str:
    gid = str(group_id or "")
    if not gid.isdigit():
        return ""
    grp = db.get_group(int(gid))
    return str(grp["root_dir"]) if grp else ""


def restore_version(snap_id: int, ctx: dict | None = None) -> tuple[bool, str]:
    """把某个快照写回原路径；覆盖前先把当前内容也存一份，恢复也能反悔。"""
    snap = db.get_version_snapshot(snap_id)
    if not snap:
        return False, "版本记录不存在"
    stored = Path(str(snap.get("stored_path") or ""))
    if not stored.is_file():
        return False, "快照文件已丢失，无法恢复"
    vpath = str(snap.get("vpath") or "")
    root = _group_root(snap.get("group_id"))
    if not root:
        return False, "所属账号组不存在，无法定位原目录"
    target = Path(root) / vpath.lstrip("/")
    if Path(root).resolve() not in target.resolve().parents:
        return False, "原路径越界，已拒绝"
    try:
        if target.is_file():
            version_snapshot(str(target), vpath,
                             {"group_id": snap.get("group_id"), "username": _ctx_user(ctx) or "admin"})
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".restore.tmp")
        shutil.copy2(str(stored), str(tmp))
        os.replace(str(tmp), str(target))
        db.audit("version_restore", username=_ctx_user(ctx) or "admin",
                 ip=(ctx or {}).get("ip", ""), path=vpath,
                 detail=f"恢复版本 #{snap_id}（{human_size(int(snap.get('size') or 0))}）")
        try:
            from . import storage
            storage.invalidate(root)
        except Exception:
            log.debug("恢复版本后刷新用量失败", exc_info=True)
        return True, f"已恢复到 {vpath}"
    except Exception as exc:
        log.warning("恢复版本失败 id=%s：%s", snap_id, exc)
        return False, f"恢复失败：{exc}"


def delete_version(snap_id: int, ctx: dict | None = None) -> tuple[bool, str]:
    snap = db.get_version_snapshot(snap_id)
    if not snap:
        return False, "版本记录不存在"
    stored = Path(str(snap.get("stored_path") or ""))
    try:
        if stored.is_file():
            stored.unlink()
    except OSError as exc:
        return False, f"删除快照文件失败：{exc}"
    db.delete_version_snapshot(snap_id)
    db.audit("version_delete", username=_ctx_user(ctx) or "admin",
             ip=(ctx or {}).get("ip", ""), path=str(snap.get("vpath") or ""),
             detail=f"清理版本 #{snap_id}")
    return True, "已清理该版本"


def hash_file(path: str) -> str:
    """管理台“文件校验”用：返回 SHA-256，空串表示算不了。"""
    return _sha256_file(path)


# ---------------------------------------------------------------- Defender 扫描


def _defender_exe() -> str | None:
    candidates = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Windows Defender" / "MpCmdRun.exe",
        Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "Microsoft" / "Windows Defender" / "Platform",
    ]
    for item in candidates[:1]:
        if item.exists():
            return str(item)
    platform = candidates[1]
    if platform.exists():
        found = sorted(platform.glob("*/MpCmdRun.exe"), reverse=True)
        if found:
            return str(found[0])
    return None


def _scan_one(real_path: str, vpath: str, ctx: dict) -> None:
    exe = _defender_exe()
    if not exe:
        db.audit("virus_scan_error", username=_ctx_user(ctx), ip=(ctx or {}).get("ip", ""),
                 path=vpath, detail="未找到 Windows Defender 扫描程序", success=False)
        return
    try:
        proc = subprocess.run([exe, "-Scan", "-ScanType", "3", "-File", real_path],
                              capture_output=True, text=True, encoding="mbcs", errors="replace",
                              timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()[:400]
        # MpCmdRun 返回码：0 未发现威胁，2 发现威胁，其他为扫描异常
        if proc.returncode == 2:
            # 2.1.22：接线 upload_scan_action。设置里一直有这一项，但以前无论选什么
            # 都只会隔离——「仅告警」等于没有实现。现在按设置分流，且只认白名单里的值：
            # 写错/空值一律按隔离处理（安全侧默认，不能因为配置笔误放过威胁文件）。
            action = (db.get_setting("upload_scan_action", "quarantine") or "").strip()
            if action == "alert":
                db.audit("virus", username=_ctx_user(ctx), ip=(ctx or {}).get("ip", ""),
                         path=vpath,
                         detail=f"Defender 检出威胁，按设置仅告警（文件保留在原处）：{out}"[:400],
                         success=False)
                log.warning("上传文件检出威胁，按设置仅告警 path=%s", vpath)
                return
            _quarantine_root.mkdir(parents=True, exist_ok=True)
            target = _quarantine_root / f"{time.strftime('%Y%m%d-%H%M%S')}-{_safe_name(os.path.basename(real_path))}"
            shutil.move(real_path, str(target))
            db.audit("virus", username=_ctx_user(ctx), ip=(ctx or {}).get("ip", ""),
                     path=vpath,
                     detail=f"Defender 检出威胁，已隔离到 quarantine（动作={action or 'quarantine'}）：{out}"[:400],
                     success=False)
            log.warning("上传文件检出威胁并隔离 path=%s", vpath)
        elif proc.returncode == 0:
            db.audit("virus_scan", username=_ctx_user(ctx), ip=(ctx or {}).get("ip", ""),
                     path=vpath, detail="Defender 扫描通过")
        else:
            db.audit("virus_scan_error", username=_ctx_user(ctx), ip=(ctx or {}).get("ip", ""),
                     path=vpath, detail=f"扫描异常 code={proc.returncode} {out}", success=False)
    except Exception as exc:
        db.audit("virus_scan_error", username=_ctx_user(ctx), ip=(ctx or {}).get("ip", ""),
                 path=vpath, detail=f"扫描失败：{exc}", success=False)


def _scan_worker() -> None:
    while True:
        item = _scan_queue.get()
        try:
            if item is None:
                return
            _scan_one(*item)
        except Exception:
            log.exception("上传扫描异常")
        finally:
            _scan_queue.task_done()


def scan_upload_async(real_path: str, vpath: str, ctx: dict | None) -> None:
    try:
        if db.get_setting("upload_scan", "0") != "1":
            return
        if not real_path or not os.path.isfile(real_path):
            return
        global _scan_thread
        with _scan_lock:
            if _scan_thread is None or not _scan_thread.is_alive():
                _scan_thread = threading.Thread(target=_scan_worker, name="upload-scan", daemon=True)
                _scan_thread.start()
        _scan_queue.put((real_path, vpath, dict(ctx or {})))
    except Exception as exc:
        log.warning("提交上传扫描失败：%s", exc)


def maintain() -> None:
    purge_recycle()
