# -*- coding: utf-8 -*-
"""传输性能基准与回归对比（审查意见 #69）。

在 127.0.0.1 上起一次真实服务（SFTP + FTP），用同一份 32 MB 数据量分别测
SFTP 上传 / 下载、FTP 上传 / 下载的吞吐（MB/s），把结果写进
`docs/benchmarks/<版本>.json`，并与上一份基线对比：任一项跌幅超过 20%
即判为回归（退出码 2），用于每次发布前自动对比、及时发现性能退化。

用法：
    python tools/bench_transfer.py                 # 跑一次，写 JSON 并与上一版对比
    python tools/bench_transfer.py --no-write      # 只测不写（自测用）
    python tools/bench_transfer.py --compare-only  # 只做基线对比（自测用）

注意：
- 只在回环网卡上跑，结果反映服务端处理开销，不受真实网络影响；
- 每次运行都会复制 / 删除临时文件，数据目录用临时目录，不碰线上数据。
"""
from __future__ import annotations

import argparse
import ftplib
import io
import json
import os
import shutil
import socket
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

# 数据目录必须在 import app.config 之前定下来（config 在导入时读取），
# 否则基准会写进线上数据目录、甚至撞上已有账号组。
_TMPDIR = Path(tempfile.mkdtemp(prefix="bench_weishi_"))
os.environ["SFTP_DATA_DIR"] = str(_TMPDIR / "data")

CHUNK = 32 * 1024 * 1024          # 每个方向的总数据量：32 MB
REGRESS_RATIO = 0.25              # 跌幅超过 25% 判回归（回环噪声见 REPEATS）
REPEATS = 3                       # 每个方向测 3 次取最好值，压掉调度抖动
MIN_SECONDS = 0.05                # 样本太短时的下限，避免除零


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _payload() -> bytes:
    """固定内容的数据块（可压缩性稳定，避免随机数比真实文件慢太多）。"""
    unit = b"weishi-sftp-benchmark-payload-0123456789abcdef" * 64
    return (unit * (CHUNK // len(unit) + 1))[:CHUNK]


def measure_sftp(port: int, payload: bytes, tmp: Path) -> dict:
    import paramiko
    out = {}
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("127.0.0.1", port=port, username="bench", password="Passw0rd123",
                   look_for_keys=False, allow_agent=False, timeout=10,
                   banner_timeout=10, auth_timeout=10)
    sftp = client.open_sftp()

    ups, downs = [], []
    for _ in range(REPEATS):
        t0 = time.time()
        with sftp.file("up.bin", "wb") as f:
            f.set_pipelined(True)
            f.write(payload)
        ups.append(max(time.time() - t0, MIN_SECONDS))

        t0 = time.time()
        with sftp.file("up.bin", "rb") as f:
            f.prefetch(payload.__len__())
            got = f.read(len(payload))
        downs.append(max(time.time() - t0, MIN_SECONDS))
        assert got == payload, "SFTP 回读内容不一致"

    up, down = min(ups), min(downs)     # 取最好的一次：回环上噪声主要来自调度抖动
    out["sftp_up_mbps"] = round(len(payload) / up / 1024 / 1024, 2)
    out["sftp_down_mbps"] = round(len(payload) / down / 1024 / 1024, 2)
    sftp.close()
    client.close()
    return out


def measure_ftp(port: int, payload: bytes) -> dict:
    out = {}
    ftp = ftplib.FTP()
    ftp.connect("127.0.0.1", port, timeout=15)
    ftp.login("bench", "Passw0rd123")

    ups, downs = [], []
    for _ in range(REPEATS):
        t0 = time.time()
        ftp.storbinary("STOR ftp.bin", io.BytesIO(payload), blocksize=256 * 1024)
        ups.append(max(time.time() - t0, MIN_SECONDS))

        buf = io.BytesIO()
        t0 = time.time()
        ftp.retrbinary("RETR ftp.bin", buf.write, blocksize=256 * 1024)
        downs.append(max(time.time() - t0, MIN_SECONDS))
        assert buf.getvalue() == payload, "FTP 回读内容不一致"

    up, down = min(ups), min(downs)
    out["ftp_up_mbps"] = round(len(payload) / up / 1024 / 1024, 2)
    out["ftp_down_mbps"] = round(len(payload) / down / 1024 / 1024, 2)
    try:
        ftp.quit()
    except Exception:
        ftp.close()
    return out


def run_suite() -> dict:
    tmp = _TMPDIR

    from app import database as db
    from app.runtime import Runtime
    from app.security import PERM_FULL, hash_password

    root = tmp / "root"
    root.mkdir()
    sftp_port, ftp_port = free_port(), free_port()

    runtime = Runtime()
    db.set_settings({"sftp_host": "127.0.0.1", "sftp_port": str(sftp_port),
                     "ftp_host": "127.0.0.1", "ftp_port": str(ftp_port),
                     "ftp_enabled": "1", "ftp_plain_enabled": "1",
                     "idle_timeout": "900", "max_auth_tries": "3",
                     "upload_limit_mb": "20480", "ban_threshold": "50",
                     "ban_minutes": "1", "account_lock_threshold": "50"})
    runtime.sftp.refresh_config()
    gid = db.create_group("性能基准", str(root), PERM_FULL, 0, "bench")
    db.create_user("bench", hash_password("Passw0rd123"), gid, "inherit", 0, 1, "", 0, "bench",
                   allow_ftp=1)

    ok, msg = runtime.start_sftp()
    assert ok, "SFTP 启动失败: %s" % msg
    ok, msg = runtime.start_ftp()
    assert ok, "FTP 启动失败: %s" % msg

    payload = _payload()
    result = {}
    try:
        result.update(measure_sftp(sftp_port, payload, tmp))
        result.update(measure_ftp(ftp_port, payload))
    finally:
        runtime.stop_sftp()
        try:
            runtime.ftp.stop()
        except Exception:
            pass
        shutil.rmtree(tmp, ignore_errors=True)

    from app.config import APP_VERSION
    result["version"] = APP_VERSION
    result["payload_mb"] = CHUNK // 1024 // 1024
    result["loopback"] = True
    return result


def load_baseline(directory: Path, current_version: str) -> dict:
    """取版本号最大的历史基准（排除当前版本自己）。"""
    best, best_key = None, None
    for f in sorted(directory.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        ver = str(data.get("version") or f.stem)
        if ver == current_version:
            continue
        key = [int(x) for x in ver.replace("v", "").split(".") if x.isdigit()]
        if best_key is None or key > best_key:
            best, best_key = data, key
    return best or {}


def compare(current: dict, baseline: dict) -> list:
    """返回回归项列表：[(key, base, now, 跌幅百分比)]。"""
    keys = ["sftp_up_mbps", "sftp_down_mbps", "ftp_up_mbps", "ftp_down_mbps"]
    out = []
    for k in keys:
        b = baseline.get(k)
        n = current.get(k)
        if not b or not n:
            continue
        drop = (float(b) - float(n)) / float(b)
        if drop > REGRESS_RATIO:
            out.append((k, float(b), float(n), round(drop * 100, 1)))
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="传输性能基准与回归对比")
    ap.add_argument("--no-write", action="store_true", help="只测不写 JSON")
    ap.add_argument("--compare-only", action="store_true", help="只做基线对比")
    ap.add_argument("--current", help="compare-only 时当前结果 JSON 路径")
    args = ap.parse_args(argv)

    bench_dir = BASE / "docs" / "benchmarks"
    bench_dir.mkdir(parents=True, exist_ok=True)
    from app.config import APP_VERSION

    if args.compare_only:
        cur_path = Path(args.current) if args.current else bench_dir / ("%s.json" % APP_VERSION)
        current = json.loads(cur_path.read_text(encoding="utf-8"))
    else:
        current = run_suite()
        if not args.no_write:
            (bench_dir / ("%s.json" % current["version"])).write_text(
                json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")

    baseline = load_baseline(bench_dir, current["version"])
    print("版本 %s：SFTP 上 %.2f / 下 %.2f MB/s，FTP 上 %.2f / 下 %.2f MB/s" % (
        current["version"], current.get("sftp_up_mbps", 0), current.get("sftp_down_mbps", 0),
        current.get("ftp_up_mbps", 0), current.get("ftp_down_mbps", 0)))
    if not baseline:
        print("无历史基线，本次作为基线")
        return 0
    print("基线 %s：SFTP 上 %.2f / 下 %.2f，FTP 上 %.2f / 下 %.2f" % (
        baseline.get("version"), baseline.get("sftp_up_mbps", 0), baseline.get("sftp_down_mbps", 0),
        baseline.get("ftp_up_mbps", 0), baseline.get("ftp_down_mbps", 0)))
    regress = compare(current, baseline)
    if regress:
        for k, b, n, pct in regress:
            print("[回归] %s：%.2f -> %.2f MB/s，跌 %.1f%%" % (k, b, n, pct))
        return 2
    print("对比通过：无超过 %.0f%% 的性能回归" % (REGRESS_RATIO * 100))
    return 0


if __name__ == "__main__":
    sys.exit(main())



