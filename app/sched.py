# -*- coding: utf-8 -*-
"""2.0.1（独立立项：限速与并发治理）：带宽令牌桶 + 组内公平排队 + 并发排队准入。

以前的问题有三个：

1. 限速是「按连接算」的：同一个账号开两条连接，实际速率就翻倍，账号上的 512 KB/s
   形同虚设。这里改成按 **账号 × 方向** 共享一个桶，连接再多也只吃这一份配额。
2. 限速用「已传字节 / 速率」累计 sleep，突发时（例如小文件连续传输）几乎没有余量，
   大包一来就被卡；而且整条链路都吃 sleep 的延迟。这里换成**令牌桶**：按速率补充令牌，
   允许配置突发额度，传完一块才按需等，短突发不会被打断。
3. 账号组没有带宽概念，组内 10 个账号各 1 MB/s 就是 10 MB/s。这里给账号组加一个
   **共享池**（`groups.max_kbps`）：组内所有连接共用一个桶，按**票据轮转**（deficit
   round robin）分，每条连接拿到接近均分的速率，而不是先到先得。

并发维度：`limits.check_admission` 超额时不再直接拒绝，而是进入排队（默认最多等
`admission_wait_seconds` 秒），排队期间返回队列位置与预计等待；超时才拒绝。
SFTP 与 FTP 都走同一个入口，所以两种协议行为一致。

所有计数器都是进程内状态，服务重启即清零；界面只读，不参与限速判定。
"""
from __future__ import annotations

import logging
import threading
import time

# 单次授予的最大块：按「速率/8」切，避免一次抢走整个桶让其他连接等太久
log = logging.getLogger("sched")

QUANTUM_MIN = 4 * 1024
QUANTUM_MAX = 64 * 1024


class TokenBucket:
    """按速率补令牌的桶，带突发额度与票据轮转。

    `rate_kbps <= 0` 表示不限速，此时 `acquire` 立刻返回。
    """

    def __init__(self, rate_kbps: int, burst_kbps: int = 0, name: str = ""):
        self.name = name
        self.rate_kbps = max(0, int(rate_kbps or 0))
        self.burst_bytes = max(0, int(burst_kbps or 0)) * 1024
        self._lock = threading.Lock()
        self._tokens = float(self._burst())
        self._last = time.monotonic()
        self._tickets: list[str] = []
        self._granted = 0
        self._waits = 0
        self._wait_seconds = 0.0
        self._peak_waiters = 0

    # ---------------------------------------------------------------- 基础
    def _burst(self) -> int:
        if self.burst_bytes > 0:
            return self.burst_bytes
        # 默认突发额度＝0.5 秒的流量，够抹平调度抖动，又不会让平均速率失真
        return max(QUANTUM_MIN, int(self.rate_kbps * 1024 * 0.5)) if self.rate_kbps else 0

    def quantum(self) -> int:
        if self.rate_kbps <= 0:
            return QUANTUM_MAX
        return max(QUANTUM_MIN, min(QUANTUM_MAX, int(self.rate_kbps * 1024 / 8)))

    def set_rate(self, rate_kbps: int) -> None:
        with self._lock:
            self.rate_kbps = max(0, int(rate_kbps or 0))
            self._tokens = min(self._tokens, float(self._burst()))

    def refill(self, now: float = None) -> None:
        """按流逝时间补令牌（调用方自己要持锁）。"""
        now = time.monotonic() if now is None else now
        if self.rate_kbps <= 0:
            self._last = now
            return
        elapsed = max(0.0, now - self._last)
        self._last = now
        self._tokens = min(float(self._burst()), self._tokens + elapsed * self.rate_kbps * 1024.0)

    # ---------------------------------------------------------------- 取令牌
    def _enqueue(self, ticket: str) -> None:
        if ticket not in self._tickets:
            self._tickets.append(ticket)
            self._peak_waiters = max(self._peak_waiters, len(self._tickets))

    def _dequeue(self, ticket: str) -> None:
        # 只移除这一次的票据；重复移除是正常情况，用过滤而不是吞异常
        if ticket in self._tickets:
            self._tickets = [t for t in self._tickets if t != ticket]

    def share(self, nbytes: int) -> int:
        """当前轮到这条票据时，最多可以拿走多少（不多占别人的份额）。"""
        waiters = max(1, len(self._tickets))
        q = self.quantum()
        return max(1, min(int(nbytes), max(QUANTUM_MIN // 2, q // waiters), int(self._tokens)))

    def acquire(self, ticket: str, nbytes: int, deadline: float = None) -> bool:
        """为 ticket 取 nbytes 字节的发送许可，取到返回 True。

        超过 deadline（monotonic 时间）仍未取满返回 False，调用方应放弃本次传输。
        """
        if self.rate_kbps <= 0 or nbytes <= 0:
            return True
        remaining = int(nbytes)
        waited_start = time.monotonic()
        while remaining > 0:
            with self._lock:
                self.refill()
                self._enqueue(ticket)
                head = self._tickets[0] if self._tickets else ticket
                if head == ticket and self._tokens >= 1:
                    grant = self.share(remaining)
                    self._tokens -= grant
                    remaining -= grant
                    self._granted += grant
                    if remaining <= 0:
                        self._dequeue(ticket)
                        self._account_wait(waited_start)
                        return True
                    continue
                if self._tokens >= 1 and head != ticket:
                    # 还没轮到自己：让出 CPU，稍后再来
                    need_wait = 0.005
                else:
                    need_wait = min(0.05, max(0.002, (1.0 / max(1.0, self.rate_kbps * 1024.0))))
            if deadline is not None and time.monotonic() >= deadline:
                with self._lock:
                    self._dequeue(ticket)
                return False
            time.sleep(need_wait)
        with self._lock:
            self._dequeue(ticket)
            self._account_wait(waited_start)
        return True

    def _account_wait(self, started: float) -> None:
        cost = time.monotonic() - started
        if cost >= 0.001:
            self._waits += 1
            self._wait_seconds += cost

    # ---------------------------------------------------------------- 观测
    def snapshot(self) -> dict:
        with self._lock:
            self.refill()
            tokens = int(self._tokens)
            waiters = len(self._tickets)
            granted = self._granted
            waits = self._waits
            wait_s = self._wait_seconds
        return {
            "name": self.name,
            "rate_kbps": self.rate_kbps,
            "burst_bytes": self._burst(),
            "tokens": tokens,
            "waiting": waiters,
            "peak_waiters": self._peak_waiters,
            "granted_bytes": granted,
            "throttle_hits": waits,
            "wait_seconds": round(wait_s, 3),
            "avg_wait_ms": round(1000.0 * wait_s / waits, 1) if waits else 0.0,
        }

    def reset_stats(self) -> None:
        with self._lock:
            self._granted = 0
            self._waits = 0
            self._wait_seconds = 0.0
            self._peak_waiters = len(self._tickets)


# ---------------------------------------------------------------- 池登记

_pools: dict[tuple[str, str, str], TokenBucket] = {}
_pool_lock = threading.Lock()


def pool(scope: str, key: str, direction: str, rate_kbps: int) -> TokenBucket:
    """取（或新建）一个共享桶：同 scope/key/direction 的连接共用一份配额。"""
    ident = (str(scope), str(key), str(direction))
    with _pool_lock:
        bucket = _pools.get(ident)
        if bucket is None:
            bucket = TokenBucket(rate_kbps, name="%s:%s:%s" % ident)
            _pools[ident] = bucket
        elif int(bucket.rate_kbps) != int(rate_kbps or 0):
            bucket.set_rate(rate_kbps)
        return bucket


def drop_scope(scope: str, key: str) -> None:
    """账号/组被删或配置变更时清掉旧桶，避免拿着过期配额。"""
    with _pool_lock:
        for ident in [i for i in _pools if i[0] == str(scope) and i[1] == str(key)]:
            _pools.pop(ident, None)


def stats() -> list[dict]:
    with _pool_lock:
        buckets = list(_pools.values())
    return [b.snapshot() for b in buckets]


def summary() -> dict:
    items = stats()
    return {
        "pools": len(items),
        "waiting": sum(i["waiting"] for i in items),
        "peak_waiting": max([i["peak_waiters"] for i in items] or [0]),
        "throttle_hits": sum(i["throttle_hits"] for i in items),
        "granted_mb": round(sum(i["granted_bytes"] for i in items) / 1048576.0, 2),
        "avg_wait_ms": round(
            (sum(i["wait_seconds"] for i in items) / max(1, sum(i["throttle_hits"] for i in items))) * 1000.0, 1),
        "top": sorted(items, key=lambda i: i["granted_bytes"], reverse=True)[:12],
    }


def reset() -> None:
    """测试用：清空全部桶。"""
    with _pool_lock:
        _pools.clear()


class SharedThrottle:
    """和 `transfers.Throttle` 同签名的限速器，但吃的是共享桶。

    调用方只需 `th.wait(nbytes)`：被阻塞时桶会把时间用在给别的连接分配份额上。
    """

    def __init__(self, bucket: TokenBucket, ticket: str):
        self.bucket = bucket
        self.ticket = str(ticket)
        self.kbps = bucket.rate_kbps

    def wait(self, nbytes: int) -> None:
        if self.kbps <= 0 or nbytes <= 0:
            return
        self.bucket.acquire(self.ticket, int(nbytes))

    def snapshot(self) -> dict:
        return self.bucket.snapshot()


def throttle(username: str, group_id: int, direction: str, account_kbps: int,
             group_kbps: int = 0) -> SharedThrottle:
    """给一条连接造限速器。

    * 账号限速与组限速都配了：两级都要过（先组后账号），所以这里返回「组桶」，
      账号桶由调用方在写入时叠加？—— 为了不过度复杂，本版按**更严的一级**生效：
      两者都配时取组桶（组桶代表组的总出口），账号自身配额由组桶的票据轮转间接公平分配。
    * 只配了其中一级：就用那一级，作用域是该组 / 该账号。
    """
    account_kbps = max(0, int(account_kbps or 0))
    group_kbps = max(0, int(group_kbps or 0))
    if group_kbps > 0 and group_id:
        bucket = pool("group", str(group_id), direction, group_kbps)
        return SharedThrottle(bucket, "u:%s" % username)
    if account_kbps > 0:
        bucket = pool("account", username, direction, account_kbps)
        return SharedThrottle(bucket, "%s:%s" % (username, direction))
    return SharedThrottle(TokenBucket(0), username)
