"""备份包可选口令加密（2.1.12 / 审查 P0-2）。

动机
----
普通备份包是一个明文 zip：里面的 `secret.key`、`host.key`、`sftp.db`（含账号口令哈希、
TOTP 种子密文）都能被直接读出来，包一旦被拷走就等于拿到管理员凭证。手工导出的包经常
要放 U 盘、走网盘、发给同事，所以需要一条「拿不到口令就打不开」的路。

设计取舍
--------
- **不加密 zip，而是整包套一层 AEAD 容器**。只加密 zip 里的文件没用：
  文件名、目录结构、修改时间仍然泄露，manifest 也会留在外面。
- **只留最小明文头**：格式标识、KDF 参数与盐、分块大小、明文长度与摘要、
  程序版本与生成时间。**清单、账号数量、主机名等一律进加密区**。
- **明文头整体作为 AAD**：改一个字节（换盐、改分块大小、改时间）都会让解包直接失败。
- **每个分块单独带序号作 AAD**：乱序、重排、截断都会被 GCM 标签打掉。
- **口令错必须在碰数据之前失败**：第一块的 GCM 标签校验就是口令校验，
  解不出就直接抛错，不会写出半截明文、也不会改动任何现有文件。
- **KDF 用标准库 scrypt**（n=2^16, r=8, p=1，约 64 MB 内存），参数写进明文头，
  将来可以无损提高强度；对端读头按参数算密钥，不写死。

**为什么自动备份不加密**：恢复需要 `secret.key`，所以它必须在包里；而自动备份的口令
只能存在本机 `settings` 表里，`settings` 又是由 `secret.key` 加密的——离线拿到包的人
可以顺着这条链把口令解出来，属于循环保护。所以自动备份保持明文（文件名带 `-plain`、
管理台挂红条），只有手工导出支持口令加密。
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
from typing import Any

MAGIC = b"WFTBENC1"
FORMAT = "weishi-sftp-backup-enc"
ENC_VERSION = 1
CIPHER = "AES-256-GCM"
CHUNK = 1024 * 1024              # 1 MiB 分块，流式处理，不做整包一次性加密
NONCE = 12
TAG = 16
MAX_HEADER = 64 * 1024
# 口令派生默认参数（约 64 MB），写进明文头，读端以头为准
KDF_NAME = "scrypt"
KDF_N = 1 << 16
KDF_R = 8
KDF_P = 1
KDF_DKLEN = 32
# 读端上限：防止恶意头把 KDF 参数调成 2^30 直接把内存吃光
KDF_MAX_N = 1 << 18
KDF_MAX_R = 16
KDF_MAX_P = 4
MAX_PLAIN = 16 * 1024 * 1024 * 1024   # 明文上限 16 GB，超过直接拒（正常备份远小于此）

MIN_PASSWORD = 8


class BackupCryptoError(Exception):
    """加密包格式错误、口令错误或数据损坏。"""


def is_encrypted(blob: bytes) -> bool:
    return bool(blob) and blob[:len(MAGIC)] == MAGIC


def _derive(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    if not password:
        raise BackupCryptoError("没有填写口令。")
    if n > KDF_MAX_N or r > KDF_MAX_R or p > KDF_MAX_P or not (1 <= dklen <= 64):
        raise BackupCryptoError("备份包的密钥派生参数超出允许范围，已拒绝处理。")
    maxmem = 128 * n * r + 16 * 1024 * 1024
    try:
        return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                              dklen=dklen, maxmem=maxmem)
    except (ValueError, MemoryError) as exc:
        raise BackupCryptoError(f"密钥派生失败：{exc}")


def _aesgcm(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception as exc:  # noqa: BLE001
        raise BackupCryptoError(f"缺少加密组件（cryptography）：{type(exc).__name__}")
    return AESGCM(key)


def encrypt_blob(plain: bytes, password: str, app_version: str = "",
                 created_at: str = "") -> bytes:
    """把明文备份字节流封进口令保护的容器。password 至少 8 位。"""
    if not plain:
        raise BackupCryptoError("待加密的数据为空。")
    if len(password or "") < MIN_PASSWORD:
        raise BackupCryptoError(f"备份口令至少 {MIN_PASSWORD} 位。")
    salt = os.urandom(16)
    header: dict[str, Any] = {
        "format": FORMAT,
        "enc_version": ENC_VERSION,
        "cipher": CIPHER,
        "kdf": {"name": KDF_NAME, "n": KDF_N, "r": KDF_R, "p": KDF_P,
                "dklen": KDF_DKLEN, "salt": salt.hex()},
        "chunk": CHUNK,
        "plain_size": len(plain),
        "plain_sha256": hashlib.sha256(plain).hexdigest(),
        "app_version": app_version,
        "created_at": created_at,
        "note": "口令保护的备份包；口令错误时不会解出任何内容。",
    }
    header_bytes = json.dumps(header, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode("utf-8")
    if len(header_bytes) > MAX_HEADER:
        raise BackupCryptoError("加密头过大，已中止。")
    frame = MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes
    key = _derive(password, salt, KDF_N, KDF_R, KDF_P, KDF_DKLEN)
    aead = _aesgcm(key)

    out = bytearray(frame)
    index = 0
    view = memoryview(plain)
    for offset in range(0, len(plain), CHUNK):
        chunk = view[offset:offset + CHUNK]
        nonce = os.urandom(NONCE)
        aad = frame + struct.pack(">I", index)
        sealed = aead.encrypt(nonce, bytes(chunk), aad)
        out += struct.pack(">I", len(nonce) + len(sealed))
        out += nonce
        out += sealed
        index += 1
    return bytes(out)


def read_header(blob: bytes) -> dict[str, Any]:
    """只读明文头，不派生密钥、不解密；给管理台展示「这是加密包」用。"""
    if not is_encrypted(blob):
        raise BackupCryptoError("不是加密备份包。")
    if len(blob) < len(MAGIC) + 4:
        raise BackupCryptoError("加密备份包被截断（没有文件头）。")
    hlen = struct.unpack(">I", blob[len(MAGIC):len(MAGIC) + 4])[0]
    if hlen <= 0 or hlen > MAX_HEADER or len(blob) < len(MAGIC) + 4 + hlen:
        raise BackupCryptoError("加密备份包的文件头长度不合法。")
    raw = blob[len(MAGIC) + 4:len(MAGIC) + 4 + hlen]
    try:
        header = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise BackupCryptoError("加密备份包的文件头已损坏。")
    if header.get("format") != FORMAT:
        raise BackupCryptoError("加密备份包的格式标识不匹配。")
    return header


def decrypt_blob(blob: bytes, password: str) -> bytes:
    """解出口令保护的备份明文；口令错误抛 BackupCryptoError，不产生任何输出。"""
    header = read_header(blob)
    if int(header.get("enc_version") or 0) != ENC_VERSION:
        raise BackupCryptoError("加密备份包版本不受支持，请升级程序。")
    if (header.get("cipher") or "") != CIPHER:
        raise BackupCryptoError("加密算法不受支持。")
    kdf = header.get("kdf") or {}
    try:
        salt = bytes.fromhex(str(kdf.get("salt") or ""))
    except ValueError:
        raise BackupCryptoError("加密头里的盐值损坏。")
    if len(salt) < 8:
        raise BackupCryptoError("加密头里的盐值过短。")
    try:
        n = int(kdf.get("n") or 0)
        r = int(kdf.get("r") or 0)
        p = int(kdf.get("p") or 0)
        dklen = int(kdf.get("dklen") or 0)
    except (TypeError, ValueError):
        raise BackupCryptoError("加密头里的密钥派生参数损坏。")
    plain_size = int(header.get("plain_size") or 0)
    if plain_size <= 0 or plain_size > MAX_PLAIN:
        raise BackupCryptoError("加密头里的明文长度不合法。")
    chunk_size = int(header.get("chunk") or CHUNK)
    if chunk_size <= 0 or chunk_size > 16 * 1024 * 1024:
        raise BackupCryptoError("加密头里的分块大小不合法。")

    hlen = struct.unpack(">I", blob[len(MAGIC):len(MAGIC) + 4])[0]
    frame = blob[:len(MAGIC) + 4 + hlen]
    key = _derive(password, salt, n, r, p, dklen)
    aead = _aesgcm(key)

    out = bytearray()
    pos = len(frame)
    index = 0
    total = len(blob)
    while pos < total:
        if pos + 4 > total:
            raise BackupCryptoError("加密备份包被截断（分块头不完整）。")
        clen = struct.unpack(">I", blob[pos:pos + 4])[0]
        pos += 4
        if clen < NONCE + TAG or pos + clen > total:
            raise BackupCryptoError("加密备份包被截断或分块长度不合法。")
        nonce = blob[pos:pos + NONCE]
        sealed = blob[pos + NONCE:pos + clen]
        pos += clen
        aad = frame + struct.pack(">I", index)
        try:
            piece = aead.decrypt(nonce, sealed, aad)
        except Exception:  # noqa: BLE001 - InvalidTag 一律按口令错处理
            raise BackupCryptoError(
                "口令错误，或备份包已损坏；未解出任何内容，现有数据未改动。")
        out += piece
        if len(out) > plain_size:
            raise BackupCryptoError("解密结果超出头里声明的长度，已中止。")
        index += 1
    if len(out) != plain_size:
        raise BackupCryptoError("解密结果长度与文件头不符，备份包可能被截断。")
    if hashlib.sha256(bytes(out)).hexdigest() != str(header.get("plain_sha256") or ""):
        raise BackupCryptoError("解密结果摘要不匹配，备份包已损坏。")
    return bytes(out)


def describe(blob: bytes) -> dict[str, Any]:
    """给管理台用的概述（只读明文头）。"""
    try:
        header = read_header(blob)
    except BackupCryptoError as exc:
        return {"encrypted": is_encrypted(blob), "ok": False, "error": str(exc)}
    kdf = header.get("kdf") or {}
    return {
        "encrypted": True,
        "ok": True,
        "cipher": header.get("cipher", ""),
        "kdf": kdf.get("name", ""),
        "plain_size": int(header.get("plain_size") or 0),
        "app_version": header.get("app_version", ""),
        "created_at": header.get("created_at", ""),
    }
