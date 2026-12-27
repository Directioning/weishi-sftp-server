"""账号有效期与限速（1.9.7 / 审查意见 #25 / #26 / #30）。

- 有效期：账号可设「到期时间」，到点后不能再登录，并在下一次维护轮次被自动禁用并留一条审计；
- 临时账号：一键生成 1 / 7 / 30 天有效期的账号，用户名与密码自动生成，到期自动失效；
- 限速：上传、下载分别限速（KB/s），0 表示不限速。

时间统一存 `YYYY-MM-DD HH:MM:SS`（本地时间），只比字符串即可，
避免 SQLite 里混着 `YYYY-MM-DD` 和 ISO 字符串导致比较结果不直观。
"""
from __future__ import annotations

import logging
import secrets
import string
from datetime import datetime, timedelta

from . import database as db

log = logging.getLogger("accounts")

EXPIRE_FORMAT = "%Y-%m-%d %H:%M:%S"
PRESETS = (1, 7, 30, 90)


def temp_password(length: int = 14) -> str:
    """临时账号密码：字母 + 数字，避开易混字符。"""
    alphabet = "".join(c for c in string.ascii_letters + string.digits
                       if c not in "lIO01")
    return "".join(secrets.choice(alphabet) for _ in range(max(8, length)))


def normalize_expires(text: str) -> tuple[str, str]:
    """把页面输入规范成入库字符串，返回 (值, 错误)。空串表示永不过期。"""
    text = (text or "").strip()
    if not text:
        return "", ""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%Y/%m/%d %H:%M", "%Y/%m/%d"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            log.debug("accounts.py:38 except ValueError:", exc_info=True)
            continue
        return parsed.strftime(EXPIRE_FORMAT), ""
    return "", "有效期格式不正确，请填 2026-12-31 或 2026-12-31 18:00 这样的日期时间。"


def expires_display(value: str) -> str:
    """页面展示：只显示到分钟，永久有效时给中文说明。"""
    value = (value or "").strip()
    if not value:
        return "永久"
    return value[:16]


def is_expired(user: dict | None, now: datetime | None = None) -> bool:
    if not user:
        return False
    value = (user.get("expires_at") or "").strip()
    if not value:
        return False
    now = now or datetime.now()
    return value <= now.strftime(EXPIRE_FORMAT)


def expired_reason(user: dict | None) -> str:
    value = (user.get("expires_at") or "").strip()
    return f"账号已于 {value[:16]} 到期" if value else "账号已到期"


def temp_username(prefix: str = "tmp") -> str:
    """生成一个不冲突的临时账号名：tmp + 月日 + 4 位序号。"""
    stamp = datetime.now().strftime("%m%d")
    for index in range(1, 100):
        name = f"{prefix}{stamp}{index:02d}"
        if not db.get_user_by_name(name):
            return name
    return f"{prefix}{datetime.now().strftime('%m%d%H%M%S')}"


def expire_now(now: datetime | None = None) -> list[str]:
    """把已到期但还启用的账号置为禁用，返回被禁用的账号名。

    由维护任务调用；登录入口另有实时判断，所以这里只是「状态与实际一致」，
    不会出现「明明到期了还能登录」的窗口。
    """
    now = now or datetime.now()
    stamp = now.strftime(EXPIRE_FORMAT)
    expired = db.list_users_expired(stamp)
    done = []
    for user in expired:
        db.update_user(int(user["id"]), enabled=0)
        db.audit("account_expire", username=user["username"],
                 detail=f"账号到期（{user['expires_at'][:16]}），已自动禁用", success=True)
        done.append(user["username"])
    return done


def status_text(user: dict, now: datetime | None = None) -> tuple[str, str]:
    """返回 (徽标文字, 样式类)：正常 / 即将到期 / 已到期。"""
    value = (user.get("expires_at") or "").strip()
    if not value:
        return "永久", "muted"
    now = now or datetime.now()
    if value <= now.strftime(EXPIRE_FORMAT):
        return "已到期", "badge-delete"
    try:
        left = datetime.strptime(value, EXPIRE_FORMAT) - now
    except ValueError:
        return value[:10], "muted"
    if left <= timedelta(days=3):
        return "%s（剩 %d 天）" % (value[:10], max(1, left.days)), "badge-warn"
    return value[:10], "ok"
