"""心跳、启动记账与只读降级（2.1.1「坏了自己起来」）。

自用的服务器没有人值班，所以「坏了自己起来」不能靠人盯，只能靠机器自己保证：

1. **心跳**：运行期每 30 秒把 ``data/heartbeat.json`` 原子重写一次（pid / 版本 /
   启动时刻 / 运行时长 / 最近一次维护结论）。看门狗只看这个文件的年龄：
   超过阈值（默认 90 秒）就认为进程卡死或已退出。
2. **启动记账**：每次启动读 ``data/boot.json``，判断上次是不是干净退出、
   上次运行撑了多久。上次没干净退出且运行不足 5 分钟就再次启动，记一次「连续崩溃」；
   有连续崩溃历史时，启动原因会带上一句「上次是崩溃退出」。
3. **只读降级**：连续崩溃达到 3 次，写 ``data/degraded.flag`` —— 管理台拒绝一切写操作，
   SFTP/FTP 的上传、删除、改名一并拒绝，只保留读与下载；同时发 P1 告警。
   降级不会自己消失，必须由管理员在总览页点「解除只读降级」并写明原因。

所有状态文件都按「写临时文件 → ``os.replace``」原子替换，断电只会丢掉最后一次心跳，
不会留下半截 JSON 让下一次启动读不出来。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import APP_VERSION, DATA_DIR

log = logging.getLogger("heartbeat")

HEARTBEAT_NAME = "heartbeat.json"
BOOT_NAME = "boot.json"
DEGRADE_NAME = "degraded.flag"
WATCHDOG_NAME = "watchdog.json"
STATE_VERSION = 1

DEFAULT_INTERVAL_SECONDS = 30
DEFAULT_STALE_SECONDS = 90          # 正常 30 秒一跳，三跳没动静就判定卡死
MAX_CRASH_STREAK = 3                # 连续崩溃到 3 次自动降级只读
CRASH_WINDOW_SECONDS = 300          # 上次运行不足 5 分钟又起来，算「连续崩溃」

_lock = threading.Lock()
_cache: dict[str, tuple[float, int, dict]] = {}


def now_text(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts or time.time()).strftime("%Y-%m-%d %H:%M:%S")


def path_of(name: str) -> Path:
    return DATA_DIR / name


# ------------------------------------------------------------------ 文件读写
def _read_json(path: Path) -> dict:
    """读 JSON；按 (mtime, size) 缓存，避免每个请求都摸一次磁盘。"""
    try:
        stat = path.stat()
    except OSError:
        return {}
    key = str(path)
    sig = (stat.st_mtime, stat.st_size)
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] == sig[0] and hit[1] == sig[1]:
            return dict(hit[2])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("读取状态文件失败 %s：%s", path.name, exc)
        return {}
    if not isinstance(data, dict):
        return {}
    with _lock:
        _cache[key] = (sig[0], sig[1], dict(data))
    return data


def _write_json(path: Path, data: dict) -> bool:
    """原子写：临时文件 + os.replace；失败只记日志，不抛给调用方。"""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
        return True
    except OSError as exc:
        log.warning("写状态文件失败 %s：%s", path.name, exc)
        return False


# ------------------------------------------------------------------ 心跳
def read_heartbeat() -> dict:
    return _read_json(path_of(HEARTBEAT_NAME))


def write_heartbeat(pid: int | None = None, version: str = APP_VERSION,
                    extra: dict | None = None) -> dict:
    """写一次心跳。``started_ts`` 由 ``begin_start`` 落在 boot.json，这里读回来带上。"""
    ts = time.time()
    boot = read_boot()
    data: dict[str, Any] = {
        "version": STATE_VERSION,
        "app_version": version,
        "pid": int(pid or os.getpid()),
        "beat_ts": ts,
        "beat_at": now_text(ts),
        "started_ts": float(boot.get("started_ts") or ts),
        "started_at": boot.get("started_at") or now_text(ts),
        "start_reason": boot.get("reason") or "服务启动",
        "crash_streak": int(boot.get("crash_streak") or 0),
        "uptime_sec": int(max(0.0, ts - float(boot.get("started_ts") or ts))),
    }
    if extra:
        data.update({k: v for k, v in extra.items() if k not in ("version", "pid")})
    _write_json(path_of(HEARTBEAT_NAME), data)
    return data


def beat(extra: dict | None = None) -> dict:
    return write_heartbeat(extra=extra)


def age_seconds() -> float | None:
    """心跳距今多少秒；没有心跳文件返回 None。"""
    data = read_heartbeat()
    ts = data.get("beat_ts")
    try:
        return max(0.0, time.time() - float(ts))
    except (TypeError, ValueError):
        return None


def stale_seconds_default() -> int:
    try:
        from . import database as db
        value = db.get_int_setting("watchdog_stale_minutes", 3)
    except Exception:  # noqa: BLE001 - 库还没初始化时用默认值
        value = 3
    value = max(1, min(720, int(value or 3)))
    return value * 60


def status(stale_seconds: int | None = None) -> dict:
    """心跳状态：fresh / stale / missing。"""
    limit = int(stale_seconds or stale_seconds_default())
    data = read_heartbeat()
    age = age_seconds()
    if not data or age is None:
        return {"state": "missing", "age_sec": None, "age_text": "没有心跳文件",
                "stale_sec": limit, "heartbeat": {}}
    state = "fresh" if age <= limit else "stale"
    return {"state": state, "age_sec": int(age),
            "age_text": ("%d 秒前" % int(age) if age < 120
                         else "%d 分钟前" % int(age // 60)),
            "stale_sec": limit, "heartbeat": data}


# ------------------------------------------------------------------ 启动记账
def read_boot() -> dict:
    return _read_json(path_of(BOOT_NAME))


def begin_start(reason: str = "", pid: int | None = None,
                version: str = APP_VERSION) -> dict:
    """启动时记账，返回本次启动信息。

    ``crash_streak`` 的判定：上次没有标记 clean_exit，且上次运行时长不足
    ``CRASH_WINDOW_SECONDS``，就算一次连续崩溃；否则从 1 重新计数。
    """
    prev = read_boot()
    now = time.time()
    prev_started = float(prev.get("started_ts") or 0) or 0.0
    prev_stopped = float(prev.get("stopped_ts") or 0) or 0.0
    prev_clean = bool(prev.get("clean_exit"))
    streak = 0
    last_exit = "首次启动"
    if prev_started:
        ran_for = (prev_stopped or now) - prev_started
        if prev_clean:
            last_exit = "上次正常停止"
        elif ran_for < CRASH_WINDOW_SECONDS:
            streak = int(prev.get("crash_streak") or 0) + 1
            last_exit = "上次异常退出（运行 %d 秒）" % int(max(0, ran_for))
        else:
            streak = 1
            last_exit = "上次异常退出（运行 %d 分钟）" % int(max(0, ran_for) // 60 or 1)
    elif prev.get("crash_streak"):
        streak = int(prev.get("crash_streak") or 0)

    text = (reason or "服务启动").strip()
    if streak:
        text = "%s（%s，连续第 %d 次）" % (text, last_exit, streak)
    # 2.1.51：把上次启动记下的监听端口与版本带过来。以前这里重建 boot 字典会把
    # ports_effective 丢掉，等于每次重启都「没有上一次可比」，升级后端口悄然改变
    # 这件事永远只能在同一进程内比到——那正是 62871/62872 当时查不出的原因。
    prev_ports = prev.get("ports_effective")
    baseline = prev_ports if isinstance(prev_ports, dict) else {}
    boot = {
        "version": STATE_VERSION,
        "started_ts": now,
        "started_at": now_text(now),
        "pid": int(pid or os.getpid()),
        "app_version": version,
        "reason": text,
        "reason_raw": (reason or "服务启动").strip(),
        "last_exit": last_exit,
        "crash_streak": streak,
        "clean_exit": False,
        "run_count": int(prev.get("run_count") or 0) + 1,
        "prev_app_version": str(prev.get("app_version") or ""),
        "ports_effective": dict(baseline),
        # 2.1.52：把「上一次」单独存一份基线。端口是分两段记的（先 SFTP/FTP，
        # 后管理台），若拿「本次已记到的值」当基线比对，后一段就比不出差异——
        # 管理台端口在升级后被改这件事恰好会漏报。基线整次启动内不覆盖。
        "ports_baseline": dict(baseline),
        "ports_reported": [],
        "ports_pending": ["sftp", "ftp", "web"],
        # 2.1.53（Muse 2.1.52 复审尾巴）：ports_changed 每次启动清零，
        # 段内由 record_ports() 累积，不再被后一段整体覆盖。
        "ports_changed": [],
        "ports_prev_at": str(prev.get("ports_at") or ""),
    }
    _write_json(path_of(BOOT_NAME), boot)
    write_heartbeat(pid=boot["pid"], version=version)
    return boot


def end_clean(reason: str = "") -> dict:
    """关停时标记干净退出，让下一次启动不再算崩溃。"""
    boot = read_boot()
    ts = time.time()
    boot.update({"clean_exit": True, "stopped_ts": ts, "stopped_at": now_text(ts),
                 "stop_reason": reason or "正常停止"})
    _write_json(path_of(BOOT_NAME), boot)
    return boot


def boot_info() -> dict:
    boot = read_boot()
    if not boot:
        return {"started_at": "", "reason": "", "crash_streak": 0, "clean_exit": False,
                "run_count": 0, "last_exit": "", "ports_effective": {},
                "ports_changed": [], "ports_prev": {}, "ports_after_upgrade": False,
                "prev_app_version": "", "ports_baseline": {}, "ports_reported": [],
                "ports_pending": []}
    return boot


def record_ports(ports: dict[str, str], actor: str = "system", version: str = "") -> dict:
    """2.1.48：把本次实际监听的地址端口记进 ``boot.json``，并和上一次的比。

    为什么：升级安装不碰端口设置，端口只可能被别的东西写坏（例如某次临时脚本把
    settings 里的 ``sftp_port`` 改成了随机端口）。现场当时只看到「连不上了」，
    却看不出「这次监听的端口和上次不是同一个」。这里只记账、只留痕，绝不改设置。

    ``ports`` 形如 ``{"sftp": "127.0.0.1:2222", "ftp": ..., "web": ...}``；
    同一个键上次有值、这次也有值、但不一样，就记一条差异并写审计事件
    ``port_changed``。返回 ``{"effective": ..., "changed": [...]}``。

    2.1.51 加：传入 ``version`` 时，与 ``boot.json`` 里上次启动的版本比，能判断
    「这次是不是升级后的首启」。升级后首启若端口也变了，审计与日志都写明
    「升级后首启（旧版 → 新版）」，避免把升级背锅或漏掉线索。

    2.1.52 修：端口是**分两段**记的——``start_services()`` 之后先记 SFTP/FTP，
    ``start_web()`` 之后才记管理台。以前这里把 ``ports_effective`` 整体换成
    「本次传进来的那几键」，第一段就把上次的管理台端口冲掉了，第二段再比时
    旧值已空、比不出差异，**管理台端口跨重启/升级后被改恰好漏报**（反过来的
    启动顺序同理冲掉 SFTP/FTP）。现在改为：

    - 「上一次」单独存一份 ``ports_baseline``（``begin_start()`` 写入，整次启动不覆盖）；
    - ``ports_effective`` 合并写入：本次没报到的键沿用已记下的值，不整体替换；
    - 只对**本次报到**的键做差异比对；本次全部报到完（``ports_pending`` 空）才算核对完成。

    2.1.53 修（Muse 2.1.52 复审尾巴）：``ports_changed`` 以前每段都整体换成
    这一段的差异——第一段 SFTP/FTP 变了、第二段管理台没变时，boot.json 里的
    差异被第二段的空表覆盖，第一段的变化只剩审计和日志里有。现在同一启动内
    **累积并去重**（``begin_start()`` 清零），两段的变化都留在 boot.json 里。
    """
    reported = {str(k): str(v) for k, v in (ports or {}).items() if v}
    boot = read_boot()
    baseline_raw = boot.get("ports_baseline")
    if not isinstance(baseline_raw, dict):
        # 2.1.51 及更早的 boot.json 没有 ports_baseline：退回到当时记的 ports_effective
        baseline_raw = boot.get("ports_effective") or {}
    prev = {str(k): str(v) for k, v in baseline_raw.items() if v}
    effective_prev = {str(k): str(v) for k, v in (boot.get("ports_effective") or {}).items() if v}
    effective = dict(effective_prev)
    effective.update(reported)
    prev_version = str(boot.get("prev_app_version") or "") or str(boot.get("app_version") or "")
    upgraded = bool(version and prev_version and str(version) != prev_version)
    done = [str(k) for k in (boot.get("ports_reported") or []) if str(k)]
    labels = {"sftp": "SFTP", "ftp": "FTP", "web": "管理台"}
    changed: list[str] = []
    for key in ("sftp", "ftp", "web"):
        if key not in reported:
            continue            # 2.1.52：本次没报到这个键，不比、也不覆盖
        new = reported.get(key) or ""
        # 2.1.52：本键这次启动已经报过一次，就和「刚记下的值」比（同一进程内的变化）；
        # 第一次报到，才和上一次启动的基线比（跨重启 / 升级）。
        old = (effective_prev.get(key) if key in done else prev.get(key)) or ""
        if old and new and old != new:
            changed.append("%s 上次 %s → 本次 %s" % (labels.get(key, key.upper()), old, new))
    for key in reported:
        if key not in done:
            done.append(key)
    pending = [k for k in ("sftp", "ftp", "web") if k not in done]
    # 2.1.53：同一启动内累积差异，去重保序，不让后一段把前一段的留痕覆盖掉
    accumulated: list[str] = []
    old_changed = boot.get("ports_changed")
    for row in (old_changed if isinstance(old_changed, list) else []):
        text = str(row or "")
        if text and text not in accumulated:
            accumulated.append(text)
    for text in changed:
        if text not in accumulated:
            accumulated.append(text)
    boot["ports_effective"] = effective
    boot["ports_prev"] = prev
    boot["ports_baseline"] = prev
    boot["ports_reported"] = done
    boot["ports_pending"] = pending
    boot["ports_changed"] = accumulated
    boot["ports_at"] = now_text()
    boot["ports_version"] = str(version or prev_version or "")
    boot["ports_after_upgrade"] = upgraded
    if upgraded:
        boot["ports_upgrade_from"] = prev_version
    _write_json(path_of(BOOT_NAME), boot)
    if changed:
        text = "；".join(changed)
        if upgraded:
            head = "升级后首启（%s → %s）监听端口与上次不同：" % (prev_version, version)
        else:
            head = "本次启动监听端口与上次不同："
        log.warning("%s%s", head, text)
        try:
            from . import database as db
            db.audit("port_changed", username=actor,
                     detail=(head + text)[:200], success=False)
        except Exception:  # noqa: BLE001 - 库没起来也只丢审计，不影响启动
            log.debug("写端口差异审计失败", exc_info=True)
    elif upgraded and not pending:
        log.info("升级后首启（%s → %s），监听端口与上次一致：%s",
                 prev_version, version, effective)
    if pending:
        log.info("端口记账：本次报到 %s，%s 尚未起服务，留待下一段再记",
                 "/".join(sorted(reported)) or "无", "/".join(pending))
    return {"effective": effective, "changed": changed, "changed_all": accumulated,
            "prev": prev, "upgraded": upgraded, "version": str(version or ""),
            "reported": list(done), "pending": pending}


# ------------------------------------------------------------------ 只读降级
def degrade_active() -> bool:
    return path_of(DEGRADE_NAME).exists()


def degrade_info() -> dict:
    data = _read_json(path_of(DEGRADE_NAME))
    if not data:
        return {"active": False}
    data["active"] = True
    return data


def set_degrade(reason: str, actor: str = "system") -> dict:
    """进入只读降级并留痕（写标记 + 审计 + P1 告警）。"""
    ts = time.time()
    data = {"version": STATE_VERSION, "reason": reason[:200], "actor": actor,
            "created_ts": ts, "created_at": now_text(ts),
            "crash_streak": int(read_boot().get("crash_streak") or 0)}
    _write_json(path_of(DEGRADE_NAME), data)
    try:
        from . import database as db
        db.audit("degraded_mode", username=actor, detail=("进入只读降级：" + reason)[:200],
                 success=False)
    except Exception:  # noqa: BLE001 - 库不可用时也必须把标记写下去
        log.exception("写降级审计失败")
    try:
        from . import alerts
        alerts.notify_event("degraded_mode", username=actor, detail=reason[:200], success=False)
    except Exception:  # noqa: BLE001
        log.exception("发降级告警失败")
    log.warning("进入只读降级：%s", reason)
    return data


def clear_degrade(actor: str = "", note: str = "") -> bool:
    path = path_of(DEGRADE_NAME)
    if not path.exists():
        return False
    try:
        path.unlink()
    except OSError as exc:
        log.warning("解除降级失败：%s", exc)
        return False
    # 解除后把崩溃计数清零，否则下一次重启又会立刻判定降级
    boot = read_boot()
    boot["crash_streak"] = 0
    boot["degraded_cleared_at"] = now_text()
    _write_json(path_of(BOOT_NAME), boot)
    try:
        from . import database as db
        db.audit("degraded_cleared", username=actor or "system",
                 detail=(("解除只读降级：" + note) if note else "解除只读降级")[:200])
    except Exception:  # noqa: BLE001
        log.exception("写解除降级审计失败")
    try:
        from . import alerts
        alerts.resolve_event("degraded_mode", username=actor or "system")
    except Exception:  # noqa: BLE001
        log.exception("收尾降级告警失败")
    log.warning("只读降级已解除（操作人 %s）", actor or "system")
    return True


# ------------------------------------------------------------------ 看门狗历史
def read_watchdog() -> dict:
    return _read_json(path_of(WATCHDOG_NAME))


def write_watchdog(data: dict) -> bool:
    return _write_json(path_of(WATCHDOG_NAME), data)


# ------------------------------------------------------------------ 汇总
def summary(stale_seconds: int | None = None) -> dict:
    """总览页与 /healthz 用的一页纸结论。"""
    beat_state = status(stale_seconds)
    boot = boot_info()
    degrade = degrade_info()
    dog = read_watchdog()
    return {
        "heartbeat": beat_state,
        "boot": boot,
        "degrade": degrade,
        "degraded": bool(degrade.get("active")),
        "watchdog": {
            "enabled": bool(dog.get("enabled")),
            "restarts": int(dog.get("restarts") or 0),
            "last_action": dog.get("last_action") or "",
            "last_action_at": dog.get("last_action_at") or "",
            "next_delay_sec": int(dog.get("next_delay_sec") or 0),
            "last_error": dog.get("last_error") or "",
            # 2.1.14：归因与台账（原因 → 动作 → 证据），总览页直接展示
            "cause": dog.get("cause") or "",
            "cause_counts": dog.get("cause_counts") or {},
            "ledger": (dog.get("ledger") or [])[-5:],
            "history": (dog.get("history") or [])[-5:],
        },
        "start_reason": boot.get("reason") or "",
        "crash_streak": int(boot.get("crash_streak") or 0),
        "max_crash_streak": MAX_CRASH_STREAK,
        "healthy": beat_state["state"] == "fresh" and not degrade.get("active"),
    }


def reset_for_tests() -> None:
    """测试用：清掉缓存与本模块写出的状态文件。"""
    with _lock:
        _cache.clear()
    for name in (HEARTBEAT_NAME, BOOT_NAME, DEGRADE_NAME, WATCHDOG_NAME):
        try:
            path_of(name).unlink()
        except OSError:
            log.debug("清理状态文件 %s 失败（可能不存在）", name)
