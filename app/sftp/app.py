# -*- coding: utf-8 -*-
"""SFTP 服务应用：配置、生命周期、会话管理与用量查询。"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from typing import Any

import paramiko

from .. import database as db
from .. import limits, netcheck, sessionreclaim, storage
from ..config import HOST_KEY_PATH
from ..security import AdmissionGuard
from .session import _Session
from .transport import _TCPHandler, _ThreadingTCPServer

log = logging.getLogger("sftp")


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
        from ..database import get_int_setting, get_setting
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
            # 2.1.38：把本实例的会话探针交给回收器（服务停了就摘掉）
            sessionreclaim.register_probe("SFTP", self.probe_session)
            # 2.1.52：再把「对端清单」（本实例当前持有的 sid）交过去当第二证据
            # 2.1.58：连同「本实例是否在运行」一起交过去——服务没起来时清单本来就是空的，
            # 只有服务确实在跑、清单又空，才能按「真没有会话」处理
            sessionreclaim.register_peer_list("SFTP", self.session_sids, self.is_running)
            log.info("SFTP 已启动 %s:%s", self.bind_host, self.bind_port)
            db.audit("server_start", path="/", detail=f"服务启动，监听 {self.bind_host}:{self.bind_port}")
            return True, "启动成功"

    def stop(self) -> tuple[bool, str]:
        sessionreclaim.unregister_probe("SFTP", self.probe_session)
        sessionreclaim.unregister_peer_list("SFTP", self.session_sids)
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
    def check_admission(self, username: str, group_id: int, user: dict, group: dict,
                        is_cancelled=None) -> tuple[bool, str]:
        """1.9.12：账号 / 账号组 / 全站三级并发判定（跨协议共享计数）。

        2.0.1：超额时先排队等空位（admission_wait_seconds，0 表示像以前一样立刻拒绝）。
        2.1.36：透传 is_cancelled，排队期间客户端断开就立刻停止等待。
        """
        user_limit = int(user.get("max_sessions") or 0) or self.default_max_sessions
        return limits.check_admission(
            username, group_id,
            user_limit=user_limit,
            group_limit=int((group or {}).get("max_sessions") or 0),
            global_limit=self.max_sessions_global,
            wait_seconds=db.get_int_setting("admission_wait_seconds", 5),
            is_cancelled=is_cancelled,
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

    def probe_session(self, sid: str):
        """2.1.38：这条会话还在不在（True=还在 / False=已经不在 / None=判断不了）。

        2.1.47：判断「已经不在」时把原因一起回给回收器——`"missing"` 表示服务自己的
        会话表里没有这条（登记表残留），`"gone"` 表示连接确实断了。日报按这两个口径分列，
        现场才知道该去修登记表还是该去修探针。回收器只对连续两轮判不在的会话动手，
        所以这里宁可返回 None 也不猜。
        """
        sess = self.sessions.get(sid)
        if sess is None:
            # 登记表里有、服务自己的会话表里没有：这就是幽灵条目
            return "missing"
        transport = getattr(sess, "transport", None)
        if transport is None:
            return None
        try:
            if not transport.is_active():
                return "gone"
            return "gone" if netcheck.peer_gone(getattr(transport, "sock", None)) else True
        except Exception:  # noqa: BLE001 - 判断不了就别下结论
            log.debug("SFTP 会话探针异常 sid=%s", sid, exc_info=True)
            return None

    def session_sids(self) -> list[str]:
        """2.1.52：本实例当前持有的会话 sid 清单（给回收器当第二证据，不是活性判断）。"""
        try:
            return [str(sid) for sid in list(self.sessions)]
        except Exception:  # noqa: BLE001 - 第二证据拿不到时按「问不到」处理
            log.debug("读取 SFTP 会话清单失败", exc_info=True)
            return []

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

