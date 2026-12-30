"""FTP / FTPS 服务端：复用账号、账号组、权限位与安全策略。

设计要点：
- 认证走 users 表，协议开关 allow_ftp 决定能否登录；
- 目录、权限、配额、防篡改、回收站、版本快照、上传扫描与 SFTP 完全一致；
- 失败计数、IP 封禁、永久池与 SFTP 共用同一个 LoginGuard；
- 默认只允许显式 FTPS（AUTH TLS），明文 FTP 需显式开启。
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pyftpdlib.authorizers import AuthenticationFailed
from pyftpdlib.filesystems import AbstractedFS, FilesystemError
from pyftpdlib.handlers import DTPHandler, FTPHandler, TLS_DTPHandler, TLS_FTPHandler
from pyftpdlib.log import logger
from pyftpdlib.servers import ThreadedFTPServer

from . import database as db
from . import (accounts, diskguard, exts, geo, limits, migrate, mounts, nameguard, netcheck,
               netlog, pending, policy, portlink, protection, resume, sched, sessionreclaim,
               storage, transfers)
from .config import DATA_DIR
from .fileservice import Denied, FileService
from .security import (
    PERM_DELETE, PERM_READ, PERM_WRITE, effective_perms, has_perm, ip_allowed, perm_text,
    verify_password,
)

log = logging.getLogger("ftp")

# 2.1.12：FTP 侧权限位缓存。pyftpdlib 每个命令都会问一次 `authorizer.get_perms()`，
# 原来每次都 `db.get_user_by_name()` 查库（含一次 group 查询），一个 dir 列表要查几十次。
# 这里按账号缓存 10 秒；管理员改权限 / 踢会话时用 `invalidate_perms()` 立即失效，
# 所以「改完立刻生效」仍然成立，只是不再把查询压到每条命令上。
PERM_CACHE_TTL = 10.0
_perm_cache: dict[str, tuple[float, str]] = {}
_perm_lock = threading.Lock()


def invalidate_perms(username: str = "") -> int:
    """清掉某个账号（或全部）的权限缓存；返回清掉的条数。"""
    with _perm_lock:
        if username:
            return 1 if _perm_cache.pop(str(username), None) is not None else 0
        n = len(_perm_cache)
        _perm_cache.clear()
        return n


def _perms_for(username: str) -> str:
    """按账号权限位算 pyftpdlib 权限字符（带缓存）。"""
    name = str(username or "")
    if not name:
        return ""
    now = time.time()
    with _perm_lock:
        hit = _perm_cache.get(name)
        if hit and now - hit[0] < PERM_CACHE_TTL:
            return hit[1]
    user = db.get_user_by_name(name)
    chars = ""
    if user:
        bits = effective_perms(user)
        if has_perm(bits, PERM_READ):
            chars += "elr"      # 列表 / 进目录 / 下载
        if has_perm(bits, PERM_WRITE):
            chars += "awm"      # 上传 / 续写 / 建目录
        if has_perm(bits, PERM_DELETE):
            chars += "df"       # 删除 / 重命名
    with _perm_lock:
        _perm_cache[name] = (now, chars)
    return chars


CERT_PATH = DATA_DIR / "ftp_cert.pem"
KEY_PATH = DATA_DIR / "ftp_key.pem"


def _audit(event: str, ctx: dict | None, path: str = "", detail: str = "",
           ok: bool = True) -> None:
    db.audit_async(event, username=(ctx or {}).get("username", ""),
                   ip=(ctx or {}).get("ip", ""), path=path, detail=detail, success=ok)


def ensure_certificate() -> tuple[str, str]:
    """生成/复用 FTP 自签证书。"""
    if CERT_PATH.exists() and KEY_PATH.exists():
        return str(CERT_PATH), str(KEY_PATH)
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    import ipaddress

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "WeishiFTP"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Weishi Technology"),
    ])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now() - timedelta(days=1))
            .not_valid_after(datetime.now() + timedelta(days=820))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            ]), critical=False)
            .sign(key, hashes.SHA256()))
    CERT_PATH.parent.mkdir(parents=True, exist_ok=True)
    KEY_PATH.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    CERT_PATH.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    try:
        os.chmod(KEY_PATH, 0o600)
    except Exception:
        log.debug("ftp_server.py:80 except Exception:", exc_info=True)
    return str(CERT_PATH), str(KEY_PATH)


def cert_fingerprint() -> str:
    if not CERT_PATH.exists():
        return "-"
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes
        cert = x509.load_pem_x509_certificate(CERT_PATH.read_bytes())
        digest = cert.fingerprint(hashes.SHA256())
        return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")
    except Exception:
        return "-"


class _Session:
    __slots__ = ("sid", "username", "ip", "handler", "created", "last", "bytes_in",
                 "bytes_out", "protocol", "group_id")

    def __init__(self, sid: str, username: str, ip: str, handler,
                 group_id: int = 0) -> None:
        self.sid = sid
        self.username = username
        self.ip = ip
        # 1.9.12：组级并发限制要按组统计
        self.group_id = int(group_id or 0)
        self.handler = handler
        self.created = time.time()
        self.last = time.time()
        self.bytes_in = 0
        self.bytes_out = 0
        self.protocol = "FTP"

    def add_bytes(self, uploaded: int, downloaded: int) -> None:
        if uploaded:
            self.bytes_in += int(uploaded)
        if downloaded:
            self.bytes_out += int(downloaded)
        self.last = time.time()


class _TrackedFile:
    """1.9.7：把 pyftpdlib 打开的真实文件包一层，读写时计数、限速、登记进度。

    只代理读写，其它属性（name/fileno/closed/seek…）原样透传，避免破坏 pyftpdlib
    对文件对象的假设。
    """

    def __init__(self, fileobj, transfer_id: int, throttle, direction: str,
                 root: str = "", quota_mb: int = 0, username: str = "",
                 protocol: str = "FTP", vpath: str = "", local_path: str = "",
                 service: "FileService | None" = None):
        self._f = fileobj
        self._tid = transfer_id
        # 1.9.19（审查意见 #60）：写入过程中的配额判定也走共用服务，与 SFTP 同一实现
        self._service = service
        # 1.9.14（审查意见 #38）：上传开始登记「未完成上传」，正常结束删行
        self._ok = True
        self._pending_id = 0
        # 2.0.12：统一续传登记——同一文件已有上传时直接拒绝，续传时记录「已计过账」的字节数
        self._resume_skip = 0
        if direction == "upload":
            session = resume.begin(username, protocol, vpath, local_path)
            if not session.get("ok", True):
                raise OSError(session.get("reason") or "该文件已有上传会话在进行")
            self._pending_id = int(session.get("id") or 0)
            self._resume_skip = int(session.get("skip") or 0)
        self._throttle = throttle
        self._direction = direction
        self._local_path = local_path
        # 1.9.12：按账号累计流量，文件结束时一次性入账
        self._username = username
        self._bytes_in = 0
        self._bytes_out = 0
        # 1.9.9（审查意见 20）：上传时把已写字节计入配额预留，并发上传不再一起写爆
        self._root = root if direction == "upload" else ""
        self._quota_mb = int(quota_mb or 0)
        self._reserve = storage.begin_upload(self._root) if self._root else ""

    def read(self, *args, **kwargs):
        data = self._f.read(*args, **kwargs)
        if data:
            self._bytes_out += len(data)
            self._throttle.wait(len(data))
            transfers.update(self._tid, len(data))
        return data

    def readline(self, *args, **kwargs):
        data = self._f.readline(*args, **kwargs)
        if data:
            self._bytes_out += len(data)
            self._throttle.wait(len(data))
            transfers.update(self._tid, len(data))
        return data

    def write(self, data):
        if self._quota_mb > 0 and self._root and self._service is not None:
            # 2.0.8：判定 + 预留原子完成，避免并发写超
            decision = storage.admit(self._reserve, self._root, self._quota_mb, len(data))
            if not decision.get("ok", True):
                self._ok = False
                raise OSError(decision.get("reason") or "账号组存储配额已满（写入时判定）")
        written = self._f.write(data)
        size = len(data) if written is None else written
        if size:
            self._bytes_in += size
            if self._reserve:
                storage.commit(self._reserve, size)
            self._throttle.wait(size)
            transfers.update(self._tid, size)
        return written

    def writelines(self, lines):
        for line in lines:
            self.write(line)

    def close(self):
        try:
            return self._f.close()
        finally:
            if self._reserve:
                storage.end_upload(self._reserve)
                self._reserve = ""
            transfers.finish(self._tid, "done")
            if self._pending_id:
                # 2.0.12：结束统一走 resume.end（清进程内占用 + 结算会话行）
                resume.end(self._pending_id, self._local_path, ok=self._ok,
                           bytes_done=self._bytes_in)
                self._pending_id = 0
            if self._username and (self._bytes_in or self._bytes_out):
                try:
                    limits.add(self._username,
                               uploaded=resume.credits(self._bytes_in, self._resume_skip),
                               downloaded=self._bytes_out)
                except Exception:  # noqa: BLE001 - 统计失败不影响传输结果
                    log.debug("累计 FTP 流量失败", exc_info=True)

    def __getattr__(self, name):
        return getattr(self._f, name)

    def __iter__(self):
        return iter(self._f)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class _VirtualFS(AbstractedFS):
    """在 pyftpdlib 2.x 的“真实路径”语义上执行权限位与防护策略。

    注意：pyftpdlib 2.x 在 pre_process_command 中已把客户端参数转成真实路径，
    因此这里所有方法收到的是绝对真实路径，不再重复 ftp2fs。
    """

    def __init__(self, root, cmd_channel):
        super().__init__(root, cmd_channel)
        self.ctx = dict(getattr(cmd_channel, "session_ctx", {}) or {})

    @property
    def fs(self) -> FileService:
        """共用文件服务（审查意见 #60）：与 SFTP 同一套权限/配额/磁盘/扩展名/回收站判定。"""
        return FileService(self.ctx)

    @property
    def perms(self) -> int:
        return int(self.ctx.get("perms", 0))

    def _need(self, bit: int, vpath: str, need: str) -> None:
        if not has_perm(self.perms, bit):
            _audit("deny", self.ctx, vpath, f"无{need}权限", ok=False)
            log.warning("FTP 拒绝访问 user=%s ip=%s path=%s need=%s",
                        self.ctx.get("username"), self.ctx.get("ip"), vpath, need)
            raise FilesystemError(f"无{need}权限")

    def _vpath(self, real: str) -> str:
        try:
            return self.fs2ftp(real)
        except Exception:
            return "/"

    # -------------------------------------------------- 额外授权目录（1.9.15 / #33）
    def _mounts(self) -> list[dict]:
        return self.ctx.get("mounts") or []

    def _mount_point(self, real: str) -> dict | None:
        return self.fs.mount_point(real)

    def _target_root(self, real: str) -> str:
        return self.fs.target_root(real)

    def ftp2fs(self, ftppath):
        """虚拟路径 → 真实路径：`/` 走账号组根目录，`/<挂载名>/...` 走挂载目录。"""
        try:
            norm = self.ftpnorm(ftppath)
        except Exception:  # noqa: BLE001
            return super().ftp2fs(ftppath)
        mount, rest = mounts.split(norm, self._mounts())
        if mount is None:
            return super().ftp2fs(ftppath)
        base = os.path.normpath(mount["path"])
        rel = rest.strip("/")
        return os.path.normpath(os.path.join(base, rel)) if rel else base

    def fs2ftp(self, fspath):
        real = os.path.normpath(fspath if self._isabs(fspath) else os.path.join(self.root, fspath))
        target = os.path.normcase(real)
        for mount in self._mounts():
            base = os.path.normpath(mount["path"])
            if target == os.path.normcase(base):
                return "/" + mount["name"]
            if target.startswith(os.path.normcase(base) + os.sep):
                rel = real[len(base):].replace(os.sep, "/")
                return "/" + mount["name"] + rel
        return super().fs2ftp(fspath)

    def _quota_full(self, pending: int = 0) -> bool:
        # 1.9.4：与 SFTP 共用 app/storage 的用量缓存，不再各算一套
        # 1.9.8：改用三态判定，扫描未完成时按保守口径处理（与 SFTP 结论一致）
        # 1.9.19（#60）：判定逻辑本身搬进 app/fileservice，两边只保留一个实现
        return self.fs.quota_exceeded(pending)

    # -------------------------------------------------- 目录
    def listdir(self, path):
        self._need(PERM_READ, self._vpath(path), "读取")
        # 2.1.19：历史遗留的 ADS/保留名一律不列出（列出来也打不开、删不掉）
        names = [name for name in os.listdir(path) if not nameguard.check_component(name)]
        if os.path.normcase(os.path.normpath(path)) == os.path.normcase(os.path.normpath(self.root)):
            for mount in self._mounts():
                if mount["name"] not in names:
                    names.append(mount["name"])
        return names

    def chdir(self, path):
        self._need(PERM_READ, self._vpath(path), "读取")
        if os.path.isdir(path):
            self._cwd = self.fs2ftp(path)

    def _guard_name(self, path, vpath, client_path=""):
        """2.1.19（审查 P1-1）：ADS / 保留名 / 结尾点空格，与 SFTP 同一份判定。

        FTP 侧拿到的是真实路径，但客户端实际输入的名字才是要看的对象；
        `vpath` 没有名字时（一般是根目录）退回真实路径最后一段。
        """
        why = nameguard.check_virtual(client_path or vpath) or nameguard.check_real(path)
        if why:
            _audit("deny", self.ctx, vpath, why, ok=False)
            raise FilesystemError(why)

    def mkdir(self, path):
        vpath = self._vpath(path)
        self._need(PERM_WRITE, vpath, "写入")
        self._guard_name(path, vpath)
        if self._quota_full():
            raise FilesystemError("账号组存储配额已满")
        os.mkdir(path)
        _audit("mkdir", self.ctx, vpath, "FTP 新建目录")

    def rmdir(self, path):
        vpath = self._vpath(path)
        self._need(PERM_DELETE, vpath, "删除")
        self._guard_name(path, vpath)
        if self._mount_point(path):
            _audit("deny", self.ctx, vpath, "挂载点不可删除", ok=False)
            raise FilesystemError("这是额外授权目录的挂载点，请在管理台解除挂载")
        if nameguard.is_reparse_point(path):
            _audit("deny", self.ctx, vpath, "链接或联接点不可删除", ok=False)
            raise FilesystemError("该目录是链接或联接点，不允许通过客户端删除")
        if int(self.ctx.get("deny_delete") or 0):
            _audit("deny", self.ctx, vpath, "账号禁止删除", ok=False)
            raise FilesystemError("该账号禁止删除")
        os.rmdir(path)
        _audit("rmdir", self.ctx, vpath, "FTP 删除目录")
        self.fs.invalidate_usage()

    # -------------------------------------------------- 文件
    def open(self, filename, mode):
        vpath = self._vpath(filename)
        writing = any(flag in mode for flag in ("w", "a", "+"))
        if writing:
            self._need(PERM_WRITE, vpath, "写入")
            self._guard_name(filename, vpath)
            resume = ("a" in mode or ("+" in mode and "w" not in mode))
            if int(self.ctx.get("deny_overwrite") or 0) and os.path.exists(filename):
                _audit("deny", self.ctx, vpath, "账号禁止覆盖已有文件", ok=False)
                raise FilesystemError("该账号禁止覆盖已有文件")
            # 1.9.19（#60）：迁移中 / 扩展名策略 / 配额 / 磁盘空间，四道关与 SFTP 同一实现
            try:
                self.fs.pre_write(filename, vpath)
            except Denied as exc:
                _audit("deny", self.ctx, vpath, exc.message, ok=False)
                raise FilesystemError(exc.message)
            try:
                action = self.fs.before_overwrite(filename, vpath, resume=resume)
            except Exception as exc:  # 1.9.4 严格模式：旧版本没能备份下来就不允许覆盖
                _audit("deny", self.ctx, vpath, str(exc), ok=False)
                raise FilesystemError(str(exc))
            if action == "resume":
                # 1.9.16（#39）：APPE / REST 续传的半截文件不做版本快照
                log.info("FTP 续传跳过版本快照 path=%s user=%s", vpath, self.ctx.get("username"))
        else:
            self._need(PERM_READ, vpath, "读取")

        handle = open(filename, mode)
        # 1.9.7：实时传输登记 + 按账号限速（0 表示不限速）
        try:
            ctx = self.ctx or {}
            direction = "upload" if writing else "download"
            limit = int(ctx.get("upload_kbps" if writing else "download_kbps") or 0)
            total = 0
            if not writing:
                try:
                    total = int(os.path.getsize(filename))
                except OSError:
                    total = 0
            tid = transfers.start(username=str(ctx.get("username") or ""),
                                  ip=str(ctx.get("ip") or ""), protocol="FTP",
                                  path=vpath, direction=direction, total=total,
                                  limit_kbps=limit)
            # 2.0.1：限速改为共享桶（账号内多连接共用配额，组池优先）
            throttle = sched.throttle(str(ctx.get("username") or ""),
                                      int(ctx.get("group_id") or 0), direction,
                                      limit, int(ctx.get("group_kbps") or 0))
            return _TrackedFile(handle, tid, throttle, direction,
                                root=self.root if writing else "",
                                quota_mb=int(ctx.get("quota_mb") or 0) if writing else 0,
                                username=str(ctx.get("username") or ""), protocol="FTP",
                                vpath=vpath, local_path=filename, service=self.fs)
        except Exception:  # noqa: BLE001
            log.debug("登记 FTP 实时传输失败", exc_info=True)
            return handle

    def remove(self, path):
        vpath = self._vpath(path)
        self._need(PERM_DELETE, vpath, "删除")
        self._guard_name(path, vpath)
        if self._mount_point(path):
            _audit("deny", self.ctx, vpath, "挂载点不可删除", ok=False)
            raise FilesystemError("这是额外授权目录的挂载点，请在管理台解除挂载")
        if int(self.ctx.get("deny_delete") or 0):
            _audit("deny", self.ctx, vpath, "账号禁止删除", ok=False)
            raise FilesystemError("该账号禁止删除")
        moved = self.fs.delete_file(path, vpath, "FTP 删除")
        _audit("delete", self.ctx, vpath, "FTP 删除文件" + ("（已移入回收站）" if moved else ""))
        self.fs.invalidate_usage()

    def rename(self, src, dst):
        vpath = self._vpath(src)
        self._need(PERM_DELETE, vpath, "删除")
        self._need(PERM_WRITE, vpath, "写入")
        self._guard_name(dst, self._vpath(dst))
        if self._mount_point(src) or self._mount_point(dst):
            _audit("deny", self.ctx, vpath, "挂载点不可重命名", ok=False)
            raise FilesystemError("额外授权目录的挂载点不能重命名")
        if int(self.ctx.get("deny_rename") or 0):
            _audit("deny", self.ctx, vpath, "账号禁止重命名", ok=False)
            raise FilesystemError("该账号禁止重命名")
        if os.path.exists(dst) and int(self.ctx.get("deny_overwrite") or 0):
            _audit("deny", self.ctx, self._vpath(dst), "账号禁止覆盖已有文件", ok=False)
            raise FilesystemError("该账号禁止覆盖已有文件")
        os.rename(src, dst)
        _audit("rename", self.ctx, vpath, f"FTP 重命名 → {self._vpath(dst)}")


class _DTPLimitMixin:
    """限制单文件上传大小，并把实际传输字节计入会话统计。"""

    def close(self):
        limit = int(getattr(self.cmd_channel, "upload_limit", 0) or 0)
        if self.receive and limit and self.tot_bytes_received > limit:
            setattr(self.cmd_channel, "_limit_exceeded", True)
            # 丢弃超限文件并直接向控制通道回 552（覆盖 pyftpdlib 默认的 226）
            name = getattr(self.file_obj, "name", "") if self.file_obj else ""
            try:
                if self.file_obj and not self.file_obj.closed:
                    self.file_obj.close()
                if name:
                    os.remove(name)
            except OSError:
                log.debug("ftp_server.py:456 except OSError:", exc_info=True)
            self._resp = None
            try:
                self.cmd_channel.respond("552 Exceeded storage allocation.", logfun=logger.info)
            except Exception:
                log.debug("回写 552 失败", exc_info=True)
        try:
            session = getattr(self.cmd_channel, "ftp_session", None)
            if session is not None and not getattr(self, "_counted", False):
                self._counted = True
                session.add_bytes(getattr(self, "tot_bytes_received", 0),
                                  getattr(self, "tot_bytes_sent", 0))
        finally:
            try:
                super().close()
            except Exception:
                # 客户端已发 close_notify 时 pyOpenSSL 关闭可能抛 SysCallError，
                # 数据通道已无用，忽略即可。
                log.debug("关闭数据通道时忽略异常", exc_info=True)


class _DTP(_DTPLimitMixin, DTPHandler):
    pass


class _TLSDTP(_DTPLimitMixin, TLS_DTPHandler):
    pass


class _HandlerMixin:
    """SFTP/FTP 共用的认证、审计、会话与防护钩子。"""

    abstracted_fs = _VirtualFS
    dtp_handler = _TLSDTP
    encoding = "utf8"
    use_gmt_times = True
    banner = "唯识科技 SFTP/FTP 服务"

    # -------------------------------------------------- 认证
    def on_connect(self):
        self.session_ctx = {}
        self.ftp_session = None
        self._limit_exceeded = False
        self.upload_limit = int(self.server.app.upload_limit_bytes or 0)
        net_cfg = policy.net()
        if net_cfg["geo_mode"] != "off":
            allowed, reason = geo.get_filter().allowed(self.remote_ip, net_cfg["geo_mode"])
            if not allowed:
                netlog.note("geo_block", self.remote_ip, net_cfg["geo_log_policy"],
                            f"来源地域限制：{reason}（FTP）")
                try:
                    self.close()
                except Exception:
                    log.debug("ftp_server.py:509 except Exception:", exc_info=True)
                return
        netlog.note("connect", self.remote_ip, net_cfg["log_connect"], "FTP 连接建立")
        # 2.1.56：记下客户端这次连到的**本机**端口（本地端口才是客户端填的号），
        # 给总览的「端口联动自检」当第三列。记账失败不影响连接处理。
        try:
            portlink.note("ftp", self.socket.getsockname()[1], self.remote_ip)
        except (OSError, ValueError):
            log.debug("记录 FTP 客户端端口失败 ip=%s", self.remote_ip, exc_info=True)

    def on_disconnect(self):
        sess = getattr(self, "ftp_session", None)
        if sess is not None:
            self.server.app.remove_session(sess.sid, sess)
            _audit("disconnect", {"username": sess.username, "ip": self.remote_ip}, "/",
                   f"FTP 会话结束，上传 {sess.bytes_in} 字节，下载 {sess.bytes_out} 字节")

    def _log_passive_port(self, kind: str) -> None:
        """被动模式下把实际监听端口写进日志，便于排查 NAT 端口映射。"""
        try:
            sock = getattr(self, "_dtp_acceptor", None)
            if sock is not None:
                addr = sock.getsockname()
                log.info("FTP %s 被动数据通道监听 %s:%s（客户需能连到此端口）",
                         kind, addr[0], addr[1])
        except Exception:
            log.debug("记录被动端口失败", exc_info=True)

    def ftp_PASV(self, line):
        result = super().ftp_PASV(line)
        self._log_passive_port("PASV")
        return result

    def ftp_EPSV(self, line):
        result = super().ftp_EPSV(line)
        self._log_passive_port("EPSV")
        return result

    def on_login(self, username):
        ctx = dict(self.session_ctx or {})
        sid = os.urandom(8).hex()
        ctx["sid"] = sid
        self.session_ctx = ctx
        sess = _Session(sid, username, self.remote_ip, self,
                          int(ctx.get("group_id") or 0))
        self.ftp_session = sess
        self.server.app.add_session(sess)
        db.touch_login(username)
        tls = "FTPS" if getattr(self, "_ssl_established", False) else "FTP"
        _audit("login", ctx, "/", f"登录成功（{tls}），权限：{perm_text(int(ctx.get('perms', 0)))}")
        log.info("FTP 登录成功 user=%s ip=%s tls=%s perms=%s",
                 username, self.remote_ip, bool(getattr(self, "_ssl_established", False)),
                 int(ctx.get("perms", 0)))

    def on_login_failed(self, username, password):
        # 失败计数与审计已在认证阶段完成，这里只记一条精简日志
        log.warning("FTP 认证失败 user=%s ip=%s", username, self.remote_ip)

    def on_logout(self, username):
        pass

    # -------------------------------------------------- 传输完成
    def on_file_sent(self, file):
        vpath = self.fs.fs2ftp(file)
        try:
            size = os.path.getsize(file)
        except OSError:
            size = 0
        _audit("download", self.session_ctx, vpath, f"FTP 下载 {size} 字节")

    def on_file_received(self, file):
        vpath = self.fs.fs2ftp(file)
        # 1.9.4：上传落地后让用量缓存失效，下一次配额检查立即反映新占用
        try:
            root = self.fs.root if getattr(self, "fs", None) is not None else ""
            if root:
                storage.invalidate(root)
        except Exception:
            log.debug("刷新用量缓存失败", exc_info=True)
        if getattr(self, "_limit_exceeded", False):
            try:
                os.remove(file)
            except OSError:
                log.debug("ftp_server.py:586 except OSError:", exc_info=True)
            _audit("upload", self.session_ctx, vpath,
                   "FTP 上传超过单文件上限，已丢弃", ok=False)
            return
        try:
            size = os.path.getsize(file)
        except OSError:
            size = 0
        _audit("upload", self.session_ctx, vpath, f"FTP 上传 {size} 字节")
        protection.scan_upload_async(file, vpath, self.session_ctx)

    def on_incomplete_file_received(self, file):
        if getattr(self, "_limit_exceeded", False):
            try:
                os.remove(file)
            except OSError:
                log.debug("ftp_server.py:602 except OSError:", exc_info=True)


class _TLSHandler(_HandlerMixin, TLS_FTPHandler):
    pass


class _PlainHandler(_HandlerMixin, FTPHandler):
    pass


class _Authorizer:
    """pyftpdlib 认证入口：复用 users 表、IP 白名单、封禁与账号锁定。"""

    def __init__(self, app: "FTPServerApp") -> None:
        self.app = app

    def validate_authentication(self, username, password, handler):
        app = self.app
        ip = handler.remote_ip or ""
        username = str(username or "")

        banned, remain = app.guard.is_banned(ip)
        if banned:
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   f"IP 已封禁，剩余 {remain} 秒", ok=False)
            raise AuthenticationFailed(f"IP 已封禁，剩余 {remain} 秒，请稍后再试")

        locked, remain = app.guard.account_locked(username, ip)
        if locked:
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   f"账号已锁定，剩余 {remain} 秒", ok=False)
            raise AuthenticationFailed("账号已锁定，请稍后再试")

        user = db.get_user_by_name(username)
        if not user:
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "账号不存在（FTP）", ok=False)
            raise AuthenticationFailed("账号或密码错误")

        if int(user.get("pubkey_only") or 0):
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "该账号仅允许公钥登录（FTP 不支持公钥）", ok=False)
            raise AuthenticationFailed("该账号仅允许公钥登录（SFTP）")

        if not int(user.get("allow_ftp") or 0):
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "该账号未开启 FTP 访问", ok=False)
            raise AuthenticationFailed("该账号未开启 FTP 访问")

        if not int(user.get("enabled") or 0):
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "账号已停用（FTP）", ok=False)
            raise AuthenticationFailed("账号或密码错误")

        if not ip_allowed(user.get("ip_allowlist") or "", ip):
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   f"来源 IP 不在白名单（{user.get('ip_allowlist')}）", ok=False)
            raise AuthenticationFailed("来源 IP 不在允许范围")

        if not verify_password(password, user.get("password_hash") or ""):
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "密码错误（FTP）", ok=False)
            raise AuthenticationFailed("账号或密码错误")

        # 1.9.7：到期账号不再允许登录（与维护任务的自动禁用互为兜底）。
        # 密码校验之后才判断，避免不知道密码的人也能探出账号是否到期。
        if accounts.is_expired(user):
            reason = accounts.expired_reason(user)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   reason + "（FTP）", ok=False)
            raise AuthenticationFailed(reason)

        group = db.get_group(int(user["group_id"])) if user.get("group_id") else None
        if not group:
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "账号未绑定账号组", ok=False)
            raise AuthenticationFailed("账号配置不完整")

        root = str(group.get("root_dir") or "")
        if not root or not os.path.isdir(root):
            app.guard.record_failure(ip, username)
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "账号组根目录不存在或不可访问", ok=False)
            raise AuthenticationFailed("账号组根目录不可用")

        # 1.9.12（审查意见 #31）：与 SFTP 同一套三级并发判定，跨协议合计
        # 2.1.37（Muse 2.1.36 复审尾巴 #2）：FTP 侧也把「客户端还在不在」传进去，
        # 排队期间客户端走了立刻停止等待，别再排满 5 秒。
        allowed, why = app.check_admission(
            username, int(group.get("id") or 0), user, group,
            is_cancelled=lambda: netcheck.peer_gone(
                getattr(handler, "socket", None),
                log_debug=lambda m: log.debug("ftp admission cancel: %s", m),
            ),
        )
        if not allowed:
            _audit("login_denied", {"username": username, "ip": ip}, "/", why, ok=False)
            raise AuthenticationFailed("并发连接已达上限")
        # 2.1.37：排到空位后、登记会话前再复核一次，已走就不再登记，避免 FTP 侧
        # 也留幽灵会话（2.1.36 修的是 SFTP 侧同一层问题）。
        if netcheck.peer_gone(
            getattr(handler, "socket", None),
            log_debug=lambda m: log.debug("ftp post-admission: %s", m),
        ):
            _audit("login_denied", {"username": username, "ip": ip}, "/",
                   "排队期间客户端已断开（FTP）", ok=False)
            raise AuthenticationFailed("连接已断开")

        perms = effective_perms(user)
        handler.session_ctx = {
            "username": username,
            "ip": ip,
            "root": root,
            "perms": perms,
            "quota_mb": int(group.get("quota_mb") or 0),
            "group": group.get("name", ""),
            # 1.9.4：版本快照目录按账号组隔离，需要稳定组 ID
            "group_id": int(group.get("id") or 0),
            "deny_delete": int(user.get("deny_delete") or 0),
            "deny_rename": int(user.get("deny_rename") or 0),
            "deny_overwrite": int(user.get("deny_overwrite") or 0),
            # 1.9.7：按账号配置的上传/下载限速（KB/s，0 不限）
            "upload_kbps": int(user.get("upload_kbps") or 0),
            "download_kbps": int(user.get("download_kbps") or 0),
            # 2.0.1：账号组带宽共享池（KB/s，0 不限）
            "group_kbps": int(group.get("max_kbps") or 0),
            # 1.9.15（审查意见 #33）：账号的额外授权目录，挂在 /<挂载名>
            "mounts": mounts.as_mounts(mounts.list_for_user(int(user.get("id") or 0))),
            # 1.9.16（#37）：账号组的上传扩展名白 / 黑名单（空串=不限）
            "ext_allow": str(group.get("upload_allow_exts") or ""),
            "ext_deny": str(group.get("upload_deny_exts") or ""),
        }
        app.guard.record_success(ip, username)
        return True

    def get_home_dir(self, username):
        user = db.get_user_by_name(str(username or ""))
        group = db.get_group(int(user["group_id"])) if user and user.get("group_id") else None
        return str((group or {}).get("root_dir") or self.app.fallback_root)

    def get_msg_login(self, username):
        return "Login successful."

    def get_msg_quit(self, username):
        return "Goodbye."

    def has_user(self, username):
        user = db.get_user_by_name(str(username or ""))
        return bool(user and int(user.get("allow_ftp") or 0))

    def get_perms(self, username):
        # 2.1.12（审查 P0-3）：按账号真实权限位映射 pyftpdlib 权限字符，
        # 不再返回全集；M（chmod）永不给，FTP 侧不提供改属性能力。
        # 2.1.12：结果按账号缓存（见 _perms_for），改权限 / 踢会话时立即失效。
        return _perms_for(username)

    def has_perm(self, username, perm, path=None):
        # 2.1.12（审查 P0-3）：细粒度仍由 _VirtualFS 按路径判定，
        # 但这里不再无条件放行——权限位不允许的命令（如 SITE CHMOD）直接拒。
        return str(perm or "") in self.get_perms(username)

    # pyftpdlib 2.x 要求实现的两个钩子（本服务不做系统级用户切换）
    def impersonate_user(self, username, password):
        return None

    def terminate_impersonation(self, username):
        return None


class FTPServerApp:
    def __init__(self, guard):
        self.guard = guard
        self.fallback_root = str(DATA_DIR)
        self._server = None
        self._thread = None
        self._lock = threading.Lock()
        self.sessions: dict[str, _Session] = {}
        self._session_lock = threading.Lock()
        self.error = ""
        self.started_at = 0.0
        self.host = "0.0.0.0"
        self.port = 21
        self.plain_enabled = False
        self.passive_start = 30000
        self.passive_end = 30009
        self.masquerade = ""
        self.max_conn_per_ip = 0
        self.upload_limit_bytes = 10 * 1024 * 1024 * 1024
        self.idle_timeout = 900
        self.default_max_sessions = 3
        self.max_sessions_global = 0
        self.max_conn = 200

    # -------------------------------------------------- 配置
    def refresh_config(self) -> None:
        self.host = db.get_setting("ftp_host", "0.0.0.0")
        self.port = db.get_int_setting("ftp_port", 21)
        self.plain_enabled = db.get_setting("ftp_plain_enabled", "0") == "1"
        self.passive_start = db.get_int_setting("ftp_passive_start", 30000)
        self.passive_end = db.get_int_setting("ftp_passive_end", 30009)
        self.masquerade = (db.get_setting("ftp_masquerade_address", "") or "").strip()
        self.max_conn_per_ip = db.get_int_setting("ftp_max_conn_per_ip", 10)
        self.max_conn = db.get_int_setting("ftp_max_conn", 200)
        self.upload_limit_bytes = max(0, db.get_int_setting("upload_limit_mb", 10240)) * 1024 * 1024
        self.idle_timeout = max(0, db.get_int_setting("idle_timeout", 900))
        self.default_max_sessions = db.get_int_setting("max_sessions_per_user", 3)
        self.max_sessions_global = max(0, db.get_int_setting("max_sessions_global", 0))

    def _build_handler(self):
        cert, key = ensure_certificate()
        attrs: dict[str, Any] = {
            "authorizer": _Authorizer(self),
            "passive_ports": range(self.passive_start, self.passive_end + 1),
            "masquerade_address": self.masquerade or None,
            "timeout": self.idle_timeout or 300,
            "max_login_attempts": max(1, db.get_int_setting("max_auth_tries", 3)),
            "auth_failed_timeout": 3.0,
            # 2.1.12（审查 P0-3）：禁止主动模式连到与控制连接不同 IP 的地址，
            # 堵掉经典 FTP bounce（借服务器扫描/打内网）。
            "permit_foreign_addresses": False,
        }
        attrs.update({
            "certfile": cert,
            "keyfile": key,
            "tls_control_required": not self.plain_enabled,
            "tls_data_required": not self.plain_enabled,
        })
        return type("WeishiFTPHandler", (_TLSHandler,), attrs)

    # -------------------------------------------------- 生命周期
    def start(self) -> tuple[bool, str]:
        with self._lock:
            if self._server is not None:
                return True, "FTP 服务已在运行"
            self.refresh_config()
            if not (1 <= self.port <= 65535):
                self.error = "FTP 端口配置不合法"
                return False, self.error
            if self.passive_start > self.passive_end:
                self.error = "FTP 被动端口范围配置不合法"
                return False, self.error
            try:
                handler = self._build_handler()
                server = ThreadedFTPServer((self.host, self.port), handler)
            except OSError as exc:
                self.error = f"FTP 端口监听失败：{exc}"
                log.error(self.error)
                return False, self.error
            server.app = self
            server.max_cons = max(1, self.max_conn)
            server.max_cons_per_ip = max(0, self.max_conn_per_ip)
            self._server = server
            self._thread = threading.Thread(target=server.serve_forever,
                                            name="ftp-accept", daemon=True)
            self._thread.start()
            self.started_at = time.time()
            self.error = ""
            # 2.1.38：把本实例的会话探针交给回收器（服务停了就摘掉）
            sessionreclaim.register_probe("FTP", self.probe_session)
            # 2.1.52：再把「对端清单」（本实例当前持有的 sid）交过去当第二证据
            # 2.1.58：连同「本实例是否在运行」一起交过去（空清单的判定口径以前置条件为准）
            sessionreclaim.register_peer_list("FTP", self.session_sids, self.is_running)
            db.audit("server_start", path="/",
                     detail=f"FTP 服务启动，监听 {self.host}:{self.port}，"
                            f"明文 {'允许' if self.plain_enabled else '禁止'}")
            log.info("FTP 已启动 %s:%s（明文=%s）", self.host, self.port, self.plain_enabled)
            return True, "FTP 启动成功"

    def stop(self) -> tuple[bool, str]:
        sessionreclaim.unregister_probe("FTP", self.probe_session)
        sessionreclaim.unregister_peer_list("FTP", self.session_sids)
        with self._lock:
            server, self._server = self._server, None
            if server is not None:
                try:
                    server.close_all()
                except Exception:
                    log.exception("关闭 FTP 监听失败")
                db.audit("server_stop", detail="FTP 服务停止")
                log.info("FTP 已停止")
            with self._session_lock:
                for sid in list(self.sessions):
                    limits.unregister(sid)
                self.sessions.clear()
            return True, "已停止" if server is not None else "FTP 服务未运行"

    def is_running(self) -> bool:
        return self._server is not None

    def status(self) -> dict[str, Any]:
        uptime = int(time.time() - self.started_at) if self.is_running() and self.started_at else 0
        days, rem = divmod(max(0, uptime), 86400)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        with self._session_lock:
            count = len(self.sessions)
        return {
            "running": self.is_running(),
            "host": self.host,
            "port": self.port,
            "tls": CERT_PATH.exists() and KEY_PATH.exists(),
            "plain": self.plain_enabled,
            "passive": f"{self.passive_start}-{self.passive_end}",
            "sessions": count,
            "uptime_seconds": uptime,
            "uptime_text": f"{days}天 {hours:02d}:{minutes:02d}:{seconds:02d}",
            "fingerprint": cert_fingerprint(),
            "error": self.error,
        }

    # -------------------------------------------------- 会话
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

    def add_session(self, session: _Session) -> None:
        with self._session_lock:
            self.sessions[session.sid] = session
        limits.register(session.sid, "FTP", session.username,
                        getattr(session, "group_id", 0))

    def remove_session(self, sid: str, session: _Session | None = None) -> None:
        with self._session_lock:
            current = self.sessions.get(sid)
            if current is not None:
                self.sessions.pop(sid, None)
        limits.unregister(sid)

    def session_sids(self) -> list[str]:
        """2.1.52：本实例当前持有的会话 sid 清单（给回收器当第二证据，不是活性判断）。"""
        with self._session_lock:
            return [str(s.sid) for s in self.sessions.values()]

    def probe_session(self, sid: str):
        """2.1.38：这条 FTP 会话还在不在（True=还在 / False=已不在 / None=判断不了）。

        2.1.47：判不在时带原因——`"missing"` 是服务会话表里没有，`"gone"` 是连接真断了。
        """
        with self._session_lock:
            session = self.sessions.get(sid)
        if session is None:
            return "missing"
        handler = getattr(session, "handler", None)
        sock = getattr(handler, "socket", None)
        if sock is None:
            return None
        return "gone" if netcheck.peer_gone(sock) else True

    def count_user_sessions(self, username: str) -> int:
        with self._session_lock:
            return sum(1 for s in self.sessions.values() if s.username == username)

    def online_sessions(self) -> list[dict[str, Any]]:
        with self._session_lock:
            items = list(self.sessions.values())
        return [{
            "sid": s.sid,
            "username": s.username,
            "ip": s.ip,
            "protocol": "FTP",
            "created": s.created,
            "last": s.last,
            "bytes_in": s.bytes_in,
            "bytes_out": s.bytes_out,
            "idle": int(time.time() - s.last),
            "pid": 0,
        } for s in items]

    def kick_session(self, sid: str) -> bool:
        with self._session_lock:
            session = self.sessions.get(sid)
        if not session:
            return False
        try:
            handler = session.handler
            handler.ioloop.call_soon_threadsafe(handler.close)
            return True
        except Exception:
            log.exception("断开 FTP 会话失败 sid=%s", sid)
            return False

    def kick_user(self, username: str) -> int:
        count = 0
        # 2.1.12：踢人时顺手清掉权限缓存，避免「已降权但缓存里还是旧权限」的窗口
        invalidate_perms(username)
        with self._session_lock:
            sids = [sid for sid, s in self.sessions.items() if s.username == username]
        for sid in sids:
            if self.kick_session(sid):
                count += 1
        return count

    # -------------------------------------------------- 容量（1.9.4 统一走 app/storage）
    def group_usage(self, root: str) -> int:
        return storage.used_bytes(root)

    def invalidate_usage(self, root: str = "") -> None:
        storage.invalidate(root)

