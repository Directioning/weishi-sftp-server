# -*- coding: utf-8 -*-
"""2.1.27 长稳（soak）验证器：带负载跑 72 小时，按开跑前写死的判据出结论。

为什么要有它
------------
2.1.23 的 bench 只回答「本机多快」，回答不了「连续跑三天会不会慢慢变坏」。
真正会翻车的是这几类慢变量：内存慢慢涨、线程只增不减、日志越滚越大、
配额口径和时间偏移、大目录扫描越来越慢、看门狗半夜重启过几次没人知道。

判据先写死再开跑（写在 `docs/SOAK-2.1.27.md` 与 `CRITERIA` 常量里），
不允许跑完再挑标准——那是自欺。

用法
    python tools/longrun.py --data-dir D:\\SFTP\\_soak\\2127 --hours 72
    python tools/longrun.py --data-dir D:\\SFTP\\_soak\\2127 --hours 0.2 --sample-seconds 20  # 冒烟
    python tools/longrun.py --report D:\\SFTP\\_soak\\2127                          # 只看已有数据出报告
    python tools/longrun.py --data-dir ... --hours 0.2 --keep-server              # 不自起服务（外挂服务）

产出
    <data-dir>\\soak-state.json    每 6 小时一个对账点 + 全程元信息
    <data-dir>\\soak-samples.jsonl 每分钟一行采样
    <data-dir>\\SOAK-REPORT.md     结论（通过 / 未通过 + 每条判据的实测值）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

MB = 1024 * 1024

# ---------------------------------------------------------------- 判据（开跑前写死）
# 每一条都能被一个数字回答；不写「明显变慢」「基本稳定」这种没法验收的话。
CRITERIA = [
    {"key": "restarts", "text": "看门狗/进程重启次数 = 0（自愈次数不为零即算不稳）",
     "limit": 0, "kind": "max"},
    {"key": "thread_growth", "text": "预热后线程数：末 1 小时中位数 - 首 1 小时中位数 ≤ 6（看只增不减，不看瞬时抖动）",
     "limit": 6, "kind": "max"},
    {"key": "rss_growth_pct", "text": "末 1 小时内存中位数相对首 1 小时中位数增长 ≤ 15%",
     "limit": 15.0, "kind": "max"},
    {"key": "quota_drift_pct", "text": "每 6 小时配额口径对账偏差 ≤ 1%（且绝对差 ≤ 4 MB）",
     "limit": 1.0, "kind": "max"},
    {"key": "error_rate_pct", "text": "负载操作失败率 ≤ 0.5%",
     "limit": 0.5, "kind": "max"},
    {"key": "scan_growth", "text": "末次全量扫描耗时 / 首次扫描耗时 ≤ 1.5",
     "limit": 1.5, "kind": "max"},
    {"key": "log_growth_mb", "text": "日志目录增长 ≤ 300 MB",
     "limit": 300.0, "kind": "max"},
    {"key": "missing_ops", "text": "负载累计成功操作数 > 0（没跑起来等于没验）",
     "limit": 0, "kind": "min_exclusive"},
]

QUOTA_TOLERANCE_BYTES = 4 * MB


# ---------------------------------------------------------------- 小工具
def now_text(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts if ts else time.time()))


def _median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else 0.0


def _pct(a: float, b: float) -> float:
    """a 相对 b 变化百分比（b 为 0 时返回 0，避免除零炸在夜里）。"""
    if not b:
        return 0.0
    return (float(a) - float(b)) / float(b) * 100.0


def walk_bytes(root: Path) -> int:
    """独立数一遍磁盘真实用量（不经过任何缓存，作为对账基准）。"""
    total = 0
    if not root.exists():
        return 0
    for dirpath, _dirnames, filenames in os.walk(str(root)):
        for name in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return total


def dir_bytes(path: Path) -> int:
    return walk_bytes(path)


def free_gb(path: Path) -> float:
    """所在卷剩余空间（GB）。长稳必须自己看盘，不然写满了才发现。"""
    try:
        return shutil.disk_usage(str(path)).free / (1024 ** 3)
    except OSError:
        return -1.0


# ---------------------------------------------------------------- 采样（不依赖 psutil）
def process_rss_mb(pid: int) -> float | None:
    """取进程常驻内存（MB）。Windows 优先走 API，退回 tasklist；其它平台读 /proc。

    不引入 psutil：用户装机环境常常没有 pip，多一个第三方包就多一个装不上的理由。
    """
    if os.name == "nt":
        value = _rss_win_api(pid)
        if value is not None:
            return value
        return _rss_tasklist(pid)
    try:
        with open("/proc/%d/status" % pid, "r", encoding="utf-8") as fp:
            for line in fp:
                if line.startswith("VmRSS:"):
                    return round(float(line.split()[1]) / 1024.0, 1)
    except OSError:
        return None
    return None


def _rss_win_api(pid: int) -> float | None:
    """GetProcessMemoryInfo：不依赖 tasklist 的输出格式与语言。"""
    try:
        import ctypes
        from ctypes import wintypes

        class _Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return None
        counters = _Counters()
        counters.cb = ctypes.sizeof(_Counters)
        got = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        kernel32.CloseHandle(handle)
        if not got:
            return None
        return round(counters.WorkingSetSize / float(MB), 1)
    except Exception:  # noqa: BLE001 - 取不到内存不该中断长稳
        return None


def _rss_tasklist(pid: int) -> float | None:
    try:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                             capture_output=True, text=True, timeout=20).stdout
    except Exception:  # noqa: BLE001
        return None
    for line in out.splitlines():
        parts = [p.strip().strip('"') for p in line.split(",")]
        if len(parts) < 5:
            continue
        digits = "".join(ch for ch in parts[-1] if ch.isdigit())
        if digits:
            try:
                return round(float(digits) / 1024.0, 1)
            except ValueError:
                return None
    return None


def http_get(url: str, timeout: float = 10.0) -> str:
    """不用 requests：标准库足够，装机环境也不需要额外依赖。"""
    import urllib.request
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 - 本机回环
        return resp.read().decode("utf-8", "replace")


def parse_metric(text: str, name: str) -> float | None:
    """从 Prometheus 文本里取一个不带标签的样本值。"""
    for line in text.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        if line.startswith(name + " ") or line.startswith(name + "{"):
            try:
                return float(line.rsplit(" ", 1)[-1])
            except ValueError:
                return None
    return None


def wait_port(host: str, port: int, timeout: float = 60.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=2):
                return True
        except OSError:
            time.sleep(0.5)
    return False


# ---------------------------------------------------------------- 服务与账号准备
def seed(data_dir: Path, root: Path, username: str = "soak", password: str = "Soak#2026!pass",
         port: int = 2222, sftp_only: bool = True) -> dict:
    """建一个只给指定目录的账号，并把 SFTP 端口固定下来。

    必须在服务启动之前做：Service 起来后再从外面写 sqlite，容易被锁。
    """
    os.environ["SFTP_DATA_DIR"] = str(data_dir)
    from app import database as db, security
    db.init_db()
    # 长稳必关回收站：每轮删除都进回收站会把磁盘吃干净（2.1.28 实测 45 分钟写满 57GB）
    db.set_settings({"sftp_port": str(port), "ftp_port": "0" if sftp_only else "2121",
                     "recycle_enabled": "0"})
    group_id = None
    for group in db.list_groups():
        if group.get("name") == "soak":
            group_id = int(group["id"])
            break
    if group_id is None:
        group_id = db.create_group("soak", str(root), 7, 0, "长稳验证专用组")
    existing = [u for u in db.list_users() if u.get("username") == username]
    if existing:
        db.update_user(int(existing[0]["id"]), password_hash=security.hash_password(password),
                       enabled=1, group_id=group_id)
    else:
        db.create_user(username, security.hash_password(password), group_id, "group", 7, 1,
                       "", 4, "长稳验证专用账号")
    return {"group": group_id, "root": str(root), "port": port}


def start_server(data_dir: Path, py: str, log_path: Path, port: int = 2222) -> subprocess.Popen:
    """前台起一份服务（无窗口、不打开浏览器），输出重定向到文件。

    注意：dev 侧的 py312 是 embedded 版，带 `python312._pth`（隔离模式），
    直接 `python run.py` 会 `No module named 'app'`——所以用 -c 引导先 sys.path.insert，
    再 runpy 以 `__main__` 跑 run.py，等价于正常启动。
    """
    env = dict(os.environ)
    env["SFTP_DATA_DIR"] = str(data_dir)
    env.pop("PYTHONPATH", None)  # 宿主注入的 site-packages 会污染嵌入版解释器
    bootstrap = (
        "import sys, runpy, os;"
        "sys.path.insert(0, r'%s');"
        "sys.argv = [r'%s', '--data-dir', r'%s', '--console', '--no-open'];"
        "runpy.run_path(r'%s', run_name='__main__')"
    ) % (BASE, BASE / "run.py", data_dir, BASE / "run.py")
    log = open(str(log_path), "ab")
    return subprocess.Popen([py, "-c", bootstrap], stdout=log, stderr=log, env=env)


# ---------------------------------------------------------------- 负载
class Load:
    """带真实 SFTP 协议的开销：上传 / 下载 / 列目录 / 改名 / 删除。

    每条线程一条独立连接，循环往复；统计只记成功与失败次数、字节数、耗时。
    """

    def __init__(self, host: str, port: int, user: str, password: str, root: Path,
                 threads: int = 4, file_mb: int = 4, keep_files: int = 300) -> None:
        self.host, self.port = host, port
        self.user, self.password = user, password
        self.root = Path(root)
        self.threads = threads
        self.file_mb = file_mb
        # 2.1.27：留一个固定大小的「存量池」。全删干净的话，扫描与配额都是 1 MB 级，
        # 三天下来看不出退化；留 ~300 份文件（默认 4 MB × 300 ≈ 1.2 GB）才有信号。
        self.keep_files = max(2, int(keep_files or 0))
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.stats = {"ok": 0, "fail": 0, "bytes_up": 0, "bytes_down": 0, "errors": [],
                      # 2.1.28：每线程各自的活动计数，避免「4 线程只有 1 条在干活」也判正式负载
                      "workers": [0] * max(1, threads)}
        self._workers: list[threading.Thread] = []

    def _count(self, key: str, nbytes: int = 0, err: str = "") -> None:
        with self.lock:
            if key == "ok":
                self.stats["ok"] += 1
            elif key == "fail":
                self.stats["fail"] += 1
                if err and len(self.stats["errors"]) < 40:
                    self.stats["errors"].append(err[:160])
            if nbytes:
                self.stats["bytes_up" if key == "up" else "bytes_down"] += nbytes

    def _worker(self, index: int) -> None:
        import paramiko
        payload = os.urandom(MB)
        name = "soak%02d" % index
        cap = max(2, self.keep_files // max(1, self.threads))
        mine: list[str] = []
        while not self.stop.is_set():
            try:
                transport = paramiko.Transport((self.host, self.port))
                transport.banner_timeout = 30
                transport.connect(username=self.user, password=self.password)
                sftp = paramiko.SFTPClient.from_transport(transport)
                try:  # 这一轮内循环，减少反复建连的开销，但仍每 20 次重连一次
                    for _ in range(20):
                        if self.stop.is_set():
                            break
                        target = "%s-%d-%d.bin" % (name, int(time.time() * 1000), index)
                        size = self.file_mb
                        with sftp.file(target, "wb") as fp:
                            written = 0
                            while written < size * MB:
                                fp.write(payload)
                                written += len(payload)
                        self._count("up", size * MB)
                        sftp.stat(target)
                        with sftp.file(target, "rb") as fp:
                            got = 0
                            while True:
                                block = fp.read(MB)
                                if not block:
                                    break
                                got += len(block)
                        self._count("down", got)
                        sftp.listdir(".")
                        mine.append(target)
                        # 存留池满了：把最老的一份改名再删掉（顺带覆盖 rename / delete 两条路径）
                        while len(mine) > cap:
                            old = mine.pop(0)
                            try:
                                sftp.rename(old, old + ".old")
                                sftp.remove(old + ".old")
                            except Exception:  # noqa: BLE001 - 别的线程可能已删
                                pass
                        self._count("ok")
                        with self.lock:
                            self.stats["workers"][index] += 1
                finally:
                    try:
                        sftp.close()
                    except Exception:  # noqa: BLE001
                        pass
                    transport.close()
            except Exception as exc:  # noqa: BLE001 - 负载里任何异常都只记数，不中断
                self._count("fail", 0, "%s: %s" % (type(exc).__name__, exc))
                time.sleep(1.0)

    def start(self) -> None:
        for index in range(self.threads):
            worker = threading.Thread(target=self._worker, args=(index,), name="soak-%02d" % index)
            worker.daemon = True
            worker.start()
            self._workers.append(worker)

    def stop_all(self) -> None:
        self.stop.set()
        for worker in self._workers:
            worker.join(timeout=30)


# ---------------------------------------------------------------- 主流程
def _append_jsonl(path: Path, row: dict) -> None:
    with open(str(path), "a", encoding="utf-8") as fp:
        fp.write(json.dumps(row, ensure_ascii=False) + "\n")


def quota_check(root: Path) -> dict:
    """配额口径对账：缓存扫描值 vs 独立磁盘值 vs 台账足迹。"""
    from app import storage
    before_mode = storage.get_mode()
    storage.set_mode("standard")
    cached = int(storage.usage(str(root), budget=600).get("bytes") or 0)
    footprint = storage.footprint(str(root))
    disk = walk_bytes(root)
    drift = cached - disk
    drift_pct = (abs(drift) / disk * 100.0) if disk else (0.0 if not cached else 100.0)
    storage.set_mode(before_mode)
    return {"cached": cached, "disk": disk, "drift": drift, "drift_pct": round(drift_pct, 3),
            "footprint": footprint,
            # 2.1.29（Muse P1）：单点口径与总体一致，都要求「≤1% 且 ≤4MB」，
            # 以前这里是 or，单点标记会误导看报告的人。
            "ok": bool(abs(drift) <= QUOTA_TOLERANCE_BYTES and drift_pct <= 1.0)}


def scan_cost(root: Path) -> float:
    """一次全量扫描要多久（退化看的就是这个数）。"""
    from app import storage
    storage.invalidate(str(root))
    started = time.perf_counter()
    storage.usage(str(root), budget=600)
    return round(time.perf_counter() - started, 3)


def run(args) -> int:
    data_dir = Path(args.data_dir)
    root = data_dir / "spool"
    data_dir.mkdir(parents=True, exist_ok=True)
    root.mkdir(parents=True, exist_ok=True)
    state_path = data_dir / "soak-state.json"
    samples_path = data_dir / "soak-samples.jsonl"
    log_path = data_dir / "server.log"

    if args.skip_seed:
        info = {"group": None, "root": str(root), "port": args.port, "skipped": True}
    else:
        info = seed(data_dir, root, port=args.port)
    py = args.python or sys.executable
    proc = None
    external_pid = int(args.pid or 0)
    if not args.keep_server and not external_pid:
        proc = start_server(data_dir, py, log_path, port=args.port)
        external_pid = proc.pid
    if not wait_port("127.0.0.1", args.port, timeout=120):
        print("服务端口没起来，先看 %s" % log_path)
        return 2
    print("服务已就绪：127.0.0.1:%d（数据目录 %s，pid %s）" % (args.port, data_dir, external_pid))

    # 2.1.44：开跑前先把「这次到底测的是哪个 exe」核一遍。
    # 声明与实际不一致时默认拒绝起跑——72 小时的时间不能拿去产出一份注定不合格的证据。
    check = subject_check(getattr(args, "subject", "") or "", pid=external_pid)
    if not check["ok"]:
        print("实测对象核对不通过：%s" % "；".join(check["problems"]))
        if not getattr(args, "allow_subject_mismatch", False):
            print("拒绝起跑（改了它会烧掉 %.1f 小时却交出废证据）。"
                  " 确认要跑请加 --allow-subject-mismatch，届时证据里会标红。" % float(args.hours))
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=30)
                except Exception:  # noqa: BLE001
                    pass
            return 2
        print("按 --allow-subject-mismatch 继续起跑；这条不一致会写进证据，结论不会是「通过」。")
    else:
        print("实测对象：%s" % subject_text(check))

    started = time.time()
    started_mono = time.monotonic()   # 单调时钟计量实际运行时长，墙钟只作显示
    planned_seconds = float(args.hours) * 3600.0
    run_id = "%s-%s" % (time.strftime("%Y%m%d%H%M%S", time.localtime(started)),
                        uuid.uuid4().hex[:8])
    log_dir = data_dir / "logs"
    log_baseline = dir_bytes(log_dir) if log_dir.exists() else 0
    meta = {"version": _app_version(), "started": now_text(started), "hours": args.hours,
            "seed": "skipped" if args.skip_seed else "done",
            "port": args.port, "load_threads": args.load_threads, "file_mb": args.file_mb,
            "sample_seconds": args.sample_seconds, "criteria": CRITERIA,
            "max_disk_gb": args.max_disk_gb, "min_free_gb": args.min_free_gb,
            "run_id": run_id, "planned_seconds": planned_seconds,
            "quota_seconds": args.quota_seconds,
            "log_baseline_bytes": log_baseline,
            "host": os.environ.get("COMPUTERNAME", socket.gethostname()),
            "python": py, "root": str(root),
            "subject": args.subject or ("exe" if args.keep_server else "源码运行时"),
            "subject_check": check}
    _write_state(state_path, {"meta": meta, "samples": 0, "quotas": [], "scans": {},
                              "subject_check": check, "done": False, "pid": external_pid,
                              "run_id": run_id,
                              "completion": {"done": False, "run_id": run_id,
                                             "planned_seconds": planned_seconds,
                                             "actual_seconds": 0.0,
                                             "end_reason": "running"}})

    load = Load("127.0.0.1", args.port, "soak", "Soak#2026!pass", root,
                threads=args.load_threads, file_mb=args.file_mb, keep_files=args.keep_files)
    load.start()

    log_dir = data_dir / "logs"
    samples: list[dict] = []
    quotas: list[dict] = []
    scans: dict[str, float] = {"first": scan_cost(root)}
    next_quota = started + args.quota_seconds
    deadline = started + args.hours * 3600
    ended_reason = "error"   # 默认按异常算，正常路径自己覆盖成 deadline / interrupt / disk
    web_port = _web_port(data_dir)
    try:
        while True:
            now = time.time()
            row = {"at": now_text(now), "elapsed_min": round((now - started) / 60.0, 1),
                   "run_id": run_id,
                   "rss_mb": process_rss_mb(external_pid) if external_pid else None,
                   "threads": None, "restarts": None, "sessions": None,
                   "ok": load.stats["ok"], "fail": load.stats["fail"],
                   "bytes_up": load.stats["bytes_up"], "bytes_down": load.stats["bytes_down"]}
            try:
                text = http_get("http://127.0.0.1:%d/metrics" % web_port)
                row["threads"] = parse_metric(text, "wftp_threads")
                row["restarts"] = parse_metric(text, "wftp_watchdog_restarts_total")
                row["run_count"] = parse_metric(text, "wftp_process_run_count")
                row["sessions"] = parse_metric(text, "wftp_sessions")
            except Exception:  # noqa: BLE001 - 管理台没开也不该中断长稳
                pass
            # 磁盘保护：数据目录超上限、或整卷快写满，立刻收工出报告（别把用户盘写死）
            data_gb = dir_bytes(data_dir) / (1024 ** 3)
            disk_free = free_gb(data_dir)
            row["data_gb"] = round(data_gb, 2)
            row["free_gb"] = round(disk_free, 2)
            samples.append(row)
            _append_jsonl(samples_path, row)
            if data_gb > args.max_disk_gb or (0 <= disk_free < args.min_free_gb):
                print("[%s] 磁盘保护触发：数据 %.2f GB（上限 %.2f）、剩余 %.2f GB（下限 %.2f）"
                      % (now_text(now), data_gb, args.max_disk_gb, disk_free, args.min_free_gb))
                meta["abort"] = "disk"
                ended_reason = "disk"
                break
            if now >= next_quota:
                quotas.append(quota_check(root))
                quotas[-1]["at"] = now_text(now)
                quotas[-1]["elapsed_min"] = round((now - started) / 60.0, 1)
                scans["last"] = scan_cost(root)
                _write_state(state_path, {"meta": meta, "samples": len(samples),
                                          "quotas": quotas, "scans": scans, "done": False,
                                          "subject_check": check,
                                          "pid": external_pid, "run_id": run_id,
                                          "completion": {"done": False, "run_id": run_id,
                                                         "planned_seconds": planned_seconds,
                                                         "actual_seconds": round(time.monotonic() - started_mono, 1),
                                                         "end_reason": "running"},
                                          "last_sample": row})
                print("[%s] 对账点 %d：偏差 %.3f%%" % (now_text(now), len(quotas),
                                                   quotas[-1]["drift_pct"]))
                next_quota += args.quota_seconds
            if now >= deadline:
                ended_reason = "deadline"
                break
            time.sleep(max(1.0, float(args.sample_seconds)))
    except KeyboardInterrupt:
        ended_reason = "interrupt"
        print("收到中断，按当前数据出报告（结论只会是「未完成」）")
    finally:
        load.stop_all()
        actual_seconds = round(time.monotonic() - started_mono, 1)
        log_end = dir_bytes(log_dir) if log_dir.exists() else 0
        log_growth = log_end - log_baseline if log_end >= log_baseline else log_end
        reached = ended_reason == "deadline" and actual_seconds + 1.0 >= planned_seconds
        completion = {"done": reached, "run_id": run_id, "end_reason": ended_reason,
                      "planned_seconds": planned_seconds, "actual_seconds": actual_seconds,
                      "ended_at": now_text()}
        log_info = {"baseline": log_baseline, "end": log_end, "growth": log_growth}
        load_stats = dict(load.stats)
        result = judge(meta, samples, quotas, scans, log_growth, load_stats,
                       completion, log_info, subject_check=check)
        _write_state(state_path, {"meta": meta, "samples": len(samples), "quotas": quotas,
                                  "scans": scans, "done": completion["done"],
                                  "subject_check": check,
                                  "run_id": run_id, "completion": completion, "log": log_info,
                                  "verdict": result["verdict"], "checks": result["checks"],
                                  "evidence": result.get("evidence") or [],
                                  "reason": result.get("reason", ""),
                                  "workers": list(load_stats.get("workers") or []),
                                  "load_errors": load.stats["errors"][:10]})
        report = render_report(meta, result, samples, quotas, scans,
                               load.stats["errors"][:5], check)
        (data_dir / "SOAK-REPORT.md").write_text(report, encoding="utf-8")
        print(report)
        if proc is not None:  # 只收自己起的服务，外部的绝不动
            try:
                proc.terminate()
                proc.wait(timeout=30)
            except Exception:  # noqa: BLE001
                pass
    return verdict_exit_code(result["verdict"])


def _app_version() -> str:
    os.environ.pop("SFTP_DATA_DIR", None)
    from app.config import APP_VERSION
    return APP_VERSION


# ---------------------------------------------------------------- 实测对象交叉核对（2.1.44）
# 2.1.45（Muse 2.1.44 尾巴 #3）：版本号加边界。原来的 `2\.\d+\.\d+` 会从 IP
# `192.168.2.1` 里抽出 `2.168.2`；声明里先写「参考 2.1.28 清单，实际 2.1.44」时
# 也会抽错第一个——两边都判定顺序往「拒绝起跑」错，不危险但会白拦。
_SUBJECT_VERSION_RE = re.compile(r"(?<![\d.])2\.\d+\.\d+(?![\d.])")
_SUBJECT_HASH_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])")
# 2.1.45（Muse 2.1.44 尾巴 #2）：路径要能带空格。`D:\Program Files\WeishiFTP\WeishiFTP.exe`
# 正是实际安装路径，原来 `[^\s…]` 在空格处断开，只抽出 `Files\WeishiFTP\...`，
# 路径写对了反而判「不存在」、拒绝起跑。改成到第一个 `.exe` 为止（惰性），
# 引号包裹的路径优先整体取。
_SUBJECT_QUOTED_EXE_RE = re.compile(r"[\"'“”‘’]([^\"'“”‘’]*?\.exe)[\"'“”‘’]", re.IGNORECASE)
_SUBJECT_EXE_RE = re.compile(r"([A-Za-z]:\\[^\"'“”‘’，。；\r\n]*?\.exe|[^\s\"'“”‘’，。；\s]*\.exe)",
                             re.IGNORECASE)


def parse_subject(text: str) -> dict:
    """把 `--subject` 这段人写的说明里能核验的东西拆出来（版本 / SHA-256 / exe 路径）。

    为什么拆：`--subject` 以前就是一句自由文本，写「exe 2.1.28 / <sha256>」也行、
    写「打包版」也行——报告里看着像记录了实测对象，实际没法核。
    这里只抽可核验字段，抽不到的一律给空串，不猜。

    2.1.45（Muse 2.1.44 尾巴 #2/#3）：
    - exe 路径支持带空格 / 引号包裹，并把所有候选留下来；优先挑**盘上真存在**的那个，
      都对不上才回落到最后一个——「路径写对了起不来」比「路径写错了能起跑」更伤人。
    - 版本号取**最后一个**能独立成立的 `2.x.y`：声明通常以实际版本收尾，
      前面出现的「参考 2.1.28」只是举例。
    """
    text = str(text or "")
    versions = _SUBJECT_VERSION_RE.findall(text)
    hashes = _SUBJECT_HASH_RE.findall(text)
    candidates = [c.strip() for c in _SUBJECT_QUOTED_EXE_RE.findall(text)]
    if not candidates:
        candidates = [c.strip() for c in _SUBJECT_EXE_RE.findall(text)]
    candidates = [c for c in candidates if c]
    exe = ""
    for item in reversed(candidates):
        try:
            if Path(item).is_file():
                exe = item
                break
        except OSError:
            continue
    if not exe and candidates:
        exe = candidates[-1]
    return {"raw": text.strip(),
            "version": versions[-1] if versions else "",
            "sha256": hashes[0].lower() if hashes else "",
            "exe": exe,
            "exe_candidates": candidates}


def file_sha256(path: Path) -> str:
    """分块算文件 SHA-256（exe 有 20 MB，一次读进内存没必要）。"""
    digest = hashlib.sha256()
    with open(path, "rb") as fp:
        for block in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def process_image_path(pid: int) -> str:
    """取进程可执行文件的完整路径：Windows 走 QueryFullProcessImageNameW，其它平台读 /proc。

    不引入 psutil，理由同内存采样。取不到就返回空串，绝不抛异常打断长稳。
    """
    pid = int(pid or 0)
    if not pid:
        return ""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ""
            size = wintypes.DWORD(32768)
            buf = ctypes.create_unicode_buffer(size.value)
            got = kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
            kernel32.CloseHandle(handle)
            return buf.value if got else ""
        except Exception:  # noqa: BLE001 - 取不到路径不该中断长稳
            return ""
    try:
        return os.readlink("/proc/%d/exe" % pid)
    except OSError:
        return ""


def exe_version(path: Path) -> str:
    """读 PE 里的 ProductVersion（Windows 资源）。取不到返回空串。

    为什么不拿 `app.config.APP_VERSION` 当被测对象版本：
    `--keep-server` 跑的是已经装好的 exe，而源码目录可能早往前走了好几个版本；
    用源码版本去核 exe，会把「老 exe 在跑」这种正常情况误判成不一致。
    """
    try:
        import ctypes
        from ctypes import wintypes

        path = Path(path)
        if not path.is_file():
            return ""
        version = ctypes.WinDLL("version", use_last_error=True)
        size = version.GetFileVersionInfoSizeW(str(path), None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not version.GetFileVersionInfoW(str(path), 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        if not version.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)) or not ptr:
            return ""

        class _Fixed(ctypes.Structure):
            _fields_ = [("dwSignature", wintypes.DWORD), ("dwStrucVersion", wintypes.DWORD),
                        ("dwFileVersionMS", wintypes.DWORD), ("dwFileVersionLS", wintypes.DWORD),
                        ("dwProductVersionMS", wintypes.DWORD),
                        ("dwProductVersionLS", wintypes.DWORD)]

        fixed = ctypes.cast(ptr, ctypes.POINTER(_Fixed)).contents
        parts = (fixed.dwProductVersionMS >> 16, fixed.dwProductVersionMS & 0xFFFF,
                 fixed.dwProductVersionLS >> 16, fixed.dwProductVersionLS & 0xFFFF)
        text = "%d.%d.%d.%d" % parts
        return text[:-2] if text.endswith(".0") else text
    except Exception:  # noqa: BLE001 - 读不到版本资源不算证据问题，交给别的判据
        return ""


def subject_check(subject: str, pid: int = 0, exe_path: str = "") -> dict:
    """核对「这轮长稳测的到底是什么」：实测 exe 的 SHA-256 / 版本 vs `--subject` 声明。

    判定口径（这里的结论会进报告、进归档 manifest，所以只认能对得上的证据）：
    - 声明的 SHA-256 与实测不一致 → `ok=False`（拿旧 exe 交新版本证据，这一条就拦住）；
    - 声明的 exe 路径不存在 → `ok=False`（声明不实）；
    - 声明了版本，且能读到 exe 的版本，两者不一致 → `ok=False`；
    - 声明里没写 SHA-256，但能摸到 exe → 实测值照样补进证据（`measured=True`），
      不算错：这是「帮你把没写的补上」，不是「你写错了」。
    - 2.1.45（Muse 2.1.44 尾巴 #1）：`ok` 要求至少有一头落地——要么摸到实际 exe
      （有实测哈希），要么明确是源码运行时（`runtime_image` 非空）。原来「什么都不声明」
      反而 `ok=True`，激励方向是反的：声明错了被拦、干脆不声明反而放行。
      两头都落不了地记一条 problem，默认拒绝起跑、强跑标红，和四种不通过同一待遇。
    """
    declared = parse_subject(subject)
    path = ""
    source = ""
    image = process_image_path(pid) if pid else ""
    # 源码运行时进程镜像是 python.exe：那是解释器，不是被测对象。
    # 把它当「实际 exe」算 SHA-256 只会误导人，因此单独记下来、不参与核对。
    runtime_image = image if Path(image).name.lower().startswith(("python", "py")) else ""
    for candidate, why in ((exe_path, "参数"), (declared["exe"], "声明"),
                           ("" if runtime_image else image, "进程")):
        if candidate and Path(str(candidate)).is_file():
            path, source = str(candidate), why
            break
    measured_hash = ""
    measured_size = 0
    measured_version = ""
    if path:
        try:
            measured_hash = file_sha256(Path(path))
            measured_size = Path(path).stat().st_size
        except OSError:
            measured_hash = ""
        measured_version = exe_version(Path(path))

    problems: list[str] = []
    if declared["sha256"] and not measured_hash:
        problems.append("声明了 SHA-256，但没摸到实际 exe，无法核对")
    elif declared["sha256"] and measured_hash and declared["sha256"] != measured_hash:
        problems.append("声明的 SHA-256（%s…）与实际运行的 exe（%s…）不一致"
                        % (declared["sha256"][:12], measured_hash[:12]))
    if declared["exe"] and not Path(declared["exe"]).is_file():
        problems.append("声明的 exe 路径不存在：%s" % declared["exe"])
    if declared["version"] and measured_version and declared["version"] != measured_version:
        problems.append("声明的版本 %s 与 exe 里的版本 %s 不一致"
                        % (declared["version"], measured_version))
    # 2.1.45：两头都落不了地就不放行——没摸到 exe 也说不出是源码运行时，
    # 这份报告里的「实测对象」就等于一句谁都能写的话。
    if not path and not runtime_image:
        problems.append("既没摸到实际 exe，也看不出是源码运行时（声明与进程都核不上）")

    return {"raw": declared["raw"],
            "declared_version": declared["version"],
            "declared_sha256": declared["sha256"],
            "declared_exe": declared["exe"],
            "exe_candidates": declared.get("exe_candidates") or [],
            "exe_path": path,
            "exe_source": source,
            "runtime_image": image,
            "measured_sha256": measured_hash,
            "measured_size": measured_size,
            "measured_version": measured_version,
            "measured": bool(measured_hash) and not declared["sha256"],
            "ok": not problems,
            "problems": problems}


def subject_text(check: dict | None) -> str:
    """把核对结果渲染成一行给人看的话（报告与 manifest 共用同一口径）。"""
    if not isinstance(check, dict) or not check:
        return "未记录（2.1.44 之前的证据没有这一项）"
    bits = []
    if check.get("exe_path"):
        bits.append("exe %s（来源：%s）" % (check["exe_path"], check.get("exe_source") or "?"))
    elif check.get("runtime_image"):
        bits.append("源码运行时（进程 %s，非打包 exe）" % check["runtime_image"])
    else:
        bits.append("未能定位实际 exe")
    if check.get("measured_sha256"):
        bits.append("SHA-256 %s%s" % (check["measured_sha256"],
                                     "（实测补录）" if check.get("measured") else ""))
    if check.get("measured_version"):
        bits.append("exe 版本 %s" % check["measured_version"])
    if not check.get("ok"):
        bits.append("核对不通过：" + "；".join(check.get("problems") or ["原因未记录"]))
    return "，".join(bits)


def _web_port(data_dir: Path) -> int:
    """从数据库里读管理台端口（没读到就按默认 8080）。"""
    try:
        os.environ["SFTP_DATA_DIR"] = str(data_dir)
        from app import database as db
        value = db.get_settings().get("web_port") or "8080"
        return int(value)
    except Exception:  # noqa: BLE001
        return 8080


def _write_state(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))


# ---------------------------------------------------------------- 判定
def _num_between(item: dict, key: str) -> float | None:
    """取一个必须是非负有限数的字段；None / 空串 / 非数字一律当「缺失」返回 None。"""
    value = item.get(key)
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def validate_evidence(meta: dict, samples: list[dict], quotas: list[dict], scans: dict,
                      completion: dict, log: dict, load_stats: dict,
                      subject_check: dict | None = None) -> list[dict]:
    """先判「这份证据够不够正式验收」，再谈八项阈值。

    2.1.28 新增（Codex 2.1.27 长稳补充审查 P0）：只跑 10 分钟、遥测全空、
    对账点一个没有的合成数据，以前会被判「通过」——那是把证据缺失当成了指标达标。
    这里把「必须跑满」与「缺证据绝不判通过」两条线单独列成检查项。
    """
    checks: list[dict] = []
    WINDOW_RATIO = 0.9   # 首末窗口遥测「有值」比例门槛（与 threads/RSS 口径统一）
    planned = _num_between(meta, "planned_seconds") or 0.0
    sample_seconds = _num_between(meta, "sample_seconds") or 60.0
    quota_seconds = _num_between(meta, "quota_seconds") or 6 * 3600.0
    run_id = (completion or {}).get("run_id") or meta.get("run_id")

    def add(key: str, ok_flag: bool, text: str, actual: str) -> None:
        checks.append({"key": key, "text": text, "ok": bool(ok_flag), "actual": actual})

    verdict_done = bool((completion or {}).get("done"))
    reason = (completion or {}).get("end_reason") or "未知"
    actual_seconds = _num_between(completion or {}, "actual_seconds") or 0.0
    add("run_complete", verdict_done and actual_seconds + 1.0 >= planned and planned > 0,
        "跑满计划时长", "实际 %.1f 秒 / 计划 %.1f 秒，结束原因 %s"
        % (actual_seconds, planned, {"deadline": "到点", "interrupt": "人工中断",
                                     "error": "异常", "disk": "磁盘保护"}.get(reason, reason)))

    # 采样连续性：末点要覆盖到计划尾，相邻两点不能断档超过 2 个采样周期
    gaps: list[float] = []
    for prev, cur in zip(samples, samples[1:]):
        a, b = _num_between(prev, "elapsed_min"), _num_between(cur, "elapsed_min")
        if a is not None and b is not None:
            gaps.append(b - a)
    worst_gap = max(gaps) if gaps else 0.0
    span_min = _num_between(samples[-1], "elapsed_min") if samples else None
    covered = bool(samples) and span_min is not None and \
        span_min * 60.0 + sample_seconds >= planned
    add("samples_cover", covered and worst_gap * 60.0 <= 2.0 * sample_seconds,
        "采样覆盖全程且无断档",
        ("共 %d 点，末点 %.1f 分钟，最大间隔 %.1f 分钟"
         % (len(samples), span_min or 0, worst_gap)) if samples else "没有任何采样")

    # 2.1.29（Muse 复审探针）：中段 elapsed_min 被挖空时，相邻断档算不出来就会漏判。
    # 时间字段缺失一律显式记缺口，不再跳过。
    missing_elapsed = sum(1 for s in samples if _num_between(s, "elapsed_min") is None)
    add("samples_elapsed", bool(samples) and missing_elapsed == 0,
        "每个采样都有时间戳",
        "共 %d 点，缺时间戳 %d 点" % (len(samples), missing_elapsed))

    # 2.1.29（Muse）：run_id 不许 None 混入——混入即无法证明是同一次运行。
    same_run = bool(run_id) and bool(samples) \
        and all(s.get("run_id") == run_id for s in samples)
    missing_run = sum(1 for s in samples if s.get("run_id") in (None, ""))
    add("run_id_single", same_run, "样本同属一次运行",
        "run_id=%s，缺 run_id %d 点，样本中出现的 run_id %s"
        % (run_id, missing_run, sorted({str(s.get("run_id")) for s in samples})[:3]))

    # 对账点：72 小时 / 每 6 小时 = 12 个，须落在各自预定时间点附近，不能重复凑数
    expected = int(planned // quota_seconds) if quota_seconds > 0 else 0
    marks: list[float] = []
    tolerant = 0
    for index, item in enumerate(quotas, start=1):
        minute = _num_between(item, "elapsed_min")
        want = index * quota_seconds / 60.0
        if minute is None:
            continue
        if abs(minute - want) <= 0.25 * quota_seconds / 60.0:
            tolerant += 1
        marks.append(minute)
    add("quota_points", expected > 0 and len(quotas) >= expected and tolerant >= expected,
        "对账点按预定时间到齐",
        "应有 %d 个（每 %.0f 小时），实有 %d 个，落在预定时间点 %d 个"
        % (expected, quota_seconds / 3600.0, len(quotas), tolerant))

    # 2.1.29（Muse 复审探针）：对账点时间齐全但 drift_pct/drift 全空时，
    # 以前会被当 0 偏差判「通过」——数值缺失必须显式记缺口，不许补零。
    valued = [q for q in quotas
              if _num_between(q, "drift_pct") is not None and _num_between(q, "drift") is not None]
    add("quota_values", expected > 0 and len(quotas) >= expected and len(valued) == len(quotas),
        "对账点偏差数值可核验",
        "共 %d 个对账点，带数值 %d 个，缺数值 %d 个"
        % (len(quotas), len(valued), len(quotas) - len(valued)))

    # 首末窗口遥测必须有真值；「None」不等于 0 次重启、0 增长
    def window(values: list) -> tuple[float, float | None]:
        nums = [v for v in values if v is not None]
        return (float(len(nums)) / len(values) if values else 0.0, _median(nums) if nums else None)
    head, tail = samples[:60], samples[-60:]
    for key in ("threads", "rss_mb", "restarts", "run_count"):
        ratio_head, _ = window([s.get(key) for s in head])
        ratio_tail, tail_median = window([s.get(key) for s in tail])
        if key == "rss_mb":
            add("rss_windows", ratio_head >= 0.9 and ratio_tail >= 0.9 and tail_median is not None,
                "内存首末窗口有实测值",
                "首窗 %.0f%% / 末窗 %.0f%% 有值" % (ratio_head * 100, ratio_tail * 100))
        if key == "threads":
            add("threads_windows", ratio_head >= 0.9 and ratio_tail >= 0.9 and tail_median is not None,
                "线程首末窗口有实测值",
                "首窗 %.0f%% / 末窗 %.0f%% 有值" % (ratio_head * 100, ratio_tail * 100))
    # 2.1.29（Muse 复审探针）：以前只查末一行有计数，首末窗口全空也放行。
    # 2.1.31（Muse 复审尾巴 #1）：原实现是首窗/末窗「任一值存在」即通过，
    # 中间几千行全空也能过，与 threads/RSS 的 ≥90% 口径不一致；
    # 统一改成窗口有值比例 ≥ WINDOW_RATIO 才认。
    def _window_ratio(key: str, part: list) -> float:
        if not part:
            return 0.0
        filled = sum(1 for s in part if _num_between(s, key) is not None)
        return float(filled) / len(part)

    def _head_tail_ok(key: str) -> bool:
        if not samples:
            return False
        return (_window_ratio(key, samples[:60]) >= WINDOW_RATIO
                and _window_ratio(key, samples[-60:]) >= WINDOW_RATIO)

    def _window_text(key: str) -> str:
        if not samples:
            return "无采样"
        return "首窗 %.0f%% / 末窗 %.0f%% 有值" % (
            _window_ratio(key, samples[:60]) * 100,
            _window_ratio(key, samples[-60:]) * 100)

    add("counters_present", _head_tail_ok("restarts") and _head_tail_ok("run_count"),
        "重启/启动计数可核验",
        "restarts %s；run_count %s" % (_window_text("restarts"), _window_text("run_count")))
    add("load_windows_present", _head_tail_ok("ok") and _head_tail_ok("fail"),
        "负载成功/失败计数首末可核验",
        "ok %s；fail %s" % (_window_text("ok"), _window_text("fail")))

    # 计数只能单调不减
    regressed = False
    last_ok = last_fail = -1
    for item in samples:
        cur_ok, cur_fail = _num_between(item, "ok"), _num_between(item, "fail")
        if cur_ok is not None and last_ok >= 0 and cur_ok < last_ok:
            regressed = True
        if cur_fail is not None and last_fail >= 0 and cur_fail < last_fail:
            regressed = True
        if cur_ok is not None:
            last_ok = cur_ok
        if cur_fail is not None:
            last_fail = cur_fail
    add("counters_monotonic", not regressed, "负载计数不回退",
        "成功/失败累计单调递减" if regressed else "成功/失败累计单调不减")

    add("scans_present", bool(scans.get("first")) and bool(scans.get("last")),
        "扫描首末两次都有值",
        "首次 %s / 末次 %s" % (scans.get("first"), scans.get("last")))

    add("log_window", _num_between(log or {}, "baseline") is not None
        and _num_between(log or {}, "end") is not None,
        "日志有本次基线与末值",
        "基线 %s / 末值 %s" % (_size((log or {}).get("baseline")),
                              _size((log or {}).get("end"))))

    workers = [int(x or 0) for x in (load_stats.get("workers") or [])]
    want_workers = int(_num_between(meta, "load_threads") or 0)
    active = [w for w in workers if w > 0]
    add("workers_active", want_workers <= 1 or len(active) >= want_workers,
        "每条负载线程都有活动", "线程 %d 条，有活动 %d 条：%s"
        % (want_workers, len(active), workers))

    # 2.1.44：实测对象可核验。以前 `--subject` 是自由文本，报告里写「exe 2.1.28」，
    # 实际跑的可能还是 2.1.27 那个 exe——旧 exe 交新版本证据，谁也看不出来。
    # 口径：2.1.44 起的新证据必须核对得上；2.1.44 之前的老证据没有这一项，
    # 记「未记录」并放行（不追溯判红，正在跑的那轮不受影响）。
    declared = None if not isinstance(subject_check, dict) or not subject_check else subject_check
    if declared is None:
        add("subject_verifiable", True, "实测对象可核验（此项为本版新增）",
            "本版未记录实测对象核对（2.1.44 之前的证据），按「未记录」放行")
    else:
        add("subject_verifiable", bool(declared.get("ok")), "实测对象可核验",
            subject_text(declared))
    return checks


def judge(meta: dict, samples: list[dict], quotas: list[dict], scans: dict, log_growth: int,
          load_stats: dict, completion: dict | None = None, log: dict | None = None,
          subject_check: dict | None = None) -> dict:
    """正式入口：先验证据，再验八项阈值，最后给四态结论。

    结论只有四种：
    - `短跑`：计划时长 < 1 小时（冒烟），只代表本次短跑，绝不冒充 72 小时验收；
    - `未完成`：没跑满计划（中断 / 异常 / 磁盘保护 / 到点但时长不足）；
    - `证据不足`：跑满了，但采样、对账、遥测、扫描、日志有缺口，不能拿零值充实测；
    - 证据完整之后才可能是 `通过` / `未通过`。
    """
    planned = _num_between(meta, "planned_seconds") or 0.0
    metrics = evaluate(samples, quotas, scans, log_growth, load_stats)
    smoke = 0 < planned < 3600.0
    evidence = validate_evidence(meta, samples, quotas, scans, completion or {}, log or {},
                                 load_stats, subject_check=subject_check)
    if not samples:
        return {"verdict": "未完成", "checks": metrics["checks"], "evidence": evidence,
                "smoke": smoke,
                "reason": "没有任何采样，不能判长稳"}
    if smoke:
        bad = [c for c in metrics["checks"] if not c["ok"]]
        verdict = "短跑" if not bad else "未通过"
        return {"verdict": verdict, "checks": metrics["checks"], "evidence": evidence,
                "smoke": True,
                "reason": "计划不足 1 小时，只能算冒烟，不代表 72 小时长稳"}
    missing = [c for c in evidence if not c["ok"]]
    done = bool((completion or {}).get("done"))
    if not done:
        verdict = "未完成"
        reason = "没有跑满计划时长（结束原因：%s）" % (
            {"deadline": "到点", "interrupt": "人工中断", "error": "异常",
             "disk": "磁盘保护"}.get((completion or {}).get("end_reason") or "", "未知"))
    elif missing:
        verdict = "证据不足"
        reason = "证据缺口 %d 项：%s" % (len(missing), "、".join(c["text"] for c in missing[:4]))
    else:
        verdict = metrics["verdict"]
        reason = "" if verdict == "通过" else "八项阈值有超标"
    return {"verdict": verdict, "checks": metrics["checks"], "evidence": evidence,
            "smoke": False, "reason": reason}


def verdict_exit_code(verdict: str) -> int:
    """退出码：通过/短跑 0，未通过 1，未完成/证据不足 2。"""
    return {"通过": 0, "短跑": 0, "未通过": 1}.get(verdict, 2)


def evaluate(samples: list[dict], quotas: list[dict], scans: dict, log_growth: int,
             load_stats: dict) -> dict:
    """按 CRITERIA 逐条判定，返回 {verdict, checks}。纯函数，方便单测。"""
    checks = []
    if not samples:
        return {"verdict": "未通过", "checks": [{"key": "no_samples", "ok": False,
                                                 "actual": "没有任何采样",
                                                 "text": "至少要有采样"}]}

    # 预热 5 分钟后再看线程数与内存，避免启动期把结论带偏
    warm = [s for s in samples if float(s.get("elapsed_min") or 0) >= 5] or samples
    threads = [float(s["threads"]) for s in warm if s.get("threads") is not None]
    t_first = _median([float(s["threads"]) for s in warm
                       if s.get("threads") is not None and float(s.get("elapsed_min") or 0) < 60])
    t_last = _median([float(s["threads"]) for s in warm
                      if s.get("threads") is not None
                      and float(s.get("elapsed_min") or 0)
                      >= float(warm[-1].get("elapsed_min") or 0) - 60])
    thread_growth = (t_last - t_first) if (t_first and t_last) else 0.0

    first_hour = [s["rss_mb"] for s in warm
                  if s.get("rss_mb") is not None and float(s.get("elapsed_min") or 0) < 60]
    last_hour = [s["rss_mb"] for s in warm
                 if s.get("rss_mb") is not None
                 and float(s.get("elapsed_min") or 0) >= float(warm[-1].get("elapsed_min") or 0) - 60]
    rss_growth = _pct(_median(last_hour), _median(first_hour)) if first_hour and last_hour else 0.0

    restarts = max([float(s.get("restarts") or 0) for s in samples] or [0.0])
    runs = max([float(s.get("run_count") or 0) for s in samples] or [0.0])
    worst_quota = max([float(q.get("drift_pct") or 0) for q in quotas] or [0.0])
    worst_drift_bytes = max([abs(int(q.get("drift") or 0)) for q in quotas] or [0])

    ok, fail = int(load_stats.get("ok") or 0), int(load_stats.get("fail") or 0)
    error_rate = (fail / float(ok + fail) * 100.0) if (ok + fail) else 0.0
    first_scan = float(scans.get("first") or 0)
    last_scan = float(scans.get("last") or 0)
    scan_growth = (last_scan / first_scan) if first_scan else 0.0

    def add(key: str, ok_flag: bool, actual: str) -> None:
        item = next((c for c in CRITERIA if c["key"] == key), {"key": key, "text": key})
        checks.append({"key": key, "text": item["text"], "ok": bool(ok_flag), "actual": actual})

    add("restarts", restarts <= 0 and runs <= 1,
        "重启 %d 次 / 启动 %d 次" % (restarts, runs))
    add("thread_growth", thread_growth <= 6,
        "线程中位数 %.0f → %.0f（%+.0f），全程 %s~%s"
        % (t_first, t_last, thread_growth, min(threads) if threads else "无",
           max(threads) if threads else "无"))
    add("rss_growth_pct", rss_growth <= 15.0,
        "内存 %.1f MB → %.1f MB（%+.1f%%）" % (_median(first_hour), _median(last_hour), rss_growth)
        if first_hour and last_hour else "没有取到进程内存")
    add("quota_drift_pct", worst_quota <= 1.0 and worst_drift_bytes <= QUOTA_TOLERANCE_BYTES,
        "最大偏差 %.3f%%（%d 字节），对账 %d 次" % (worst_quota, worst_drift_bytes, len(quotas)))
    add("error_rate_pct", error_rate <= 0.5,
        "成功 %d / 失败 %d（%.3f%%）" % (ok, fail, error_rate))
    add("scan_growth", scan_growth <= 1.5,
        "首次 %.3f 秒 → 末次 %.3f 秒（%.2f×）" % (first_scan, last_scan, scan_growth))
    add("log_growth_mb", log_growth <= 300 * MB,
        "日志目录 %.1f MB" % (log_growth / MB))
    add("missing_ops", ok > 0, "成功操作 %d 次" % ok)

    verdict = "通过" if all(c["ok"] for c in checks) else "未通过"
    return {"verdict": verdict, "checks": checks}


def render_report(meta: dict, result: dict, samples: list[dict], quotas: list[dict],
                  scans: dict, errors: list[str] | None = None,
                  check: dict | None = None) -> str:
    lines = ["# 唯识科技SFTP 长稳验证报告（%s）" % meta.get("version", ""), "",
             "- 时间：%s 起，计划 %.1f 小时" % (meta.get("started", ""), float(meta.get("hours") or 0)),
             "- 实测对象：%s" % (meta.get("subject") or meta.get("python") or "未记录"),
             "- 对象核对：%s" % subject_text(check or meta.get("subject_check")),
             "- 负载：%s 线程 × %s MB 上传/下载/列目录/改名/删除（真实 SFTP 协议）"
             % (meta.get("load_threads"), meta.get("file_mb")),
             "- 采样：每 %s 秒一次，共 %d 点；对账点 %d 个"
             % (meta.get("sample_seconds"), len(samples), len(quotas)),
             "- 结论：**%s**" % result["verdict"], ""]
    if result.get("reason"):
        lines += ["- 判定依据：%s" % result["reason"], ""]
    if result.get("evidence"):
        lines += ["## 验收资格（先验证据，再验阈值）", "", "| 项目 | 实测 | 结论 |", "| --- | --- | --- |"]
        for item in result["evidence"]:
            lines.append("| %s | %s | %s |" % (item["text"], item["actual"],
                                              "通过" if item["ok"] else "**不满足**"))
        lines += [""]
    lines += ["## 八项阈值", "", "| 判据 | 实测 | 结论 |", "| --- | --- | --- |"]
    for item in result["checks"]:
        lines.append("| %s | %s | %s |" % (item["text"], item["actual"],
                                          "通过" if item["ok"] else "**未通过**"))
    if quotas:
        lines += ["", "## 配额口径对账（每 6 小时）", "",
                  "| 时间 | 缓存扫描 | 磁盘实际 | 偏差 | 偏差% |", "| --- | --- | --- | --- | --- |"]
        for q in quotas:
            lines.append("| %s | %s | %s | %d | %.3f%% |"
                         % (q.get("at", ""), _size(q.get("cached", 0)), _size(q.get("disk", 0)),
                            int(q.get("drift") or 0), float(q.get("drift_pct") or 0)))
    if samples:
        lines += ["", "## 采样首末对比", "",
                  "| 项目 | 首次 | 末次 |", "| --- | --- | --- |",
                  "| 内存 MB | %s | %s |" % (samples[0].get("rss_mb"), samples[-1].get("rss_mb")),
                  "| 线程数 | %s | %s |" % (samples[0].get("threads"), samples[-1].get("threads")),
                  "| 累计成功操作 | %s | %s |" % (samples[0].get("ok"), samples[-1].get("ok"))]
    lines += ["", "口径：本机回环 + 真实 SFTP 协议；内存取进程 RSS（tasklist / VmRSS），"
                  "不引入 psutil。判据在开跑前写死在 `docs/SOAK-%s.md`。" % meta.get("version", "")]
    if errors:
        lines += ["", "## 负载侧异常（前 %d 条）" % len(errors), ""]
        lines += ["- `%s`" % item for item in errors]
    return "\n".join(lines) + "\n"


def _size(value) -> str:
    try:
        value = int(value or 0)
    except (TypeError, ValueError):
        return str(value)
    if abs(value) >= MB:
        return "%.1f MB" % (value / MB)
    if abs(value) >= 1024:
        return "%.1f KB" % (value / 1024)
    return "%d 字节" % value


def _expect_kind(value, kind, label: str):
    """按预期类型收口：缺省（None）给空容器，类型写坏一律 ValueError。

    2.1.32（Muse 复审 2.1.31 的尾巴）：state 顶层是对象、但子字段被写成别的类型时，
    以前 get 出来直接当对象/数组用，会抛 AttributeError（如 meta="x"）或 TypeError
    （如 workers=3），对读者是「程序崩了」而不是「证据坏了」。这里在入口统一把关，
    把异常补全成带字段名与实测值的 ValueError，由 report_only / archive_evidence
    打印并返回 2。
    """
    if value is None:
        return kind()
    if not isinstance(value, kind):
        raise ValueError("soak-state.json 的 %s 应为%s，实际是 %s：%r"
                         % (label,
                            "对象（JSON object）" if kind is dict else "数组（JSON array）",
                            type(value).__name__, value))
    return value


def _load_evidence(data_dir: Path) -> dict:
    """读归档证据并重算结论（不写文件）。report_only 与 archive_evidence 共用。

    2.1.31（Muse 复审尾巴 #2）：state 不是对象、样本某行不是对象、末行缺 ok/fail
    这类坏证据，以前直接抛 JSONDecodeError / KeyError 给作者看。现在统一转成
    ValueError（带人话），由调用方打印并返回 2。
    2.1.32：子字段（meta / quotas 及每项 / scans / completion / log / workers /
    load_errors）类型也逐项把关，同样只抛 ValueError。
    """
    try:
        state = json.loads((data_dir / "soak-state.json").read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError("soak-state.json 不是合法 JSON（第 %d 行）：%s"
                         % (exc.lineno, exc.msg)) from None
    if not isinstance(state, dict):
        raise ValueError("soak-state.json 顶层不是对象，无法当作长稳证据")
    samples = []
    for lineno, line in enumerate(
            (data_dir / "soak-samples.jsonl").read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError("soak-samples.jsonl 第 %d 行不是合法 JSON：%s"
                             % (lineno, exc.msg)) from None
        if not isinstance(item, dict):
            raise ValueError("soak-samples.jsonl 第 %d 行不是对象" % lineno)
        samples.append(item)
    meta = _expect_kind(state.get("meta"), dict, "meta")
    quotas = _expect_kind(state.get("quotas"), list, "quotas")
    for idx, item in enumerate(quotas, start=1):
        if not isinstance(item, dict):
            raise ValueError("soak-state.json 的 quotas 第 %d 项应为对象，实际是 %s：%r"
                             % (idx, type(item).__name__, item))
    scans = _expect_kind(state.get("scans"), dict, "scans")
    completion = state.get("completion")
    if completion is not None:
        completion = _expect_kind(completion, dict, "completion")
    log_info = state.get("log")
    if log_info is not None:
        log_info = _expect_kind(log_info, dict, "log")
    workers = _expect_kind(state.get("workers"), list, "workers")
    load_errors = _expect_kind(state.get("load_errors"), list, "load_errors")
    # 2.1.44：实测对象核对段。老证据没有这一项（None 合法，按「未记录」处理）；
    # 写坏了（比如写成字符串）就是坏证据，别让下游 subject_text 抛 AttributeError。
    subject_check = _expect_kind(state.get("subject_check"), dict, "subject_check") if \
        state.get("subject_check") is not None else None
    if completion is None:   # 旧版 state 没有完成标志：不臆造，按「未完成」处理
        last_min = _num_between(samples[-1], "elapsed_min") if samples else None
        completion = {"done": False, "run_id": state.get("run_id") or meta.get("run_id"),
                      "end_reason": "legacy", "planned_seconds": meta.get("planned_seconds") or 0,
                      "actual_seconds": (last_min or 0.0) * 60.0}
    # 2.1.34（Muse 复审 2.1.32 尾巴）：completion.done 是完成标志，
    # 以前直接 bool() 取真值——写成字符串 "false" 会被当成「已跑满」判通过。
    # 这里要求真正的布尔值，不是布尔就按坏证据处理（返回 2，不冒充通过）。
    done = completion.get("done")
    if not isinstance(done, bool):
        raise ValueError("soak-state.json 的 completion.done 应为 true / false，实际是 %s：%r"
                         % (type(done).__name__, done))
    try:
        log_growth = int((log_info or {}).get("growth") or 0)
    except (TypeError, ValueError):
        raise ValueError("soak-state.json 的 log.growth 不是数字：%r"
                         % (log_info or {}).get("growth")) from None
    # 末行缺 ok/fail 时以前会 KeyError；这里视为坏证据，给调用方一个人话原因。
    last = samples[-1] if samples else {}
    if samples and (_num_between(last, "ok") is None or _num_between(last, "fail") is None):
        raise ValueError("soak-samples.jsonl 末行缺 ok/fail 负载计数，无法当作长稳证据")
    load_stats = {"ok": _num_between(last, "ok") or 0,
                  "fail": _num_between(last, "fail") or 0,
                  "workers": workers}
    try:
        result = judge(meta, samples, quotas, scans, log_growth, load_stats, completion, log_info,
                       subject_check=subject_check)
    except TypeError as exc:
        # 字段类型写坏后，真正的报错往往发生在 judge 里的比较/相加；
        # 兜一层，保证对外仍然是「证据坏了」的 ValueError，而不是程序崩了。
        raise ValueError("证据字段类型不对，无法判定：%s" % exc) from None
    return {"meta": meta, "samples": samples, "quotas": quotas, "scans": scans,
            "completion": completion, "log": log_info, "result": result,
            "subject": state.get("subject") or "", "errors": load_errors,
            "subject_check": subject_check}


def report_only(data_dir: Path) -> int:
    """按归档证据重算，只读已落盘的终态，不去现读可能已经变化的日志目录。"""
    try:
        data = _load_evidence(data_dir)
    except ValueError as exc:
        print("证据不可用，无法出报告：%s" % exc)
        return 2
    except OSError as exc:
        print("证据文件读不出来，无法出报告：%s" % exc)
        return 2
    text = render_report(data["meta"], data["result"], data["samples"], data["quotas"],
                         data["scans"], data["errors"], data.get("subject_check"))
    (data_dir / "SOAK-REPORT.md").write_text(text, encoding="utf-8")
    print(text)
    return verdict_exit_code(data["result"]["verdict"])


def archive_evidence(data_dir: Path, dest: Path) -> int:
    """把一次长稳的证据整理成可递交的归档目录（2.1.30）。

    为什么做：72 小时跑完以后，证据散在数据目录里、报告是现算的，
    别人（或半年后的自己）拿到时无法判断「这份报告是不是从这份样本算出来的」。
    归档做三件事：
    1) 只归档**必需的三件**：`soak-state.json`、`soak-samples.jsonl`、重算出的 `SOAK-REPORT.md`；
    2) `manifest.json` 记录版本、判定、退出码、实测对象、每个文件的大小与 SHA-256、生成时间；
    3) 归档前用同一套 `judge()` 重算一次，结论与 manifest 一致，避免「报告与样本对不上」。
    缺必需文件直接报错返回 2，不生成半份归档。
    2.1.31（Muse 复审尾巴 #2）：坏证据（state 坏 JSON、样本行缺键）不再抛异常，
    一律打印人话并返回 2；目标目录非空时拒绝，避免旧文件混在归档里、不进 manifest。
    """
    required = [data_dir / "soak-state.json", data_dir / "soak-samples.jsonl"]
    missing = [p.name for p in required if not p.is_file()]
    if missing:
        print("缺必需证据，拒绝归档：%s" % "、".join(missing))
        return 2
    if dest.exists() and any(dest.iterdir() if dest.is_dir() else [dest]):
        print("目标目录非空，拒绝归档：%s（请换空目录，免得旧文件混进来" % dest)
        print("  且不在 manifest 里、接收方分不清哪份是本次证据）")
        return 2
    try:
        data = _load_evidence(data_dir)
    except ValueError as exc:
        print("证据不可用，拒绝归档：%s" % exc)
        return 2
    except OSError as exc:
        print("证据文件读不出来，拒绝归档：%s" % exc)
        return 2
    dest.mkdir(parents=True, exist_ok=True)
    report = dest / "SOAK-REPORT.md"
    report.write_text(render_report(data["meta"], data["result"], data["samples"],
                                    data["quotas"], data["scans"], data["errors"],
                                    data.get("subject_check")),
                      encoding="utf-8")
    files = []
    for src in required:
        target = dest / src.name
        target.write_bytes(src.read_bytes())
        files.append(target)
    files.append(report)
    entries = []
    for path in files:
        raw = path.read_bytes()
        entries.append({"name": path.name, "size": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest()})
    verdict = data["result"]["verdict"]
    manifest = {
        "version": data["meta"].get("version") or "",
        "subject": data["subject"],
        "subject_check": data.get("subject_check") or None,
        "verdict": verdict,
        "exit_code": verdict_exit_code(verdict),
        "reason": data["result"].get("reason") or "",
        "planned_seconds": data["meta"].get("planned_seconds"),
        "actual_seconds": (data["completion"] or {}).get("actual_seconds"),
        "end_reason": (data["completion"] or {}).get("end_reason"),
        "run_id": (data["completion"] or {}).get("run_id"),
        "samples": len(data["samples"]),
        "quota_points": len(data["quotas"]),
        "created_at": now_text(),
        "files": entries,
    }
    (dest / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print("已归档到 %s：判定「%s」，样本 %d 点，对账点 %d 个"
          % (dest, verdict, len(data["samples"]), len(data["quotas"])))
    # 2.1.50：归档完提醒下一步——归档里的实测 exe 与发版清单指不指同一个二进制，
    # 光看两份文件看不出来，得跑一遍联动核对。
    print("  下一步核对归档与发版清单是否指同一个 exe：")
    print("  python tools/soak_release_check.py --archive %s --assets <dist 目录>" % dest)
    return manifest["exit_code"]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="唯识科技SFTP 长稳（soak）验证")
    parser.add_argument("--data-dir", default=r"D:\SFTP\_soak\2127")
    parser.add_argument("--hours", type=float, default=72.0)
    parser.add_argument("--sample-seconds", type=float, default=60.0)
    parser.add_argument("--quota-seconds", type=float, default=6 * 3600.0)
    parser.add_argument("--load-threads", type=int, default=4)
    parser.add_argument("--file-mb", type=int, default=4)
    parser.add_argument("--keep-files", type=int, default=300,
                        help="存留池大小（份）；全删干净看不出扫描/配额退化")
    parser.add_argument("--max-disk-gb", type=float, default=6.0,
                        help="数据目录占用上限（GB），超了自动停并出报告")
    parser.add_argument("--min-free-gb", type=float, default=2.0,
                        help="整卷剩余空间下限（GB），低于它自动停并出报告")
    parser.add_argument("--port", type=int, default=2222)
    parser.add_argument("--python", default=None, help="起服务用的解释器（默认本进程解释器）")
    parser.add_argument("--keep-server", action="store_true", help="服务已在跑，不自起")
    parser.add_argument("--skip-seed", action="store_true",
                        help="不再 seed（账号与三项设置在起服务之前已经 seed 过；"
                             "配合 --keep-server 用，避免服务运行中写库）")
    parser.add_argument("--pid", type=int, default=0, help="外部已启动服务的 pid（配合 --keep-server，取内存用）")
    parser.add_argument("--subject", default="",
                        help="实测对象（打包 EXE 路径 / 版本 / SHA-256 或源码提交），写进报告与 state")
    parser.add_argument("--allow-subject-mismatch", action="store_true",
                        help="实测对象核对不通过时仍起跑（证据里会标红，结论不会是「通过」）")
    parser.add_argument("--report", nargs="?", const="", default=None,
                        help="只按已有数据出报告（可带目录）")
    parser.add_argument("--archive", default=None,
                        help="把数据目录里的长稳证据归档到指定目录（写 manifest 与校验和）")
    args = parser.parse_args(argv)
    if args.archive:
        return archive_evidence(Path(args.data_dir), Path(args.archive))
    if args.report is not None:
        return report_only(Path(args.report or args.data_dir))
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
