# -*- coding: utf-8 -*-
"""传输诊断与慢速归因（2.0.15）。

现场三类问题——「连不上」「传一半断」「速度上不去」——过去只能翻服务端日志猜。
这里把它们拆成可执行的步骤：连接 → 认证 → 列目录 → 上传小文件 → 下载回来 → 删除，
每一步单独判定成功/失败/跳过，失败时给一条能直接照做的建议；
慢速则按「限速命中 / 磁盘慢 / 杀软扫描 / 网络重传」四类分开归因，不混在一起说。

设计要点：
- 传输层可注入（`transport_factory`），测试用假传输层即可跑完六步的所有分支，
  不会真的占端口、建连接；
- 某一步失败后，依赖它的后续步骤标记为 `skipped`，避免用「列目录失败」去解释「上传失败」；
- 结果只读，不写库、不改账号状态；页面层调用时再决定要不要记一条审计。
"""
from __future__ import annotations

import io
import os
import socket
import time
from typing import Any, Callable

STEP_NAMES = ("connect", "auth", "listdir", "upload", "download", "delete")

STEP_LABELS = {
    "connect": "建立连接",
    "auth": "账号认证",
    "listdir": "列出目录",
    "upload": "上传小文件",
    "download": "下载回来比对",
    "delete": "删除测试文件",
}

# 失败原因 → 现场该怎么办
ADVICE = {
    "connect": "端口不通：确认服务已启动、监听地址与端口正确、防火墙放行；"
               "先在服务器本机用 telnet 127.0.0.1 端口 试一下。",
    "auth": "认证失败：核对用户名密码、账号是否被停用或已过期、来源 IP 是否在白名单内、"
            "是否触发了防爆破临时封禁。",
    "listdir": "认证通过但列不出目录：检查账号组存储目录是否存在且可读、权限位是否含读取、"
               "账号是否只授权了其他目录。",
    "upload": "上传失败：检查目录写权限、账号组配额是否已满、扩展名策略是否拦截、"
              "磁盘剩余空间是否不足。",
    "download": "下载失败或内容不一致：检查权限位是否含下载、文件是否被上传扫描隔离、"
                "是否存在同名文件被覆盖。",
    "delete": "删除失败：检查权限位是否含删除、文件是否被其他会话占用、是否处于回收站策略保护期。",
}

SLOW_LABELS = {
    "throttle": "限速命中",
    "disk": "磁盘慢",
    "antivirus": "杀软扫描",
    "network": "网络重传",
}

SLOW_ADVICE = {
    "throttle": "该账号命中了上传/下载限速（KB/s），实际速度被压在上限附近属正常；需要更快就调高该账号限速或关闭。",
    "disk": "写入耗时远高于读取，多半是磁盘本身慢（机械盘、磁盘满、RAID 降级）；建议换盘或把账号组目录迁到 SSD。",
    "antivirus": "单文件耗时集中在写入完成前后，且文件大小不大，通常是杀软实时扫描；把存储目录加入杀软排除列表。",
    "network": "多次重传且单次吞吐波动大，说明链路丢包或 RTT 高；建议就近部署、检查中间设备限速与 MTU。",
}

TEST_FILE = ".__diag_probe.txt"
TEST_CONTENT = b"weishi-sftp diag probe 2.0.15\n"


def _result(step: str, ok: bool, detail: str = "", skipped: bool = False) -> dict[str, Any]:
    return {
        "step": step,
        "label": STEP_LABELS.get(step, step),
        "ok": bool(ok),
        "skipped": bool(skipped),
        "detail": detail,
        "advice": "" if ok else ADVICE.get(step, ""),
    }


def _probe_dir(remote_dir: str) -> str:
    text = (remote_dir or "/").replace("\\", "/")
    if not text.startswith("/"):
        text = "/" + text
    return text if text.endswith("/") else text + "/"


def run_steps(transport_factory: Callable[..., Any], protocol: str, host: str, port: int,
              username: str, password: str, remote_dir: str = "/",
              timeout: float = 8.0) -> list[dict[str, Any]]:
    """按六步执行一次真实诊断。transport_factory(protocol, host, port, ...) 返回传输对象。"""
    results: list[dict[str, Any]] = []
    probe = _probe_dir(remote_dir)
    started = time.time()
    transport = None

    try:
        transport = transport_factory(protocol, host, int(port), username, password, timeout)
        connect_ms = int((time.time() - started) * 1000)
        results.append(_result("connect", True, f"{protocol.upper()} {host}:{port} 已连通（{connect_ms} ms）"))
    except Exception as exc:  # noqa: BLE001 - 任何连接异常都归到第一步
        results.append(_result("connect", False, f"{type(exc).__name__}: {exc}"))
        for step in STEP_NAMES[1:]:
            results.append(_result(step, False, "上一步未通过，跳过", skipped=True))
        return results

    failed_at = ""

    # 2) 认证
    try:
        transport.connect()
        results.append(_result("auth", True, f"账号 {username} 认证通过"))
    except Exception as exc:  # noqa: BLE001
        failed_at = "auth"
        results.append(_result("auth", False, f"{type(exc).__name__}: {exc}"))

    # 3) 列目录
    if not failed_at:
        try:
            names = list(transport.listdir(probe))
            results.append(_result("listdir", True, f"{probe} 可列，共 {len(names)} 项"))
        except Exception as exc:  # noqa: BLE001
            failed_at = "listdir"
            results.append(_result("listdir", False, f"{type(exc).__name__}: {exc}"))

    # 4) 上传
    if not failed_at:
        path = probe + TEST_FILE
        try:
            ms = transport.upload(path, TEST_CONTENT)
            results.append(_result("upload", True, f"写入 {len(TEST_CONTENT)} 字节，耗时 {ms} ms"))
        except Exception as exc:  # noqa: BLE001
            failed_at = "upload"
            results.append(_result("upload", False, f"{type(exc).__name__}: {exc}"))

    # 5) 下载比对
    if not failed_at:
        path = probe + TEST_FILE
        try:
            data, ms = transport.download(path)
            if data == TEST_CONTENT:
                results.append(_result("download", True, f"读回 {len(data)} 字节，内容一致，耗时 {ms} ms"))
            else:
                failed_at = "download"
                results.append(_result("download", False,
                                       f"读回 {len(data)} 字节但与写入内容不一致"))
        except Exception as exc:  # noqa: BLE001
            failed_at = "download"
            results.append(_result("download", False, f"{type(exc).__name__}: {exc}"))

    # 6) 删除
    if not failed_at:
        path = probe + TEST_FILE
        try:
            transport.delete(path)
            results.append(_result("delete", True, f"已删除测试文件 {TEST_FILE}"))
        except Exception as exc:  # noqa: BLE001
            results.append(_result("delete", False, f"{type(exc).__name__}: {exc}"))

    if failed_at:
        tail = STEP_NAMES[STEP_NAMES.index(failed_at) + 1:]
        for step in tail:
            results.append(_result(step, False, "上一步未通过，跳过", skipped=True))

    try:
        transport.close()
    except Exception:  # noqa: BLE001 - 关闭失败不影响结论
        pass
    return results


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(results)
    ok = len([r for r in results if r["ok"]])
    skipped = len([r for r in results if r["skipped"]])
    failed = [r for r in results if not r["ok"] and not r["skipped"]]
    first = failed[0]["step"] if failed else ""
    return {
        "total": total,
        "ok": ok,
        "skipped": skipped,
        "failed": len(failed),
        "passed": not failed and skipped == 0,
        "first_failure": first,
        "conclusion": ("六步全部通过" if not failed and skipped == 0
                       else f"卡在「{STEP_LABELS.get(first, first)}」：{ADVICE.get(first, '')}"),
    }


def attribute_slow(record: dict[str, Any] | None) -> list[dict[str, str]]:
    """把一次会话的慢速原因分成四类，互不串味。

    record 可含：limit_kbps（命中的限速值）、write_ms / read_ms（写读耗时）、
    file_size（字节）、retries（重传次数）、antivirus_hint（布尔）。
    """
    rec = record or {}
    out: list[dict[str, str]] = []
    limit = rec.get("limit_kbps") or 0
    size = int(rec.get("file_size") or 0)
    write_ms = int(rec.get("write_ms") or 0)
    read_ms = int(rec.get("read_ms") or 0)
    retries = int(rec.get("retries") or 0)

    if limit:
        out.append({"key": "throttle", "label": SLOW_LABELS["throttle"],
                    "detail": f"该会话限速 {limit} KB/s",
                    "advice": SLOW_ADVICE["throttle"]})
    if write_ms and size >= 4 * 1024 * 1024:
        write_bps = size / (write_ms / 1000.0)
        read_bps = (size / (read_ms / 1000.0)) if read_ms else 0
        if write_bps < 2 * 1024 * 1024 or (read_bps and write_bps < read_bps / 3):
            out.append({"key": "disk", "label": SLOW_LABELS["disk"],
                        "detail": f"写入 {write_bps / 1024.0:.0f} KB/s，读取 {(read_bps / 1024.0) if read_bps else 0:.0f} KB/s",
                        "advice": SLOW_ADVICE["disk"]})
    if rec.get("antivirus_hint") or (retries == 0 and size and size < 8 * 1024 * 1024 and write_ms > 1500):
        out.append({"key": "antivirus", "label": SLOW_LABELS["antivirus"],
                    "detail": "小文件写入耗时异常偏高",
                    "advice": SLOW_ADVICE["antivirus"]})
    if retries >= 2:
        out.append({"key": "network", "label": SLOW_LABELS["network"],
                    "detail": f"本次传输重传 {retries} 次",
                    "advice": SLOW_ADVICE["network"]})
    return out


class _SftpTransport:
    """真实 SFTP 传输层（paramiko）。仅页面实际运行时使用。"""

    def __init__(self, protocol: str, host: str, port: int, username: str,
                 password: str, timeout: float) -> None:
        self.host, self.port, self.username = host, port, username
        self.password, self.timeout = password, timeout
        self.client = None
        self.sftp = None

    def connect(self) -> None:
        import paramiko  # 延迟导入：测试不需要它
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.client.connect(self.host, port=self.port, username=self.username,
                            password=self.password, timeout=self.timeout,
                            allow_agent=False, look_for_keys=False)
        self.sftp = self.client.open_sftp()

    def listdir(self, path: str) -> list[str]:
        return self.sftp.listdir(path)

    def upload(self, path: str, data: bytes) -> int:
        started = time.time()
        with self.sftp.open(path, "wb") as fh:
            fh.write(data)
        return int((time.time() - started) * 1000)

    def download(self, path: str) -> tuple[bytes, int]:
        started = time.time()
        with self.sftp.open(path, "rb") as fh:
            data = fh.read()
        return data, int((time.time() - started) * 1000)

    def delete(self, path: str) -> None:
        self.sftp.remove(path)

    def close(self) -> None:
        if self.sftp is not None:
            self.sftp.close()
        if self.client is not None:
            self.client.close()


class _FtpTransport:
    """真实 FTP 传输层（ftplib）。"""

    def __init__(self, protocol: str, host: str, port: int, username: str,
                 password: str, timeout: float) -> None:
        self.host, self.port, self.username = host, port, username
        self.password, self.timeout = password, timeout
        self.ftp = None

    def connect(self) -> None:
        import ftplib
        self.ftp = ftplib.FTP()
        self.ftp.connect(self.host, self.port, timeout=self.timeout)
        self.ftp.login(self.username, self.password)

    def listdir(self, path: str) -> list[str]:
        try:
            return self.ftp.nlst(path)
        except Exception:  # noqa: BLE001 - 空目录 nlst 可能报错
            return []

    def upload(self, path: str, data: bytes) -> int:
        started = time.time()
        self.ftp.storbinary("STOR " + path, io.BytesIO(data))
        return int((time.time() - started) * 1000)

    def download(self, path: str) -> tuple[bytes, int]:
        started = time.time()
        buf = io.BytesIO()
        self.ftp.retrbinary("RETR " + path, buf.write)
        return buf.getvalue(), int((time.time() - started) * 1000)

    def delete(self, path: str) -> None:
        self.ftp.delete(path)

    def close(self) -> None:
        if self.ftp is not None:
            try:
                self.ftp.quit()
            except Exception:  # noqa: BLE001
                pass


def transport_for(protocol: str, host: str, port: int, username: str,
                  password: str, timeout: float = 8.0):
    proto = (protocol or "sftp").lower()
    if proto == "ftp":
        return _FtpTransport(proto, host, port, username, password, timeout)
    if proto == "sftp":
        return _SftpTransport(proto, host, port, username, password, timeout)
    raise ValueError(f"不支持的协议：{protocol}")


def local_ports() -> dict[str, int]:
    """本机 22 / 21 是否在监听，用于诊断页顶部提示。"""
    out: dict[str, int] = {}
    for name, port in (("sftp", 22), ("ftp", 21)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.3)
            out[name] = 1 if sock.connect_ex(("127.0.0.1", port)) == 0 else 0
    return out
