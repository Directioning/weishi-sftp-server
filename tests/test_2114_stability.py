# -*- coding: utf-8 -*-
"""2.1.14 回归：自动备份信封加密（方案 A）+ 看门狗分级重启与归因台账。

背景（Muse 复审后的验收口径）：
- 自动备份是 `-key` 信封包：DEK 随机、KEK 由本机 `secret.key` 派生、包内**不含** secret.key；
- 包里保留 host_key（被 DEK 保护），恢复后主机指纹不变，客户端不用重新确认；
- 同机恢复全程无口令；包被单独拷走（换一台机器）解不开；
- 本机 secret.key 被删/被换 → 自动恢复**明确失败**并提示走口令导出的分支，不悄悄降级；
- 写端只写 v2，读端永久兼容 v1（2.1.12 的口令包）；
- 明文头不再写 plain_size，改用密文记录长度推导 + 末尾结束记录防截断；
- 看门狗先归因再处置：进程已退出只启动、端口无响应/进程卡死才强杀重启、
  整机故障（盘余量低于下限）停手并告警；每次判断和证据进 ledger。

运行：python tests/test_2114_stability.py
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import socket
import struct
import sys
import time
import zipfile
from pathlib import Path

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t2114_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = Path(DATA)
config.ensure_dirs()

from app import backup, backupcrypto, database as db  # noqa: E402

db.init_db()

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


# ---------------------------------------------------------------- v1 老格式构造
def make_v1(plain: bytes, password: str) -> bytes:
    """按 2.1.12 的格式手工造一个老包：头里有 plain_size、没有 dek、魔数 WFTBENC1。"""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    salt = os.urandom(16)
    n, r, p, dklen = 1 << 12, 8, 1, 32      # 测试用小参数，读端以头为准
    key = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p,
                         dklen=dklen, maxmem=128 * n * r + 16 * 1024 * 1024)
    header = {
        "format": backupcrypto.FORMAT, "enc_version": 1,
        "cipher": backupcrypto.CIPHER,
        "kdf": {"name": "scrypt", "n": n, "r": r, "p": p, "dklen": dklen,
                "salt": salt.hex()},
        "chunk": 64 * 1024, "plain_size": len(plain),
        "app_version": "2.1.12", "created_at": "2026-12-27 03:00:00",
        "note": "2.1.12 口令包",
    }
    hb = json.dumps(header, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":")).encode("utf-8")
    frame = backupcrypto.MAGIC_V1 + struct.pack(">I", len(hb)) + hb
    aead = AESGCM(key)
    out = bytearray(frame)
    index = 0
    view = memoryview(plain)
    chunk = 64 * 1024
    for offset in range(0, len(plain), chunk):
        nonce = os.urandom(12)
        sealed = aead.encrypt(nonce, bytes(view[offset:offset + chunk]),
                              frame + struct.pack(">I", index))
        out += struct.pack(">I", len(nonce) + len(sealed)) + nonce + sealed
        index += 1
    return bytes(out)


def split_records(blob: bytes):
    hlen = struct.unpack(">I", blob[8:12])[0]
    frame = blob[:12 + hlen]
    pos = len(frame)
    records = []
    while pos < len(blob):
        clen = struct.unpack(">I", blob[pos:pos + 4])[0]
        records.append(blob[pos:pos + 4 + clen])
        pos += 4 + clen
    return frame, records


def main():
    # ------------------------------------------------------------ 一、信封格式
    plain = b"PK\x03\x04" + os.urandom(5000)
    secret = b"local-secret-material-" + os.urandom(8)
    env = backupcrypto.encrypt_blob_with_key(plain, secret, app_version="2.1.14")
    header = backupcrypto.read_header(env)
    ok("密钥模式魔数与版本", env[:8] == b"WFTBENC2" and header.get("enc_version") == 2)
    ok("模式标为 key", header.get("mode") == "key", header.get("mode"))
    ok("头里有被包裹的 DEK", bool((header.get("dek") or {}).get("wrapped")), header.get("dek"))
    ok("明文头不含 plain_size", "plain_size" not in header, sorted(header.keys()))
    ok("明文头不含任何文件名/密钥线索",
       b"secret.key" not in env[:2000] and b"sftp.db" not in env[:2000])
    ok("同材料可解", backupcrypto.decrypt_blob_with_key(env, secret) == plain)
    try:
        backupcrypto.decrypt_blob_with_key(env, b"another-secret-material")
        ok("别的密钥解不开（包被单独拷走即无法解密）", False, "居然解开了")
    except backupcrypto.BackupCryptoError as exc:
        ok("别的密钥解不开（包被单独拷走即无法解密）",
           "密钥" in str(exc) or "口令" in str(exc), str(exc))
    try:
        backupcrypto.decrypt_blob(env, "Passw0rd-2024")
        ok("key 模式的包不接受口令解", False, "用口令解开了")
    except backupcrypto.BackupCryptoError:
        ok("key 模式的包不接受口令解", True)
    ok("describe 报 key 模式且不漏大小",
       backupcrypto.describe(env).get("mode") == "key"
       and "plain_size" not in backupcrypto.describe(env))

    # 尾部结束记录：删掉末尾整条记录（分块边界截断）必须被拒
    frame, records = split_records(env)
    ok("信封包末尾有结束记录", len(records) >= 2, len(records))
    cut = frame + b"".join(records[:-1])
    try:
        backupcrypto.decrypt_blob_with_key(cut, secret)
        ok("分块边界截断被拒", False, "截掉结尾还能解")
    except backupcrypto.BackupCryptoError as exc:
        ok("分块边界截断被拒", "截断" in str(exc) or "结尾" in str(exc), str(exc))
    tampered = bytearray(env)
    tampered[-20] ^= 0x01
    try:
        backupcrypto.decrypt_blob_with_key(bytes(tampered), secret)
        ok("密文篡改被 GCM 标签拦下", False, "篡改还能解")
    except backupcrypto.BackupCryptoError:
        ok("密文篡改被 GCM 标签拦下", True)
    # 改头（把 mode 改成 passphrase）→ DEK 包裹的 AAD 绑定失败
    hl = struct.unpack(">I", env[8:12])[0]
    hdr = json.loads(env[12:12 + hl].decode("utf-8"))
    hdr["mode"] = "passphrase"
    hb = json.dumps(hdr, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":")).encode("utf-8")
    forged = b"WFTBENC2" + struct.pack(">I", len(hb)) + hb + env[12 + hl:]
    try:
        backupcrypto.decrypt_blob_with_key(forged, secret)
        ok("换头拼接被拒（AAD 绑定模式与盐）", False, "换头还能解")
    except backupcrypto.BackupCryptoError:
        ok("换头拼接被拒（AAD 绑定盐、模式与 KDF 参数）", True)

    # ------------------------------------------------------------ 二、v1 兼容
    legacy_plain = b"legacy-payload-" + os.urandom(200000)   # 跨多个 64 KiB 分块
    v1 = make_v1(legacy_plain, "OldPassw0rd")
    ok("v1 老包被识别为加密包", backupcrypto.is_encrypted(v1))
    ok("v1 老包被标成 passphrase 模式", backupcrypto.mode_of(v1) == "passphrase")
    ok("v1 老包仍能解（读端永久兼容）",
       backupcrypto.decrypt_blob(v1, "OldPassw0rd") == legacy_plain)
    ok("v1 头里仍读得到 plain_size",
       backupcrypto.describe(v1).get("plain_size") == len(legacy_plain))
    try:
        backupcrypto.decrypt_blob(v1, "WrongPass0rd")
        ok("v1 老包错口令仍被拒", False)
    except backupcrypto.BackupCryptoError:
        ok("v1 老包错口令仍被拒", True)
    try:
        backupcrypto.decrypt_blob_with_key(v1, secret)
        ok("v1 老包不能用本机密钥解（会提示要口令）", False)
    except backupcrypto.BackupCryptoError as exc:
        ok("v1 老包不能用本机密钥解（会提示要口令）", "口令" in str(exc), str(exc))

    # ------------------------------------------------------------ 三、自动备份链路
    gid = db.create_group("bk_group", str(Path(DATA) / "bkroot"), 7, 0, "bk")
    (Path(DATA) / "bkroot").mkdir(parents=True, exist_ok=True)
    db.create_user("bk_user", "hash", gid, "inherit", 0, 1, "", 0, "bk")
    db.set_settings({"auto_backup_enabled": "1", "auto_backup_hour": "0"})

    from app import autobackup  # noqa: E402

    res = autobackup.run_backup(force=True)
    ok("自动备份成功", res.get("ok") is True, res)
    name = Path(res["file"]).name
    ok("自动备份文件名带 -key", name.endswith("-key.wftpbackup"), name)
    blob = Path(res["file"]).read_bytes()
    ok("自动备份是加密容器", backup.is_encrypted(blob))
    ok("自动备份是 key 模式", backup.encryption_mode(blob) == "key")

    manifest = backup.inspect_backup(blob)          # 不带口令，走本机密钥
    names = {item["name"] for item in manifest["files"]}
    ok("自动备份包内不含 secret.key", "secret.key" not in names, sorted(names))
    ok("自动备份包内保留 host_key（主机指纹不变）", "host_key" in names, sorted(names))
    ok("清单声明 secret_key_included=false",
       (manifest.get("encryption") or {}).get("secret_key_included") is False)
    raw = zipfile.ZipFile(io.BytesIO(backupcrypto.decrypt_blob_with_key(blob, secret_of())))
    ok("解出来的 zip 里确实没有 secret.key", "secret.key" not in raw.namelist(),
       raw.namelist())
    raw.close()
    ok("包内读不到 zip 明文结构", b"PK\x03\x04" not in blob[:4096])
    ok("包内读不到 sftp.db 字样", b"sftp.db" not in blob[:4096])

    # 同机恢复：全程无口令
    staged = backup.stage_restore(blob)
    ok("同机恢复全程无口令即可暂存", staged.get("format") == backup.FORMAT)
    pending = backup.pending_info()
    ok("暂存目录里有 payload 与 meta", bool(pending), pending)
    ok("meta 记录输入是加密的", (pending or {}).get("encrypted_input") is True)
    backup.cancel_pending_restore()

    # ------------------------------------------------------------ 四、拿不到本机钥匙
    original = (Path(DATA) / "secret.key").read_bytes()
    Path(DATA) / "secret.key.keep"
    (Path(DATA) / "secret.key.keep").write_bytes(original)
    (Path(DATA) / "secret.key").unlink()
    try:
        backup.inspect_backup(blob)
        ok("删掉本机 secret.key 后自动恢复明确失败", False, "居然还能解")
    except backup.BackupError as exc:
        text = str(exc)
        ok("删掉本机 secret.key 后自动恢复明确失败",
           "secret.key" in text and ("口令" in text or "原机" in text), text)
    # 换一份 secret.key（等价于把包拷到另一台机器）→ 也解不开，且提示分支
    (Path(DATA) / "secret.key").write_bytes(b"someone-elses-key-" + os.urandom(16))
    try:
        backup.inspect_backup(blob)
        ok("包被拷到别的机器（密钥不同）解不开", False, "居然还能解")
    except backup.BackupError as exc:
        ok("包被拷到别的机器（密钥不同）解不开", "口令" in str(exc), str(exc))
    # 恢复原钥匙，后续测试用
    (Path(DATA) / "secret.key").write_bytes(original)
    (Path(DATA) / "secret.key.keep").unlink()
    ok("换回原 secret.key 后又能解", backup.inspect_backup(blob).get("format") == backup.FORMAT)

    # ------------------------------------------------------------ 五、口令导出可异地恢复
    enc_blob, enc_manifest = backup.create_backup("Passw0rd-214")
    ok("口令导出是 passphrase 模式", backup.encryption_mode(enc_blob) == "passphrase")
    ok("口令包 manifest 标记加密", enc_manifest.get("encrypted") is True)
    ok("口令包文件名带 -enc", "-enc.wftpbackup" in backup.backup_filename(encrypted=True))
    # 模拟新机：换一把 secret.key（口令包不应该依赖本机密钥）
    (Path(DATA) / "secret.key").write_bytes(b"new-machine-key-" + os.urandom(16))
    host_in_pack = zipfile.ZipFile(
        io.BytesIO(backupcrypto.decrypt_blob(enc_blob, "Passw0rd-214"))).read("host_key")
    ok("新机上用口令解开口令包",
       backup.inspect_backup(enc_blob, "Passw0rd-214").get("format") == backup.FORMAT)
    cur_host = (Path(DATA) / "host_key").read_bytes()
    ok("口令包里的 host_key 与本机一致（指纹可延续）",
       hashlib.sha256(host_in_pack).hexdigest() == hashlib.sha256(cur_host).hexdigest())
    try:
        backup.inspect_backup(enc_blob)
        ok("口令包不填口令被拒", False)
    except backup.BackupError as exc:
        ok("口令包不填口令被拒", "口令" in str(exc), str(exc))
    (Path(DATA) / "secret.key").write_bytes(original)

    # 明文包仍然可用（兼容），但文件名标 -plain
    plain_blob, _ = backup.create_backup()
    ok("不传参数仍是明文包（兼容老流程）", not backup.is_encrypted(plain_blob))
    ok("明文包文件名带 -plain", "-plain.wftpbackup" in backup.backup_filename())

    # ------------------------------------------------------------ 六、看门狗分级
    from app import heartbeat, watchdog  # noqa: E402

    heartbeat.reset_for_tests()
    ok("同进程 pid 判定为活着", watchdog.pid_alive(os.getpid()))
    ok("不存在的 pid 判定为已退出", not watchdog.pid_alive(999999), watchdog.pid_alive(999999))

    # 端口探测：自己开一个临时监听，确认能探到
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    ok("端口在听时探测为通", watchdog.probe_port(port))
    srv.close()
    time.sleep(0.2)
    ok("端口关了以后探测为不通", not watchdog.probe_port(port, timeout=0.5))

    ok("进程已退出 → 只启动", watchdog.decide(watchdog.CAUSE_PROCESS_MISSING) == "start")
    ok("端口无响应 → 强杀重启", watchdog.decide(watchdog.CAUSE_PORT_SILENT) == "restart")
    ok("进程卡死 → 强杀重启", watchdog.decide(watchdog.CAUSE_HUNG) == "restart")
    ok("整机故障 → 停手", watchdog.decide(watchdog.CAUSE_HOST) == "hold")
    ok("判断不出来 → 按老行为重启", watchdog.decide(watchdog.CAUSE_UNKNOWN) == "restart")

    # diagnos: 心跳过期 + pid 不存在 → process_missing
    heartbeat.write_heartbeat(pid=999999)
    hp = heartbeat.path_of(heartbeat.HEARTBEAT_NAME)
    blob_hb = heartbeat._read_json(hp)
    blob_hb["beat_ts"] = time.time() - 600
    heartbeat._write_json(hp, blob_hb)
    verdict = watchdog.diagnose(heartbeat.status(60), mode="portable")
    ok("归因：pid 不在 → process_missing", verdict["cause"] == "process_missing", verdict)
    ok("证据里带 pid 存活与端口", "pid_alive" in verdict["evidence"]
       and "ports" in verdict["evidence"], verdict["evidence"])

    calls = []

    def fake_restart(mode, service, exe, pid):
        calls.append(pid)
        return True, "fake ok"

    result = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable")
    ok("进程已退出时只启动（pid 传 0，不盲杀）",
       result["action"] == "start" and calls and calls[-1] == 0, (result.get("action"), calls))
    state = heartbeat.read_watchdog()
    ok("台账记下归因与证据", state.get("cause") == "process_missing"
       and bool(state.get("ledger")) and "evidence" in state["ledger"][-1], state.get("cause"))
    ok("按原因计数", int((state.get("cause_counts") or {}).get("process_missing") or 0) >= 1,
       state.get("cause_counts"))

    # 整机故障：盘余量低于下限 → 停手、不调用重启、发告警
    heartbeat.reset_for_tests()
    heartbeat.write_heartbeat(pid=os.getpid())
    blob_hb = heartbeat._read_json(hp)
    blob_hb["beat_ts"] = time.time() - 600
    heartbeat._write_json(hp, blob_hb)
    old_min = watchdog.MIN_FREE_MB
    watchdog.MIN_FREE_MB = 10 ** 9        # 假装盘已经不够
    calls.clear()
    try:
        from app import alerts
        alerts.reset_for_tests()
        held = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable")
        ok("整机故障时停手（hold）", held["action"] == "hold", held.get("action"))
        ok("停手时不执行任何重启动作", calls == [], calls)
        ok("停手时发 P1 告警 watchdog_host_fault",
           any(item.get("event") == "watchdog_host_fault"
               for item in alerts.health().get("active") or []),
           alerts.health().get("active"))
        ok("停手也进台账", heartbeat.read_watchdog().get("cause") == "host_fault")
        ok("停手后下次探测间隔拉长",
           heartbeat.read_watchdog().get("next_delay_sec") == watchdog.BACKOFF[-1])
    finally:
        watchdog.MIN_FREE_MB = old_min

    # 心跳新鲜 → 一律不动手，归因清空
    heartbeat.write_heartbeat(pid=os.getpid())
    calls.clear()
    none = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable")
    ok("心跳新鲜时不动手", none["action"] == "none" and calls == [], none.get("action"))
    ok("心跳恢复后归因清空、退避归零",
       heartbeat.read_watchdog().get("cause") == ""
       and heartbeat.read_watchdog().get("next_delay_sec") == 0)

    # probe=False 保留老行为（排障开关）
    heartbeat.reset_for_tests()
    heartbeat.write_heartbeat(pid=999999)
    blob_hb = heartbeat._read_json(hp)
    blob_hb["beat_ts"] = time.time() - 600
    heartbeat._write_json(hp, blob_hb)
    calls.clear()
    old = watchdog.run_once(stale_seconds=60, restart_fn=fake_restart, mode="portable",
                            probe=False)
    ok("probe=False 时按老行为重启", old["action"] == "restart", old.get("action"))
    ok("老行为仍然带上心跳里的 pid", calls and calls[-1] == 999999, calls)

    # heartbeat.summary 暴露台账给总览页
    summary = heartbeat.summary(60)
    ok("总览能读到看门狗归因与台账",
       "cause" in summary["watchdog"] and "ledger" in summary["watchdog"],
       sorted(summary["watchdog"].keys()))

    # 页面与文档接线
    tpl = (Path(BASE) / "app" / "templates" / "dashboard.html").read_text(encoding="utf-8")
    ok("总览页有归因卡片", "最近归因" in tpl)
    ok("总览页展示台账", "hb.watchdog.ledger" in tpl)
    ok("总览页说明分级处置", "停手" in tpl and "不再盲杀" in tpl)
    bak = (Path(BASE) / "app" / "templates" / "backup.html").read_text(encoding="utf-8")
    ok("备份页说明 -key 与 secret.key 不进包", "-key" in bak and "包里不含" in bak)

    print("\n== 2.1.14 稳定性批次：通过 %d 项，失败 %d 项 ==" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


def secret_of() -> bytes:
    return (Path(DATA) / "secret.key").read_bytes()


if __name__ == "__main__":
    sys.exit(main())
