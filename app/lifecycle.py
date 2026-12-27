# -*- coding: utf-8 -*-
"""2.0.14：账号生命周期自动化。

三个真实风险，对应三个能力：

1. **到期前提醒**：账号有 ``expires_at`` 却没人盯着日历，往往是「到期当天文件传一半被踢下线」。
   这里提前 N 天（默认 7）发一条 P3 告警（站内 + 已配置的邮件 / webhook），
   同一账号只提醒一次（``expire_warned_at`` 落库），到期当天由 ``accounts.expire_now`` 自动停用。
2. **空置账号识别**：按「最近登录 + 最近审计活动」判断长期不用的账号，
   列出来后可以一键批量停用（不删数据、可恢复）。
3. **生命周期留痕**：停用 / 恢复都写审计，并带上触发原因（到期 / 空置 / 手动），
   页面上按原因分组，交接时不用再问「这个号为什么停的」。

时间统一存 ``YYYY-MM-DD HH:MM:SS``（本地时间），只比字符串，与 ``accounts`` 保持一致。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from . import accounts, alerts
from . import database as db

log = logging.getLogger("lifecycle")

WARN_SETTING = "expire_warn_days"
IDLE_SETTING = "idle_days"
AUTO_IDLE_SETTING = "lifecycle_auto_disable_idle"

DEFAULT_WARN_DAYS = 7
DEFAULT_IDLE_DAYS = 90

REASON_EXPIRE = "到期"
REASON_IDLE = "空置"
REASON_MANUAL = "手动"


def _stamp(moment: datetime) -> str:
    return moment.strftime(accounts.EXPIRE_FORMAT)


def warn_days() -> int:
    """到期前多少天开始提醒（1~90，配置异常时回落到默认 7）。"""
    try:
        value = db.get_int_setting(WARN_SETTING, DEFAULT_WARN_DAYS)
    except Exception:  # noqa: BLE001 - 读配置失败不应该让维护任务整体失败
        log.debug("读取到期提醒天数失败", exc_info=True)
        return DEFAULT_WARN_DAYS
    return min(90, max(1, value or DEFAULT_WARN_DAYS))


def idle_days() -> int:
    """多久不用算空置（7~3650，配置异常时回落到默认 90）。"""
    try:
        value = db.get_int_setting(IDLE_SETTING, DEFAULT_IDLE_DAYS)
    except Exception:  # noqa: BLE001
        log.debug("读取空置天数失败", exc_info=True)
        return DEFAULT_IDLE_DAYS
    return min(3650, max(7, value or DEFAULT_IDLE_DAYS))


def auto_disable_idle() -> bool:
    """维护任务是否自动停用空置账号（默认关闭，避免误伤只在月底用的账号）。"""
    try:
        return db.get_setting(AUTO_IDLE_SETTING, "0") == "1"
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- 到期提醒
def expiring_soon(days: int | None = None, now: datetime | None = None,
                  include_warned: bool = False) -> list[dict[str, Any]]:
    """列出「已启用、有到期时间、在 N 天内到期、尚未提醒」的账号（按到期时间升序）。"""
    now = now or datetime.now()
    days = warn_days() if days is None else max(1, days)
    start = _stamp(now)
    end = _stamp(now + timedelta(days=days))
    out = []
    for user in db.list_users():
        value = (user.get("expires_at") or "").strip()
        if not value or not int(user.get("enabled") or 0):
            continue
        if value <= start or value > end:
            continue
        if not include_warned and (user.get("expire_warned_at") or ""):
            continue
        left = (datetime.strptime(value, accounts.EXPIRE_FORMAT) - now).days
        out.append(dict(user, days_left=max(0, left)))
    out.sort(key=lambda u: u.get("expires_at") or "")
    return out


def mark_warned(user_id: int, now: datetime | None = None) -> None:
    """记下「已提醒过」，避免每小时维护都发一遍。"""
    now = now or datetime.now()
    db.update_user(user_id, expire_warned_at=_stamp(now))


def warn_expiring(now: datetime | None = None, notify: bool = True) -> list[str]:
    """给 N 天内到期的账号各提醒一次，返回账号名列表。

    - 审计写 ``account_expiring``（带剩余天数），页面与日志里都能查；
    - 告警走 ``account_expiring``（P3），走的是已配置的邮件 / webhook 通道；
    - 提醒失败（比如告警出口不可用）不影响标记，避免下一轮重复轰炸。
    """
    now = now or datetime.now()
    done = []
    for user in expiring_soon(now=now):
        name = user.get("username") or ""
        left = int(user.get("days_left") or 0)
        detail = ("账号将于 %s 到期（剩 %d 天），到期后自动停用，数据保留"
                  % ((user.get("expires_at") or "")[:16], left))
        try:
            db.audit("account_expiring", username=name, detail=detail, success=True)
        except Exception:  # noqa: BLE001
            log.debug("到期提醒写审计失败 username=%s", name, exc_info=True)
        if notify:
            try:
                alerts.notify_event("account_expiring", username=name, detail=detail)
            except Exception:  # noqa: BLE001
                log.debug("到期提醒发告警失败 username=%s", name, exc_info=True)
        try:
            mark_warned(int(user["id"]), now)
        except Exception:  # noqa: BLE001
            log.debug("到期提醒标记失败 username=%s", name, exc_info=True)
            continue
        done.append(name)
    return done


# ---------------------------------------------------------------- 空置识别
def last_activity(now: datetime | None = None) -> dict[str, str]:
    """每个账号的最近活动时间：取「最后登录」与「审计日志里最后一次出现」的较晚者。

    审计表里只有成功登录 / 传输 / 管理等事件，所以这个值比 ``last_login`` 更能反映真实使用；
    查不到任何记录的账号不会出现在返回里。
    """
    out: dict[str, str] = {}
    try:
        with db.connect() as con:
            rows = con.execute(
                "SELECT username, MAX(ts) AS last_ts FROM audit_logs "
                "WHERE username<>'' GROUP BY username").fetchall()
        for row in rows:
            name = row["username"]
            value = row["last_ts"] or ""
            if value > out.get(name, ""):
                out[name] = value
    except Exception:  # noqa: BLE001 - 审计库异常时退化为只看 last_login
        log.debug("读取最近活动失败", exc_info=True)
    for user in db.list_users():
        name = user.get("username") or ""
        value = (user.get("last_login") or "").strip()
        if value and value > out.get(name, ""):
            out[name] = value
    return out


def idle_accounts(days: int | None = None, now: datetime | None = None) -> list[dict[str, Any]]:
    """列出长期不用但仍启用的账号，按「越久没用越靠前」排序。

    判定口径：最近活动（见 :func:`last_activity`）早于 now - days；从未登录过的账号按创建时间算。
    """
    now = now or datetime.now()
    days = idle_days() if days is None else max(1, days)
    cutoff = _stamp(now - timedelta(days=days))
    seen = last_activity(now)
    out = []
    for user in db.list_users():
        if not int(user.get("enabled") or 0):
            continue
        name = user.get("username") or ""
        last = seen.get(name) or (user.get("created_at") or "")[:19]
        if last and last > cutoff:
            continue
        try:
            idle_for = (now - datetime.strptime(last, accounts.EXPIRE_FORMAT)).days if last else days
        except ValueError:
            idle_for = days
        out.append(dict(user, last_seen=last or "从未使用", idle_days=max(0, idle_for)))
    out.sort(key=lambda u: u.get("last_seen") or "")
    return out


# ---------------------------------------------------------------- 停用 / 恢复
def disable(user_id: int, reason: str, actor: str = "system",
            protocol_note: str = "") -> bool:
    """停用账号（不删数据），并把原因写进 ``disabled_reason`` 与审计。"""
    user = db.get_user(user_id)
    if not user:
        return False
    reason = (reason or REASON_MANUAL).strip()
    db.update_user(user_id, enabled=0, disabled_reason=reason)
    detail = "账号已停用（原因：%s），数据保留、可恢复" % reason
    if protocol_note:
        detail += "；" + protocol_note
    try:
        db.audit("account_disable", username=user.get("username") or "", detail=detail,
                 success=True)
    except Exception:  # noqa: BLE001
        log.debug("停用写审计失败 user_id=%s", user_id, exc_info=True)
    log.info("账号已停用：%s（原因 %s，操作人 %s）", user.get("username"), reason, actor)
    return True


def restore(user_id: int, actor: str = "system") -> bool:
    """恢复被停用的账号：重新启用、清掉停用原因、重置到期提醒标记（续期后要能再提醒一次）。"""
    user = db.get_user(user_id)
    if not user:
        return False
    db.update_user(user_id, enabled=1, disabled_reason="", expire_warned_at="")
    try:
        db.audit("account_restore", username=user.get("username") or "",
                 detail="账号已恢复启用（原停用原因：%s）" % ((user.get("disabled_reason") or "-")),
                 success=True)
    except Exception:  # noqa: BLE001
        log.debug("恢复写审计失败 user_id=%s", user_id, exc_info=True)
    return True


def disable_idle(days: int | None = None, dry_run: bool = True,
                 now: datetime | None = None) -> list[str]:
    """批量停用空置账号；``dry_run=True`` 只返回清单不动库。"""
    targets = idle_accounts(days=days, now=now)
    names = [u.get("username") or "" for u in targets]
    if dry_run:
        return names
    done = []
    for user in targets:
        if disable(int(user["id"]), REASON_IDLE,
                   protocol_note="空置 %d 天未使用" % int(user.get("idle_days") or 0)):
            done.append(user.get("username") or "")
    return done


def expire_and_disable(now: datetime | None = None) -> list[str]:
    """到点自动停用（复用 1.9.7 逻辑），额外补一条原因，便于页面按原因分组。"""
    done = accounts.expire_now(now)
    for name in done:
        user = db.get_user_by_name(name)
        if user:
            db.update_user(int(user["id"]), disabled_reason=REASON_EXPIRE)
    return done


# ---------------------------------------------------------------- 页面汇总
def disabled_accounts() -> list[dict[str, Any]]:
    """按停用原因分组的已停用账号。"""
    out = []
    for user in db.list_users():
        if int(user.get("enabled") or 0):
            continue
        reason = (user.get("disabled_reason") or "").strip() or "未记录"
        out.append(dict(user, reason_text=reason))
    return out


def summary(now: datetime | None = None) -> dict[str, Any]:
    """生命周期页顶部统计：即将到期 / 空置 / 已停用 / 本轮到点停用。"""
    now = now or datetime.now()
    expiring = expiring_soon(now=now, include_warned=True)
    idle = idle_accounts(now=now)
    disabled = disabled_accounts()
    return {
        "warn_days": warn_days(),
        "idle_days": idle_days(),
        "auto_disable_idle": auto_disable_idle(),
        "expiring": expiring,
        "idle": idle,
        "disabled": disabled,
        "counts": {
            "expiring": len(expiring),
            "idle": len(idle),
            "disabled": len(disabled),
            "disabled_expire": sum(1 for u in disabled if u["reason_text"] == REASON_EXPIRE),
            "disabled_idle": sum(1 for u in disabled if u["reason_text"] == REASON_IDLE),
            "disabled_manual": sum(1 for u in disabled if u["reason_text"] == REASON_MANUAL),
        },
    }
