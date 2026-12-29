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
import json
import os
import shutil
import socket
import statistics
import subprocess
import sys
import threading
import time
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
    {"key": "rss_growth_pct", "text": "末 1 小时内存均值相对首 1 小时均值增长 ≤ 15%",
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
    db.set_settings({"sftp_port": str(port), "ftp_port": "0" if sftp_only else "2121"})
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
        self.stats = {"ok": 0, "fail": 0, "bytes_up": 0, "bytes_down": 0, "errors": []}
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
            "footprint": footprint, "ok": bool(abs(drift) <= QUOTA_TOLERANCE_BYTES
                                               or drift_pct <= 1.0)}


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

    started = time.time()
    meta = {"version": _app_version(), "started": now_text(started), "hours": args.hours,
            "port": args.port, "load_threads": args.load_threads, "file_mb": args.file_mb,
            "sample_seconds": args.sample_seconds, "criteria": CRITERIA,
            "host": os.environ.get("COMPUTERNAME", socket.gethostname()),
            "python": py, "root": str(root)}
    _write_state(state_path, {"meta": meta, "samples": 0, "quotas": [], "scans": {},
                              "done": False, "pid": external_pid})

    load = Load("127.0.0.1", args.port, "soak", "Soak#2026!pass", root,
                threads=args.load_threads, file_mb=args.file_mb, keep_files=args.keep_files)
    load.start()

    log_dir = data_dir / "logs"
    samples: list[dict] = []
    quotas: list[dict] = []
    scans: dict[str, float] = {"first": scan_cost(root)}
    next_quota = started + args.quota_seconds
    deadline = started + args.hours * 3600
    web_port = _web_port(data_dir)
    try:
        while True:
            now = time.time()
            row = {"at": now_text(now), "elapsed_min": round((now - started) / 60.0, 1),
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
            samples.append(row)
            _append_jsonl(samples_path, row)
            if now >= next_quota:
                quotas.append(quota_check(root))
                quotas[-1]["at"] = now_text(now)
                scans["last"] = scan_cost(root)
                _write_state(state_path, {"meta": meta, "samples": len(samples),
                                          "quotas": quotas, "scans": scans, "done": False,
                                          "pid": external_pid,
                                          "last_sample": row})
                print("[%s] 对账点 %d：偏差 %.3f%%" % (now_text(now), len(quotas),
                                                   quotas[-1]["drift_pct"]))
                next_quota += args.quota_seconds
            if now >= deadline:
                break
            time.sleep(max(1.0, float(args.sample_seconds)))
    except KeyboardInterrupt:
        print("收到中断，按当前数据出报告")
    finally:
        load.stop_all()
        log_growth = dir_bytes(log_dir) if log_dir.exists() else 0
        result = evaluate(samples, quotas, scans, log_growth, load.stats)
        _write_state(state_path, {"meta": meta, "samples": len(samples), "quotas": quotas,
                                  "scans": scans, "done": True,
                                  "verdict": result["verdict"], "checks": result["checks"],
                                  "load_errors": load.stats["errors"][:10]})
        report = render_report(meta, result, samples, quotas, scans,
                               load.stats["errors"][:5])
        (data_dir / "SOAK-REPORT.md").write_text(report, encoding="utf-8")
        print(report)
        if proc is not None:  # 只收自己起的服务，外部的绝不动
            try:
                proc.terminate()
                proc.wait(timeout=30)
            except Exception:  # noqa: BLE001
                pass
    return 0 if result["verdict"] == "通过" else 1


def _app_version() -> str:
    os.environ.pop("SFTP_DATA_DIR", None)
    from app.config import APP_VERSION
    return APP_VERSION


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
                  scans: dict, errors: list[str] | None = None) -> str:
    lines = ["# 唯识科技SFTP 长稳验证报告（%s）" % meta.get("version", ""), "",
             "- 时间：%s 起，计划 %.1f 小时" % (meta.get("started", ""), float(meta.get("hours") or 0)),
             "- 负载：%s 线程 × %s MB 上传/下载/列目录/改名/删除（真实 SFTP 协议）"
             % (meta.get("load_threads"), meta.get("file_mb")),
             "- 采样：每 %s 秒一次，共 %d 点；对账点 %d 个"
             % (meta.get("sample_seconds"), len(samples), len(quotas)),
             "- 结论：**%s**" % result["verdict"], "",
             "| 判据 | 实测 | 结论 |", "| --- | --- | --- |"]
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


def report_only(data_dir: Path) -> int:
    state = json.loads((data_dir / "soak-state.json").read_text(encoding="utf-8"))
    samples = [json.loads(line) for line in
               (data_dir / "soak-samples.jsonl").read_text(encoding="utf-8").splitlines() if line]
    log_dir = data_dir / "logs"
    log_growth = dir_bytes(log_dir) if log_dir.exists() else 0
    load_stats = {"ok": samples[-1]["ok"] if samples else 0,
                  "fail": samples[-1]["fail"] if samples else 0}
    result = evaluate(samples, state.get("quotas") or [], state.get("scans") or {},
                      log_growth, load_stats)
    text = render_report(state.get("meta") or {}, result, samples,
                         state.get("quotas") or [], state.get("scans") or {},
                         state.get("load_errors") or [])
    (data_dir / "SOAK-REPORT.md").write_text(text, encoding="utf-8")
    print(text)
    return 0 if result["verdict"] == "通过" else 1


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
    parser.add_argument("--port", type=int, default=2222)
    parser.add_argument("--python", default=None, help="起服务用的解释器（默认本进程解释器）")
    parser.add_argument("--keep-server", action="store_true", help="服务已在跑，不自起")
    parser.add_argument("--pid", type=int, default=0, help="外部已启动服务的 pid（配合 --keep-server，取内存用）")
    parser.add_argument("--report", nargs="?", const="", default=None,
                        help="只按已有数据出报告（可带目录）")
    args = parser.parse_args(argv)
    if args.report is not None:
        return report_only(Path(args.report or args.data_dir))
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
