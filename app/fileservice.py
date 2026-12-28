# -*- coding: utf-8 -*-
"""SFTP / FTP 共用的文件管理服务（审查意见 #60）。

1.9.19 之前，两套协议各自实现了一遍「权限位判定、额外授权目录归属、配额、磁盘保护、
扩展名策略、覆盖前版本快照、删除进回收站、用量缓存失效」，同一套规则在两个文件里
各写一次，改一处忘一处是迟早的事。这里把与协议无关的部分收拢到一个服务里：

- 会话上下文（ctx）里已有的权限位、组根目录、挂载目录、配额、扩展名策略全部由本服务解释；
- 协议层只负责把「客户端路径」翻译成「真实路径」，以及把结果翻译成各自协议的错误码
  （SFTP 返回整型状态，FTP 抛 FilesystemError）；
- 规则的执行顺序在这里固定：**迁移中 → 扩展名 → 配额 → 磁盘空间 → 覆盖前版本快照**。

不在这里做的事：路径越界校验依赖协议自身的路径语义（SFTP 是虚拟路径，FTP 由
pyftpdlib 先转成真实路径），仍留在各自实现里；审计文字保留协议前缀，便于日志区分。
"""
from __future__ import annotations

import logging
import os
import threading
import time

from . import database as db
from . import diskguard, exts, migrate, pending, protection, storage
from .security import PERM_DELETE, PERM_READ, PERM_WRITE, has_perm  # noqa: F401  （对外复用）

log = logging.getLogger("fscommon")


class Denied(Exception):
    """策略拒绝：消息直接展示给客户端（中文），由协议层转成错误码。"""

    def __init__(self, message: str, need: str = ""):
        super().__init__(message)
        self.message = message
        self.need = need


class FileService:
    """一次会话一个实例，读取 ctx 里的策略字段；无自有状态，可安全并发。"""

    # 批量破坏性操作的计数是「账号级」的，跨协议、跨会话共享同一份计数
    _bulk_lock = threading.Lock()
    _bulk_ops: dict[str, list[float]] = {}
    _bulk_alerted: dict[str, float] = {}

    def __init__(self, ctx: dict | None = None):
        # 直接引用会话上下文，不做拷贝：协议层（或测试）后续补写的策略字段照样生效
        self.ctx: dict = ctx if ctx is not None else {}

    # ---------------------------------------------------------------- 基础属性
    @property
    def perms(self) -> int:
        return int(self.ctx.get("perms", 0))

    @property
    def username(self) -> str:
        return str(self.ctx.get("username") or "")

    @property
    def ip(self) -> str:
        return str(self.ctx.get("ip") or "")

    def root(self) -> str:
        return str(self.ctx.get("root") or "")

    def group_id(self) -> int:
        try:
            return int(self.ctx.get("group_id") or 0)
        except (TypeError, ValueError):
            return 0

    def mounts(self) -> list[dict]:
        return self.ctx.get("mounts") or []

    def quota_mb(self) -> int:
        try:
            return int(self.ctx.get("quota_mb") or 0)
        except (TypeError, ValueError):
            return 0

    def flag(self, name: str) -> int:
        try:
            return int(self.ctx.get(name) or 0)
        except (TypeError, ValueError):
            return 0

    # ---------------------------------------------------------------- 权限
    def allows(self, bit: int) -> bool:
        return has_perm(self.perms, bit)

    def require(self, bit: int, vpath: str, need: str) -> None:
        """没有对应权限位就抛 Denied（need 用于提示与审计文字）。"""
        if not has_perm(self.perms, bit):
            raise Denied("无%s权限" % need, need)

    def require_all(self, bits_text: str, vpath: str) -> None:
        """`require_all("写+删", ...)`：文字是给人看的，位按固定约定解释。"""
        mapping = {
            "读": PERM_READ,
            "写": PERM_WRITE,
            "删": PERM_DELETE,
        }
        for name in bits_text.split("+"):
            name = name.strip()
            if name in mapping and not self.allows(mapping[name]):
                raise Denied("重命名需要同时具备写、删权限", "写+删")

    # ---------------------------------------------------------------- 目录归属
    def target_root(self, real: str) -> str:
        """真实路径所属的根（组根目录或某个挂载目录），取最长匹配用于磁盘与配额判断。"""
        candidates = []
        primary = self.root()
        if primary and _inside(real, primary):
            candidates.append(primary)
        for mount in self.mounts():
            if _inside(real, mount.get("path", "")):
                candidates.append(mount["path"])
        if not candidates:
            return primary
        return max(candidates, key=len)

    def mount_point(self, real: str) -> dict | None:
        """真实路径正好是某个挂载目录本身时返回该挂载（用于拒绝删除/改名）。"""
        target = os.path.normcase(os.path.normpath(real))
        for mount in self.mounts():
            if target == os.path.normcase(os.path.normpath(mount.get("path", ""))):
                return mount
        return None

    # ---------------------------------------------------------------- 配额与磁盘
    def quota_exceeded(self, pending_bytes: int = 0) -> bool:
        """三态配额判定：扫描未完成时按保守口径处理（1.9.8）。"""
        quota_mb = self.quota_mb()
        if quota_mb <= 0:
            return False
        info = storage.check_quota(self.root(), quota_mb, pending_bytes=pending_bytes)
        state = info.get("state")
        if state == "counting":
            log.info("配额统计未完成（user=%s root=%s 已知=%s 字节），先用保守判定",
                     self.username, self.root(), info["used"])
        elif state == "over_loose":
            # 2.0.8 宽松口径：放行但要让运维看见，否则「盘写满了没人知道」
            log.warning("宽松口径超额放行（user=%s root=%s 已用=%s 上限=%s）",
                        self.username, self.root(), info["used"], info["limit"])
            storage._bump("loose_allowed")
        return bool(info["over"])

    # ---------------------------------------------------------------- 写入前检查
    def _check_degraded(self, vpath: str) -> None:
        """2.1.1：只读降级期间拒绝一切写操作（读取与下载照常）。

        降级是「连续崩溃 3 次」后的自保动作：这时最怕的是继续写入把数据搞得更乱，
        所以宁可挡住业务，也要让管理员先到机器前面看一眼。
        """
        from . import heartbeat
        if not heartbeat.degrade_active():
            return
        info = heartbeat.degrade_info()
        log.warning("只读降级期间拒绝写入 user=%s path=%s", self.username, vpath)
        raise Denied("系统处于只读降级（%s），上传/删除/改名已暂停，请管理员先解除降级"
                     % (info.get("reason") or "连续崩溃"), "写")

    def pre_write(self, real: str, vpath: str) -> None:
        """写操作前的统一关卡；顺序固定，任何一项不过都抛 Denied。

        只读降级 → 迁移中 → 扩展名策略 → 配额 → 磁盘剩余空间。五道关都只在「要写」时才有意义。
        """
        self._check_degraded(vpath)
        if migrate.is_busy(self.group_id()):
            raise Denied("账号组存储目录正在迁移，请稍后重试", "写")
        ok_ext, why_ext = exts.check_in_ctx(self.ctx, real)
        if not ok_ext:
            raise Denied(why_ext, "写")
        if self.quota_exceeded():
            raise Denied("账号组空间配额已满", "写")
        allowed, why = diskguard.check_write(self.target_root(real))
        if not allowed:
            raise Denied(why, "写")

    def before_overwrite(self, real: str, vpath: str, resume: bool = False) -> str:
        """覆盖已有文件前的处理，返回动作说明（供日志）：

        - ``"resume"``：断线续传写入半截文件，**不做**版本快照（1.9.16 / #39）；
        - ``"snapshot"``：正常覆盖，先做版本快照，失败抛 VersionBackupError（严格模式）；
        - ``"skip"``：文件不存在，无需处理。
        """
        if not os.path.exists(real):
            return "skip"
        if resume:
            # 2.0.12：续传判定交给统一登记层——同一文件已有上传就明确拒绝，
            # 有未过期残片就按「续传」处理（不做版本快照，避免把半截文件存成历史版本）。
            from . import resume as _resume
            verdict = _resume.decide(real)
            if verdict.get("action") == "busy":
                raise Denied("该文件已有上传会话在进行，请稍后重试或换文件名", "写")
            if verdict.get("action") == "resume":
                return "resume"
            if pending.has_unfinished(real):
                return "resume"
        try:
            protection.version_snapshot(real, vpath, self.ctx)
        except protection.VersionBackupError:
            raise
        return "snapshot"

    # ---------------------------------------------------------------- 删除与收尾
    def delete_file(self, real: str, vpath: str, action: str) -> bool:
        """删除文件：优先移入回收站，回收站不可用时退回真删；返回是否已回收。"""
        # 2.1.1：只读降级期间删除也算写操作，一并挡住
        self._check_degraded(vpath)
        moved = False
        try:
            moved = protection.recycle_file(real, vpath, self.ctx, action)
        except Exception:  # noqa: BLE001 - 回收站失败不应挡住删除本身
            log.debug("移入回收站失败 path=%s", vpath, exc_info=True)
            moved = False
        if not moved:
            os.remove(real)
        return moved

    def scan_upload(self, local_path: str, vpath: str) -> None:
        """上传完成后的异步扫描（病毒/敏感内容），失败只记日志。"""
        try:
            protection.scan_upload_async(local_path, vpath, self.ctx)
        except Exception:  # noqa: BLE001
            log.debug("登记上传扫描失败 path=%s", vpath, exc_info=True)

    def invalidate_usage(self, root: str = "") -> None:
        storage.invalidate(root or self.root())

    # ---------------------------------------------------------------- 批量告警
    def note_destructive(self, action: str, vpath: str) -> int:
        """同一账号短时间内大量删除/改名/覆盖时写一条批量告警；返回当前窗口内次数。"""
        username = self.username
        if not username:
            return 0
        try:
            threshold = max(1, db.get_int_setting("bulk_op_threshold", 50))
            window = max(60, db.get_int_setting("bulk_op_window_sec", 600))
        except Exception:  # noqa: BLE001
            threshold, window = 50, 600
        now = time.time()
        alert = False
        with FileService._bulk_lock:
            stamps = [t for t in FileService._bulk_ops.get(username, []) if now - t < window]
            stamps.append(now)
            FileService._bulk_ops[username] = stamps
            count = len(stamps)
            last = FileService._bulk_alerted.get(username, 0)
            if count >= threshold and now - last >= window:
                FileService._bulk_alerted[username] = now
                alert = True
        if alert:
            detail = f"{window} 秒内{action}达到 {count} 次，阈值 {threshold}"
            db.audit_async(event="bulk_alert", username=username, ip=self.ip,
                           path=vpath, detail=detail, success=False)
            log.warning("批量破坏性操作告警 user=%s ip=%s action=%s count=%s",
                        username, self.ip, action, count)
        return count

    def reset_bulk_state(self) -> None:
        with FileService._bulk_lock:
            FileService._bulk_ops.clear()
            FileService._bulk_alerted.clear()


def _inside(path: str, root: str) -> bool:
    """真实路径是否位于 root 之内（解析软链接后比较）。"""
    try:
        p = os.path.normcase(os.path.realpath(path))
        r = os.path.normcase(os.path.realpath(root))
        return os.path.commonpath([p, r]) == r
    except (ValueError, OSError):
        return False
