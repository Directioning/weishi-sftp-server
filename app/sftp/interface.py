# -*- coding: utf-8 -*-
"""SFTP 虚拟文件系统接口：路径映射、权限位、防护策略落地。"""
from __future__ import annotations

import logging
import os
import time
from typing import Any

import paramiko

from .. import mounts, nameguard, storage
from ..fileservice import Denied, FileService
from ..security import (PERM_DELETE, PERM_READ, PERM_WRITE, contains_traversal, has_perm,
                        normalize_virtual_path)
from .common import _audit, _inside
from .handle import SFTPHandle

log = logging.getLogger("sftp")


class SFTPInterface(paramiko.SFTPServerInterface):
    """每个 SFTP 会话一个实例；把虚拟路径映射到组根目录并按权限位放行。

    1.9.19（审查意见 #60）：权限、配额、磁盘保护、扩展名策略、覆盖前版本快照、删除进
    回收站等「与协议无关」的判定统一交给 app.fileservice.FileService，本类只负责路径
    语义与 paramiko 的返回码。
    """

    def __init__(self, server, *args, **kwargs):
        super().__init__(server, *args, **kwargs)
        self.server_obj = server  # SSHServer
        self.ctx: dict[str, Any] = server.session_ctx

    @property
    def fs(self) -> FileService:
        """共用文件服务。每次取用时新建（无状态、只持有 ctx 引用），
        这样测试里用 ``__new__`` 手工构造的实例、以及运行期补写的 ctx 字段都能生效。"""
        return FileService(self.ctx)

    # -------------------------------------------------- 基础
    @property
    def perms(self) -> int:
        return int(self.ctx.get("perms", 0))

    def touch(self) -> None:
        self.server_obj.touch()

    def _root(self) -> str:
        return self.fs.root()

    def _resolve(self, path: str, need_write: bool = False) -> tuple[str, str]:
        """返回 (虚拟路径, 本地绝对路径)；越界或非法抛 PermissionError。

        1.9.15（审查意见 #33）：先按账号的「额外授权目录」分派——
        `/` 落到账号组根目录，`/<挂载名>/...` 落到对应挂载目录。
        """
        if contains_traversal(path):
            raise PermissionError("路径包含越界字符")
        # 2.1.19（审查 P1-1）：ADS（`文件.txt:流名`）、Windows 保留设备名、
        # 结尾点/空格等名字在这里一刀切，避免绕开扩展名策略与用量统计。
        why_name = nameguard.check_virtual(path)
        if why_name:
            raise PermissionError(why_name)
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
        return self.fs.mounts()

    def _is_mount_point(self, vpath: str) -> bool:
        mount, rest = mounts.split(vpath, self._mounts())
        return mount is not None and not rest.strip("/")

    def _target_root(self, real: str) -> str:
        """真实路径所属的根（主目录或某个挂载目录），用于磁盘与用量判断。"""
        return self.fs.target_root(real)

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
        """1.9.8：三态配额判定（实现在 app.fileservice，与 FTP 共用一套口径）。"""
        return self.fs.quota_exceeded(pending)

    def _admit_upload(self, token: str, nbytes: int) -> dict:
        """2.0.8：写入前的原子配额申请（判定 + 预留一次完成）。

        与 `_quota_exceeded` 的区别：这里把本次要写的字节直接登记成预留，
        两个并发上传不会各自看到旧用量、一起把配额写爆。
        """
        quota_mb = self.fs.quota_mb()
        if quota_mb <= 0:
            return {"ok": True, "state": "unlimited", "mode": storage.get_mode()}
        return storage.admit(token, self.fs.root(), quota_mb, nbytes)

    def _note_destructive(self, action: str, vpath: str) -> None:
        """同一账号短时间内大量删除/改名/覆盖时写一条批量告警（跨协议共享计数）。"""
        self.fs.note_destructive(action, vpath)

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
                    # 2.1.19：不合规的名字（历史遗留的 ADS/保留名）不列出来——
                    # 列出来客户端也打不开，只会被当成「服务器坏了」。
                    if nameguard.check_component(entry.name):
                        continue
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
        if write_intent:
            # 1.9.19（#60）：迁移中 / 扩展名策略 / 配额 / 磁盘空间 四道关统一在共用服务里
            try:
                self.fs.pre_write(real, vpath)
            except Denied as exc:
                return self._deny(vpath, exc.message, exc.need)

        exists = os.path.exists(real)
        if os.path.isdir(real):
            return paramiko.SFTP_FAILURE
        if write_intent and exists and int(self.ctx.get("deny_overwrite") or 0):
            self._note_destructive("覆盖", vpath)
            return self._deny(vpath, "账号策略禁止覆盖已有文件", "写")
        resume = bool(write_intent and exists and (
            (flags & os.O_APPEND) or ((flags & os.O_RDWR) and not (flags & os.O_TRUNC))))
        if write_intent and exists:
            try:
                action = self.fs.before_overwrite(real, vpath, resume=resume)
            except Exception as exc:  # 1.9.4 严格模式：备份失败就拒绝覆盖
                return self._deny(vpath, str(exc), "写")
            if action == "resume":
                # 1.9.16（#39）：断线续传（APPE / 偏移写入）不复制半截文件做版本，
                # 否则一个 10 GB 的半成品会被整份复制一次，续传反而变成磁盘与 IO 灾难。
                log.info("续传跳过版本快照 path=%s user=%s", vpath, self.ctx.get("username"))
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
            moved = self.fs.delete_file(real, vpath, "删除")
            _audit("delete", self.ctx, vpath, "删除文件（已移入回收站）" if moved else "删除文件")
            self._note_destructive("删除", vpath)
            # 1.9.4：删除会释放空间，立即让用量缓存失效
            self.fs.invalidate_usage()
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
                    try:
                        self.fs.before_overwrite(rnew, vnew)
                    except Exception as exc:  # 严格模式：备份失败就不允许覆盖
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
        # 2.1.19（审查 P1-1）：mount 出来的额外授权目录不能再被客户端 rmdir 掉。
        # 以前只挡了 remove()/rename()，删除目录这条路径漏了，等于允许客户端把授权入口摘掉。
        if self._is_mount_point(vpath):
            return self._deny(vpath, "这是额外授权目录的挂载点，请在管理台解除挂载", "删")
        # 目录联接/符号链接：os.rmdir 能删掉的是链接本身，但客户端会以为「目录连同数据没了」，
        # 直接拒绝，让管理员在机器上看清楚再处理。
        if nameguard.is_reparse_point(real):
            return self._deny(vpath, "该目录是链接或联接点，不允许通过客户端删除", "删")
        if int(self.ctx.get("deny_delete") or 0):
            self._note_destructive("删除目录", vpath)
            return self._deny(vpath, "账号策略禁止删除目录", "删")
        try:
            os.rmdir(real)
            _audit("rmdir", self.ctx, vpath, "删除目录")
            self._note_destructive("删除目录", vpath)
            self.fs.invalidate_usage()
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

