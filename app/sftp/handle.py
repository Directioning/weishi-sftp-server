# -*- coding: utf-8 -*-
"""SFTP 文件句柄：读写、限速、配额预留、上传完成后的收尾。"""
from __future__ import annotations

import logging
import os
import time

import paramiko

from .. import pending, resume, sched, storage, transfers
from .common import _audit

log = logging.getLogger("sftp")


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
        # 2.0.1：限速改为共享桶——同一账号的多条连接吃同一份配额，组限速优先
        ctx = interface.ctx if interface is not None else {}
        self.transfer_id = 0
        self._throttle = None
        direction = "upload" if self.writefile is not None else "download"
        limit = int(ctx.get("upload_kbps" if direction == "upload" else "download_kbps") or 0)
        group_kbps = int(ctx.get("group_kbps") or 0)
        try:
            self.transfer_id = transfers.start(
                username=str(ctx.get("username") or ""), ip=str(ctx.get("ip") or ""),
                protocol="SFTP", path=vpath, direction=direction, total=0, limit_kbps=limit)
            self._throttle = sched.throttle(
                str(ctx.get("username") or ""), int(ctx.get("group_id") or 0),
                direction, limit, group_kbps)
        except Exception:  # noqa: BLE001
            log.debug("登记实时传输失败", exc_info=True)
        # 1.9.14（审查意见 #38）：上传开始时登记一条「未完成上传」，
        # 正常结束就删掉，异常中断会留下记录供管理台清理
        # 2.0.12：统一续传登记——同一文件已有上传时拒绝；续传时记下「已计过账」的字节数
        self.pending_id = 0
        self._resume_skip = 0
        if self.writefile is not None:
            session = resume.begin(str(ctx.get("username") or ""), "SFTP", vpath, local_path)
            if not session.get("ok", True):
                self.upload_denied = True
                _audit("deny", self.interface.ctx, self.vpath,
                       session.get("reason") or "该文件已有上传会话在进行", ok=False)
            else:
                self.pending_id = int(session.get("id") or 0)
                self._resume_skip = int(session.get("skip") or 0)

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
                # 2.0.8：判定与预留一次完成（admit），并发上传不会各自通过后一起写爆
                decision = self.interface._admit_upload(self._reserve_token, len(data))
                if not decision.get("ok", True):
                    self.upload_denied = True
                    _audit("deny", self.interface.ctx, self.vpath,
                           decision.get("reason") or "账号组空间配额已满（写入时判定）", ok=False)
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
                # 预留转实写（未走 admit 的路径也能正确结算）
                storage.commit(self._reserve_token, len(data))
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
            # 2.0.12：结束统一走 resume.end（清进程内占用 + 结算会话行）
            resume.end(self.pending_id, getattr(self, "local_path", ""),
                       ok=not self.upload_denied, bytes_done=self.bytes_written)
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
                    from .. import protection
                    protection.scan_upload_async(self.local_path, self.vpath, self.interface.ctx)
                except Exception:
                    log.debug("sftp_server.py:231 except Exception:", exc_info=True)
        elif self.bytes_read:
            _audit("download", self.interface.ctx, self.vpath,
                   f"读取 {self.bytes_read} 字节")
        # 1.9.12（审查意见 #29）：单文件结束按账号累计上下行流量，日粒度落库
        if self.bytes_written or self.bytes_read:
            try:
                # 2.0.12：续传 / 整文件重传时，开头已计过账的字节不重复计入流量
                limits.add(str(self.interface.ctx.get("username") or ""),
                           uploaded=resume.credits(self.bytes_written,
                                                   getattr(self, "_resume_skip", 0)),
                           downloaded=self.bytes_read)
            except Exception:  # noqa: BLE001 - 统计失败不影响传输结果
                log.debug("累计流量失败", exc_info=True)

