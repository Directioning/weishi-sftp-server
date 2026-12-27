"""SSH / SFTP 服务端：认证、会话、虚拟目录、权限落地。"""
from __future__ import annotations

import hmac
import logging
import os
import posixpath
import socket
import socketserver
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import paramiko

from . import database as db
from . import (accounts, diskguard, exts, geo, limits, migrate, mounts, netlog, pending,
               policy, storage, transfers)
from .config import HOST_KEY_PATH
from .security import (
    PERM_DELETE, PERM_FULL, PERM_READ, PERM_WRITE, AdmissionGuard, contains_traversal,
    effective_perms, has_perm, ip_allowed, normalize_virtual_path, perm_text, verify_password,
)

log = logging.getLogger("sftp")

SFTP_FLAG_READ = 0x1
SFTP_FLAG_WRITE = 0x2


def _audit(event: str, ctx: dict | None, path: str = "", detail: str = "", ok: bool = True) -> None:
    # 审计落库改为后台队列，避免 SQLite 被锁或磁盘变慢时占住 SFTP 请求线程，
    # 让客户端误以为写操作超时。
    db.audit_async(event, username=(ctx or {}).get("username", ""), ip=(ctx or {}).get("ip", ""),
                   path=path, detail=detail, success=ok)


def _inside(path: str, root: str) -> bool:
    try:
        p = os.path.normcase(os.path.realpath(path))
        r = os.path.normcase(os.path.realpath(root))
        return os.path.commonpath([p, r]) == r
    except (ValueError, OSError):
        return False


class _Session:
    __slots__ = ("sid", "username", "ip", "transport", "created", "last", "bytes_in", "bytes_out",
                 "group_id")

    def __init__(self, sid: str, username: str, ip: str, transport: paramiko.Transport,
                 group_id: int = 0):
        self.sid = sid
        # 1.9.12：组级并发限制要按组统计，会话上必须带上组 ID
        self.group_id = int(group_id or 0)
        self.username = username
        self.ip = ip
        self.transport = transport
        self.created = time.time()
        self.last = time.time()
        self.bytes_in = 0
        self.bytes_out = 0


class SFTPHandle(paramiko.SFTPHandle):
    def __init__(self, flags: int, fileobj, interface: "SFTPInterface", vpath: str,
                 mode: str, local_path: str = ""):
        super().__init__(flags)
        self.f = fileobj
        self.local_path = local_path
        self.readfile = fileobj if "r" in mode else None
        self.writefile = fileobj if ("w" in mode or "a" in mode or "+" in mode) else None
        self.interface = interface
        self.vpath = vpath
        self.bytes_read = 0
        self.bytes_written = 0
        self._write_pos = fileobj.tell() if self.writefile is not None else 0
        self.upload_denied = False
        self._closed = False
        # 1.9.9（审查意见 20）：上传预留令牌，写入的字节计入配额 pending
        self._reserve_token = ""
        self._reserve_root = ""
        if self.writefile is not None:
            try:
                self._reserve_root = str(interface._root() or "")
                if self._reserve_root:
                    self._reserve_token = storage.begin_upload(self._reserve_root)
            except Exception:  # noqa: BLE001
                log.debug("登记配额预留失败", exc_info=True)
        # 1.9.7：实时传输登记与按账号限速（0 表示不限速）
        ctx = interface.ctx if interface is not None else {}
        self.transfer_id = 0
        self._throttle = None
        direction = "upload" if self.writefile is not None else "download"
        limit = int(ctx.get("upload_kbps" if direction == "upload" else "download_kbps") or 0)
        try:
            self.transfer_id = transfers.start(
                username=str(ctx.get("username") or ""), ip=str(ctx.get("ip") or ""),
                protocol="SFTP", path=vpath, direction=direction, total=0, limit_kbps=limit)
            self._throttle = transfers.Throttle(limit)
        except Exception:  # noqa: BLE001
            log.debug("登记实时传输失败", exc_info=True)
        # 1.9.14（审查意见 #38）：上传开始时登记一条「未完成上传」，
        # 正常结束就删掉，异常中断会留下记录供管理台清理
        self.pending_id = 0
        if self.writefile is not None:
            self.pending_id = pending.begin(
                str(ctx.get("username") or ""), "SFTP", vpath, local_path)

    def read(self, offset: int, length: int) -> bytes | int:
        if self.readfile is None:
            return paramiko.SFTP_OP_UNSUPPORTED
        try:
            self.readfile.seek(offset)
            data = self.readfile.read(length)
            self.bytes_read += len(data)
            self.interface.server_obj.add_bytes(self.interface.ctx.get("sid", ""),
                                                downloaded=len(data))
            # 1.9.7：下载限速与实时进度
            if self._throttle is not None and data:
                self._throttle.wait(len(data))
                transfers.update(self.transfer_id, len(data))
            return data
        except OSError:
            return paramiko.SFTP_FAILURE

    def write(self, offset: int, data: bytes) -> int:
        if self.upload_denied:
            return paramiko.SFTP_FAILURE
        if self.writefile is None:
            return paramiko.SFTP_OP_UNSUPPORTED
        limit = self.interface.ctx.get("upload_limit_bytes") or 0
        if limit and offset + len(data) > limit:
            self.upload_denied = True
            _audit("deny", self.interface.ctx, self.vpath,
                   f"超过单文件上传上限 {limit // (1024 * 1024)} MB", ok=False)
            return paramiko.SFTP_FAILURE
        # 1.9.9（审查意见 20）：先按“已写入 + 本块”判配额，再真正落盘，
        # 这样两个并发上传不会各自看到旧用量、一起把配额写爆。
        if self._reserve_root:
            try:
                if self.interface._quota_exceeded(pending=len(data)):
                    self.upload_denied = True
                    _audit("deny", self.interface.ctx, self.vpath,
                           "账号组空间配额已满（写入时判定）", ok=False)
                    return paramiko.SFTP_FAILURE
            except Exception:  # noqa: BLE001
                log.debug("写入时配额判定失败", exc_info=True)
        try:
            started = time.perf_counter()
            if offset != self._write_pos:
                self.writefile.seek(offset)
            self.writefile.write(data)
            # 不再对每个 SFTP 数据块强制 flush：交给文件对象/系统缓存批量落盘，
            # 避免慢盘、杀软实时扫描时单次写阻塞超过客户端的 10 秒写超时。
            self._write_pos = offset + len(data)
            self.bytes_written += len(data)
            if self._reserve_token:
                storage.add_upload(self._reserve_token, len(data))
            self.interface.server_obj.add_bytes(self.interface.ctx.get("sid", ""),
                                                uploaded=len(data))
            # 1.9.7：上传限速与实时进度
            if self._throttle is not None:
                self._throttle.wait(len(data))
                transfers.update(self.transfer_id, len(data))
            self.interface.touch()
            elapsed = time.perf_counter() - started
            if elapsed >= 2:
                log.warning("慢写入 path=%s offset=%s bytes=%s 耗时=%.2fs",
                            self.vpath, offset, len(data), elapsed)
            return paramiko.SFTP_OK
        except OSError as exc:
            log.warning("写入失败 path=%s offset=%s bytes=%s err=%s",
                        self.vpath, offset, len(data), exc)
            return paramiko.SFTP_FAILURE

    def stat(self) -> paramiko.SFTPAttributes | int:
        try:
            st = os.stat(self.interface._resolve(self.vpath)[1])
            return paramiko.SFTPAttributes.from_stat(st)
        except OSError:
            return paramiko.SFTP_NO_SUCH_FILE

    def chattr(self, attr: paramiko.SFTPAttributes) -> int:
        return self.interface.chattr(self.vpath, attr)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        started = time.perf_counter()
        try:
            if self.f:
                self.f.close()
        except Exception as exc:
            log.warning("关闭文件失败 path=%s err=%s", self.vpath, exc)
        elapsed = time.perf_counter() - started
        if elapsed >= 2:
            log.warning("慢关闭 path=%s bytes=%s 耗时=%.2fs",
                        self.vpath, self.bytes_written, elapsed)
        self.interface.touch()
        if self.transfer_id:
            transfers.finish(self.transfer_id, "failed" if self.upload_denied else "done")
        if getattr(self, "pending_id", 0):
            pending.finish(self.pending_id, ok=not self.upload_denied,
                           bytes_done=self.bytes_written)
            self.pending_id = 0
        if self.writefile is not None or self.bytes_written:
            _audit("upload", self.interface.ctx, self.vpath,
                   f"写入 {self.bytes_written} 字节", ok=not self.upload_denied)
            # 1.9.4：写完立刻让用量缓存失效，下一个 open 的配额检查能看到真实占用
            try:
                root = str(self.interface.ctx.get("root") or "")
                if root:
                    storage.invalidate(root)
            except Exception:
                log.debug("刷新用量缓存失败", exc_info=True)
            # 1.9.9：先让真实用量生效，再释放预留，避免“刚释放就被别处当成余量”
            if self._reserve_token:
                try:
                    storage.end_upload(self._reserve_token)
                except Exception:  # noqa: BLE001
                    log.debug("释放配额预留失败", exc_info=True)
                self._reserve_token = ""
            if not self.upload_denied:
                try:
                    from . import protection
                    protection.scan_upload_async(self.local_path, self.vpath, self.interface.ctx)
                except Exception:
                    log.debug("sftp_server.py:231 except Exception:", exc_info=True)
        elif self.bytes_read:
            _audit("download", self.interface.ctx, self.vpath,
                   f"读取 {self.bytes_read} 字节")
        # 1.9.12（审查意见 #29）：单文件结束按账号累计上下行流量，日粒度落库
        if self.bytes_written or self.bytes_read:
            try:
                limits.add(str(self.interface.ctx.get("username") or ""),
                           uploaded=self.bytes_written, downloaded=self.bytes_read)
            except Exception:  # noqa: BLE001 - 统计失败不影响传输结果
                log.debug("累计流量失败", exc_info=True)


class SFTPInterface(paramiko.SFTPServerInterface):
    """每个 SFTP 会话一个实例；把虚拟路径映射到组根目录并按权限位放行。"""

    _bulk_lock = threading.Lock()
    _bulk_ops: dict[str, list[float]] = {}
    _bulk_alerted: dict[str, float] = {}

    def __init__(self, server, *args, **kwargs):
        super().__init__(server, *args, **kwargs)
        self.server_obj = server  # SSHServer
        self.ctx: dict[str, Any] = server.session_ctx

    # -------------------------------------------------- 基础
    @property
    def perms(self) -> int:
        return int(self.ctx.get("perms", 0))

    def touch(self) -> None:
        self.server_obj.touch()

    def _root(self) -> str:
        return self.ctx.get("root", "")

    def _resolve(self, path: str, need_write: bool = False) -> tuple[str, str]:
        """返回 (虚拟路径, 本地绝对路径)；越界或非法抛 PermissionError。

        1.9.15（审查意见 #33）：先按账号的「额外授权目录」分派——
        `/` 落到账号组根目录，`/<挂载名>/...` 落到对应挂载目录。
        """
        if contains_traversal(path):
            raise PermissionError("路径包含越界字符")
        vpath = normalize_virtual_path(path)
        primary = self._root()
        if not primary or not os.path.isdir(primary):
            raise PermissionError("账号组根目录不可用")
        mount, rest = mounts.split(vpath, self._mounts())
        if mount is not None:
            if not mount["available"]:
                raise PermissionError("挂载目录不存在或不可访问：%s" % mount["path"])
            root = mount["path"]
        else:
            root, rest = primary, vpath
        target = os.path.join(root, rest.lstrip("/")) if rest.strip("/") else root
        if not _inside(target, root):
            raise PermissionError("路径越出允许目录")
        return vpath, target

    def _mounts(self) -> list[dict]:
        return self.ctx.get("mounts") or []

    def _is_mount_point(self, vpath: str) -> bool:
        mount, rest = mounts.split(vpath, self._mounts())
        return mount is not None and not rest.strip("/")

    def _target_root(self, real: str) -> str:
        """真实路径所属的根（主目录或某个挂载目录），用于磁盘与用量判断。"""
        candidates = []
        primary = self._root()
        if _inside(real, primary):
            candidates.append(primary)
        for mount in self._mounts():
            if _inside(real, mount["path"]):
                candidates.append(mount["path"])
        if not candidates:
            return primary
        return max(candidates, key=len)

    def _deny(self, vpath: str, detail: str, need: str = "") -> int:
        _audit("deny", self.ctx, vpath, detail, ok=False)
        log.warning("拒绝访问 user=%s ip=%s path=%s need=%s",
                    self.ctx.get("username"), self.ctx.get("ip"), vpath, need)
        return paramiko.SFTP_PERMISSION_DENIED

    def _check(self, bit: int, vpath: str, need: str) -> bool:
        if has_perm(self.perms, bit):
            return True
        return False

    def _quota_exceeded(self, pending: int = 0) -> bool:
        """1.9.8：改用三态配额判定，扫描未完成时不再直接把“没超”当结论。"""
        quota_mb = int(self.ctx.get("quota_mb") or 0)
        if quota_mb <= 0:
            return False
        info = storage.check_quota(self._root(), quota_mb, pending_bytes=pending)
        if info["state"] == "counting":
            log.info("配额统计未完成（SFTP user=%s root=%s 已知=%s 字节），先用保守判定",
                     self.ctx.get("username"), self._root(), info["used"])
        return bool(info["over"])

    def _note_destructive(self, action: str, vpath: str) -> None:
        """同一账号短时间内大量删除/改名/覆盖时，写一条批量告警，便于对接监控。"""
        username = str(self.ctx.get("username") or "")
        if not username:
            return
        try:
            threshold = max(1, db.get_int_setting("bulk_op_threshold", 50))
            window = max(60, db.get_int_setting("bulk_op_window_sec", 600))
        except Exception:
            threshold, window = 50, 600
        now = time.time()
        alert = False
        count = 0
        with SFTPInterface._bulk_lock:
            stamps = [t for t in SFTPInterface._bulk_ops.get(username, []) if now - t < window]
            stamps.append(now)
            SFTPInterface._bulk_ops[username] = stamps
            count = len(stamps)
            last = SFTPInterface._bulk_alerted.get(username, 0)
            if count >= threshold and now - last >= window:
                SFTPInterface._bulk_alerted[username] = now
                alert = True
        if alert:
            detail = f"{window} 秒内{action}达到 {count} 次，阈值 {threshold}"
            _audit("bulk_alert", self.ctx, vpath, detail, ok=False)
            log.warning("批量破坏性操作告警 user=%s ip=%s action=%s count=%s",
                        username, self.ctx.get("ip"), action, count)

    # -------------------------------------------------- 目录/属性
    def canonicalize(self, path: str) -> str:
        try:
            return normalize_virtual_path(path)
        except ValueError:
            return "/"

    def list_folder(self, path: str) -> list[paramiko.SFTPAttributes] | int:
        try:
            vpath, real = self._resolve(path)
        except PermissionError as exc:
            return self._deny(path, str(exc), "读")
        if not self._check(PERM_READ, vpath, "读"):
            return self._deny(vpath, "无读取权限", "读")
        if not os.path.isdir(real):
            return paramiko.SFTP_NO_SUCH_FILE
        out: list[paramiko.SFTPAttributes] = []
        try:
            with os.scandir(real) as entries:
                for entry in entries:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        attr = paramiko.SFTPAttributes.from_stat(st)
                        attr.filename = entry.name
                        out.append(attr)
                    except OSError:
                        log.debug("sftp_server.py:387 except OSError:", exc_info=True)
                        continue
        except PermissionError:
            return self._deny(vpath, "操作系统拒绝读取该目录", "读")
        except OSError:
            return paramiko.SFTP_FAILURE
        # 1.9.15（#33）：根目录里补上挂载点，客户端看到的是统一的一棵树
        present = {attr.filename for attr in out if getattr(attr, "filename", "")}
        for mount in mounts.children(vpath, self._mounts()):
            if mount["name"] in present:
                continue
            attr = paramiko.SFTPAttributes()
            attr.filename = mount["name"]
            try:
                st = os.stat(mount["path"])
                attr.from_stat(st)
            except OSError:
                attr.st_mode = 0o040755
            attr.filename = mount["name"]
            out.append(attr)
        self.touch()
        return out

    def stat(self, path: str) -> paramiko.SFTPAttributes | int:
        return self._stat_impl(path, follow=True)

    def lstat(self, path: str) -> paramiko.SFTPAttributes | int:
        return self._stat_impl(path, follow=False)

    def _stat_impl(self, path: str, follow: bool) -> paramiko.SFTPAttributes | int:
        try:
            vpath, real = self._resolve(path)
        except PermissionError as exc:
            return self._deny(path, str(exc), "读")
        if not self._check(PERM_READ, vpath, "读"):
            return self._deny(vpath, "无读取权限", "读")
        try:
            st = os.stat(real, follow_symlinks=follow)
            self.touch()
            return paramiko.SFTPAttributes.from_stat(st)
        except FileNotFoundError:
            return paramiko.SFTP_NO_SUCH_FILE
        except OSError:
            return paramiko.SFTP_FAILURE

    def chattr(self, path: str, attr: paramiko.SFTPAttributes) -> int:
        try:
            vpath, real = self._resolve(path)
        except PermissionError as exc:
            return self._deny(path, str(exc), "写")
        if not has_perm(self.perms, PERM_WRITE):
            return self._deny(vpath, "无写入权限，禁止修改属性", "写")
        if not os.path.exists(real):
            return paramiko.SFTP_NO_SUCH_FILE
        try:
            # 仅接受时间戳；POSIX 权限位在 Windows 上忽略，避免越权改 ACL
            atime = getattr(attr, "st_atime", None)
            mtime = getattr(attr, "st_mtime", None)
            if atime is not None or mtime is not None:
                st = os.stat(real)
                os.utime(real, (atime if atime is not None else st.st_atime,
                                mtime if mtime is not None else st.st_mtime))
            self.touch()
            return paramiko.SFTP_OK
        except OSError:
            return paramiko.SFTP_FAILURE

    # -------------------------------------------------- 文件
    def open(self, path: str, flags: int, attr: paramiko.SFTPAttributes) -> SFTPHandle | int:
        started = time.perf_counter()
        try:
            vpath, real = self._resolve(path, need_write=True)
        except PermissionError as exc:
            return self._deny(path, str(exc))
        write_intent = bool(flags & (os.O_WRONLY | os.O_RDWR | os.O_APPEND |
                                     os.O_CREAT | os.O_TRUNC | os.O_EXCL))
        read_intent = bool(flags & os.O_RDWR) or not write_intent

        if write_intent and not has_perm(self.perms, PERM_WRITE):
            return self._deny(vpath, "无写入权限，上传/修改被拒绝", "写")
        if read_intent and not has_perm(self.perms, PERM_READ):
            return self._deny(vpath, "无读取权限，下载被拒绝", "读")
        if write_intent and migrate.is_busy(int(self.ctx.get("group_id") or 0)):
            # 1.9.16（#40）：账号组存储目录正在迁移，先拒绝写入，避免边搬边写丢文件
            return self._deny(vpath, "账号组存储目录正在迁移，请稍后重试", "写")
        if write_intent:
            # 1.9.16（#37）：按账号组限制上传扩展名（白名单 / 黑名单）
            allowed_ext, why_ext = exts.check_in_ctx(self.ctx, real)
            if not allowed_ext:
                return self._deny(vpath, why_ext, "写")
        if write_intent and self._quota_exceeded():
            return self._deny(vpath, "账号组空间配额已满", "写")
        if write_intent:
            # 1.9.6：磁盘真的满了再写会把文件写坏、数据库也写不进去，直接拒绝
            allowed, why = diskguard.check_write(self._target_root(real))
            if not allowed:
                return self._deny(vpath, why, "写")

        exists = os.path.exists(real)
        if os.path.isdir(real):
            return paramiko.SFTP_FAILURE
        if write_intent and exists and int(self.ctx.get("deny_overwrite") or 0):
            self._note_destructive("覆盖", vpath)
            return self._deny(vpath, "账号策略禁止覆盖已有文件", "写")
        resume = bool(write_intent and exists and (
            (flags & os.O_APPEND) or ((flags & os.O_RDWR) and not (flags & os.O_TRUNC))))
        if write_intent and exists and resume and pending.has_unfinished(real):
            # 1.9.16（#39）：断线续传（APPE / 偏移写入）不复制半截文件做版本，
            # 否则一个 10 GB 的半成品会被整份复制一次，续传反而变成磁盘与 IO 灾难。
            log.info("续传跳过版本快照 path=%s user=%s", vpath, self.ctx.get("username"))
        elif write_intent and exists:
            from . import protection
            try:
                protection.version_snapshot(real, vpath, self.ctx)
            except protection.VersionBackupError as exc:
                # 1.9.4 严格模式：备份失败就拒绝覆盖
                return self._deny(vpath, str(exc), "写")
        if attr and getattr(attr, "st_mode", None) and (attr.st_mode & 0o170000) == 0o120000:
            return paramiko.SFTP_FAILURE

        mode = "rb"
        if flags & os.O_RDWR:
            mode = "r+b" if exists else "w+b"
        elif write_intent:
            if flags & os.O_APPEND:
                mode = "ab"
            elif exists and not (flags & os.O_TRUNC) and not (flags & os.O_EXCL):
                mode = "r+b"
            else:
                mode = "wb"
        try:
            f = open(real, mode, buffering=1024 * 1024 if write_intent else -1)
        except FileNotFoundError:
            return paramiko.SFTP_NO_SUCH_FILE
        except PermissionError:
            return self._deny(vpath, "操作系统拒绝访问该文件", "写" if write_intent else "读")
        except OSError:
            return paramiko.SFTP_FAILURE

        handle = SFTPHandle(flags, f, self, vpath, mode, real)
        if write_intent and exists:
            self._note_destructive("覆盖", vpath)
        if write_intent:
            self.touch()
        elapsed = time.perf_counter() - started
        if elapsed >= 2:
            log.warning("慢打开 path=%s 耗时=%.2fs", vpath, elapsed)
        return handle

    def remove(self, path: str) -> int:
        try:
            vpath, real = self._resolve(path)
        except PermissionError as exc:
            return self._deny(path, str(exc), "删")
        if not has_perm(self.perms, PERM_DELETE):
            return self._deny(vpath, "无删除权限", "删")
        if self._is_mount_point(vpath):
            return self._deny(vpath, "这是额外授权目录的挂载点，请在管理台解除挂载", "删")
        if int(self.ctx.get("deny_delete") or 0):
            self._note_destructive("删除", vpath)
            return self._deny(vpath, "账号策略禁止删除文件", "删")
        if os.path.isdir(real) and not os.path.islink(real):
            return paramiko.SFTP_FAILURE
        try:
            moved = False
            try:
                from . import protection
                moved = protection.recycle_file(real, vpath, self.ctx, "删除")
            except Exception:
                moved = False
            if not moved:
                os.remove(real)
            _audit("delete", self.ctx, vpath, "删除文件（已移入回收站）" if moved else "删除文件")
            self._note_destructive("删除", vpath)
            # 1.9.4：删除会释放空间，立即让用量缓存失效
            storage.invalidate(self._root())
            return paramiko.SFTP_OK
        except FileNotFoundError:
            return paramiko.SFTP_NO_SUCH_FILE
        except OSError:
            return paramiko.SFTP_FAILURE

    def rename(self, oldpath: str, newpath: str) -> int:
        return self._rename(oldpath, newpath, overwrite=True)

    def posix_rename(self, oldpath: str, newpath: str) -> int:
        return self._rename(oldpath, newpath, overwrite=True)

    def _rename(self, oldpath: str, newpath: str, overwrite: bool) -> int:
        try:
            vold, rold = self._resolve(oldpath)
            vnew, rnew = self._resolve(newpath)
        except PermissionError as exc:
            return self._deny(oldpath, str(exc), "写+删")
        if not (has_perm(self.perms, PERM_WRITE) and has_perm(self.perms, PERM_DELETE)):
            return self._deny(vold, "重命名需要同时具备写、删权限", "写+删")
        if self._is_mount_point(vold) or self._is_mount_point(vnew):
            return self._deny(vold, "额外授权目录的挂载点不能重命名，请在管理台调整", "写+删")
        if int(self.ctx.get("deny_delete") or 0):
            self._note_destructive("重命名", vold)
            return self._deny(vold, "账号策略禁止删除/重命名（重命名会移除原文件）", "删")
        if int(self.ctx.get("deny_rename") or 0):
            self._note_destructive("重命名", vold)
            return self._deny(vold, "账号策略禁止重命名", "写+删")
        if overwrite and int(self.ctx.get("deny_overwrite") or 0) and os.path.exists(rnew):
            self._note_destructive("覆盖", vnew)
            return self._deny(vnew, "账号策略禁止覆盖已有文件", "写")
        if not os.path.exists(rold):
            return paramiko.SFTP_NO_SUCH_FILE
        try:
            if overwrite:
                if os.path.isfile(rnew):
                    from . import protection
                    try:
                        protection.version_snapshot(rnew, vnew, self.ctx)
                    except protection.VersionBackupError as exc:
                        return self._deny(vnew, str(exc), "写")
                os.replace(rold, rnew)
            else:
                if os.path.exists(rnew):
                    return paramiko.SFTP_FAILURE
                os.rename(rold, rnew)
            _audit("rename", self.ctx, vold, f"重命名为 {vnew}")
            self._note_destructive("重命名", vold)
            return paramiko.SFTP_OK
        except OSError:
            return paramiko.SFTP_FAILURE

    def mkdir(self, path: str, attr: paramiko.SFTPAttributes) -> int:
        try:
            vpath, real = self._resolve(path, need_write=True)
        except PermissionError as exc:
            return self._deny(path, str(exc), "写")
        if not has_perm(self.perms, PERM_WRITE):
            return self._deny(vpath, "无写入权限，禁止新建目录", "写")
        try:
            os.mkdir(real)
            _audit("mkdir", self.ctx, vpath, "新建目录")
            return paramiko.SFTP_OK
        except FileExistsError:
            return paramiko.SFTP_FAILURE
        except OSError:
            return paramiko.SFTP_FAILURE

    def rmdir(self, path: str) -> int:
        try:
            vpath, real = self._resolve(path)
        except PermissionError as exc:
            return self._deny(path, str(exc), "删")
        if not has_perm(self.perms, PERM_DELETE):
            return self._deny(vpath, "无删除权限，禁止删除目录", "删")
        if int(self.ctx.get("deny_delete") or 0):
            self._note_destructive("删除目录", vpath)
            return self._deny(vpath, "账号策略禁止删除目录", "删")
        try:
            os.rmdir(real)
            _audit("rmdir", self.ctx, vpath, "删除目录")
            self._note_destructive("删除目录", vpath)
            storage.invalidate(self._root())
            return paramiko.SFTP_OK
        except OSError:
            return paramiko.SFTP_FAILURE

    def symlink(self, target_path: str, path: str) -> int:
        # 禁止创建符号链接，防止越过组根目录
        return self._deny(path, "禁止创建符号链接", "安全策略")

    def readlink(self, path: str) -> str | int:
        try:
            vpath, real = self._resolve(path)
        except PermissionError as exc:
            return self._deny(path, str(exc), "读")
        if not has_perm(self.perms, PERM_READ):
            return self._deny(vpath, "无读取权限", "读")
        try:
            return os.readlink(real).replace("\\", "/")
        except OSError:
            return paramiko.SFTP_NO_SUCH_FILE

    # -------------------------------------------------- 生命周期
    def session_started(self):
        _audit("session_start", self.ctx, "/", "SFTP 会话建立")
        log.info("SFTP 会话开始 user=%s ip=%s", self.ctx.get("username"), self.ctx.get("ip"))

    def session_ended(self):
        _audit("session_end", self.ctx, "/", "SFTP 会话结束")
        log.info("SFTP 会话结束 user=%s ip=%s", self.ctx.get("username"), self.ctx.get("ip"))
        sid = self.ctx.get("sid")
        if sid:
            self.server_obj.app.remove_session(sid)


# ------------------------------------------------------ SSH 服务接口

class SSHServer(paramiko.ServerInterface):
    def __init__(self, app: "SFTPServerApp", transport: paramiko.Transport, ip: str,
                 max_channels: int = 4):
        self.app = app
        self.transport = transport
        self.ip = ip
        self.session_ctx: dict[str, Any] | None = None
        self.auth_failures = 0
        self.transport = transport
        self._touched = time.time()
        self.max_channels = max(1, int(max_channels or 4))
        self.channel_count = 0
        self.admission_released = False

    def touch(self) -> None:
        self._touched = time.time()
        sid = (self.session_ctx or {}).get("sid")
        if sid:
            self.app.touch_session(sid)

    def add_bytes(self, sid: str, uploaded: int = 0, downloaded: int = 0) -> None:
        if sid:
            self.app.add_session_bytes(sid, uploaded, downloaded)

    def get_banner(self):
        return ("", "en-US")

    def get_allowed_auths(self, username: str) -> str:
        methods = []
        if db.get_setting("allow_password_auth", "1") == "1":
            methods.append("password")
        methods.append("publickey")
        return ",".join(methods)

    def check_auth_password(self, username: str, password: str) -> int:
        app = self.app
        ip = self.ip
        banned, remain = app.guard.is_banned(ip)
        if banned:
            self._fail(username, f"IP 已封禁，剩余 {remain} 秒")
            return paramiko.AUTH_FAILED

        locked, remain = app.guard.account_locked(username, ip)
        if locked:
            self._fail(username, f"账号已锁定，剩余 {remain} 秒")
            return paramiko.AUTH_FAILED

        user = db.get_user_by_name(username)
        if not user:
            app.guard.record_failure(ip, username)
            self._fail(username, "账号不存在")
            return paramiko.AUTH_FAILED
        if int(user.get("pubkey_only") or 0):
            self._fail(username, "该账号仅允许公钥登录")
            return paramiko.AUTH_FAILED
        if not int(user.get("enabled") or 0):
            app.guard.record_failure(ip, username)
            self._fail(username, "账号已停用")
            return paramiko.AUTH_FAILED
        if not int(user.get("allow_sftp") if user.get("allow_sftp") is not None else 1):
            self._fail(username, "该账号未开启 SFTP 访问")
            return paramiko.AUTH_FAILED
        if not ip_allowed(user.get("ip_allowlist") or "", ip):
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   f"来源 IP 不在白名单（{user.get('ip_allowlist')}）", ok=False)
            return paramiko.AUTH_FAILED
        if not verify_password(password, user.get("password_hash") or ""):
            app.guard.record_failure(ip, username)
            self._fail(username, "密码错误")
            return paramiko.AUTH_FAILED
        # 1.9.7：到期账号不再允许登录，与维护任务的自动禁用互为兜底。
        # 密码校验之后才判断，避免不知道密码的人也能探出账号是否到期。
        if accounts.is_expired(user):
            self._fail(username, accounts.expired_reason(user))
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   accounts.expired_reason(user), ok=False)
            return paramiko.AUTH_FAILED

        group = db.get_group(int(user["group_id"])) if user.get("group_id") else None
        if not group:
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "账号未绑定账号组", ok=False)
            return paramiko.AUTH_FAILED
        root = str(group.get("root_dir") or "")
        if not root or not os.path.isdir(root):
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "账号组根目录不存在或不可访问", ok=False)
            return paramiko.AUTH_FAILED

        # 1.9.12（审查意见 #31）：三级并发判定，账号 → 账号组 → 全站，跨 SFTP/FTP 合计
        allowed, why = app.check_admission(username, int(group.get("id") or 0),
                                          user, group)
        if not allowed:
            _audit("login_denied", {"username": username, "ip": ip}, "/", why, ok=False)
            return paramiko.AUTH_FAILED

        self._start_user_session(user, group, "密码")
        return paramiko.AUTH_SUCCESSFUL

    def _start_user_session(self, user: dict, group: dict, method: str) -> None:
        username = str(user.get("username") or "")
        ip = self.ip
        perms = effective_perms(user)
        sid = os.urandom(8).hex()
        self.session_ctx = {
            "username": username,
            "ip": ip,
            "sid": sid,
            "root": str(group.get("root_dir") or ""),
            "perms": perms,
            "quota_mb": int(group.get("quota_mb") or 0),
            "upload_limit_bytes": self.app.upload_limit_bytes,
            "group": group.get("name", ""),
            # 1.9.4：版本快照目录按账号组隔离，需要稳定组 ID
            "group_id": int(group.get("id") or 0),
            "session_id": sid,
            "deny_delete": int(user.get("deny_delete") or 0),
            "deny_rename": int(user.get("deny_rename") or 0),
            "deny_overwrite": int(user.get("deny_overwrite") or 0),
            # 1.9.7：按账号配置的上传/下载限速（KB/s，0 不限）
            "upload_kbps": int(user.get("upload_kbps") or 0),
            "download_kbps": int(user.get("download_kbps") or 0),
            # 1.9.15（审查意见 #33）：账号的额外授权目录，挂在 /<挂载名>
            "mounts": mounts.as_mounts(mounts.list_for_user(int(user.get("id") or 0))),
            # 1.9.16（#37）：账号组的上传扩展名白 / 黑名单（空串=不限）
            "ext_allow": str(group.get("upload_allow_exts") or ""),
            "ext_deny": str(group.get("upload_deny_exts") or ""),
        }
        self.app.guard.record_success(ip, username)
        db.touch_login(username)
        self.app.add_session(_Session(sid, username, ip, self.transport,
                                      int(self.session_ctx.get("group_id") or 0)))
        _audit("login", self.session_ctx, "/",
               f"登录成功（{method}），权限：{perm_text(perms)}", ok=True)
        log.info("登录成功 user=%s ip=%s method=%s perms=%s", username, ip, method, perms)
        self._release_admission()

    def _release_admission(self) -> None:
        if self.admission_released:
            return
        self.admission_released = True
        guard = getattr(self.app, "admission", None)
        if guard is not None:
            guard.release(self.ip)

    def _fail(self, username: str, reason: str) -> None:
        self.auth_failures += 1
        _audit("login_denied", {"username": username, "ip": self.ip}, "/", reason, ok=False)
        # 封禁/锁定后同一连接可能持续重试；只在前 3 次和每 10 次打 warning，避免日志洪泛
        if self.auth_failures <= 3 or self.auth_failures % 10 == 0:
            log.warning("认证失败 user=%s ip=%s reason=%s count=%s",
                        username, self.ip, reason, self.auth_failures)
        if self.auth_failures >= self.app.max_auth_tries:
            self._release_admission()
            try:
                threading.Timer(0.3, self.transport.close).start()
            except Exception:
                log.debug("sftp_server.py:840 except Exception:", exc_info=True)

    def check_auth_publickey(self, username: str, key) -> int:
        app = self.app
        ip = self.ip
        banned, remain = app.guard.is_banned(ip)
        if banned:
            self._fail(username, f"IP 已封禁，剩余 {remain} 秒")
            return paramiko.AUTH_FAILED
        locked, remain = app.guard.account_locked(username, ip)
        if locked:
            self._fail(username, f"账号已锁定，剩余 {remain} 秒")
            return paramiko.AUTH_FAILED
        user = db.get_user_by_name(username)
        if not user or not int(user.get("enabled") or 0):
            self._fail(username, "账号不存在或已停用")
            return paramiko.AUTH_FAILED
        if not int(user.get("allow_sftp") if user.get("allow_sftp") is not None else 1):
            self._fail(username, "该账号未开启 SFTP 访问")
            return paramiko.AUTH_FAILED
        if not ip_allowed(user.get("ip_allowlist") or "", ip):
            self._fail(username, f"来源 IP 不在白名单（{user.get('ip_allowlist')}）")
            return paramiko.AUTH_FAILED
        matched = None
        for item in db.list_user_public_keys(int(user["id"])):
            if item.get("key_type") == key.get_name() and hmac.compare_digest(
                    str(item.get("key_data") or ""), key.get_base64()):
                matched = item
                break
        if not matched:
            self._fail(username, "公钥未授权")
            return paramiko.AUTH_FAILED
        group = db.get_group(int(user["group_id"])) if user.get("group_id") else None
        if not group:
            self._fail(username, "账号未绑定账号组")
            return paramiko.AUTH_FAILED
        root = str(group.get("root_dir") or "")
        if not root or not os.path.isdir(root):
            self._fail(username, "账号组根目录不存在或不可访问")
            return paramiko.AUTH_FAILED
        # 1.9.12（审查意见 #31）：三级并发判定，账号 → 账号组 → 全站，跨 SFTP/FTP 合计
        allowed, why = app.check_admission(username, int(group.get("id") or 0),
                                          user, group)
        if not allowed:
            _audit("login_denied", {"username": username, "ip": ip}, "/", why, ok=False)
            return paramiko.AUTH_FAILED
        db.touch_public_key(int(matched["id"]))
        self._start_user_session(user, group, "公钥")
        return paramiko.AUTH_SUCCESSFUL

    def check_channel_request(self, kind: str, chanid: int) -> int:
        if kind != "session":
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        if self.channel_count >= self.max_channels:
            log.warning("单连接通道数超限 ip=%s count=%s", self.ip, self.channel_count)
            return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED
        self.channel_count += 1
        return paramiko.OPEN_SUCCEEDED

    def check_channel_subsystem_request(self, channel, name: str) -> bool:
        if name != "sftp":
            return False
        if not self.session_ctx:
            return False
        self.transport.set_subsystem_handler("sftp", paramiko.SFTPServer, SFTPInterface)
        return paramiko.ServerInterface.check_channel_subsystem_request(self, channel, name)

    def check_channel_exec_request(self, channel, command) -> bool:
        return False

    def check_channel_shell_request(self, channel) -> bool:
        return False

    def check_channel_pty_request(self, channel, term, width, height, pixelwidth,
                                  pixelheight, modes) -> bool:
        return False

    def check_port_forward_request(self, address: str, port: int) -> bool:
        return False

    def check_channel_direct_tcpip_request(self, chanid: int, origin, destination) -> int:
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED


# ------------------------------------------------------ TCP 服务

class _TCPHandler(socketserver.BaseRequestHandler):
    def handle(self):
        app: "SFTPServerApp" = self.server.app
        ip = self.client_address[0]
        transport = None
        ssh = None
        admitted = False
        try:
            # 地域过滤与封禁检查都必须在 SSH 握手之前，否则境外扫描仍会消耗线程与 scrypt。
            net_cfg = policy.net()
            if net_cfg["geo_mode"] != "off":
                allowed, reason = geo.get_filter().allowed(ip, net_cfg["geo_mode"])
                if not allowed:
                    netlog.note("geo_block", ip, net_cfg["geo_log_policy"],
                                f"来源地域限制：{reason}（SFTP {self.server.server_address[1]}）")
                    return
            if app.guard.is_banned(ip)[0]:
                return
            ok, reason = app.admission.acquire(ip)
            if not ok:
                log.debug("准入拒绝 ip=%s reason=%s active=%s", ip, reason,
                          app.admission.snapshot())
                return
            admitted = True
            self.request.settimeout(20)
            try:
                self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                log.debug("sftp_server.py:954 except OSError:", exc_info=True)
            transport = paramiko.Transport(self.request)
            transport.local_version = "SSH-2.0-OpenSSH_9.6"
            transport.add_server_key(app.host_key)
            transport.banner_timeout = 5
            transport.auth_timeout = app.auth_timeout
            try:
                transport.set_keepalive(30)
            except Exception:
                log.debug("sftp_server.py:963 except Exception:", exc_info=True)
            ssh = SSHServer(app, transport, ip, max_channels=app.max_channels_per_conn)
            transport.start_server(server=ssh)
            self.request.settimeout(None)
            channel = transport.accept(5)
            if channel is None:
                return
            app.touch_session((ssh.session_ctx or {}).get("sid", ""))
            while transport.is_active():
                time.sleep(0.5)
        except (paramiko.SSHException, OSError, ValueError) as exc:
            log.debug("连接结束 ip=%s err=%s", ip, exc)
        except Exception:
            log.exception("连接处理异常 ip=%s", ip)
        finally:
            if admitted and not (ssh is not None and ssh.admission_released):
                app.admission.release(ip)
            sid = (ssh.session_ctx or {}).get("sid") if ssh else None
            if sid:
                app.remove_session(sid, reason="连接断开")
            try:
                if transport is not None:
                    transport.close()
            except Exception:
                log.debug("sftp_server.py:987 except Exception:", exc_info=True)


class _ThreadingTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass, max_workers: int = 128,
                 bind_and_activate: bool = True):
        self._worker_sem = threading.BoundedSemaphore(max(1, int(max_workers or 128)))
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    def process_request(self, request, client_address):
        if not self._worker_sem.acquire(blocking=False):
            try:
                request.close()
            except OSError:
                log.debug("sftp_server.py:1004 except OSError:", exc_info=True)
            log.warning("TCP 线程已达上限，拒绝连接 ip=%s", client_address[0])
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._worker_sem.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._worker_sem.release()


# ------------------------------------------------------ 服务应用

class SFTPServerApp:
    def __init__(self, guard):
        self.guard = guard
        self.admission = AdmissionGuard(
            lambda: db.get_int_setting("max_preauth_per_ip", 8),
            lambda: db.get_int_setting("max_preauth_global", 64),
            lambda: db.get_int_setting("max_new_conn_per_min", 60),
        )
        self.host_key = None
        self._server: _ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.sessions: dict[str, _Session] = {}
        self.error = ""
        self.started_at: float = 0
        self._watchdog: threading.Thread | None = None
        self.bind_host = "0.0.0.0"
        self.bind_port = 2222
        self.max_auth_tries = 3
        self.default_max_sessions = 3
        self.max_sessions_global = 0
        self.upload_limit_bytes = 10 * 1024 * 1024 * 1024
        self.idle_timeout = 900
        self.max_channels_per_conn = 4
        self.auth_timeout = 10
        self.max_server_threads = 128

    # 配置
    def refresh_config(self) -> None:
        from .database import get_int_setting, get_setting
        self.bind_host = get_setting("sftp_host", "0.0.0.0")
        self.bind_port = get_int_setting("sftp_port", 2222)
        self.max_auth_tries = max(1, get_int_setting("max_auth_tries", 3))
        self.default_max_sessions = get_int_setting("max_sessions_per_user", 3)
        self.max_sessions_global = max(0, get_int_setting("max_sessions_global", 0))
        self.upload_limit_bytes = max(0, get_int_setting("upload_limit_mb", 10240)) * 1024 * 1024
        self.idle_timeout = max(0, get_int_setting("idle_timeout", 900))
        self.max_channels_per_conn = max(1, get_int_setting("max_channels_per_conn", 4))
        self.auth_timeout = max(3, get_int_setting("auth_timeout_sec", 10))
        self.max_server_threads = max(16, get_int_setting("max_server_threads", 128))

    def load_host_key(self) -> None:
        HOST_KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
        if HOST_KEY_PATH.exists():
            try:
                self.host_key = paramiko.RSAKey(filename=str(HOST_KEY_PATH))
                return
            except Exception:
                log.exception("主机密钥读取失败，重新生成")
        key = paramiko.RSAKey.generate(3072)
        key.write_private_key_file(str(HOST_KEY_PATH))
        self.host_key = key
        try:
            os.chmod(HOST_KEY_PATH, 0o600)
        except Exception:
            log.debug("sftp_server.py:1077 except Exception:", exc_info=True)
        log.info("已生成新的 3072 位 RSA 主机密钥")

    def fingerprint(self) -> str:
        if not self.host_key:
            return "-"
        try:
            import base64
            import hashlib
            raw = self.host_key.asbytes()
            digest = hashlib.sha256(raw).digest()
            return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")
        except Exception:
            return "-"

    # 生命周期
    def start(self) -> tuple[bool, str]:
        with self._lock:
            if self._server:
                return True, "服务已在运行"
            self.refresh_config()
            self.load_host_key()
            try:
                server = _ThreadingTCPServer((self.bind_host, self.bind_port), _TCPHandler,
                                             max_workers=self.max_server_threads)
            except OSError as exc:
                self.error = f"端口监听失败：{exc}"
                log.error(self.error)
                return False, self.error
            server.app = self
            self._server = server
            self._thread = threading.Thread(target=server.serve_forever, name="sftp-accept", daemon=True)
            self._thread.start()
            self.started_at = time.time()
            self.error = ""
            if not self._watchdog:
                self._watchdog = threading.Thread(target=self._idle_watchdog, name="sftp-watchdog",
                                                  daemon=True)
                self._watchdog.start()
            log.info("SFTP 已启动 %s:%s", self.bind_host, self.bind_port)
            db.audit("server_start", path="/", detail=f"服务启动，监听 {self.bind_host}:{self.bind_port}")
            return True, "启动成功"

    def stop(self) -> tuple[bool, str]:
        with self._lock:
            server, self._server = self._server, None
            if server:
                server.shutdown()
                server.server_close()
            for sess in list(self.sessions.values()):
                try:
                    sess.transport.close()
                except Exception:
                    log.debug("sftp_server.py:1130 except Exception:", exc_info=True)
                limits.unregister(sess.sid)
            self.sessions.clear()
            if server:
                db.audit("server_stop", detail="服务停止")
                db.flush_audit(5)
                log.info("SFTP 已停止")
                return True, "已停止"
            return True, "服务未运行"

    def is_running(self) -> bool:
        return self._server is not None

    def status(self) -> dict[str, Any]:
        uptime_seconds = int(time.time() - self.started_at) if self.is_running() and self.started_at else 0
        uptime_seconds = max(0, uptime_seconds)
        days, remainder = divmod(uptime_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        return {
            "running": self.is_running(),
            "host": self.bind_host,
            "port": self.bind_port,
            "sessions": len(self.sessions),
            "started_at": datetime.fromtimestamp(self.started_at).strftime("%Y-%m-%d %H:%M:%S")
            if self.started_at else "",
            "uptime_seconds": uptime_seconds,
            "uptime_text": f"{days}天 {hours:02d}:{minutes:02d}:{seconds:02d}",
            "error": self.error,
            "fingerprint": self.fingerprint(),
            "max_auth_tries": self.max_auth_tries,
            "max_sessions_per_user": self.default_max_sessions,
            "max_channels_per_conn": self.max_channels_per_conn,
            "admission": self.admission.snapshot(),
        }

    # 会话
    def check_admission(self, username: str, group_id: int, user: dict, group: dict
                        ) -> tuple[bool, str]:
        """1.9.12：账号 / 账号组 / 全站三级并发判定（跨协议共享计数）。"""
        user_limit = int(user.get("max_sessions") or 0) or self.default_max_sessions
        return limits.check_admission(
            username, group_id,
            user_limit=user_limit,
            group_limit=int((group or {}).get("max_sessions") or 0),
            global_limit=self.max_sessions_global,
        )

    def add_session(self, sess: _Session) -> None:
        with self._lock:
            self.sessions[sess.sid] = sess
        limits.register(sess.sid, "SFTP", sess.username, getattr(sess, "group_id", 0))

    def touch_session(self, sid: str) -> None:
        sess = self.sessions.get(sid)
        if sess:
            sess.last = time.time()

    def add_session_bytes(self, sid: str, uploaded: int = 0, downloaded: int = 0) -> None:
        sess = self.sessions.get(sid)
        if not sess:
            return
        if uploaded:
            sess.bytes_in += int(uploaded)
        if downloaded:
            sess.bytes_out += int(downloaded)

    def remove_session(self, sid: str, reason: str = "") -> None:
        with self._lock:
            self.sessions.pop(sid, None)
        limits.unregister(sid)

    def count_user_sessions(self, username: str) -> int:
        return sum(1 for s in self.sessions.values() if s.username == username)

    def online_sessions(self) -> list[dict[str, Any]]:
        now = time.time()

        def idle_text(seconds: int) -> str:
            seconds = max(0, int(seconds))
            hours, remainder = divmod(seconds, 3600)
            minutes, secs = divmod(remainder, 60)
            return f"{hours:02d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"

        with self._lock:
            return [{
                "username": s.username, "ip": s.ip, "sid": s.sid,
                "connected": datetime.fromtimestamp(s.created).strftime("%H:%M:%S"),
                "connected_at": s.created,
                "idle": int(now - s.last),
                "idle_text": idle_text(now - s.last),
                "bytes_in": s.bytes_in, "bytes_out": s.bytes_out,
            } for s in self.sessions.values()]

    def _idle_watchdog(self) -> None:
        while True:
            time.sleep(2)
            if not self.idle_timeout:
                continue
            now = time.time()
            for sess in list(self.sessions.values()):
                if now - sess.last > self.idle_timeout:
                    log.info("空闲超时断开 user=%s ip=%s", sess.username, sess.ip)
                    db.audit("timeout", username=sess.username, ip=sess.ip,
                             detail=f"空闲超过 {self.idle_timeout} 秒，自动断开")
                    try:
                        sess.transport.close()
                    except Exception:
                        log.debug("sftp_server.py:1238 except Exception:", exc_info=True)
                    self.remove_session(sess.sid)

    def kick_user(self, username: str) -> int:
        n = 0
        for sess in list(self.sessions.values()):
            if sess.username == username:
                try:
                    sess.transport.close()
                except Exception:
                    log.debug("sftp_server.py:1248 except Exception:", exc_info=True)
                self.remove_session(sess.sid)
                n += 1
        return n

    def kick_session(self, sid: str) -> bool:
        sess = self.sessions.get(sid)
        if not sess:
            return False
        try:
            sess.transport.close()
        except Exception:
            log.debug("sftp_server.py:1260 except Exception:", exc_info=True)
        self.remove_session(sid, reason="管理员强制下线")
        db.audit("session_kick", username=sess.username, ip=sess.ip,
                 detail=f"管理员按会话强制下线 sid={sid}")
        return True

    # 磁盘用量（1.9.4 统一走 app/storage，与 FTP 共用一份缓存）
    def group_usage(self, root: str) -> int:
        return storage.used_bytes(root)

    def group_usage_detail(self, root: str) -> dict:
        return storage.describe(root)

    def invalidate_usage(self, root: str = "") -> None:
        storage.invalidate(root)
