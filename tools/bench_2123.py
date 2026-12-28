# -*- coding: utf-8 -*-
"""2.1.23 容量与并发基线（手动跑的压测脚本，不进日常回归）。

为什么要有它
------------
「稳定性优先」这件事，光有功能与用例不够：还得知道**这台机器在什么规模下会开始变慢**。
以前的 bench_164 只测一个回环上传，既没有大目录扫描，也没有并发。这里补三张表：

1. **大目录扫描**：N 个文件的一次全量统计要多久（`storage.usage`），
   以及直接列目录要多久（服务端 `listdir` 走的就是这条路径）；
2. **大文件读写**：一个文件多大时吞吐掉下来（写、读各测一轮，按 MB/s 报）；
3. **并发写**：T 个线程同时各写一个文件，总吞吐与单文件耗时（含最慢那个），
   用来判断「多客户端同时传到底会不会互相拖死」。

口径说明（写出来避免以后误读）
- 都是**本机回环 / 直写磁盘**的数字，不含网络、加密与协议开销；SFTP 实际吞吐会低于这里；
- 每个数字跑 `--rounds` 轮取中位数（默认 3），避免一次抖动影响结论；
- 结果落一份 Markdown（默认 `bench-2123.md`），可以直接贴进说明书或 issue。

用法
    python tools/bench_2123.py --dir D:\\Temp\\bench2123 --files 20000 --file-mb 256 --threads 4
    python tools/bench_2123.py --quick        # 快速版，30 秒内出结果
"""
from __future__ import annotations

import argparse
import os
import shutil
import statistics
import sys
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

MB = 1024 * 1024
CHUNK = MB

QUICK = {"files": 2000, "file_mb": 32, "threads": 4, "rounds": 1}
DEFAULT = {"files": 20000, "file_mb": 256, "threads": 4, "rounds": 3}


def _median(values):
    values = [v for v in values if v is not None]
    if not values:
        return 0.0
    return statistics.median(values)


def prepare(root: Path, files: int) -> float:
    """建 N 个小文件（每个 1 KB），返回建库耗时。"""
    root.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    payload = b"x" * 1024
    for index in range(files):
        with open(root / ("f%05d.dat" % index), "wb") as fp:
            fp.write(payload)
    return round(time.perf_counter() - started, 2)


def bench_scan(root: Path, rounds: int) -> dict:
    """一次全量目录统计（storage.usage）的耗时。"""
    from app import storage
    times = []
    for _ in range(rounds):
        storage.invalidate(str(root))
        started = time.perf_counter()
        info = storage.usage(str(root), budget=600)
        times.append(time.perf_counter() - started)
        bytes_seen = info.get("bytes", 0)
    return {"seconds": round(_median(times), 4), "bytes": bytes_seen}


def bench_list(root: Path, rounds: int) -> dict:
    """直接列目录（服务端 listdir 的底层路径）的耗时。"""
    times, count = [], 0
    for _ in range(rounds):
        started = time.perf_counter()
        with os.scandir(str(root)) as it:
            count = sum(1 for _ in it)
        times.append(time.perf_counter() - started)
    return {"seconds": round(_median(times), 6), "entries": count}


def bench_file(target: Path, size_mb: int, rounds: int) -> dict:
    """单文件写 / 读吞吐（MB/s）。"""
    write, read = [], []
    size = size_mb * MB
    payload = os.urandom(CHUNK)
    for _ in range(rounds):
        started = time.perf_counter()
        with open(target, "wb") as fp:
            written = 0
            while written < size:
                block = payload if size - written >= CHUNK else payload[: size - written]
                fp.write(block)
                written += len(block)
            fp.flush()
            os.fsync(fp.fileno())
        write.append(size / (time.perf_counter() - started) / MB)
        started = time.perf_counter()
        with open(target, "rb") as fp:
            while fp.read(CHUNK):
                pass
        read.append(size / (time.perf_counter() - started) / MB)
    return {"write_mbps": _median(write), "read_mbps": _median(read), "size_mb": size_mb}


def bench_concurrent(folder: Path, threads: int, size_mb: int) -> dict:
    """T 个线程同时各写一个文件：总吞吐、单文件耗时与最慢的那一个。"""
    folder.mkdir(parents=True, exist_ok=True)
    size = size_mb * MB
    payload = os.urandom(CHUNK)
    durations, errors = [], []
    barrier = threading.Barrier(threads)

    def worker(index: int) -> None:
        target = folder / ("conc%02d.bin" % index)
        try:
            barrier.wait(timeout=30)
            started = time.perf_counter()
            with open(target, "wb") as fp:
                written = 0
                while written < size:
                    block = payload if size - written >= CHUNK else payload[: size - written]
                    fp.write(block)
                    written += len(block)
                fp.flush()
            durations.append(time.perf_counter() - started)
        except Exception as exc:  # noqa: BLE001 - 压测里只记录，不中断
            errors.append("%s: %s" % (type(exc).__name__, exc))
        finally:
            try:
                os.unlink(target)
            except OSError:
                pass

    started_all = time.perf_counter()
    workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=600)
    elapsed = time.perf_counter() - started_all
    total_mb = threads * size_mb
    return {
        "threads": threads,
        "size_mb": size_mb,
        "wall_seconds": round(elapsed, 2),
        "total_mbps": round(total_mb / elapsed, 2) if elapsed else 0.0,
        "slowest_seconds": round(max(durations), 4) if durations else 0.0,
        "median_seconds": round(statistics.median(durations), 4) if durations else 0.0,
        "errors": errors,
    }


def run(base: Path, files: int, file_mb: int, threads: int, rounds: int) -> dict:
    """跑完整的三张表。目录放在 base 下，跑完不自动删（失败时可以现场看）。"""
    base = Path(base)
    dir_root = base / "many-files"
    conc_dir = base / "concurrent"
    big_file = base / "big.bin"
    if dir_root.exists():
        shutil.rmtree(dir_root, ignore_errors=True)
    result = {"files": files, "file_mb": file_mb, "threads": threads, "rounds": rounds,
              "dir": str(base), "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    result["prepare_seconds"] = prepare(dir_root, files)
    result["scan"] = bench_scan(dir_root, rounds)
    result["list"] = bench_list(dir_root, rounds)
    result["file"] = bench_file(big_file, file_mb, rounds)
    result["concurrent"] = bench_concurrent(conc_dir, threads, max(8, file_mb // 4))
    try:
        os.unlink(big_file)
    except OSError:
        pass
    return result


def to_markdown(result: dict) -> str:
    """把结果渲染成一张能直接贴出去的 Markdown 表。"""
    scan, listing, single = result["scan"], result["list"], result["file"]
    conc = result["concurrent"]
    per_file = (scan["seconds"] / result["files"] * 1000) if result["files"] else 0.0
    lines = [
        "# 唯识科技SFTP 容量与并发基线（2.1.23）",
        "",
        "- 生成时间：%s" % result["started"],
        "- 本机目录：`%s`" % result["dir"],
        "- 参数：目录 %d 个文件、大文件 %d MB、并发 %d 线程、每项 %d 轮取中位数"
        % (result["files"], result["file_mb"], result["threads"], result["rounds"]),
        "",
        "| 项目 | 规模 | 耗时 | 换算 |",
        "| --- | --- | --- | --- |",
        "| 建样本目录 | %d 个 1 KB 文件 | %.2f 秒 | — |"
        % (result["files"], result["prepare_seconds"]),
        "| 全量目录统计（配额扫描） | %d 个文件 / %s | %.2f 秒 | 每万个文件约 %.1f 秒 |"
        % (result["files"], _size_text(scan["bytes"]), scan["seconds"],
           per_file * 10000 / 1000),
        "| 列目录（scandir） | %d 个条目 | %.3f 秒 | — |"
        % (listing["entries"], listing["seconds"]),
        "| 单文件写 | %d MB | — | %.1f MB/s |" % (single["size_mb"], single["write_mbps"]),
        "| 单文件读 | %d MB | — | %.1f MB/s |" % (single["size_mb"], single["read_mbps"]),
        "| 并发写 %d 线程 × %d MB | 合计 %d MB | %.2f 秒 | 总吞吐 %.1f MB/s，"
        "最慢的单文件 %.2f 秒 |"
        % (conc["threads"], conc["size_mb"], conc["threads"] * conc["size_mb"],
           conc["wall_seconds"], conc["total_mbps"], conc["slowest_seconds"]),
        "",
        "口径：本机直写磁盘，不含网络、加密与协议开销；SFTP 实测吞吐会低于上表。",
    ]
    if conc["errors"]:
        lines.append("")
        lines.append("并发写过程中出现的错误：")
        lines.extend("- %s" % item for item in conc["errors"])
    return "\n".join(lines) + "\n"


def _size_text(size: int) -> str:
    if size >= MB:
        return "%.1f MB" % (size / MB)
    if size >= 1024:
        return "%.1f KB" % (size / 1024)
    return "%d 字节" % size


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="唯识科技SFTP 容量与并发基线")
    parser.add_argument("--dir", default=str(Path(os.environ.get("TEMP", ".")) / "bench2123"))
    parser.add_argument("--files", type=int, default=None)
    parser.add_argument("--file-mb", type=int, default=None)
    parser.add_argument("--threads", type=int, default=None)
    parser.add_argument("--rounds", type=int, default=None)
    parser.add_argument("--quick", action="store_true", help="快速版（30 秒内）")
    parser.add_argument("--out", default=None, help="Markdown 输出路径，默认同目录 bench-2123.md")
    args = parser.parse_args(argv)
    preset = QUICK if args.quick else DEFAULT
    files = args.files or preset["files"]
    file_mb = args.file_mb or preset["file_mb"]
    threads = args.threads or preset["threads"]
    rounds = args.rounds or preset["rounds"]
    result = run(Path(args.dir), files, file_mb, threads, rounds)
    text = to_markdown(result)
    out = Path(args.out) if args.out else Path(args.dir).parent / "bench-2123.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(text)
    print("已写入：%s" % out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
