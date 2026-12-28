# -*- coding: utf-8 -*-
"""2.1.6 回归测试：崩溃后一致性收口（记录有磁盘没有 / 磁盘有半截记录已删）。

覆盖：
- 类型一：未完成登记指向的文件不存在或 0 字节 → 进 missing 清单；
- 类型二：组目录里的 .part / .tmp 残片、库里没有登记 → 进 orphan 清单；
- 只报告：scan 不动任何文件、不删任何记录；
- 按记录清理：只删 missing 的登记行，磁盘文件不动；
- 按磁盘补登记：给残片补一条 broken 登记，文件不动、随后出现在未完成清单里；
- 崩溃标记：本次是崩溃后启动时结论里带「崩溃后首次对账」；
- 落盘：data/reconcile.json 保留最近 30 次；两种动作都写审计；
- 页面与路由：POST 三个入口、卡片文案、只报告说明。

运行：python tests/test_216_crash_reconcile.py
"""
import json
import os
import shutil
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = os.path.abspath(os.path.join(BASE, ".ci_data", "t216_" + str(int(time.time()))))
shutil.rmtree(DATA, ignore_errors=True)
os.makedirs(DATA, exist_ok=True)
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import heartbeat, reconcile  # noqa: E402

reconcile.DATA_DIR = DATA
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


def register(vpath, local_path):
    pid = db.pending_begin("alice", "sftp", vpath, local_path)
    db.pending_finish(pid, ok=False, bytes_done=0)
    return pid


def main():
    root = os.path.join(DATA, "group_a")
    os.makedirs(root, exist_ok=True)
    real_list_groups = db.list_groups
    db.list_groups = lambda: [{"name": "A组", "root_dir": root}]
    try:
        # ------------------------------------------------------------ 1. 类型一
        alive = os.path.join(root, "half.bin")
        with open(alive, "wb") as fh:
            fh.write(b"x" * 100)
        p_alive = register("/half.bin", alive)
        gone = os.path.join(root, "gone.bin")
        p_gone = register("/gone.bin", gone)
        zero = os.path.join(root, "zero.bin")
        open(zero, "wb").close()
        p_zero = register("/zero.bin", zero)

        missing = reconcile.missing_files()
        ids = [m["id"] for m in missing]
        ok("文件不见的登记进清单", p_gone in ids, ids)
        ok("0 字节也算不见", p_zero in ids, ids)
        ok("文件还在的不进清单", p_alive not in ids, ids)
        why = [m["why"] for m in missing if m["id"] == p_gone][0]
        ok("说明写清文件不存在", "不存在" in why, why)
        why = [m["why"] for m in missing if m["id"] == p_zero][0]
        ok("说明写清 0 字节", "0 字节" in why, why)

        # ------------------------------------------------------------ 2. 类型二
        part = os.path.join(root, "upload.bin.part")
        with open(part, "wb") as fh:
            fh.write(b"y" * 2048)
        tmp = os.path.join(root, "nested", "x.tmp")
        os.makedirs(os.path.dirname(tmp), exist_ok=True)
        with open(tmp, "wb") as fh:
            fh.write(b"z" * 10)
        normal = os.path.join(root, "normal.txt")
        with open(normal, "wb") as fh:
            fh.write(b"ok")

        orphan = reconcile.orphan_files()
        paths = [os.path.abspath(o["path"]) for o in orphan]
        ok("残片 .part 进清单", os.path.abspath(part) in paths, paths)
        ok("残片 .tmp 进清单", os.path.abspath(tmp) in paths, paths)
        ok("正常文件不进清单", os.path.abspath(normal) not in paths, paths)
        ok("残片带大小", any(o["size"] == 2048 for o in orphan), orphan)

        # 已被登记的文件不算孤儿
        register("/upload.bin.part", part)
        orphan2 = [os.path.abspath(o["path"]) for o in reconcile.orphan_files()]
        ok("已登记的残片不进孤儿清单", os.path.abspath(part) not in orphan2, orphan2)

        # ------------------------------------------------------------ 3. scan 只报告
        before_rows = len(db.pending_list("", limit=5000))
        before_files = sorted(os.listdir(root))
        report = reconcile.scan(trigger="manual")
        ok("对账结论带两类计数", report["counts"]["missing"] >= 2 and
           report["counts"]["orphan"] >= 1, report["counts"])
        ok("对账不动记录", len(db.pending_list("", limit=5000)) == before_rows, before_rows)
        ok("对账不动文件", sorted(os.listdir(root)) == before_files, sorted(os.listdir(root)))
        ok("结论说得清", "偏差" in report["headline"], report["headline"])
        ok("报告落盘", os.path.exists(reconcile.report_path()), str(reconcile.report_path()))

        # ------------------------------------------------------------ 4. 按记录清理
        result = reconcile.clean_records()
        ok("清理删掉了登记行", result["removed"] >= 2 and
           result["removed"] <= result["total"], result)
        left = [r["id"] for r in db.pending_list("", limit=5000)]
        ok("不见的登记已删", p_gone not in left and p_zero not in left, left)
        ok("文件还在的仍保留", p_alive in left, left)
        ok("清理不动磁盘", os.path.exists(alive) and os.path.exists(zero), alive)

        # ------------------------------------------------------------ 5. 按磁盘补登记
        adopted = reconcile.adopt_orphans()
        ok("补登记有动作", adopted["adopted"] >= 1, adopted)
        rows = db.pending_list("broken", limit=500)
        residue = [r for r in rows if r.get("protocol") == "residue"]
        ok("残片进未完成清单", bool(residue), [r.get("vpath") for r in rows][:5])
        ok("残片文件未被改动", os.path.getsize(part) == 2048, os.path.getsize(part))
        after = [os.path.abspath(o["path"]) for o in reconcile.orphan_files()]
        ok("补登记后不再算孤儿", os.path.abspath(tmp) not in after, after)

        # ------------------------------------------------------------ 6. 崩溃标记
        real_summary = heartbeat.summary
        heartbeat.summary = lambda stale_seconds=None: {
            "start_reason": "watchdog 拉起", "crash_streak": 1,
            "boot": {"clean_exit": False}, "healthy": True, "watchdog": 3}
        try:
            report = reconcile.scan(trigger="startup")
        finally:
            heartbeat.summary = real_summary
        ok("崩溃后启动能识别", report["crash"]["is_crash"] is True, report["crash"])
        ok("结论里写明崩溃后首次对账", "崩溃后首次对账" in report["headline"],
           report["headline"])

        # ------------------------------------------------------------ 7. 留存与审计
        for _ in range(35):
            reconcile.scan(trigger="loop")
        data = json.loads(open(reconcile.report_path(), encoding="utf-8").read())
        ok("只留最近 30 次", len(data["runs"]) == 30, len(data.get("runs") or []))
        rows, _total = db.list_logs(page=1, per_page=200)
        events = set(str(r.get("event") or "") for r in rows)
        ok("审计有对账扫描", "reconcile_scan" in events, sorted(events)[:8])
        ok("审计有按记录清理", "reconcile_clean" in events, sorted(events)[:8])
        ok("审计有按磁盘补登记", "reconcile_adopt" in events, sorted(events)[:8])

        info = reconcile.summary()
        ok("摘要与报告一致", info["available"] is True and
           "counts" in info and "crash" in info, info.get("headline"))
    finally:
        db.list_groups = real_list_groups

    # ------------------------------------------------------------ 8. 页面与路由
    page = open(os.path.join(BASE, "app", "templates", "pending.html"), encoding="utf-8").read()
    ok("页面有对账卡片", "崩溃后一致性对账" in page)
    ok("页面有现在对账按钮", "pending_reconcile" in page)
    ok("页面有按记录清理", "pending_reconcile_clean" in page)
    ok("页面有按磁盘补登记", "pending_reconcile_adopt" in page)
    ok("页面写明只报告不动文件", "只报告不动文件" in page)

    routes = open(os.path.join(BASE, "app", "web", "routes", "security.py"),
                  encoding="utf-8").read()
    ok("对账路由只 POST", '@_route(app, "/pending/reconcile", methods=["POST"])' in routes)
    ok("清理与补登记需要 owner", routes.count("_owner_only()") >= 2,
       routes.count("_owner_only()"))

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
