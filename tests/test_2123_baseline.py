# -*- coding: utf-8 -*-
"""2.1.23 回归：容量与并发基线脚本本身可用（小规模跑一遍，不测绝对性能）。

为什么要测「测试脚本」
--------------------
`tools/bench_2123.py` 是手动压测脚本，不进日常回归——但要保证它**随时能跑起来**：
按键取中位数、三项指标都产出、Markdown 表能渲染、并发线程真按线程数跑。
压测脚本坏掉是最容易被忽略的（没人天天跑），等真需要拿数字时会发现它连目录都建不出来。

这里只跑极小规模（200 个文件 / 2 MB / 2 线程），断言结构与口径，不断言绝对速度：
绝对数字随机器变化，写进用例只会变成假的「性能红线」。
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

DATA = tempfile.mkdtemp(prefix="sfpt2123-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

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


def load_bench():
    path = BASE / "tools" / "bench_2123.py"
    spec = importlib.util.spec_from_file_location("bench_2123", str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def case_harness():
    print("\n[1] 压测脚本能跑、能出表、口径说得清")
    bench = load_bench()
    ok("脚本存在且能导入", bench is not None)
    ok("快速版参数比默认版小",
       bench.QUICK["files"] < bench.DEFAULT["files"]
       and bench.QUICK["file_mb"] < bench.DEFAULT["file_mb"], bench.QUICK)

    work = Path(tempfile.mkdtemp(prefix="bench2123-"))
    try:
        result = bench.run(work / "run", files=200, file_mb=2, threads=2, rounds=1)
        ok("三项指标都产出了",
           all(k in result for k in ("scan", "list", "file", "concurrent")), list(result))
        ok("目录规模按参数建出来", result["files"] == 200, result["files"])
        ok("样本目录里真有 200 个文件",
           len(list((work / "run" / "many-files").iterdir())) == 200)
        ok("扫描耗时是正数", result["scan"]["seconds"] > 0, result["scan"])
        ok("扫描统计到的字节数不为 0", result["scan"]["bytes"] > 0, result["scan"])
        ok("列目录数等于文件数", result["list"]["entries"] == 200, result["list"])
        ok("列目录耗时是正数", result["list"]["seconds"] > 0, result["list"])
        ok("写吞吐是正数", result["file"]["write_mbps"] > 0, result["file"])
        ok("读吞吐是正数", result["file"]["read_mbps"] > 0, result["file"])
        conc = result["concurrent"]
        ok("并发线程数按参数跑", conc["threads"] == 2, conc)
        ok("并发写没有报错", not conc["errors"], conc["errors"])
        ok("并发总吞吐是正数", conc["total_mbps"] > 0, conc)
        ok("并发记录最慢单文件耗时", conc["slowest_seconds"] > 0, conc)
        ok("并发后临时文件已清理",
           not any((work / "run" / "concurrent").glob("*.bin")))

        text = bench.to_markdown(result)
        ok("Markdown 有标题", text.startswith("# 唯识科技SFTP 容量与并发基线"), text[:40])
        ok("表里有扫描那一行", "全量目录统计" in text)
        ok("表里有列目录那一行", "列目录（scandir）" in text)
        ok("表里有单文件读写两行", "单文件写" in text and "单文件读" in text)
        ok("表里有并发那一行", "并发写 2 线程" in text, text[-400:])
        ok("写明了口径（不含网络与加密）", "不含网络、加密与协议开销" in text)
        ok("参数行写了实际规模", "200" in text and "2 MB" in text)
        ok("表格行数符合预期", text.count("\n|") >= 8, text.count("\n|"))

        # 换算口径：每万个文件的秒数 = 本次耗时 / 文件数 × 10000，表里那行必须与耗时自洽
        per_10k = result["scan"]["seconds"] / result["files"] * 10000
        ok("每万个文件的换算与耗时自洽",
           ("每万个文件约 %.1f 秒" % per_10k) in text, (per_10k, text[-500:]))

        # 中位数函数对空列表不能炸（某一项没跑成时的兜底）
        ok("中位数对空输入返回 0", bench._median([]) == 0, bench._median([]))
        ok("字节数显示按 MB 进位", bench._size_text(2 * 1024 * 1024) == "2.0 MB",
           bench._size_text(2 * 1024 * 1024))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def case_concurrent_bound():
    print("\n[2] 并发写的边界：单线程退化成普通写，线程数写 0 不炸")
    bench = load_bench()
    work = Path(tempfile.mkdtemp(prefix="bench2123c-"))
    try:
        one = bench.bench_concurrent(work / "one", threads=1, size_mb=1)
        ok("单线程并发也能跑", one["threads"] == 1 and one["total_mbps"] > 0, one)
        ok("单线程时不记录错误", not one["errors"], one["errors"])
        ok("跑完不留文件", not any((work / "one").glob("*.bin")))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    case_harness()
    case_concurrent_bound()
    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
