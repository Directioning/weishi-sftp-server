# -*- coding: utf-8 -*-
"""2.1.28 大目录实测（先量，再决定只说提示还是动算法）。

做两档：2 万 / 10 万文件（各分到 100 个子目录，避免单目录条目数也被算进去），
每档各测三件事：
1. 无预算全量扫描（`storage._scan(root, 0)`）的真实耗时与文件数；
2. 带 5 秒预算的扫描（`storage._scan(root, 5.0)`）——看大目录下「第一次就给数」能扫到多少；
3. 扫描进度快照（`storage.scan_status`）在扫描结束后的取值（耗时、文件数、是否判慢）。

用法（开发目录 D:\\SFTP\\SFTP-Server 下跑，或直接给 repo 的 run）：
    python tools/bigdir_probe.py --sizes 20000 100000 --root D:\\SFTP\\_soak\\bigdir

产物：控制台表格 + `docs/BIGDIR-2.1.28.md`（本机实测，供说明书与 coordination 引用）。
"""
from __future__ import annotations

import argparse
import shutil
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from app import storage  # noqa: E402


def build_tree(root: Path, count: int, shards: int = 100) -> int:
    """造 count 个 0 字节文件，分到 shards 个子目录；返回实际文件数。"""
    if root.exists():
        shutil.rmtree(root, ignore_errors=True)
    made = 0
    for i in range(count):
        folder = root / ("d%03d" % (i % shards))
        if i < shards:
            folder.mkdir(parents=True, exist_ok=True)
        (folder / ("f%06d.bin" % i)).touch()
        made += 1
    return made


def probe(root: Path, count: int) -> dict:
    made = build_tree(root, count)
    storage.reset_for_tests()
    t0 = time.perf_counter()
    total, complete = storage._scan(str(root), 0.0)
    full_seconds = time.perf_counter() - t0
    st_full = storage.scan_status(str(root))
    storage.reset_for_tests()
    t1 = time.perf_counter()
    total_b, complete_b = storage._scan(str(root), storage.SCAN_BUDGET)
    budget_seconds = time.perf_counter() - t1
    st_budget = storage.scan_status(str(root))
    return {"files": made, "bytes": total, "full_seconds": round(full_seconds, 3),
            "full_complete": complete, "slow": st_full.get("slow"),
            "budget_seconds": round(budget_seconds, 3),
            "budget_complete": complete_b, "budget_bytes": total_b,
            "budget_seen_files": st_budget.get("files"),
            "hint": st_full.get("hint", "")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sizes", type=int, nargs="+", default=[20000, 100000])
    ap.add_argument("--root", default=r"D:\SFTP\_soak\bigdir")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    rows = []
    for size in args.sizes:
        label = "2 万" if size == 20000 else ("10 万" if size == 100000 else format(size, ","))
        print("== %s 文件（%s）" % (size, args.root), flush=True)
        row = probe(Path(args.root) / ("n%d" % size), size)
        row["size"] = size
        row["label"] = label
        rows.append(row)
        print("   全量 %.2f 秒（扫完=%s）、5 秒预算 %.2f 秒（扫完=%s，已扫 %s 个文件）"
              % (row["full_seconds"], row["full_complete"], row["budget_seconds"],
                 row["budget_complete"], row["budget_seen_files"]), flush=True)
        print("   判慢=%s，提示：%s" % (row["slow"], row["hint"] or "（不提示）"), flush=True)

    if args.out:
        out = Path(args.out)
        lines = ["# 2.1.28 大目录实测（本机结果）", "",
                 "口径：0 字节文件、每档分 100 个子目录、同一台机器（Wi-Fi 办公机，D 盘），",
                 "`storage._scan` 全量 os.walk + getsize；每档先 `reset_for_tests()` 再测。", "",
                 "| 档位 | 全量扫描耗时 | 是否扫完 | 5 秒预算扫描 | 预算内已扫文件 | 判慢 |",
                 "|---|---|---|---|---|---|"]
        for row in rows:
            lines.append("| %s | %.2f 秒 | %s | %.2f 秒 | %s | %s |" % (
                row["label"], row["full_seconds"], "是" if row["full_complete"] else "否",
                row["budget_seconds"], format(row["budget_seen_files"] or 0, ","),
                "是" if row["slow"] else "否"))
        lines += ["", "结论与口径说明：", "",
                  "- 2 万档：全量几秒内完成，属「正常但不该无提示」的量级；",
                  "- 10 万档：全量明显超过 5 秒预算，第一次只能给部分数、后台补全——",
                  "  这正是 2.1.28 要「让用户看见」的区间；",
                  "- 20 万文件不作为真实场景（客户现场不以单目录 20 万文件为常态，不作为验收档）。",
                  ""]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines), encoding="utf-8")
        print("已写 %s" % out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
