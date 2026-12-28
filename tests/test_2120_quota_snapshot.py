# -*- coding: utf-8 -*-
"""2.1.20 回归：配额口径统一（P1-3）+ 版本快照不再读两遍（P1-4）。

背景：
- P1-3：同一批「已写字节」被算了两次——目录扫描里有一次（半截文件就在盘上），
  预留台账的 used 里又有一次。10 GB 配额传 6 GB 文件，传到 5 GB 就被判超额，
  大文件永远传不完。现在统一成 ``storage.footprint``：扫描用量 + 未落盘预留 +
  扫描之后新写入的字节，`admit()` 与 `check_quota()` 共用同一个数字。
- P1-4：版本快照先 ``copy2`` 再 ``_sha256_file``，同一个文件读两遍；
  4 GB 老文件在慢盘上等于卡住客户端 open() 两倍时间。现在边复制边出摘要。
  超大文件做同步整份复制会把写入卡死，加 ``snapshot_max_mb``（默认 2048 MB）：
  超限跳过并留审计，严格模式下按备份失败拒绝覆盖。

运行：python tests/test_2120_quota_snapshot.py
"""
from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2120-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import protection, storage  # noqa: E402

PASS = 0
FAIL = 0
MB = 1024 * 1024


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def main():
    root = os.path.join(DATA, "quota_root")
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, "existing.bin"), "wb") as fp:
        fp.write(b"a" * MB)
    storage.invalidate(root)

    # ---------------------------------------------------------- P1-3 口径
    base = storage.footprint(root)
    ok("初始 footprint 只算盘上文件", base["used"] == MB and base["reserved"] == 0,
       base)
    ok("初始 unbanked 为 0", base["unbanked"] == 0, base)

    quota_mb = 4
    # 先验证「未落盘的预留」确实计入，然后把这个试探令牌结掉，别影响后面的批量上传
    probe = storage.begin_upload(root)
    storage.reserve(probe, MB)
    fp = storage.footprint(root)
    ok("未落盘预留计入", fp["reserved"] == MB and fp["used"] == 2 * MB, fp)

    q = storage.check_quota(root, quota_mb)
    fp = storage.footprint(root)
    ok("check_quota 与 footprint 同一口径", q["used"] == fp["used"],
       (q["used"], fp["used"]))
    ok("check_quota 明细可解释",
       q["banked"] == MB and q["reserved"] == MB and q["unbanked"] == 0, q)
    storage.end_upload(probe)

    token = storage.begin_upload(root)

    # 逐块写入：3.5 MB 数据写进 4 MB 配额（1 MB 已占用）里的 2 MB 新文件
    chunk = 256 * 1024
    written = 0
    denied_at = None
    total_plan = 2 * MB
    while written < total_plan:
        decision = storage.admit(token, root, quota_mb, chunk)
        if not decision.get("ok", True):
            denied_at = written
            break
        storage.commit(token, chunk)
        written += chunk
    ok("4 MB 配额下 2 MB 上传全程不被误判超额", denied_at is None, denied_at)
    ok("确实写满了 2 MB", written == total_plan, written)
    storage.end_upload(token)

    # 之前的口径会在这里判死：磁盘 1 MB + used 2 MB + 新块 = 超过 4 MB
    storage.invalidate(root)
    fp_after = storage.footprint(root)
    ok("invalidate 后 unbanked 清零", fp_after["unbanked"] == 0, fp_after)

    # 真超额仍然拒绝
    token2 = storage.begin_upload(root)
    storage.reserve(token2, 4 * MB)
    decision = storage.admit(token2, root, quota_mb, 1)
    ok("真超额仍被拒", decision.get("ok") is False and decision.get("state") == "over",
       decision)
    storage.end_upload(token2)

    # 并发：两个上传同时申请，合计超限时后者被拒（口径一致才不会一起写爆）
    storage.reset_for_tests()
    deep = os.path.join(DATA, "deep")
    os.makedirs(deep, exist_ok=True)
    t1 = storage.begin_upload(deep)
    t2 = storage.begin_upload(deep)
    d1 = storage.admit(t1, deep, 3, 2 * MB)
    d2 = storage.admit(t2, deep, 3, 2 * MB)
    ok("并发申请前者通过", d1.get("ok") is True, d1)
    ok("并发申请后者被拒（不会被一起写爆）", d2.get("ok") is False, d2)
    storage.end_upload(t1)
    storage.end_upload(t2)

    # ---------------------------------------------------------- P1-4 快照
    snap_root = os.path.join(DATA, "snap")
    os.makedirs(snap_root, exist_ok=True)
    src = os.path.join(snap_root, "报告.txt")
    body = (b"weishi-sftp " * 4096)
    with open(src, "wb") as fp:
        fp.write(body)
    os.utime(src, (1700000000, 1700000000))

    db.set_settings({"version_backup": "1", "version_keep": "5",
                     "snapshot_max_mb": "64", "version_strict": "0"})
    gid = db.create_group("快照组", snap_root, 0o777, 1024, "2.1.20 测试")
    ctx = {"group_id": gid, "username": "tester", "ip": "127.0.0.1"}

    made = protection.version_snapshot(src, "/报告.txt", ctx)
    ok("普通文件快照成功", made is True, made)
    rows = db.list_version_snapshots(str(gid), "", 10)
    ok("快照已登记", len(rows) == 1, rows)
    if rows:
        row = rows[0]
        size = int(row["size"] if "size" in row.keys() else row["size_bytes"])
        sha = row["sha256"]
        expect = hashlib.sha256(body).hexdigest()
        ok("快照体积正确", size == len(body), size)
        ok("边复制边算出的摘要正确", sha == expect, sha)

    stored = str(protection._version_root)
    ok("版本目录里有且只有一个备份",
       sum(1 for _p in _walk(stored)) == 1, list(_walk(stored)))
    target = next(iter(_walk(stored)))
    ok("备份 mtime 保留原文件时间", abs(os.path.getmtime(target) - 1700000000) < 2,
       os.path.getmtime(target))

    # 超大文件：跳过并留审计，不阻塞
    big = os.path.join(snap_root, "大文件.bin")
    with open(big, "wb") as fp:
        fp.write(b"b" * (2 * MB))
    db.set_settings({"snapshot_max_mb": "1"})
    before = len(db.list_version_snapshots(str(gid), "", 50))
    started = time.perf_counter()
    made = protection.version_snapshot(big, "/大文件.bin", ctx)
    elapsed = time.perf_counter() - started
    after = len(db.list_version_snapshots(str(gid), "", 50))
    ok("超上限文件跳过快照", made is False, made)
    ok("跳过时没有新增备份记录", after == before, (before, after))
    ok("跳过时几乎不花时间（没有整份复制）", elapsed < 1.0, elapsed)

    # 严格模式下超上限视为备份失败，拒绝覆盖
    db.set_settings({"version_strict": "1"})
    try:
        protection.version_snapshot(big, "/大文件.bin", ctx)
        ok("严格模式超上限应拒绝覆盖", False)
    except protection.VersionBackupError:
        ok("严格模式超上限拒绝覆盖", True)
    db.set_settings({"version_strict": "0"})

    # 设置放开后照常备份
    db.set_settings({"snapshot_max_mb": "4096"})
    ok("放开上限后大文件照常备份", protection.version_snapshot(big, "/大文件.bin", ctx) is True)
    db.set_settings({"snapshot_max_mb": "2048"})

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


def _walk(root):
    for current, _dirs, files in os.walk(root):
        for name in files:
            yield os.path.join(current, name)


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(DATA, ignore_errors=True)
