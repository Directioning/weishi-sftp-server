"""安全基础件：密码哈希、权限位、路径规整、IP 白名单、防暴力破解。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets
import struct
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger("security")

# 权限位
PERM_READ = 1
PERM_WRITE = 2
PERM_DELETE = 4
PERM_FULL = PERM_READ | PERM_WRITE | PERM_DELETE  # 7，完全控制

USERNAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2 ** 14, r=8, p=1,
                            dklen=32, maxmem=64 * 1024 * 1024)
    return "scrypt$16384$8$1${}${}".format(
        base64.b64encode(salt).decode(), base64.b64encode(digest).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(hash_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n), r=int(r),
                                p=int(p), dklen=len(expected), maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def generate_totp_secret() -> str:
    """生成 Base32 的 160 位 TOTP 密钥。"""
    raw = secrets.token_bytes(20)
    return base64.b32encode(raw).decode("ascii").rstrip("=")


def _totp_hotp(secret: str, step: int, digits: int = 6) -> str:
    padded = secret + "=" * ((8 - len(secret) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", int(step)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def totp_step(timestamp: float | None = None, period: int = 30) -> int:
    return int((time.time() if timestamp is None else timestamp) // period)


def totp_code(secret: str, timestamp: float | None = None, period: int = 30) -> str:
    return _totp_hotp(secret, totp_step(timestamp, period))


def verify_totp(secret: str, code: str, window: int = 1, period: int = 30,
                timestamp: float | None = None) -> int | None:
    """验证 6 位动态码，返回匹配的时间步；失败返回 None。"""
    code = re.sub(r"\s+", "", code or "")
    if not re.fullmatch(r"\d{6}", code):
        return None
    now = totp_step(timestamp, period)
    for offset in range(-window, window + 1):
        step = now + offset
        if hmac.compare_digest(_totp_hotp(secret, step), code):
            return step
    return None


def totp_uri(secret: str, account: str, issuer: str = "WeishiFTP") -> str:
    from urllib.parse import quote
    label = quote(f"{issuer}:{account}", safe="")
    return (f"otpauth://totp/{label}?secret={secret}&issuer={quote(issuer)}"
            f"&algorithm=SHA1&digits=6&period=30")


class SecretCryptoError(Exception):
    """敏感字段加解密失败（不留明文兜底）。"""


def _fernet():
    """取 Fernet 实例。

    2.1.12（审查 P1-8）：`secret.key` 不存在时**先生成再加密**，不再退化成固定口令
    `b"weishi"`——那个兜底是公开常量，等于把 TOTP 种子当成明文存。
    """
    from cryptography.fernet import Fernet
    from .config import SECRET_KEY_PATH
    if SECRET_KEY_PATH.exists():
        raw = SECRET_KEY_PATH.read_bytes()
    else:
        raw = load_or_create_secret(SECRET_KEY_PATH)
        log.warning("secret.key 不存在，已生成新密钥用于加密敏感字段：%s", SECRET_KEY_PATH)
    key = base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
    return Fernet(key)


def encrypt_secret(text: str) -> str:
    """加密敏感字段。失败直接抛错，绝不把明文写进数据库。"""
    if not text:
        return ""
    try:
        return "enc:" + _fernet().encrypt(text.encode("utf-8")).decode("ascii")
    except Exception as exc:  # noqa: BLE001 - 一律拒绝落明文
        raise SecretCryptoError(f"敏感字段加密失败：{type(exc).__name__}") from exc


def decrypt_secret(text: str) -> str:
    if not text or not text.startswith("enc:"):
        return text or ""
    try:
        return _fernet().decrypt(text[4:].encode("ascii")).decode("utf-8")
    except Exception:  # noqa: BLE001 - 密钥换代后历史值读不出，按空处理并告警
        log.warning("敏感字段解密失败（secret.key 可能已更换）", exc_info=True)
        return ""


def check_password_policy(password: str, min_len: int) -> str | None:
    if len(password) > 128:
        return "密码长度不能超过 128 位"
    if len(password) < min_len:
        return f"密码长度至少 {min_len} 位"
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "密码需同时包含字母和数字"
    return None


def valid_username(name: str) -> bool:
    return bool(USERNAME_RE.match(name or ""))


def parse_permissions(text: str | int | None) -> int:
    """把中文/英文权限描述解析为权限位；无法识别时抛 ValueError。"""
    if isinstance(text, int):
        return text & PERM_FULL
    if text is None:
        return 0
    raw = str(text).strip().lower()
    if not raw:
        return 0
    if raw.isdigit():
        return int(raw) & PERM_FULL
    if raw in {"full", "all", "完全控制", "完全", "读写删", "读写执行"}:
        return PERM_FULL
    if raw in {"none", "无", "只读目录", "禁止"}:
        return 0

    bits = 0
    matched = False
    tokens = re.split(r"[,，、;；/\s|+]+", raw)
    for token in tokens:
        if not token:
            continue
        if token in {"r", "read", "读", "读取", "下载", "只读"}:
            bits |= PERM_READ
            matched = True
        elif token in {"w", "write", "写", "写入", "上传", "修改"}:
            bits |= PERM_WRITE
            matched = True
        elif token in {"d", "del", "delete", "删", "删除"}:
            bits |= PERM_DELETE
            matched = True
        elif token in {"full", "all", "完全控制", "完全"}:
            bits |= PERM_FULL
            matched = True
        elif token in {"rw", "读写"}:
            bits |= PERM_READ | PERM_WRITE
            matched = True
        elif token in {"wd", "写删"}:
            bits |= PERM_WRITE | PERM_DELETE
            matched = True
        elif token in {"rd", "读删"}:
            bits |= PERM_READ | PERM_DELETE
            matched = True
    if not matched:
        raise ValueError(f"无法识别的权限：{text}")
    return bits


def perm_text(perms: int) -> str:
    perms &= PERM_FULL
    if perms == PERM_FULL:
        return "完全控制"
    if perms == 0:
        return "无权限"
    names = []
    if perms & PERM_READ:
        names.append("读")
    if perms & PERM_WRITE:
        names.append("写")
    if perms & PERM_DELETE:
        names.append("删")
    return "、".join(names)


def perm_badges(perms: int) -> list[str]:
    perms &= PERM_FULL
    if perms == PERM_FULL:
        return ["完全控制"]
    if perms == 0:
        return ["无权限"]
    out = []
    if perms & PERM_READ:
        out.append("读")
    if perms & PERM_WRITE:
        out.append("写")
    if perms & PERM_DELETE:
        out.append("删")
    return out


def effective_perms(user: dict) -> int:
    if not user:
        return 0
    if user.get("perm_mode") == "custom":
        return int(user.get("permissions") or 0) & PERM_FULL
    return int(user.get("group_permissions") or 0) & PERM_FULL


def has_perm(perms: int, bit: int) -> bool:
    return bool((perms & PERM_FULL) & bit)


def normalize_virtual_path(path: str) -> str:
    """把客户端路径转为以 / 开头的虚拟绝对路径，'..' 不会逃出根。"""
    p = (path or "/").replace("\\", "/")
    if "\x00" in p:
        raise ValueError("非法路径")
    parts: list[str] = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    return "/" + "/".join(parts)


def contains_traversal(path: str) -> bool:
    p = (path or "").replace("\\", "/")
    return "\x00" in p or ".." in p.split("/")


def ip_allowed(allowlist: str, ip: str) -> bool:
    """allowlist 为空表示不限制；支持逗号/空格/换行分隔的 IP 或 CIDR。"""
    if not allowlist or not allowlist.strip():
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    for item in re.split(r"[,，;；\s]+", allowlist.strip()):
        if not item:
            continue
        try:
            net = ipaddress.ip_network(item, strict=False)
        except ValueError:
            log.debug("security.py:262 except ValueError:", exc_info=True)
            continue
        if addr in net:
            return True
    return False


class AdmissionGuard:
    """TCP 准入限流：在 SSH 握手前限制未认证连接，避免线程与 scrypt 被洪水打满。"""

    def __init__(self, per_ip_getter, global_getter, per_min_getter):
        self._lock = threading.Lock()
        self._per_ip_getter = per_ip_getter
        self._global_getter = global_getter
        self._per_min_getter = per_min_getter
        self._active: dict[str, int] = {}
        self._active_total = 0
        self._recent: dict[str, list[float]] = {}
        self._last_sweep = 0.0

    def _sweep(self, now: float) -> None:
        if now - self._last_sweep < 5:
            return
        self._last_sweep = now
        for ip, stamps in list(self._recent.items()):
            fresh = [t for t in stamps if now - t < 60]
            if fresh:
                self._recent[ip] = fresh
            else:
                self._recent.pop(ip, None)

    def acquire(self, ip: str) -> tuple[bool, str]:
        now = time.time()
        with self._lock:
            self._sweep(now)
            per_ip = max(1, int(self._per_ip_getter() or 8))
            global_max = max(1, int(self._global_getter() or 64))
            per_min = max(1, int(self._per_min_getter() or 60))
            if self._active_total >= global_max:
                return False, "全局未认证连接已达上限"
            if self._active.get(ip, 0) >= per_ip:
                return False, "单 IP 未认证连接已达上限"
            stamps = [t for t in self._recent.get(ip, []) if now - t < 60]
            if len(stamps) >= per_min:
                return False, "单 IP 新建连接频率超限"
            stamps.append(now)
            self._recent[ip] = stamps
            self._active[ip] = self._active.get(ip, 0) + 1
            self._active_total += 1
            return True, ""

    def release(self, ip: str) -> None:
        with self._lock:
            n = self._active.get(ip, 0)
            if n <= 1:
                self._active.pop(ip, None)
            else:
                self._active[ip] = n - 1
            self._active_total = max(0, self._active_total - 1)

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {"active": self._active_total, "ips": len(self._active)}


class LoginGuard:
    """IP 封禁 + 账号锁定；IP 封禁持久化到 SQLite，支持递增封禁时长。"""

    def __init__(self, threshold_getter, ban_minutes_getter,
                 account_threshold_getter, account_minutes_getter,
                 scope: str = "sftp"):
        self._lock = threading.Lock()
        self._scope = scope
        self._ip_fail: dict[str, list[float]] = {}
        self._ip_ban_until: dict[str, float] = {}
        self._ip_ban_meta: dict[str, dict] = {}
        self._ip_strikes: dict[str, int] = {}
        self._acct_fail: dict[str, int] = {}
        self._acct_last: dict[str, float] = {}
        self._acct_lock_until: dict[str, float] = {}
        self._acct_lock_meta: dict[str, dict] = {}
        self._permanent: dict[str, dict] = {}
        self._last_sweep = 0.0
        self._threshold = threshold_getter
        self._ban_minutes = ban_minutes_getter
        self._acct_threshold = account_threshold_getter
        self._acct_minutes = account_minutes_getter
        self._load_persisted()

    def _load_persisted(self) -> None:
        """从 SQLite 恢复封禁与历史递增次数；数据库尚未初始化时静默跳过。"""
        try:
            from . import database as db
            rows = db.load_security_bans(self._scope)
        except Exception as exc:
            log.debug("读取持久化封禁失败：%s", exc)
            return
        now = time.time()
        for row in rows:
            ip = str(row.get("ip") or "")
            if not ip:
                continue
            strikes = max(1, int(row.get("strikes") or 1))
            self._ip_strikes[ip] = strikes
            permanent = bool(row.get("permanent"))
            until = float(row.get("until") or 0)
            if not permanent and until <= now:
                # 进程异常退出时防火墙规则可能残留；启动时补一次解封
                threading.Thread(target=self._firewall_unblock, args=(ip,),
                                 name="fw-unblock", daemon=True).start()
                continue
            self._ip_ban_until[ip] = 0.0 if permanent else until
            self._ip_ban_meta[ip] = {
                "banned_at": float(row.get("banned_at") or now),
                "until": 0.0 if permanent else until,
                "failures": int(row.get("failures") or 0),
                "username": str(row.get("username") or ""),
                "strikes": strikes,
                "permanent": permanent,
            }
        try:
            from . import database as db
            for row in db.load_permanent_bans():
                ip = str(row.get("ip") or "")
                if ip:
                    self._permanent[ip] = dict(row)
        except Exception as exc:
            log.debug("读取永久封禁池失败：%s", exc)

    def add_permanent(self, ip: str, reason: str = "", created_by: str = "admin") -> tuple[bool, str]:
        """加入永久封禁池；返回 (成功, 消息)。"""
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            return False, "IP 地址格式不正确"
        if addr.is_loopback or addr.is_unspecified:
            return False, "不能永久封禁本机回环或未指定地址"
        from . import database as db
        db.add_permanent_ban(ip, reason.strip()[:200], created_by)
        with self._lock:
            self._permanent[ip] = {"ip": ip, "reason": reason, "created_by": created_by,
                                  "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
        threading.Thread(target=self._firewall_block, args=(ip,), name="fw-block",
                         daemon=True).start()
        db.audit("permanent_ban", username=created_by, ip=ip,
                 detail=f"加入永久封禁池：{reason or '手动添加'}")
        return True, "已加入永久封禁池"

    def remove_permanent(self, ip: str, created_by: str = "admin") -> tuple[bool, str]:
        from . import database as db
        db.remove_permanent_ban(ip)
        with self._lock:
            self._permanent.pop(ip, None)
            # 自动升级进来的 IP 还带着普通封禁状态，手动解封时必须一并清掉
            self._ip_ban_until.pop(ip, None)
            self._ip_ban_meta.pop(ip, None)
            self._ip_fail.pop(ip, None)
            self._ip_strikes.pop(ip, None)
        try:
            db.delete_security_ban(self._scope, ip)
        except Exception:
            log.debug("security.py:422 except Exception:", exc_info=True)
        threading.Thread(target=self._firewall_unblock, args=(ip,), name="fw-unblock",
                         daemon=True).start()
        db.audit("permanent_release", username=created_by, ip=ip, detail="从永久封禁池解封")
        return True, "已从永久封禁池解封"

    def permanent_entries(self) -> list[dict]:
        with self._lock:
            return [dict(item) for item in self._permanent.values()]

    def _purge_expired(self, now: float) -> None:
        """调用方必须已持有 self._lock。"""
        for ip, until in list(self._ip_ban_until.items()):
            meta = self._ip_ban_meta.get(ip, {})
            if meta.get("permanent"):
                continue
            if until <= now:
                self._ip_ban_until.pop(ip, None)
                self._ip_ban_meta.pop(ip, None)
                threading.Thread(target=self._firewall_unblock, args=(ip,),
                                 name="fw-unblock", daemon=True).start()
        for key, until in list(self._acct_lock_until.items()):
            if until <= now:
                self._acct_lock_until.pop(key, None)
                self._acct_lock_meta.pop(key, None)

    def _sweep(self, now: float) -> None:
        """调用方必须已持有 self._lock；清理长期无活动来源，避免内存被撑大。"""
        if now - self._last_sweep < 60:
            return
        self._last_sweep = now
        window = 600
        for ip, stamps in list(self._ip_fail.items()):
            fresh = [t for t in stamps if now - t < window]
            if fresh:
                self._ip_fail[ip] = fresh
            else:
                self._ip_fail.pop(ip, None)
        for key, last in list(self._acct_last.items()):
            if now - last >= window and self._acct_lock_until.get(key, 0) <= now:
                self._acct_last.pop(key, None)
                self._acct_fail.pop(key, None)
        # 极端情况下仍限制表规模，优先丢弃最早记录
        if len(self._ip_fail) > 4096:
            for ip, _stamps in sorted(self._ip_fail.items(),
                                      key=lambda item: max(item[1] or [0]))[:len(self._ip_fail) - 4096]:
                self._ip_fail.pop(ip, None)
        if len(self._acct_last) > 4096:
            for key, _last in sorted(self._acct_last.items(),
                                     key=lambda item: item[1])[:len(self._acct_last) - 4096]:
                if self._acct_lock_until.get(key, 0) <= now:
                    self._acct_last.pop(key, None)
                    self._acct_fail.pop(key, None)

    def is_banned(self, ip: str) -> tuple[bool, int]:
        with self._lock:
            if ip in self._permanent:
                return True, -1
            meta = self._ip_ban_meta.get(ip, {})
            if meta.get("permanent"):
                return True, -1
            until = self._ip_ban_until.get(ip, 0)
            if until > time.time():
                return True, int(until - time.time()) + 1
            if until:
                self._ip_ban_until.pop(ip, None)
                self._ip_ban_meta.pop(ip, None)
                threading.Thread(target=self._firewall_unblock, args=(ip,),
                                 name="fw-unblock", daemon=True).start()
            return False, 0

    def _acct_key(self, username: str, ip: str = "") -> str:
        """账号锁定键：默认按“账号+来源 IP”，避免多 IP 攻击把正常账号全局锁死。"""
        raw = (username or "").lower()
        try:
            from . import database as db
            scope = db.get_setting("account_lock_scope", "account_ip")
        except Exception:
            scope = "account_ip"
        if scope == "account" or not ip:
            return raw
        return f"{raw}|{(ip or '').lower()}"

    def account_locked(self, username: str, ip: str = "") -> tuple[bool, int]:
        key = self._acct_key(username, ip)
        with self._lock:
            until = self._acct_lock_until.get(key, 0)
            if until > time.time():
                return True, int(until - time.time()) + 1
            if until:
                self._acct_lock_until.pop(key, None)
                self._acct_lock_meta.pop(key, None)
            return False, 0

    def _ban_duration(self, strikes: int) -> tuple[int, bool]:
        """首次用设置值，之后 1 小时 / 24 小时 / 7 天 / 永久。"""
        base = max(1, int(self._ban_minutes() or 15))
        try:
            from . import database as db
            if db.get_setting("ban_escalate", "1") != "1":
                return base, False
        except Exception:
            log.debug("security.py:524 except Exception:", exc_info=True)
        if strikes <= 1:
            return base, False
        if strikes == 2:
            return max(base, 60), False
        if strikes == 3:
            return max(base, 1440), False
        if strikes == 4:
            return max(base, 10080), False
        return 0, True

    def _persist_ip_ban(self, ip: str, strikes: int, failures: int, banned_at: float,
                        until: float, permanent: bool, username: str) -> None:
        try:
            from . import database as db
            db.upsert_security_ban(self._scope, ip, strikes, failures, banned_at,
                                   until, permanent, username, "自动封禁")
        except Exception as exc:
            log.warning("写入持久化封禁失败 ip=%s：%s", ip, exc)

    def _firewall_block(self, ip: str) -> None:
        if self._scope != "sftp":
            return
        try:
            from . import database as db
            from . import firewall
            if db.get_setting("firewall_auto_block", "1") != "1":
                return
            ports = [db.get_int_setting("sftp_port", 2222)]
            ftp_port = db.get_int_setting("ftp_port", 21)
            if db.get_setting("ftp_enabled", "0") == "1" and ftp_port not in ports:
                ports.append(ftp_port)
            # FTP 的数据通道同样要挡，否则被封的 IP 仍能连被动端口
            specs = [str(p) for p in ports]
            if db.get_setting("ftp_enabled", "0") == "1":
                p_start = db.get_int_setting("ftp_passive_start", 30000)
                p_end = db.get_int_setting("ftp_passive_end", 30009)
                if p_end < p_start:
                    p_start, p_end = p_end, p_start
                specs.append(f"{p_start}-{p_end}" if p_end > p_start else str(p_start))
            spec = ",".join(dict.fromkeys(specs))
            ok, msg = firewall.block_ip(ip, spec)
            verified, verify_msg = firewall.verify_block(ip, spec) if ok else (False, msg)
            verified_all = verified
            ok = ok and verified
            msgs = [f"{spec}: {verify_msg if ok else msg}"]
            verify_msg = "；".join(msgs)
            db.set_settings({
                "firewall_last_check": f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} {ip} {'' if verified_all else 'FAIL'}",
                "firewall_last_message": verify_msg[:200],
            })
            db.audit("firewall_check", ip=ip,
                     detail=f"{'通过' if verified_all else '失败'}：{verify_msg}",
                     success=verified_all)
            if verified_all:
                log.info("已写入 Windows 防火墙封禁：%s", ip)
            else:
                log.warning("防火墙封禁未生效 ip=%s：%s", ip, verify_msg)
        except Exception as exc:
            log.warning("防火墙封禁异常 ip=%s：%s", ip, exc)
            try:
                from . import database as db
                db.audit("firewall_check", ip=ip, detail=f"异常：{exc}", success=False)
            except Exception:
                log.debug("security.py:588 except Exception:", exc_info=True)

    def _firewall_unblock(self, ip: str) -> None:
        if self._scope != "sftp":
            return
        try:
            from . import firewall
            firewall.unblock_ip(ip)
        except Exception as exc:
            log.warning("解除防火墙封禁异常 ip=%s：%s", ip, exc)

    def record_failure(self, ip: str, username: str) -> None:
        now = time.time()
        window = 600
        acct_key = self._acct_key(username, ip)
        with self._lock:
            self._sweep(now)
            fails = [t for t in self._ip_fail.get(ip, []) if now - t < window]
            fails.append(now)
            self._ip_fail[ip] = fails
            if len(fails) >= max(1, self._threshold()):
                strikes = self._ip_strikes.get(ip, 0) + 1
                self._ip_strikes[ip] = strikes
                minutes, permanent = self._ban_duration(strikes)
                until = 0.0 if permanent else now + minutes * 60
                self._ip_ban_until[ip] = until
                self._ip_ban_meta[ip] = {
                    "banned_at": now,
                    "until": until,
                    "failures": len(fails),
                    "username": username or "",
                    "strikes": strikes,
                    "permanent": permanent,
                }
                self._ip_fail[ip] = []
                self._persist_ip_ban(ip, strikes, len(fails), now, until, permanent,
                                     username or "")
                if permanent:
                    try:
                        addr = ipaddress.ip_address(ip)
                        promotable = not (addr.is_loopback or addr.is_unspecified)
                    except ValueError:
                        promotable = False
                    # 自动升级到永久封禁时，同步放进“永久封禁 IP 池”，
                    # 这样后台能看到来源、原因，并且只能手动解封。
                    auto_reason = f"自动升级：第 {strikes} 次触发封禁（累计失败 {len(fails)} 次）"
                    if promotable:
                        try:
                            from . import database as db
                            db.add_permanent_ban(ip, auto_reason, "自动封禁")
                        except Exception as exc:
                            log.warning("自动加入永久池失败 ip=%s：%s", ip, exc)
                        self._permanent[ip] = {
                            "ip": ip,
                            "reason": auto_reason,
                            "created_by": "自动封禁",
                            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        }
                        from . import database as db
                        db.audit("permanent_ban", username="自动封禁", ip=ip,
                                 detail=f"{auto_reason}，已进入永久封禁池")
                threading.Thread(target=self._firewall_block, args=(ip,),
                                 name="fw-block", daemon=True).start()
                from . import database as db
                level = "永久" if permanent else (
                    f"{minutes} 分钟" if minutes < 60 else f"{minutes // 60} 小时")
                db.audit("ip_ban", username=username, ip=ip,
                         detail=f"失败 {len(fails)} 次，第 {strikes} 次封禁（{level}）")
            key = acct_key
            if key:
                self._acct_fail[key] = self._acct_fail.get(key, 0) + 1
                self._acct_last[key] = now
                if self._acct_fail[key] >= max(1, self._acct_threshold()):
                    until = now + max(1, self._acct_minutes()) * 60
                    self._acct_lock_until[key] = until
                    self._acct_lock_meta[key] = {
                        "username": username,
                        "ip": ip or "",
                        "banned_at": now,
                        "until": until,
                        "failures": self._acct_fail[key],
                    }
                    self._acct_fail[key] = 0
                    from . import database as db
                    db.audit("account_lock", username=username, ip=ip,
                             detail=f"失败 {self._acct_lock_meta[key]['failures']} 次，自动锁定")

    def record_success(self, ip: str, username: str) -> None:
        acct_key = self._acct_key(username, ip)
        with self._lock:
            now = time.time()
            self._ip_fail.pop(ip, None)
            self._ip_strikes.pop(ip, None)
            if self._ip_ban_until.get(ip, 0) <= now:
                self._ip_ban_meta.pop(ip, None)
            key = acct_key
            self._acct_fail.pop(key, None)
            self._acct_last.pop(key, None)
            if self._acct_lock_until.get(key, 0) <= now:
                self._acct_lock_meta.pop(key, None)
        try:
            from . import database as db
            db.delete_security_ban(self._scope, ip)
        except Exception:
            log.debug("security.py:692 except Exception:", exc_info=True)

    def reset_ip(self, ip: str) -> None:
        with self._lock:
            self._ip_ban_until.pop(ip, None)
            self._ip_ban_meta.pop(ip, None)
            self._ip_fail.pop(ip, None)
            self._ip_strikes.pop(ip, None)
        try:
            from . import database as db
            db.delete_security_ban(self._scope, ip)
        except Exception:
            log.debug("security.py:704 except Exception:", exc_info=True)
        threading.Thread(target=self._firewall_unblock, args=(ip,),
                         name="fw-unblock", daemon=True).start()

    def reset_account(self, username: str) -> None:
        raw = (username or "").lower()
        with self._lock:
            keys = [k for k in self._acct_lock_until
                    if k == raw or k.startswith(raw + "|")]
            for key in keys:
                self._acct_lock_until.pop(key, None)
                self._acct_lock_meta.pop(key, None)
            keys = [k for k in self._acct_fail if k == raw or k.startswith(raw + "|")]
            for key in keys:
                self._acct_fail.pop(key, None)
                self._acct_last.pop(key, None)

    def clear_ips(self) -> int:
        """解除全部自动 IP 封禁；手动永久封禁池保留，返回本次清除数量。"""
        with self._lock:
            now = time.time()
            ips = [ip for ip, until in self._ip_ban_until.items()
                   if not self._ip_ban_meta.get(ip, {}).get("permanent") and until > now]
            auto_permanent = [ip for ip, meta in self._ip_ban_meta.items()
                              if meta.get("permanent") and ip not in self._permanent]
            count = len(ips) + len(auto_permanent)
            self._ip_ban_until.clear()
            self._ip_ban_meta.clear()
            self._ip_fail.clear()
            self._ip_strikes.clear()
        try:
            from . import database as db
            db.clear_security_bans(self._scope)
        except Exception:
            log.debug("security.py:738 except Exception:", exc_info=True)
        for ip in set(ips) | set(auto_permanent):
            threading.Thread(target=self._firewall_unblock, args=(ip,),
                             name="fw-unblock", daemon=True).start()
        return count

    def clear_accounts(self) -> int:
        """解除全部账号锁定，返回本次清除的有效锁定数量。"""
        with self._lock:
            now = time.time()
            count = sum(1 for until in self._acct_lock_until.values() if until > now)
            self._acct_lock_until.clear()
            self._acct_lock_meta.clear()
            self._acct_fail.clear()
            self._acct_last.clear()
            return count

    def entries(self) -> dict[str, list[dict]]:
        """返回当前仍有效的 IP 封禁和账号锁定明细，供管理台展示/解除。"""
        with self._lock:
            now = time.time()
            self._sweep(now)
            self._purge_expired(now)
            ips = []
            for ip, until in sorted(self._ip_ban_until.items(),
                                    key=lambda item: item[1], reverse=True):
                if ip in self._permanent:
                    # 已经升级到永久池的 IP 只在永久池展示，避免两个列表重复且解封逻辑冲突
                    continue
                meta = self._ip_ban_meta.get(ip, {})
                permanent = bool(meta.get("permanent"))
                ips.append({
                    "ip": ip,
                    "username": meta.get("username", ""),
                    "failures": int(meta.get("failures", 0)),
                    "strikes": int(meta.get("strikes", 1)),
                    "banned_at": float(meta.get("banned_at", 0)),
                    "until": float(until),
                    "permanent": permanent,
                    "remaining": -1 if permanent else max(0, int(until - now) + 1),
                })
            accounts = []
            for key, until in sorted(self._acct_lock_until.items(),
                                     key=lambda item: item[1], reverse=True):
                meta = self._acct_lock_meta.get(key, {})
                accounts.append({
                    "username": meta.get("username") or key.split("|", 1)[0],
                    "ip": meta.get("ip") or (key.split("|", 1)[1] if "|" in key else ""),
                    "failures": int(meta.get("failures", 0)),
                    "banned_at": float(meta.get("banned_at", 0)),
                    "until": float(until),
                    "remaining": max(0, int(until - now) + 1),
                })
            return {"ips": ips, "accounts": accounts}

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            now = time.time()
            return {
                "banned_ips": sum(1 for ip, t in self._ip_ban_until.items()
                                  if self._ip_ban_meta.get(ip, {}).get("permanent") or t > now),
                "locked_accounts": sum(1 for t in self._acct_lock_until.values() if t > now),
            }


def load_or_create_secret(path: Path) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        return path.read_bytes()
    data = secrets.token_bytes(48)
    path.write_bytes(data)
    if os.name != "nt":
        os.chmod(path, 0o600)
    return data
