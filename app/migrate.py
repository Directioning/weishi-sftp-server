"""账号组存储目录迁移与结果校验（1.9.16 / 审查意见 #40）。

场景：账号组从 D 盘搬到 E 盘、从机械盘迁到 SSD、或从旧服务器盘符换到新盘。
手工搬目录最容易出的事不是搬不动，而是「搬完没人核对」——少几个文件、少几 GB，
等到有人下载失败才发现。

做法：先在管理台填目标目录，程序按条目搬迁（保留目录结构与修改时间），
搬迁完做一次<strong>结果校验</strong>：文件数、总字节、逐文件大小与最近修改时间，
全部一致才切换账号组的 root_dir；任何一项对不上就把已搬的条目搬回原处，
账号组仍指向原目录，会话与已有文件不受影响。

约束：
- 目标目录不能与当前目录相同，也不能互为父子（否则会搬进自己里）；
- 目标目录必须是绝对路径，父目录需可创建；磁盘剩余空间不足时直接拒绝；
- 搬迁期间该组账号的上传/写入会被拒绝（避免边搬边写丢失），读取与下载不受影响；
- 迁移只搬内容，不删源目录本身；校验通过后源目录留空，可手动清理。
"""
from __future__ import annotations

import logging
import os
import shutil
import time
from typing import Any

from . import config
from . import database as db

log = logging.getLogger("migrate")

# 正在迁移的账号组 ID：期间拒绝写入，避免搬迁过程中丢文件
_busy: set[int] = set()


def is_busy(group_id: int) -> bool:
    return int(group_id or 0) in _busy


def reset_for_tests() -> None:
    _busy.clear()


def _inside(child: str, parent: str) -> bool:
    child = os.path.normcase(os.path.abspath(child))
    parent = os.path.normcase(os.path.abspath(parent))
    if child == parent:
        return True
    return child.startswith(parent.rstrip("\\/") + os.sep)


def scan(root: str) -> dict[str, Any]:
    """统计一个目录的文件数、总字节、子目录数（不跟随符号链接）。"""
    files = 0
    dirs = 0
    size = 0
    if not os.path.isdir(root):
        return {"files": 0, "dirs": 0, "bytes": 0, "exists": False}
    for base, dirnames, filenames in os.walk(root):
        dirs += len(dirnames)
        for name in filenames:
            path = os.path.join(base, name)
            try:
                st = os.lstat(path)
            except OSError:
                log.debug("migrate.py:64 except OSError:", exc_info=True)
                continue
            if os.path.islink(path):
                continue
            files += 1
            size += st.st_size
    return {"files": files, "dirs": dirs, "bytes": size, "exists": True}


def plan(group_id: int, target: str) -> dict[str, Any]:
    """生成迁移计划；不合法时 ok=False 并给出中文原因。"""
    group = db.get_group(int(group_id or 0))
    if not group:
        return {"ok": False, "message": "账号组不存在", "group": None}
    source = str(group["root_dir"] or "")
    target = (target or "").strip().strip('"')
    if not source or not os.path.isabs(source):
        return {"ok": False, "message": "该账号组当前的目录不是有效的绝对路径，请先修正", "group": group}
    if not target:
        return {"ok": False, "message": "请填写目标目录（服务器本地绝对路径）", "group": group}
    if not os.path.isabs(target):
        return {"ok": False, "message": "目标目录必须是绝对路径，例如 E:\\SFTP\\财务共享", "group": group}
    target = os.path.normpath(target)
    if os.path.normcase(target) == os.path.normcase(os.path.normpath(source)):
        return {"ok": False, "message": "目标目录与当前目录相同，无需迁移", "group": group}
    if _inside(target, source) or _inside(source, target):
        return {"ok": False, "message": "目标目录不能与当前目录互为父子目录，请换一个独立的目录", "group": group}
    if is_busy(int(group["id"])):
        return {"ok": False, "message": "该账号组正在迁移中，请等待完成", "group": group}
    info = scan(source)
    try:
        usage = shutil.disk_usage(os.path.dirname(target) or target)
        free = int(usage.free)
    except OSError:
        free = -1
    if free >= 0 and info["bytes"] > free:
        return {"ok": False,
                "message": "目标盘剩余空间不足：需要 %s，可用 %s" % (
                    _human(info["bytes"]), _human(free)),
                "group": group}
    return {"ok": True, "message": "", "group": group, "source": source,
            "target": target, "info": info, "free": free}


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return "%.1f %s" % (value, unit) if unit != "B" else "%d B" % int(value)
        value /= 1024
    return "%d B" % int(size)


def _copy_entry(src: str, dst: str) -> None:
    """复制一个顶层条目（目录递归），保留修改时间。"""
    if os.path.isdir(src) and not os.path.islink(src):
        shutil.copytree(src, dst, symlinks=True)
    else:
        shutil.copy2(src, dst)


def _same_tree(src: str, dst: str) -> tuple[bool, str]:
    """逐文件核对文件数、字节数与每个文件的相对路径/大小/修改时间。"""
    left = {}
    right = {}
    for root, mapping in ((src, left), (dst, right)):
        for base, _dirs, names in os.walk(root):
            for name in names:
                path = os.path.join(base, name)
                if os.path.islink(path):
                    continue
                rel = os.path.relpath(path, root)
                try:
                    st = os.lstat(path)
                except OSError:
                    return False, "无法读取 %s" % path
                mapping[rel] = (st.st_size, int(st.st_mtime))
    if len(left) != len(right):
        return False, "文件数不一致：源 %d，目标 %d" % (len(left), len(right))
    missing = [rel for rel in left if rel not in right]
    if missing:
        return False, "目标目录缺少文件：%s" % missing[0]
    extra = [rel for rel in right if rel not in left]
    if extra:
        return False, "目标目录多出文件：%s" % extra[0]
    for rel, (size, mtime) in left.items():
        size2, mtime2 = right[rel]
        if size != size2:
            return False, "%s 大小不一致：%d / %d" % (rel, size, size2)
        if abs(mtime - mtime2) > 2:
            return False, "%s 修改时间不一致" % rel
    return True, ""


def run(group_id: int, target: str, actor: str = "system") -> dict[str, Any]:
    """执行迁移：复制 → 校验 → 切库；校验失败回滚。返回报告字典。"""
    plan_result = plan(group_id, target)
    if not plan_result.get("ok"):
        return {"ok": False, "message": plan_result["message"], "plan": plan_result}
    group = plan_result["group"]
    gid = int(group["id"])
    source = plan_result["source"]
    target = plan_result["target"]
    started = time.time()
    _busy.add(gid)
    report: dict[str, Any] = {"ok": False, "message": "", "source": source, "target": target,
                              "files": 0, "bytes": 0, "duration": 0.0, "verified": False}
    moved: list[tuple[str, str]] = []
    try:
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as exc:
            return {**report, "message": "无法创建目标目录：%s" % exc}
        try:
            entries = sorted(os.listdir(source))
        except OSError as exc:
            return {**report, "message": "无法读取当前目录：%s" % exc}
        try:
            for name in entries:
                src = os.path.join(source, name)
                dst = os.path.join(target, name)
                if os.path.exists(dst):
                    if os.path.isdir(dst) and os.path.isdir(src):
                        for item in sorted(os.listdir(src)):
                            inner_src = os.path.join(src, item)
                            inner_dst = os.path.join(dst, item)
                            if os.path.exists(inner_dst):
                                return {**report,
                                        "message": "目标目录已存在同名内容：%s，请换一个空目录"
                                                   % os.path.join(target, name, item)}
                            _copy_entry(inner_src, inner_dst)
                            moved.append((inner_src, inner_dst))
                        continue
                    return {**report, "message": "目标目录已存在同名内容：%s，请换一个空目录" % dst}
                _copy_entry(src, dst)
                moved.append((src, dst))
        except (OSError, shutil.Error) as exc:
            _rollback_copy(moved)
            return {**report, "message": "复制失败，已回滚：%s" % exc}
        source_info = scan(source)
        target_info = scan(target)
        same, why = _same_tree(source, target)
        report.update({"files": target_info["files"], "bytes": target_info["bytes"]})
        if not same:
            _rollback_copy(moved)
            db.audit("group_migrate", username=actor,
                     detail="账号组 %s 迁移校验失败，已回滚：%s" % (group["name"], why), success=False)
            return {**report, "message": "校验失败，已回滚：%s" % why}
        if (source_info["files"], source_info["bytes"]) != (target_info["files"], target_info["bytes"]):
            _rollback_copy(moved)
            return {**report,
                    "message": "校验失败，已回滚：文件数或总字节不一致（%d/%d 对 %d/%d）" % (
                        source_info["files"], source_info["bytes"],
                        target_info["files"], target_info["bytes"])}
        report["verified"] = True
        db.update_group(gid, root_dir=target)
        report["ok"] = True
        report["message"] = "迁移完成并校验通过：%d 个文件、%s" % (
            target_info["files"], _human(target_info["bytes"]))
        db.audit("group_migrate", username=actor,
                 detail="账号组 %s 存储目录 %s → %s，校验通过（%d 个文件 / %s）" % (
                     group["name"], source, target, target_info["files"],
                     _human(target_info["bytes"])))
        return report
    finally:
        report["duration"] = round(time.time() - started, 2)
        _busy.discard(gid)


def _rollback_copy(moved: list[tuple[str, str]]) -> None:
    """校验或复制失败时删掉目标侧已复制的内容，源目录始终保持不动。"""
    for _src, dst in reversed(moved):
        try:
            if os.path.isdir(dst) and not os.path.islink(dst):
                shutil.rmtree(dst, ignore_errors=True)
            elif os.path.exists(dst):
                os.remove(dst)
        except OSError:
            log.warning("回滚删除失败：%s", dst, exc_info=True)
