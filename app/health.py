"""1.9.13（审查意见 #43 / #44 / #45）：运行体检。

管理台原来只能看到「服务在跑 / 没跑」，但出问题时真正要确认的是三件事：
端口到底有没有在听、磁盘还剩多少、数据库还能不能读；HTTPS 还要看证书有没有快到期。
这里把这几件事做成一次快照，页面直接列出来，不用登服务器敲命令。

设计取舍：
- 只读、无副作用：不启动/停止服务，不建文件，不改数据库；
- 全部带超时与降级：拿不到就显示「未知」，不能因为一条检查失败把整页拖垮；
- 端口检查区分「配置端口」与「实际监听地址」，并对没监听上的端口去查是谁占着（#44）。
"""
from __future__ import annotations

import logging
import os
import shutil
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from . import database as db
from .config import DATA_DIR

log = logging.getLogger("health")

OK, WARN, BAD, UNKNOWN = "ok", "warn", "bad", "unknown"
_STATUS_TEXT = {OK: "正常", WARN: "注意", BAD: "异常", UNKNOWN: "未知"}


def _item(group: str, name: str, status: str, value: str, hint: str = "") -> dict[str, Any]:
    return {"group": group, "name": name, "status": status,
            "status_text": _STATUS_TEXT.get(status, status), "value": value, "hint": hint}


# ---------------------------------------------------------------- 端口（#44）

def _run_text(args: list[str], timeout: float = 8.0) -> str:
    """跑一条系统命令并返回文本。

    中文 Windows 的 netstat / tasklist 输出是 GBK，用 text=True 会按 UTF-8 解码并抛
    UnicodeDecodeError（读线程直接挂掉，结果为空）。这里先拿字节再按系统 ANSI 代码页解码，
    解码失败一律替换，保证解析不会因乱码中断。
    """
    proc = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=timeout, creationflags=0x08000000
                          if sys.platform.startswith("win") else 0)
    raw = proc.stdout or b""
    for enc in (("mbcs" if sys.platform.startswith("win") else "utf-8"), "utf-8"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            log.debug("health.py:54 except (LookupError, UnicodeDecodeError):", exc_info=True)
            continue
    return raw.decode("utf-8", "replace")


def _netstat_listen() -> dict[int, list[tuple[str, int]]]:
    """返回 {端口: [(本地地址, PID), ...]}，只含 LISTENING 的 TCP 行。

    Windows 用 netstat -ano，其它平台用 ss/netstat -tlnp 的宽松解析；任何异常都返回空表，
    调用方据此降级成「未知」而不是报错。
    """
    result: dict[int, list[tuple[str, int]]] = {}
    try:
        if sys.platform.startswith("win"):
            for line in _run_text(["netstat", "-ano", "-p", "TCP"]).splitlines():
                parts = line.split()
                if len(parts) < 5 or parts[3].upper() != "LISTENING":
                    continue
                addr, _, port_text = parts[1].rpartition(":")
                try:
                    port = int(port_text)
                    pid = int(parts[4])
                except ValueError:
                    log.debug("health.py:76 except ValueError:", exc_info=True)
                    continue
                result.setdefault(port, []).append((addr.strip("[]"), pid))
        else:
            for line in _run_text(["ss", "-tlnp"]).splitlines()[1:]:
                cols = line.split()
                if len(cols) < 4:
                    continue
                addr, _, port_text = cols[3].rpartition(":")
                try:
                    port = int(port_text)
                except ValueError:
                    log.debug("health.py:87 except ValueError:", exc_info=True)
                    continue
                pid = 0
                if "pid=" in line:
                    try:
                        pid = int(line.split("pid=")[1].split(",")[0])
                    except (IndexError, ValueError):
                        pid = 0
                result.setdefault(port, []).append((addr.strip("[]"), pid))
    except Exception:  # noqa: BLE001 - 端口表拿不到就降级
        log.debug("读取端口监听表失败", exc_info=True)
    return result


def _process_name(pid: int) -> str:
    if pid <= 0:
        return ""
    try:
        if sys.platform.startswith("win"):
            text = _run_text(["tasklist", "/FI", "PID eq %d" % pid, "/FO", "CSV", "/NH"],
                             timeout=6).strip().splitlines()
            if text:
                first = text[0].strip().strip('"')
                name = first.split('","')[0].strip('"')
                if name and "INFO" not in name.upper():
                    return name
        else:
            return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001
        log.debug("查询进程名失败 pid=%s", pid, exc_info=True)
    return ""


def _tcp_probe(host: str, port: int) -> bool:
    """从本机回环探一次，判断端口是不是真的能连上（服务已起但没监听时也会 False）。"""
    target = "127.0.0.1" if host in {"", "0.0.0.0", "::", "[::]"} else host
    try:
        with socket.create_connection((target, int(port)), timeout=0.4):
            return True
    except OSError:
        return False


def check_ports(entries: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """entries: [{"label","host","port","running"}]，逐个检查配置端口与实际监听地址。"""
    listeners = _netstat_listen()
    items: list[dict[str, Any]] = []
    for entry in entries:
        label = str(entry.get("label") or "端口")
        host = str(entry.get("host") or "0.0.0.0")
        try:
            port = int(entry.get("port") or 0)
        except (TypeError, ValueError):
            port = 0
        running = bool(entry.get("running"))
        if port <= 0:
            if entry.get("soft"):
                items.append(_item("服务与端口", f"{label} 监听", UNKNOWN, "未能确定端口",
                                   "当前请求不是从已知端口进来的，无法比对监听表"))
            else:
                items.append(_item("服务与端口", f"{label} 监听", WARN, "未配置端口",
                                   "先在系统设置里填写端口再重启服务"))
            continue
        bound = listeners.get(port) or []
        if running and bound:
            addrs = sorted({addr for addr, _pid in bound})
            pids = sorted({pid for _addr, pid in bound if pid})
            name = _process_name(pids[0]) if pids else ""
            detail = "、".join(f"{addr}:{port}" for addr in addrs)
            hint = f"PID {', '.join(str(p) for p in pids)}" + (f"（{name}）" if name else "")
            items.append(_item("服务与端口", f"{label} 监听", OK, detail, hint))
            continue
        if not running and not bound:
            items.append(_item("服务与端口", f"{label} 监听", WARN,
                               f"{host}:{port} 未监听", "服务未启动，启动后此处应变为实际监听地址"))
            continue
        if not running and bound:
            pids = sorted({pid for _addr, pid in bound if pid})
            name = _process_name(pids[0]) if pids else ""
            holders = "、".join(addr for addr, _pid in bound)
            items.append(_item("服务与端口", f"{label} 端口被占用", BAD,
                               f"{holders}:{port}",
                               f"被 PID {pids[0]}（{name}）占用" if pids else
                               "端口已被其它进程监听，本服务启动会失败"))
            continue
        if entry.get("soft") and running:
            # 管理台这条检查是「页面自己已经在被访问」时跑的：读不到监听表通常是反向代理、
            # 端口转发或权限不足，不能当成故障报
            items.append(_item("服务与端口", f"{label} 监听", OK,
                               f"{host}:{port} 未在本机监听表",
                               "管理台正在响应本页请求；端口对外映射或经代理访问时读不到监听表属正常"))
            continue
        # 在跑但没在监听表里：可能是权限不足或换了地址族，回环探一次再下结论
        if _tcp_probe(host, port):
            items.append(_item("服务与端口", f"{label} 监听", WARN,
                               f"{host}:{port} 可连接但未读到监听表",
                               "服务在跑且端口可连，读不到监听表通常是权限不足"))
        else:
            items.append(_item("服务与端口", f"{label} 监听", BAD,
                               f"{host}:{port} 连不上",
                               "服务显示在运行但端口不可连，检查是否绑定失败或防火墙拦截"))
    return items


# ---------------------------------------------------------------- 磁盘（#43）

def check_disk(paths: Iterable[tuple[str, str]]) -> list[dict[str, Any]]:
    """paths: [(标签, 目录)]，按盘符去重，报告剩余与占用比例。"""
    items: list[dict[str, Any]] = []
    seen: dict[str, bool] = {}
    for label, raw in paths:
        if not raw:
            continue
        path = Path(str(raw))
        probe = path
        while not probe.exists() and probe.parent != probe:
            probe = probe.parent
        key = str(probe.anchor or probe)
        if key in seen:
            continue
        seen[key] = True
        try:
            usage = shutil.disk_usage(str(probe))
        except Exception:  # noqa: BLE001
            items.append(_item("存储", f"{label}", UNKNOWN, "无法读取", "路径不可访问或没有权限"))
            continue
        free_mb = usage.free // (1024 * 1024)
        percent = int(round(usage.used * 100.0 / usage.total)) if usage.total else 0
        status, hint = OK, f"共 {usage.total // (1024 ** 3)} GB，已用 {percent}%"
        if free_mb < 512:
            status, hint = BAD, "剩余不足 512 MB，上传可能被低空间保护拒绝"
        elif free_mb < 2048:
            status, hint = WARN, "剩余不足 2 GB，建议尽快清理"
        items.append(_item("存储", f"{label}（{key}）", status,
                           f"剩余 {free_mb / 1024:.1f} GB", hint))
    return items


# ---------------------------------------------------------------- 数据库（#43）

def check_database() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    # 1.9.10 已经做过一次库文件/WAL/空闲页体检，这里直接复用，避免两处口径不一致
    try:
        info = db.db_health()
    except Exception as exc:  # noqa: BLE001
        return [_item("数据库", "库文件统计", BAD, "读取失败", f"{type(exc).__name__}: {exc}")]
    size = int(info.get("size") or 0)
    wal_size = int(info.get("wal_size") or 0)
    items.append(_item("数据库", "主库文件", OK if size else BAD,
                       info.get("size_text") or "0 MB", str(info.get("path") or "")))
    items.append(_item("数据库", "WAL 文件", WARN if info.get("wal_warn") else OK,
                       info.get("wal_text") or "0 MB",
                       "超过 64 MB 建议做一次截断检查点" if info.get("wal_warn") else
                       "处于正常范围"))
    free_text = info.get("free_text") or "0%"
    items.append(_item("数据库", "空闲页占比", WARN if info.get("free_warn") else OK, free_text,
                       "空闲页偏多，可考虑 VACUUM 回收空间" if info.get("free_warn") else
                       "处于正常范围"))
    # 只做一次轻量读，不跑完整 quick_check（大库会卡住页面）
    try:
        with db.connect() as conn:
            users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            audits = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
        items.append(_item("数据库", "读取测试", OK, f"账号 {users} 个 · 审计 {audits} 条",
                           "能正常统计行数"))
    except Exception as exc:  # noqa: BLE001
        items.append(_item("数据库", "读取测试", BAD, "读取失败", f"{type(exc).__name__}: {exc}"))
    try:
        health = db.audit_health()
        failed = int(health.get("fail_total") or 0)
        pending = int(health.get("pending") or 0)
        status = OK if health.get("healthy") else WARN
        items.append(_item("数据库", "审计写入", status,
                           f"失败 {failed} 次 · 待补写 {pending} 条",
                           "审计队列健康" if health.get("healthy") else
                           "存在写失败，恢复后会自动补写；必要时查看 audit_fail.log"))
    except Exception:  # noqa: BLE001
        log.debug("读取审计健康失败", exc_info=True)
    return items


# ---------------------------------------------------------------- 证书（#45）

def check_certificate(runtime: Any = None) -> list[dict[str, Any]]:
    info: dict[str, Any] = {}
    if runtime is not None and hasattr(runtime, "certificate_info"):
        try:
            info = runtime.certificate_info() or {}
        except Exception:  # noqa: BLE001
            info = {}
    if not info:
        cert_path = Path(DATA_DIR) / "web_cert.pem"
        if not cert_path.exists():
            return [_item("HTTPS 证书", "证书文件", UNKNOWN, "尚未生成",
                          "首次启用 HTTPS 时自动生成，启用后可在此看到到期日")]
        try:
            from cryptography import x509
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            not_after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after
            info = {"exists": True, "not_after": not_after.strftime("%Y-%m-%d"),
                    "days_left": (not_after - datetime.now(not_after.tzinfo)).days,
                    "warning": ""}
        except Exception as exc:  # noqa: BLE001
            return [_item("HTTPS 证书", "证书解析", BAD, "解析失败",
                          f"{type(exc).__name__}: {exc}")]
    if not info.get("exists"):
        return [_item("HTTPS 证书", "证书文件", WARN, "尚未生成",
                      info.get("warning") or "未启用 HTTPS 时不需要证书")]
    days = info.get("days_left")
    status = OK
    if days is None:
        status = UNKNOWN
    elif days < 0:
        status = BAD
    elif days < 30:
        status = WARN
    value = f"到期 {info.get('not_after') or '未知'}"
    if days is not None:
        value += f"（剩 {days} 天）"
    return [_item("HTTPS 证书", "证书有效期", status, value,
                  info.get("warning") or "证书有效，无需处理")]


# ---------------------------------------------------------------- 汇总

def snapshot(sftp_status: dict[str, Any], ftp_status: dict[str, Any],
             web_host: str, web_port: int, web_https: bool,
             group_roots: Iterable[tuple[str, str]] = (), runtime: Any = None
             ) -> dict[str, Any]:
    """一次性组装体检结果：端口、存储、数据库、证书。"""
    entries = [
        {"label": "SFTP", "host": sftp_status.get("host") or "0.0.0.0",
         "port": sftp_status.get("port") or 0, "running": bool(sftp_status.get("running"))},
        {"label": "FTP / FTPS", "host": ftp_status.get("host") or "0.0.0.0",
         "port": ftp_status.get("port") or 0, "running": bool(ftp_status.get("running"))},
        {"label": "管理台", "host": web_host, "port": web_port, "running": True, "soft": True},
    ]
    items: list[dict[str, Any]] = []
    items.extend(check_ports(entries))
    disk_targets = [("数据目录", str(DATA_DIR))]
    disk_targets.extend(group_roots)
    items.extend(check_disk(disk_targets))
    items.extend(check_database())
    if web_https:
        items.extend(check_certificate(runtime))
    counts = {key: sum(1 for it in items if it["status"] == key) for key in (OK, WARN, BAD, UNKNOWN)}
    if counts[BAD]:
        overall = BAD
    elif counts[WARN]:
        overall = WARN
    elif counts[UNKNOWN] and not counts[OK]:
        overall = UNKNOWN
    else:
        overall = OK
    groups: dict[str, list[dict[str, Any]]] = {}
    for it in items:
        groups.setdefault(it["group"], []).append(it)
    return {"items": items, "groups": groups, "counts": counts, "overall": overall,
            "overall_text": _STATUS_TEXT.get(overall, overall),
            "checked_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


def session_rows(sessions: Iterable[dict[str, Any]], now: float | None = None) -> list[dict[str, Any]]:
    """#42：在线连接列表补齐「协议 / 已连接时长 / 来源」三列，供页面直接渲染。"""
    import time as _time
    now = _time.time() if now is None else now
    rows: list[dict[str, Any]] = []
    for s in sessions:
        created = float(s.get("created") or 0)
        seconds = max(0, int(now - created)) if created else 0
        hours, rest = divmod(seconds, 3600)
        minutes, secs = divmod(rest, 60)
        if hours:
            duration = f"{hours} 小时 {minutes} 分"
        elif minutes:
            duration = f"{minutes} 分 {secs} 秒"
        else:
            duration = f"{secs} 秒"
        rows.append({"sid": s.get("sid", ""), "username": s.get("username", "") or "—",
                     "ip": s.get("ip", "") or "—",
                     "protocol": s.get("protocol") or "SFTP",
                     "duration": duration, "duration_seconds": seconds,
                     "idle_text": s.get("idle_text") or "",
                     # 2.1.41：ops 要能回答「这条连接最后动是什么时候」，
                     # 只给「空闲了多久」看不出是刚才动的还是十分钟前动的。
                     "last_active": _clock_text(float(s.get("last") or 0)),
                     # 2.1.43（Muse 2.1.41 尾巴 #1）：拿不到最后活跃时戳时给 None，
                     # 原来给 0 会和「刚刚动过」同值，API 消费方会误读。
                     "idle_seconds": (max(0, int(now - float(s["last"])))
                                      if s.get("last") and float(s.get("last") or 0) > 0
                                      else None),
                     "bytes_in": int(s.get("bytes_in") or 0),
                     "bytes_out": int(s.get("bytes_out") or 0)})
    rows.sort(key=lambda r: r["duration_seconds"], reverse=True)
    return rows


def _clock_text(stamp: float) -> str:
    """会话最后活跃的钟点（HH:MM:SS）；拿不到时间戳时返回「—」。"""
    if not stamp:
        return "—"
    try:
        return datetime.fromtimestamp(float(stamp)).strftime("%H:%M:%S")
    except (OverflowError, OSError, ValueError):
        return "—"


def data_dir_environment() -> dict[str, str]:
    """诊断包用：数据目录、解释器与关键路径，不含任何密码。"""
    return {"data_dir": str(DATA_DIR), "python": sys.version.split()[0],
            "platform": sys.platform, "cwd": os.getcwd()}
