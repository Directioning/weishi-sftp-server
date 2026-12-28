"""备份包加密容器（2.1.12 建立，2.1.14 升级为信封加密）。

动机
----
普通备份包是一个明文 zip：里面的 `host.key`、`sftp.db`（含账号口令哈希、TOTP 种子密文）
都能被直接读出来，包一旦被拷走就等于拿到管理员凭证。手工导出的包经常要放 U 盘、
走网盘、发给同事，所以需要一条「拿不到口令就打不开」的路。

两种开销方式（同一容器，`mode` 字段区分）
------------------------------------------
- ``mode="passphrase"``：KEK 由用户口令派生（scrypt，n=2^16）。手工导出用。
- ``mode="key"``：KEK 由本机 ``secret.key`` 派生，**包内不含 secret.key**（2.1.14）。
  自动备份用：同机恢复全程无口令；把包单独拷走，在没有 secret.key 的机器上解不开。
  离线的人顺着 `settings` 反解口令那条循环保护从此不存在。
- 两种模式都是「DEK 加密数据、KEK 只包裹 DEK」的信封结构：换口令/换 key 时
  不用重写数据段。

设计取舍
--------
- **不加密 zip，而是整包套一层 AEAD 容器**：只加密 zip 里的文件没用，
  文件名、目录结构、修改时间仍然泄露，manifest 也会留在外面。
- **明文头只留解包必需的东西**：格式标识、模式、KDF 参数与盐、分块大小、
  被包裹的 DEK、程序版本与生成时间。**明文字节数不再写进明文头**（2.1.14：
  改由密文记录长度推导），清单、账号数量、主机名一律进加密区。
- **明文头整体作为 AAD**：改一个字节（换盐、改分块大小、改时间）都会让解包直接失败；
  DEK 的包裹还额外绑定了盐、模式与 KDF 参数，防止拿别人的头拼自己的包。
- **每个分块单独带序号作 AAD**，末尾再封一条「结束记录」：
  乱序、重排、在分块边界上截断都会被打掉（只删掉最后几块也逃不过）。
- **口令/key 错必须在碰数据之前失败**：DEK 解不开就直接抛错，不会写出半截明文、
  也不会改动任何现有文件。
- **KDF 用标准库 scrypt**（n=2^16, r=8, p=1，约 64 MB 内存），参数写进明文头，
  将来可以无损提高强度；对端读头按参数算密钥，不写死。
- **读端永久兼容老格式**：`WFTBENC1`（2.1.12 的口令容器，头里带 plain_size）
  照样能解；写端只写 v2。

**为什么自动备份现在能加密了**：2.1.12 时不加密的理由是「恢复需要 secret.key，
所以它必须在包里；而自动备份口令只能存在 settings 里，settings 又由 secret.key 加密」。
2.1.14 把这条链拆开——secret.key 不进包、只当 KEK 用，包内保留 `host_key`
（被 DEK 保护），于是既保住了主机指纹不变，又不再把密钥和锁放在同一个信封里。
代价是「只剩一个自动备份包、本机 secret.key 也丢了」时无法恢复，这正是要的语义：
管理台会明确提示走「原机口令导出」那条分支，而不是悄悄降级。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import struct
from typing import Any

# 写端魔数（v2）；读端同时认 v1
MAGIC = b"WFTBENC2"
MAGIC_V1 = b"WFTBENC1"
FORMAT = "weishi-sftp-backup-enc"
ENC_VERSION = 2
ENC_VERSION_V1 = 1
CIPHER = "AES-256-GCM"
CHUNK = 1024 * 1024              # 1 MiB 分块，流式处理，不做整包一次性加密
NONCE = 12
TAG = 16
MAX_HEADER = 64 * 1024
END_INDEX = 0xFFFFFFFF           # 结束记录的序号（2.1.14 加的截断保护）
MODE_PASSPHRASE = "passphrase"
MODE_KEY = "key"
DEK_LEN = 32
# 口令/key 派生默认参数（约 64 MB），写进明文头，读端以头为准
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
    if not blob:
        return False
    head = blob[:len(MAGIC)]
    return head == MAGIC or head == MAGIC_V1


def mode_of(blob: bytes) -> str:
    """包的加密模式：`passphrase` / `key`；老格式（v1）一律算 `passphrase`。"""
    if not is_encrypted(blob):
        return ""
    if blob[:len(MAGIC_V1)] == MAGIC_V1:
        return MODE_PASSPHRASE
    try:
        return str(read_header(blob).get("mode") or MODE_PASSPHRASE)
    except BackupCryptoError:
        return MODE_PASSPHRASE


def _derive(material: bytes, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    if not material:
        raise BackupCryptoError("没有提供密钥材料。")
    if n > KDF_MAX_N or r > KDF_MAX_R or p > KDF_MAX_P or not (1 <= dklen <= 64):
        raise BackupCryptoError("备份包的密钥派生参数超出允许范围，已拒绝处理。")
    maxmem = 128 * n * r + 16 * 1024 * 1024
    try:
        return hashlib.scrypt(material, salt=salt, n=n, r=r, p=p,
                             dklen=dklen, maxmem=maxmem)
    except (ValueError, MemoryError) as exc:
        raise BackupCryptoError(f"密钥派生失败：{exc}")


def _derive_password(password: str, salt: bytes, n: int, r: int, p: int, dklen: int) -> bytes:
    if not password:
        raise BackupCryptoError("没有填写口令。")
    return _derive(password.encode("utf-8"), salt, n, r, p, dklen)


def _aesgcm(key: bytes):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception as exc:  # noqa: BLE001
        raise BackupCryptoError(f"缺少加密组件（cryptography）：{type(exc).__name__}")
    return AESGCM(key)


def _kdf_aad(magic: bytes, salt: bytes, mode: str, n: int, r: int, p: int, dklen: int) -> bytes:
    """DEK 包裹的 AAD：把盐、模式与 KDF 参数一并绑定，防止换头拼接。"""
    params = ("%d:%d:%d:%d" % (n, r, p, dklen)).encode("ascii")
    return magic + b"|dek|" + salt + b"|" + mode.encode("ascii") + b"|" + params


def _build_container(plain: bytes, material: bytes, mode: str, app_version: str,
                     created_at: str) -> bytes:
    """信封结构：随机 DEK 加密数据段，material 派生的 KEK 只包裹 DEK。"""
    if not plain:
        raise BackupCryptoError("待加密的数据为空。")
    salt = os.urandom(16)
    dek = os.urandom(DEK_LEN)
    kek = _derive(material, salt, KDF_N, KDF_R, KDF_P, KDF_DKLEN)
    dek_nonce = os.urandom(NONCE)
    wrapped = _aesgcm(kek).encrypt(dek_nonce, dek, _kdf_aad(MAGIC, salt, mode, KDF_N,
                                                            KDF_R, KDF_P, KDF_DKLEN))
    header: dict[str, Any] = {
        "format": FORMAT,
        "enc_version": ENC_VERSION,
        "mode": mode,
        "cipher": CIPHER,
        "kdf": {"name": KDF_NAME, "n": KDF_N, "r": KDF_R, "p": KDF_P,
                "dklen": KDF_DKLEN, "salt": salt.hex()},
        "dek": {"alg": CIPHER, "nonce": dek_nonce.hex(), "wrapped": wrapped.hex()},
        "chunk": CHUNK,
        "app_version": app_version,
        "created_at": created_at,
        "note": ("信封加密的备份包：先用被包裹的数据密钥解包，再按分块解密；"
                 "口令/密钥错误时不会解出任何内容。"),
    }
    header_bytes = json.dumps(header, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")).encode("utf-8")
    if len(header_bytes) > MAX_HEADER:
        raise BackupCryptoError("加密头过大，已中止。")
    frame = MAGIC + struct.pack(">I", len(header_bytes)) + header_bytes
    aead = _aesgcm(dek)

    out = bytearray(frame)
    view = memoryview(plain)
    index = 0
    for offset in range(0, len(plain), CHUNK):
        nonce = os.urandom(NONCE)
        sealed = aead.encrypt(nonce, bytes(view[offset:offset + CHUNK]),
                              frame + struct.pack(">I", index))
        out += struct.pack(">I", len(nonce) + len(sealed)) + nonce + sealed
        index += 1
    nonce = os.urandom(NONCE)
    end = aead.encrypt(nonce, b"", frame + struct.pack(">I", END_INDEX))
    out += struct.pack(">I", len(nonce) + len(end)) + nonce + end
    return bytes(out)


def encrypt_blob(plain: bytes, password: str, app_version: str = "",
                 created_at: str = "") -> bytes:
    """用手工口令封包（`mode=passphrase`）。password 至少 8 位。"""
    if len(password or "") < MIN_PASSWORD:
        raise BackupCryptoError(f"备份口令至少 {MIN_PASSWORD} 位。")
    return _build_container(plain, password.encode("utf-8"), MODE_PASSPHRASE,
                            app_version, created_at)


def encrypt_blob_with_key(plain: bytes, key_material: bytes, app_version: str = "",
                          created_at: str = "") -> bytes:
    """用本机密钥（`secret.key` 内容）封包（`mode=key`），包内不含该密钥本身。"""
    if not key_material:
        raise BackupCryptoError("缺少本机密钥，无法用密钥模式封包。")
    return _build_container(plain, bytes(key_material), MODE_KEY, app_version, created_at)


def read_header(blob: bytes) -> dict[str, Any]:
    """只读明文头，不派生密钥、不解密；给管理台展示「这是加密包」用。"""
    if not is_encrypted(blob):
        raise BackupCryptoError("不是加密备份包。")
    if len(blob) < len(MAGIC) + 4:
        raise BackupCryptoError("加密备份包被截断（没有文件头）。")
    hlen = struct.unpack(">I", blob[8:12])[0]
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


def _frame_of(blob: bytes) -> bytes:
    hlen = struct.unpack(">I", blob[8:12])[0]
    return blob[:len(MAGIC) + 4 + hlen]


def _kdf_fields(header: dict[str, Any]) -> tuple[bytes, int, int, int, int]:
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
    return salt, n, r, p, dklen


def _unwrap_dek(header: dict[str, Any], blob: bytes, material: bytes) -> tuple[bytes, bytes]:
    """用材料派生的 KEK 拆出 DEK；返回 (DEK, frame)。"""
    salt, n, r, p, dklen = _kdf_fields(header)
    mode = str(header.get("mode") or MODE_PASSPHRASE)
    dek_info = header.get("dek") or {}
    try:
        nonce = bytes.fromhex(str(dek_info.get("nonce") or ""))
        wrapped = bytes.fromhex(str(dek_info.get("wrapped") or ""))
    except ValueError:
        raise BackupCryptoError("加密头里的数据密钥记录损坏。")
    if len(nonce) != NONCE or len(wrapped) < TAG + DEK_LEN:
        raise BackupCryptoError("加密头里的数据密钥记录长度不合法。")
    frame = _frame_of(blob)
    kek = _derive(material, salt, n, r, p, dklen)
    aad = _kdf_aad(MAGIC, salt, mode, n, r, p, dklen)
    try:
        dek = _aesgcm(kek).decrypt(nonce, wrapped, aad)
    except Exception:  # noqa: BLE001 - InvalidTag 一律按「密钥/口令不对」处理
        raise BackupCryptoError("密钥或口令不正确，未能解出数据密钥；现有数据未改动。")
    if len(dek) != DEK_LEN:
        raise BackupCryptoError("解出的数据密钥长度不合法。")
    return dek, frame


def _decrypt_chunks(blob: bytes, frame: bytes, dek: bytes,
                    chunk_size: int = CHUNK) -> bytes:
    """按分块解数据段，末条必须是结束记录（截断保护）。"""
    aead = _aesgcm(dek)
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
        is_last = pos >= total
        if index == END_INDEX:
            raise BackupCryptoError("加密备份包的分块序号越界。")
        if is_last:
            aad = frame + struct.pack(">I", END_INDEX)
            try:
                aead.decrypt(nonce, sealed, aad)
            except Exception:  # noqa: BLE001
                raise BackupCryptoError(
                    "备份包结尾缺失或被截断（没有结束记录），已拒绝整包。")
            return bytes(out)
        aad = frame + struct.pack(">I", index)
        try:
            piece = aead.decrypt(nonce, sealed, aad)
        except Exception:  # noqa: BLE001
            raise BackupCryptoError(
                "口令或密钥错误，或备份包已损坏；未解出任何内容，现有数据未改动。")
        if len(piece) > chunk_size:
            raise BackupCryptoError("分块明文超出声明的大小，已中止。")
        out += piece
        if len(out) > MAX_PLAIN:
            raise BackupCryptoError("解密结果超过明文上限，已中止。")
        index += 1
    raise BackupCryptoError("加密备份包没有任何数据分块，已拒绝。")


def _decrypt_v1(blob: bytes, password: str) -> bytes:
    """2.1.12 的格式（口令 + 明文头里带 plain_size），永久保留读取。"""
    header = read_header(blob)
    if (header.get("cipher") or "") != CIPHER:
        raise BackupCryptoError("加密算法不受支持。")
    salt, n, r, p, dklen = _kdf_fields(header)
    if not password:
        raise BackupCryptoError("这是口令保护的备份包，请填写导出时设置的口令。")
    plain_size = int(header.get("plain_size") or 0)
    if plain_size <= 0 or plain_size > MAX_PLAIN:
        raise BackupCryptoError("加密头里的明文长度不合法。")
    chunk_size = int(header.get("chunk") or CHUNK)
    if chunk_size <= 0 or chunk_size > 16 * 1024 * 1024:
        raise BackupCryptoError("加密头里的分块大小不合法。")
    frame = _frame_of(blob)
    key = _derive_password(password, salt, n, r, p, dklen)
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
        except Exception:  # noqa: BLE001
            raise BackupCryptoError(
                "口令错误，或备份包已损坏；未解出任何内容，现有数据未改动。")
        out += piece
        if len(out) > plain_size:
            raise BackupCryptoError("解密结果超出头里声明的长度，已中止。")
        index += 1
    if len(out) != plain_size:
        raise BackupCryptoError("解密结果长度与文件头不符，备份包可能被截断。")
    return bytes(out)


def decrypt_blob(blob: bytes, password: str) -> bytes:
    """用口令解包（v2 passphrase 模式与 v1 老包）；错口令抛 BackupCryptoError。"""
    if not is_encrypted(blob):
        raise BackupCryptoError("不是加密备份包。")
    if blob[:len(MAGIC_V1)] == MAGIC_V1:
        return _decrypt_v1(blob, str(password or ""))
    header = read_header(blob)
    if int(header.get("enc_version") or 0) != ENC_VERSION:
        raise BackupCryptoError("加密备份包版本不受支持，请升级程序。")
    if str(header.get("mode") or MODE_PASSPHRASE) != MODE_PASSPHRASE:
        raise BackupCryptoError("这是用本机密钥加密的备份包，需要用本机 secret.key 解包。")
    if not password or len(str(password)) < 1:
        raise BackupCryptoError("这是口令保护的备份包，请填写导出时设置的口令。")
    if (header.get("cipher") or "") != CIPHER:
        raise BackupCryptoError("加密算法不受支持。")
    dek, frame = _unwrap_dek(header, blob, str(password).encode("utf-8"))
    chunk_size = int(header.get("chunk") or CHUNK)
    if chunk_size <= 0 or chunk_size > 16 * 1024 * 1024:
        raise BackupCryptoError("加密头里的分块大小不合法。")
    return _decrypt_chunks(blob, frame, dek, chunk_size)


def decrypt_blob_with_key(blob: bytes, key_material: bytes) -> bytes:
    """用本机密钥解包（`mode=key`）；密钥不匹配抛 BackupCryptoError。"""
    if not is_encrypted(blob):
        raise BackupCryptoError("不是加密备份包。")
    if blob[:len(MAGIC_V1)] == MAGIC_V1:
        raise BackupCryptoError("这是口令保护的旧格式包，需要口令，不能用本机密钥解。")
    header = read_header(blob)
    if int(header.get("enc_version") or 0) != ENC_VERSION:
        raise BackupCryptoError("加密备份包版本不受支持，请升级程序。")
    if str(header.get("mode") or "") != MODE_KEY:
        raise BackupCryptoError("这是口令保护的备份包，请填写导出时设置的口令。")
    if not key_material:
        raise BackupCryptoError("本机缺少密钥材料，无法解包。")
    dek, frame = _unwrap_dek(header, blob, bytes(key_material))
    chunk_size = int(header.get("chunk") or CHUNK)
    if chunk_size <= 0 or chunk_size > 16 * 1024 * 1024:
        raise BackupCryptoError("加密头里的分块大小不合法。")
    return _decrypt_chunks(blob, frame, dek, chunk_size)


def describe(blob: bytes) -> dict[str, Any]:
    """给管理台用的概述（只读明文头，不解密）。"""
    try:
        header = read_header(blob)
    except BackupCryptoError as exc:
        return {"encrypted": is_encrypted(blob), "ok": False, "error": str(exc)}
    kdf = header.get("kdf") or {}
    info = {
        "encrypted": True,
        "ok": True,
        "mode": str(header.get("mode") or MODE_PASSPHRASE),
        "enc_version": int(header.get("enc_version") or 0),
        "cipher": header.get("cipher", ""),
        "kdf": kdf.get("name", ""),
        "app_version": header.get("app_version", ""),
        "created_at": header.get("created_at", ""),
    }
    # v1 头里带明文长度，v2 起不再泄露（2.1.14）
    if "plain_size" in header:
        info["plain_size"] = int(header.get("plain_size") or 0)
    return info


def same_material(a: bytes, b: bytes) -> bool:
    """常数时间比较，给「本机 secret.key 是不是这个包的 KEK 来源」的提示用。"""
    return bool(a) and bool(b) and hmac.compare_digest(bytes(a), bytes(b))
