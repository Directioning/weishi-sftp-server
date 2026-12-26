"""后台维护循环（1.9.6 / 审查意见 #18）。

之前是一个 `while True: time.sleep(3600)` 的裸线程：停不掉、看不到它在干什么、
出了问题也只在日志里留一行。现在换成可停止、可观测的小调度器：

- `stop()` 能在等待中立即唤醒并退出，关停不再多等一小时也不会挂着；
- 每个任务单独记录「上次运行时间 / 耗时 / 结果 / 最近错误」，总览页直接看；
- 单个任务抛异常不会影响其它任务，也不会让线程整体退出；
- 连续失败被计数，`healthy` 为假时总览页给出提示。
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable

log = logging.getLogger("maintenance")

TaskFn = Callable[[], Any]


def _now_text(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


class MaintenanceLoop:
    def __init__(self, tasks: list[tuple[str, TaskFn]], interval: float = 3600.0):
        self.tasks = list(tasks)
        self.interval = max(1.0, float(interval))
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.runs = 0
        self.last_run_ts: float | None = None
        self.next_run_ts: float | None = None
        self.consecutive_failures = 0
        self.last_error = ""
        self.state: dict[str, dict[str, Any]] = {
            name: {"last_run": "", "last_result": "", "last_error": "", "duration_ms": 0,
                   "failures": 0}
            for name, _ in self.tasks
        }

    # ---------------------------------------------------------------- 生命周期
    def start(self) -> "MaintenanceLoop":
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._wake.clear()
        self.next_run_ts = time.time() + self.interval
        self._thread = threading.Thread(target=self._loop, name="maintenance", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> bool:
        """立即唤醒等待并退出；返回线程是否在超时内结束。"""
        self._stop.set()
        self._wake.set()
        thread = self._thread
        self._thread = None
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)
            return not thread.is_alive()
        return True

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    # ---------------------------------------------------------------- 执行
    def run_once(self) -> dict[str, Any]:
        results: dict[str, Any] = {}
        for name, fn in self.tasks:
            started = time.perf_counter()
            err = ""
            result = ""
            try:
                value = fn()
                result = "" if value is None else str(value)[:200]
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"[:200]
                log.exception("维护任务 %s 失败", name)
            duration = int((time.perf_counter() - started) * 1000)
            with self._lock:
                item = self.state.setdefault(name, {})
                item["last_run"] = _now_text()
                item["duration_ms"] = duration
                item["last_result"] = result
                item["last_error"] = err
                if err:
                    item["failures"] = int(item.get("failures", 0)) + 1
            results[name] = {"ok": not err, "result": result, "error": err,
                             "duration_ms": duration}
        with self._lock:
            self.runs += 1
            self.last_run_ts = time.time()
            failed = [k for k, v in results.items() if not v["ok"]]
            if failed:
                self.consecutive_failures += 1
                self.last_error = "；".join(f"{k}: {results[k]['error']}" for k in failed)[:300]
            else:
                self.consecutive_failures = 0
                self.last_error = ""
        return results

    def run_now(self, timeout: float = 30.0) -> dict[str, Any]:
        """同步跑一轮（设置页「立即执行一次」与测试用）。"""
        self._wake.set()
        done = threading.Event()
        box: dict[str, Any] = {}

        def _worker():
            box.update(self.run_once())
            done.set()

        threading.Thread(target=_worker, name="maintenance-now", daemon=True).start()
        done.wait(timeout)
        return box

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.next_run_ts = time.time() + self.interval
            self._wake.wait(self.interval)
            self._wake.clear()
            if self._stop.is_set():
                break
            self.run_once()
        self.next_run_ts = None
        log.info("维护线程已停止")

    # ---------------------------------------------------------------- 观测
    def status(self) -> dict[str, Any]:
        with self._lock:
            tasks = {name: dict(item) for name, item in self.state.items()}
            runs = self.runs
            last_run = _now_text(self.last_run_ts) if self.last_run_ts else ""
            next_run = _now_text(self.next_run_ts) if (self.next_run_ts and self.running) else ""
            failures = self.consecutive_failures
            err = self.last_error
        return {
            "running": self.running,
            "interval_sec": int(self.interval),
            "interval_text": (f"{int(self.interval // 60)} 分钟" if self.interval < 3600
                              else f"{self.interval / 3600:.0f} 小时"),
            "runs": runs,
            "last_run": last_run,
            "next_run": next_run,
            "consecutive_failures": failures,
            "last_error": err,
            "tasks": tasks,
            "healthy": failures < 3,
        }
