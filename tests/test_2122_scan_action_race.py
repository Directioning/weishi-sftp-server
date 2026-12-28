# -*- coding: utf-8 -*-
"""2.1.22 回归：`upload_scan_action` 真正接线 + 准入并发竞态复现。

两件事都在「设置里看着有、实际不生效」这一类：

1. 扫描动作：设置里一直有 `upload_scan_action`（隔离 / 仅告警），但执行处无论选什么
   都只会隔离——「仅告警」等于没实现，运维以为勾了「只记一条审计」，文件却还是被搬走。
   现在按设置分流，且动作只认白名单：写错、空值、大小写混写都按**隔离**处理
   （安全侧默认，不能因为配置笔误放过威胁文件）。
2. 准入竞态：`admit()` 的「算量 + 判定 + 预留」必须在同一把锁里，否则两个并发上传
   各自看到旧量、各自通过、一起把配额写爆。这类问题靠「跑一遍」很难碰到，
   所以这里直接**用多线程把它撞出来**：同一配额下 N 个线程同时申请，合计放行量不许超额。

运行：python tests/test_2122_scan_action_race.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2122-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import protection, storage  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  [ok] %s" % name)
    else:
        FAIL += 1
        print("  [FAIL] %s %s" % (name, detail))


class FakeProc:
    def __init__(self, code):
        self.returncode = code
        self.stdout = "发现威胁：EICAR-Test-File"
        self.stderr = ""


def case_scan_action():
    print("\n[1] 扫描命中后的动作：隔离 / 仅告警 / 写错按隔离")
    root = os.path.join(DATA, "scanroot")
    os.makedirs(root, exist_ok=True)
    db.set_settings({"upload_scan": "1", "upload_scan_action": "quarantine"})
    ctx = {"username": "tester", "ip": "127.0.0.1"}

    # 不让它真去调 Defender
    original_exe = protection._defender_exe
    original_run = protection.subprocess.run
    protection._defender_exe = lambda: r"C:\fake\MpCmdRun.exe"
    protection.subprocess.run = lambda *a, **k: FakeProc(2)
    try:
        # --- 默认 / 明确隔离 ---
        target = os.path.join(root, "病毒样本-1.exe")
        open(target, "wb").write(b"MZ fake")
        protection._scan_one(target, "/病毒样本-1.exe", ctx)
        ok("隔离动作：文件被搬走", not os.path.exists(target))
        quarantine = list(protection._quarantine_root.glob("*-病毒样本-1.exe"))
        ok("隔离动作：文件落在 quarantine 目录", len(quarantine) == 1, quarantine)
        rec = db.latest_audit("virus")
        ok("隔离动作：审计写的是已隔离", bool(rec) and "已隔离" in (rec.get("detail") or ""),
           rec)

        # --- 仅告警：文件必须留在原处 ---
        db.set_settings({"upload_scan_action": "alert"})
        target2 = os.path.join(root, "病毒样本-2.exe")
        open(target2, "wb").write(b"MZ fake2")
        protection._scan_one(target2, "/病毒样本-2.exe", ctx)
        ok("仅告警：文件保留在原处", os.path.exists(target2))
        ok("仅告警：没有往 quarantine 搬", not list(protection._quarantine_root.glob("*-病毒样本-2.exe")))
        rec2 = db.latest_audit("virus")
        ok("仅告警：审计写明「仅告警」与「文件保留」",
           bool(rec2) and "仅告警" in (rec2.get("detail") or "")
           and "保留" in (rec2.get("detail") or ""), rec2)
        ok("仅告警：审计仍记为失败（威胁没被处理）",
           rec2 is not None and int(rec2.get("success", 1)) == 0, rec2)

        # --- 写错的值不会变成「放过」：按隔离处理 ---
        db.set_settings({"upload_scan_action": "ALERT "})
        target3 = os.path.join(root, "病毒样本-3.exe")
        open(target3, "wb").write(b"MZ fake3")
        protection._scan_one(target3, "/病毒样本-3.exe", ctx)
        ok("大小写写混按隔离（不放过）", not os.path.exists(target3))
        ok("大小写写混：文件进了 quarantine",
           len(list(protection._quarantine_root.glob("*-病毒样本-3.exe"))) == 1)

        db.set_settings({"upload_scan_action": ""})
        target4 = os.path.join(root, "病毒样本-4.exe")
        open(target4, "wb").write(b"MZ fake4")
        protection._scan_one(target4, "/病毒样本-4.exe", ctx)
        ok("空值按隔离（不放过）", not os.path.exists(target4))

        db.set_settings({"upload_scan_action": "ignore"})
        target5 = os.path.join(root, "病毒样本-5.exe")
        open(target5, "wb").write(b"MZ fake5")
        protection._scan_one(target5, "/病毒样本-5.exe", ctx)
        ok("自造的值按隔离（白名单之外一律不放过）", not os.path.exists(target5))

        # --- 扫描通过 / 扫描异常的两条老路径不受影响 ---
        protection.subprocess.run = lambda *a, **k: FakeProc(0)
        clean = os.path.join(root, "正常文件.txt")
        open(clean, "wb").write(b"hello")
        protection._scan_one(clean, "/正常文件.txt", ctx)
        ok("扫描通过：文件保留", os.path.exists(clean))
        ok("扫描通过：审计写「扫描通过」",
           "扫描通过" in ((db.latest_audit("virus_scan") or {}).get("detail") or ""),
           db.latest_audit("virus_scan"))

        protection.subprocess.run = lambda *a, **k: FakeProc(7)
        odd = os.path.join(root, "怪文件.bin")
        open(odd, "wb").write(b"x")
        protection._scan_one(odd, "/怪文件.bin", ctx)
        ok("扫描异常：文件保留", os.path.exists(odd))
        rec_err = db.latest_audit("virus_scan_error")
        ok("扫描异常：审计记为失败", bool(rec_err) and int(rec_err.get("success", 1)) == 0,
           rec_err)
        ok("扫描异常：审计写明返回码", bool(rec_err) and "7" in (rec_err.get("detail") or ""),
           rec_err)

        # 找不到 Defender：不算威胁，只报错
        protection._defender_exe = lambda: None
        miss = os.path.join(root, "缺扫描器.txt")
        open(miss, "wb").write(b"y")
        protection._scan_one(miss, "/缺扫描器.txt", ctx)
        ok("没有 Defender：文件保留", os.path.exists(miss))
        rec_none = db.latest_audit("virus_scan_error")
        ok("没有 Defender：审计提到找不到扫描程序",
           bool(rec_none) and "Defender" in (rec_none.get("detail") or ""), rec_none)
    finally:
        protection._defender_exe = original_exe
        protection.subprocess.run = original_run
    db.set_settings({"upload_scan_action": "quarantine"})


def case_admit_race():
    print("\n[2] 准入竞态：并发申请不许一起把配额写爆")
    root = os.path.join(DATA, "quoteroot")
    os.makedirs(root, exist_ok=True)
    storage.invalidate(root)
    quota_mb = 1
    limit = quota_mb * 1024 * 1024
    chunk = 100 * 1024            # 100 KB
    threads_n = 12                 # 12 × 100 KB = 1200 KB > 1 MB
    barrier = threading.Barrier(threads_n)
    admitted = []
    lock = threading.Lock()

    def worker(seq):
        token = storage.begin_upload(root)
        try:
            barrier.wait(timeout=10)        # 尽量让 12 个线程同时进判定
            res = storage.admit(token, root, quota_mb, chunk)
            if res.get("ok"):
                with lock:
                    admitted.append(seq)
                storage.commit(token, chunk)
        except Exception:
            pass
        finally:
            storage.end_upload(token)

    workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads_n)]
    for t in workers:
        t.start()
    for t in workers:
        t.join(timeout=30)
    ok("线程都跑完了", not any(t.is_alive() for t in workers))
    granted = len(admitted) * chunk
    ok("并发放行量没有超过配额", granted <= limit, (len(admitted), granted, limit))
    ok("确实有线程被拒（撞到了边界）", len(admitted) < threads_n,
       (len(admitted), threads_n))
    fp = storage.footprint(root)
    ok("落盘口径里预留已结算为 0", fp["reserved"] == 0, fp)
    ok("落盘量与实际写入一致", fp["unbanked"] == granted, (fp["unbanked"], granted))

    # 逐个串行的老用例：边界是「用量 >= 配额就拒」，所以差一块能进，正好塞满会被拒
    storage.invalidate(root)
    token = storage.begin_upload(root)
    try:
        fits = storage.admit(token, root, quota_mb, limit - chunk)
        ok("留一块空间时放行", fits.get("ok") is True, fits)
        storage.commit(token, limit - chunk)
        last = storage.admit(token, root, quota_mb, chunk)
        ok("正好塞满那一块被判超额（口径是 used >= limit）",
           last.get("ok") is False and last.get("state") == "over", last)
        ok("被拒时给出可解释的用量", last.get("used", 0) >= limit, last.get("used"))
        ok("被判超额时预留没有被偷偷加进去",
           storage.reserved_bytes(root) == 0, storage.reserved_bytes(root))
    finally:
        storage.end_upload(token)

    # 并发下「各自看到旧量」的旧 bug 若复活，这里会出现放行数超过配额
    storage.invalidate(root)
    granted2 = []
    lock2 = threading.Lock()

    def worker2(seq):
        token2 = storage.begin_upload(root)
        try:
            barrier2.wait(timeout=10)
            res = storage.admit(token2, root, quota_mb, chunk)
            if res.get("ok"):
                storage.commit(token2, chunk)
                with lock2:
                    granted2.append(seq)
        finally:
            storage.end_upload(token2)

    barrier2 = threading.Barrier(threads_n)
    threads2 = [threading.Thread(target=worker2, args=(i,)) for i in range(threads_n)]
    for t in threads2:
        t.start()
    for t in threads2:
        t.join(timeout=30)
    ok("第二轮并发同样不超额", len(granted2) * chunk <= limit,
       (len(granted2), len(granted2) * chunk, limit))


def main():
    case_scan_action()
    case_admit_race()
    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
