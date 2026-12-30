# -*- coding: utf-8 -*-
"""2.1.10 日志别把自己吃满：按天 + 按大小双阈值，归档卷先校验再删。

自用机器半夜出事的第一名原因是磁盘被日志吃满。原来只有「审计日志保留天数」一条线，
而且只删库里的行，`data\\*.log` 与 `archive\\` 下的旧卷没人管。

三条规则：

1. **双阈值**：库里的审计日志按「天数」和「估算字节」两条线，任一超限就删最旧的；
   磁盘上的 `.log` 按大小轮转进 `archive\\`；两条线先判天数、再判大小（顺序固定，便于对账）；
2. **删之前先归档**：文件日志先轮转成归档卷，归档卷写到 `.sha256` 再参与「留最近 N 卷」的淘汰；
3. **校验不过不删**：淘汰旧卷前核对 `.sha256`，对不上就只报告、不删——宁可占点空间也别丢证据。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from . import database as db
from .config import DATA_DIR

log = logging.getLogger("logdiet")

KEEP_VOLUMES = 6
DEFAULT_MAX_MB = 256
DEFAULT_AUDIT_MB = 128
CATEGORY = "日志减肥"

OK = "ok"
WARN = "warn"
BAD = "bad"
LEVEL_TEXT = {OK: "占用正常", WARN: "偏大，已自动收紧", BAD: "超阈值，已归档/清理"}

# 2.1.34：打满预测用的采样（每 1 小时最多记一次，只在体积变化时记），
# 只存「时间戳 + 当时文件日志字节数」，不存内容。
SAMPLE_INTERVAL = 3600
SAMPLE_MIN_SPAN = 6 * 3600
SAMPLE_KEEP = 400
# 2.1.40：只用最近 7 天的采样做拟合（更早的采样被轮转吃掉，拟合到跨度太大没意义）；
# 最后一条采样超过 24 小时视为不新鲜，直接不预测——宁可不说，也别拿过期样本骗人。
FIT_WINDOW = 7 * 86400
SAMPLE_STALE = 24 * 3600


def archive_dir() -> Path:
    name = db.get_setting("log_archive_dir", "archive") or "archive"
    path = Path(DATA_DIR) / name
    return path


def _mb(value: int) -> str:
    if value >= 1024 * 1024 * 1024:
        return "%.1f GB" % (value / 1024.0 / 1024.0 / 1024.0)
    if value >= 1024 * 1024:
        return "%.1f MB" % (value / 1024.0 / 1024.0)
    return "%.1f KB" % (value / 1024.0)


def max_file_bytes() -> int:
    return max(0, db.get_int_setting("log_max_mb", DEFAULT_MAX_MB)) * 1024 * 1024


def max_audit_bytes() -> int:
    return max(0, db.get_int_setting("audit_max_mb", DEFAULT_AUDIT_MB)) * 1024 * 1024


def keep_volumes() -> int:
    return max(1, db.get_int_setting("log_keep_volumes", KEEP_VOLUMES))


# ---------------------------------------------------------------- 占用
def _log_files() -> list[Path]:
    root = Path(DATA_DIR)
    if not root.exists():
        return []
    return sorted([p for p in root.glob("*.log") if p.is_file()], key=lambda p: p.name)


def audit_bytes() -> tuple[int, int]:
    """审计表的估算字节数与行数（按文本列长度求和，不读文件）。"""
    try:
        with db.connect() as con:
            row = con.execute(
                "SELECT COUNT(*) AS n, "
                "COALESCE(SUM(LENGTH(COALESCE(ts,'')) + LENGTH(COALESCE(event,'')) + "
                "LENGTH(COALESCE(username,'')) + LENGTH(COALESCE(ip,'')) + "
                "LENGTH(COALESCE(detail,''))), 0) AS b FROM audit_logs").fetchone()
        return int(row["b"] or 0), int(row["n"] or 0)
    except Exception:  # noqa: BLE001 - 读不到就按 0 处理，不要拖垮页面
        log.debug("统计审计表占用失败", exc_info=True)
        return 0, 0


def usage() -> dict[str, Any]:
    files = _log_files()
    size = sum(p.stat().st_size for p in files if p.exists())
    root = archive_dir()
    volumes = sorted([p for p in root.glob("*.log")]) if root.exists() else []
    arch = sum(p.stat().st_size for p in volumes if p.exists())
    a_bytes, a_rows = audit_bytes()
    limit_file = max_file_bytes()
    limit_audit = max_audit_bytes()
    over_file = bool(limit_file and size > limit_file)
    over_audit = bool(limit_audit and a_bytes > limit_audit)
    level = BAD if (over_file or over_audit) else OK
    total = size + arch + a_bytes
    if level == OK and total > (limit_file + limit_audit) * 0.8:
        level = WARN
    note_sample(size)
    fc = forecast(limit_bytes=limit_file, current_bytes=size)
    advice = []
    if over_file:
        advice.append("文件日志超过 %s 上限，下次维护会轮转进 archive\\" % _mb(limit_file))
    if over_audit:
        advice.append("审计日志超过 %s 上限，下次维护会把最旧的行清掉（先写审计）" % _mb(limit_audit))
    if len(volumes) > keep_volumes():
        advice.append("归档卷 %d 个，超过保留 %d 个，下次维护校验后淘汰最旧的"
                      % (len(volumes), keep_volumes()))
    if fc.get("days_left") is not None and fc["days_left"] <= 7 and not over_file:
        advice.append("按当前速度约 %.1f 天打满，别等到报警才动手" % fc["days_left"])
    if not advice:
        advice.append("占用正常，不用管")
    return {"files": [{"name": p.name, "size": p.stat().st_size, "size_text": _mb(p.stat().st_size)}
                      for p in files],
            "log_bytes": size, "log_text": _mb(size), "limit_file_text": _mb(limit_file),
            "archive_bytes": arch, "archive_text": _mb(arch), "volumes": len(volumes),
            "keep_volumes": keep_volumes(),
            "audit_bytes": a_bytes, "audit_text": _mb(a_bytes), "audit_rows": a_rows,
            "limit_audit_text": _mb(limit_audit),
            "total_text": _mb(total), "level": level, "level_text": LEVEL_TEXT[level],
            "over_file": over_file, "over_audit": over_audit,
            "forecast": fc, "forecast_text": fc.get("text", ""),
            "advice": advice, "advice_text": "；".join(advice)}


# ---------------------------------------------------------------- 打满预测（2.1.34）
def sample_path() -> Path:
    return Path(DATA_DIR) / "log_growth.jsonl"


def _read_samples() -> list[dict[str, Any]]:
    path = sample_path()
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except ValueError:
                log.debug("跳过格式错误的增长采样行", exc_info=True)
                continue
            if not isinstance(item, dict):
                continue
            try:
                stamp = float(item.get("t"))
                size = float(item.get("bytes"))
            except (TypeError, ValueError):
                log.debug("跳过字段类型不对的增长采样行", exc_info=True)
                continue
            rows.append({"t": stamp, "bytes": size})
    except OSError:
        log.debug("读日志增长采样失败", exc_info=True)
        return []
    return rows


def note_sample(current_bytes: int, now: float | None = None) -> bool:
    """记一条增长采样：距上一条不足 1 小时、或体积没变，就不记。返回是否写入。"""
    stamp = time.time() if now is None else float(now)
    rows = _read_samples()
    if rows:
        last = rows[-1]
        if stamp - last["t"] < SAMPLE_INTERVAL:
            return False
        if abs(current_bytes - last["bytes"]) < 1024:
            return False
    rows.append({"t": round(stamp, 1), "bytes": int(current_bytes)})
    rows = rows[-SAMPLE_KEEP:]
    tmp = sample_path().with_suffix(".tmp")
    try:
        with open(str(tmp), "w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps({"t": row["t"], "bytes": row["bytes"]}) + "\n")
        os.replace(str(tmp), str(sample_path()))
    except OSError:
        log.debug("写日志增长采样失败", exc_info=True)
        return False
    return True


def _fit_slope(points: list[tuple[float, float]]) -> float:
    """最小二乘拟合斜率（字节/秒）。点共用一条直线时退化成首末两点算法。

    2.1.40：原来只拿首末两点估斜率，中间抖动（夜里停摆、白天暴涨）会让预测翻倍或腰斩；
    多点线性拟合把每条采样都用上，抖动被摊平。
    """
    if len(points) < 2:
        return 0.0
    t0 = float(points[0][0])
    xs = [float(p[0]) - t0 for p in points]
    ys = [float(p[1]) for p in points]
    n = float(len(xs))
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        # 所有点同一时刻（时间戳相同）：退化成首末两点，避免除零
        span = float(points[-1][0]) - t0
        if span <= 0:
            return 0.0
        return (float(points[-1][1]) - float(points[0][1])) / span
    sxy = sum((xs[i] - mx) * (ys[i] - my) for i in range(len(xs)))
    return sxy / sxx


def forecast(limit_bytes: int = 0, current_bytes: int | None = None,
             samples: list[dict[str, Any]] | None = None,
             now: float | None = None) -> dict[str, Any]:
    """按采样算「几天打满」。样本不足就明说不足，不外推、不填 0。

    2.1.40：① 斜率改成「最近 7 天采样多点线性拟合」，不再只取首末两点；
    ② 最后一条采样超过 24 小时就不预测（样本不新鲜，宁可不说）。
    """
    limit = int(limit_bytes or max_file_bytes())
    rows = _read_samples() if samples is None else list(samples)
    cur = int(current_bytes if current_bytes is not None else
              sum(p.stat().st_size for p in _log_files() if p.exists()))
    stamp = time.time() if now is None else float(now)
    base = {"limit_bytes": limit, "limit_text": _mb(limit), "bytes": cur, "bytes_text": _mb(cur),
            "samples": len(rows), "samples_used": 0, "method": "", "stale": False,
            "sample_age_hours": None, "per_day": None, "per_day_text": "", "days_left": None}
    if cur and limit and cur > limit:
        base["text"] = "当前日志占 %s，已超 %s 上限，下次维护会轮转" % (_mb(cur), _mb(limit))
        base["state"] = "over"
        return base
    if len(rows) < 2:
        base["text"] = "当前日志占 %s / 增长样本还不足（至少需要 6 小时），暂不预测几天打满" % _mb(cur)
        base["state"] = "no_sample"
        return base
    first, last = rows[0], rows[-1]
    last_t = float(last["t"])
    span = last_t - float(first["t"])
    if span < SAMPLE_MIN_SPAN:
        base["text"] = ("当前日志占 %s / 增长样本仅 %.1f 小时，不足 6 小时，暂不预测几天打满"
                        % (_mb(cur), span / 3600.0))
        base["state"] = "short_span"
        return base
    age = stamp - last_t
    base["sample_age_hours"] = round(age / 3600.0, 1)
    if age > SAMPLE_STALE:
        base["stale"] = True
        base["text"] = ("当前日志占 %s / 增长样本最后一条是 %.1f 小时前，已超过 24 小时，"
                        "样本不新鲜，暂不预测几天打满" % (_mb(cur), age / 3600.0))
        base["state"] = "stale"
        return base
    points = [(float(r["t"]), float(r["bytes"])) for r in rows
              if last_t - float(r["t"]) <= FIT_WINDOW]
    fallback = False
    if len(points) < 2:
        # 2.1.43（Muse 2.1.41 尾巴 #2）：拟合窗口内点不足 2 个时退回首末两点，
        # 此时跨度和「最近 7 天」对不上，flat 文案要说明是按整段采样估的。
        points = [(last_t - span, float(first["bytes"])), (last_t, float(last["bytes"]))]
        fallback = True
    base["samples_used"] = len(points)
    base["fit_fallback"] = bool(fallback)
    base["method"] = "fit"
    per_day = _fit_slope(points) * 86400.0
    base["per_day"] = round(per_day, 1)
    base["per_day_text"] = _mb(abs(per_day)) + "/天"
    if per_day <= 0:
        # 2.1.41：这里的天数按「参与拟合那批点的跨度」算，不再用全部采样的 span，
        # 否则采样攒了十几天、而拟合只看最近 7 天时，文案会写「最近 13 天没增长」对不上。
        fit_span = max(0.0, last_t - float(points[0][0]))
        days = max(1, int(round(fit_span / 86400.0)))
        if fallback:
            base["text"] = ("当前日志占 %s / 最近 %d 天（整段采样，拟合窗口内点不足）没有明显增长，"
                            "暂无打满日期" % (_mb(cur), days))
        else:
            base["text"] = "当前日志占 %s / 最近 %d 天没有明显增长，暂无打满日期" % (_mb(cur), days)
        base["state"] = "flat"
        return base
    left = max(0.0, (float(limit) - float(cur)) / per_day)
    base["days_left"] = round(left, 1)
    if left > 365:
        base["text"] = "当前日志占 %s / 按 %s 增长（%d 点拟合），一年内打不满" % (
            _mb(cur), base["per_day_text"], len(points))
        base["state"] = "far"
        return base
    base["text"] = "当前日志占 %s / 按 %s 增长（%d 点拟合），预计 %.1f 天打满" % (
        _mb(cur), base["per_day_text"], len(points), left)
    base["state"] = "ok" if left > 7 else "soon"
    return base



# ---------------------------------------------------------------- 轮转与淘汰
def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with open(str(path), "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 512), b""):
                digest.update(chunk)
    except OSError:
        log.debug("计算归档校验值失败：%s", path)
        return ""
    return digest.hexdigest()


def rotate_logs() -> list[dict[str, Any]]:
    """超过大小上限的 `.log` 轮转成归档卷（带 `.sha256`），返回每条动作。"""
    limit = max_file_bytes()
    if limit <= 0:
        return []
    root = archive_dir()
    done: list[dict[str, Any]] = []
    for path in _log_files():
        try:
            size = path.stat().st_size
        except OSError:
            log.debug("读不到日志大小，跳过：%s", path)
            continue
        if size <= limit:
            continue
        stamp = time.strftime("%Y%m%d-%H%M%S")
        index = 1
        vol = root / ("%s-%s.log" % (path.stem, stamp))
        while vol.exists():
            index += 1
            vol = root / ("%s-%s-%d.log" % (path.stem, stamp, index))
        try:
            root.mkdir(parents=True, exist_ok=True)
            os.replace(str(path), str(vol))
            digest = _sha256(vol)
            Path(str(vol) + ".sha256").write_text(digest + "  " + vol.name + "\n", encoding="utf-8")
            done.append({"name": vol.name, "bytes": size, "size_text": _mb(size), "sha256": digest})
        except OSError as exc:
            log.warning("轮转日志失败 %s：%s", path, exc)
    return done


def prune_volumes(keep: int = 0) -> dict[str, Any]:
    """归档卷只留最近 ``keep`` 个：先校验 `.sha256`，对不上不删。"""
    keep = max(1, int(keep or keep_volumes()))
    root = archive_dir()
    if not root.exists():
        return {"kept": 0, "removed": [], "skipped": []}
    volumes = sorted([p for p in root.glob("*.log")], key=lambda p: p.stat().st_mtime, reverse=True)
    removed: list[str] = []
    skipped: list[dict[str, str]] = []
    for old in volumes[keep:]:
        side = Path(str(old) + ".sha256")
        if not side.exists():
            skipped.append({"name": old.name, "reason": "缺少 .sha256，没校验不删"})
            continue
        try:
            expect = side.read_text(encoding="utf-8").split()[0].strip().lower()
        except (OSError, IndexError) as exc:
            skipped.append({"name": old.name, "reason": "校验值读不到：%s" % exc})
            continue
        got = _sha256(old)
        if not got or got != expect:
            skipped.append({"name": old.name, "reason": "校验不一致，保留备查"})
            continue
        try:
            old.unlink()
            side.unlink()
            removed.append(old.name)
        except OSError as exc:
            skipped.append({"name": old.name, "reason": "删除失败：%s" % exc})
    return {"kept": min(len(volumes), keep), "removed": removed, "skipped": skipped}


def prune_audit(days: int = 0, max_bytes: int = 0) -> dict[str, Any]:
    """审计日志双阈值：先按天数删，再按估算字节删最旧的。"""
    days = int(days or db.get_int_setting("log_retention_days", 90))
    max_bytes = int(max_bytes or max_audit_bytes())
    by_days = 0
    if days > 0:
        try:
            by_days = int(db.prune_logs(days) or 0)
        except Exception:  # noqa: BLE001
            log.exception("按天数清理审计日志失败")
    by_size = 0
    if max_bytes > 0:
        try:
            by_size = int(db.prune_logs_by_size(max_bytes) or 0)
        except Exception:  # noqa: BLE001
            log.exception("按大小清理审计日志失败")
    return {"days": days, "by_days": by_days, "by_size": by_size,
            "max_bytes": max_bytes, "removed": by_days + by_size}


def diet(actor: str = "system") -> dict[str, Any]:
    """一次完整的「减肥」：轮转文件日志 → 淘汰旧卷 → 审计双阈值，全程写审计。"""
    before = usage()
    rotated = rotate_logs()
    pruned = prune_volumes()
    audit = prune_audit()
    after = usage()
    result = {"ok": True, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "before": before, "after": after, "rotated": rotated,
              "volumes": pruned, "audit": audit,
              "freed_text": _mb(max(0, before["log_bytes"] + before["audit_bytes"]
                                    - after["log_bytes"] - after["audit_bytes"]))}
    try:
        db.audit("log_diet", username=actor,
                 detail=("日志减肥：轮转 %d 个（%s），淘汰归档卷 %d 个%s，审计按天删 %d 行 / "
                         "按大小删 %d 行，占用 %s → %s")
                        % (len(rotated), _mb(sum(r["bytes"] for r in rotated)),
                           len(pruned.get("removed") or []),
                           ("（%d 个校验不过未删）" % len(pruned.get("skipped") or []))
                           if pruned.get("skipped") else "",
                           audit.get("by_days", 0), audit.get("by_size", 0),
                           before.get("total_text"), after.get("total_text"))[:400])
    except Exception:  # noqa: BLE001
        log.debug("减肥写审计失败", exc_info=True)
    return result


def report_path() -> Path:
    return Path(DATA_DIR) / "log_diet.json"


def _load() -> dict[str, Any]:
    path = report_path()
    if not path.exists():
        return {"version": 1, "runs": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.debug("减肥台账读不到，按空台账处理")
        return {"version": 1, "runs": []}
    return data if isinstance(data, dict) else {"version": 1, "runs": []}


def record(result: dict[str, Any], keep: int = 30) -> None:
    data = _load()
    rows = [r for r in (data.get("runs") or []) if isinstance(r, dict)]
    rows.append({"at": result.get("at"), "rotated": len(result.get("rotated") or []),
                 "removed_volumes": len((result.get("volumes") or {}).get("removed") or []),
                 "skipped_volumes": len((result.get("volumes") or {}).get("skipped") or []),
                 "audit_removed": int((result.get("audit") or {}).get("removed") or 0),
                 "total_after": (result.get("after") or {}).get("total_text", "")})
    data["version"] = 1
    data["runs"] = rows[-max(1, int(keep)):]
    tmp = report_path().with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(report_path()))
    except OSError:
        log.debug("写减肥台账失败", exc_info=True)


def summary(limit: int = 5) -> dict[str, Any]:
    rows = _load().get("runs") or []
    rows = [r for r in rows if isinstance(r, dict)][-max(1, int(limit)):]
    rows.reverse()
    return {"usage": usage(), "recent": rows,
            "text": ("上次减肥：%s，之后占用 %s" % (rows[0].get("at"), rows[0].get("total_after"))
                     if rows else "还没跑过自动减肥（维护线程会按阈值自动跑）")}


def reset_for_tests() -> None:
    path = Path(DATA_DIR) / "log_diet.json"
    try:
        path.unlink()
    except OSError:
        log.debug("reset_for_tests：减肥台账不存在或删不掉")
