# -*- coding: utf-8 -*-
"""2.0.9 账号与权限批量治理：筛选、差异预览、批次快照、一键回滚。

设计取舍：
1. **预览与执行分离**：预览只算差异，不写库；确认后才落一次快照再改。
2. **批次是快照，不是日志**：每个批次把「改动前的字段值」原样存进 batch_jobs.snapshot，
   回滚就是把这份快照写回账号，不依赖审计日志反解。
3. **批次审计一条**：一次批量操作只写一条 `batch_apply`，明细（逐账号改了哪些字段）
   跟着快照一起可查可导出，避免把审计表灌成流水账。
"""
from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any, Iterable

from . import database as db

log = logging.getLogger("batch")

# 模板里会覆盖到账号上的字段（与 database.TEMPLATE_FIELDS 一致）
FIELDS = db.TEMPLATE_FIELDS

FIELD_LABELS = {
    "perm_mode": "权限模式",
    "permissions": "权限位",
    "deny_delete": "禁止删除",
    "deny_rename": "禁止重命名",
    "deny_overwrite": "禁止覆盖",
    "pubkey_only": "仅公钥登录",
    "allow_sftp": "允许 SFTP",
    "allow_ftp": "允许 FTP",
    "max_sessions": "最大并发",
    "upload_kbps": "上传限速",
    "download_kbps": "下载限速",
}

# 布尔型字段在界面上显示成「开 / 关」
BOOL_FIELDS = {"deny_delete", "deny_rename", "deny_overwrite", "pubkey_only",
               "allow_sftp", "allow_ftp"}


def field_text(field: str, value: Any) -> str:
    """把字段值转成能直接给人看的文本。"""
    if field == "perm_mode":
        return "继承账号组" if str(value) == "inherit" else "自定义"
    if field in BOOL_FIELDS:
        return "开" if int(value or 0) else "关"
    if field in ("upload_kbps", "download_kbps"):
        return "不限" if not int(value or 0) else "%d KB/s" % int(value)
    if field == "max_sessions":
        return "不限" if not int(value or 0) else "%d 个" % int(value)
    return str(value if value is not None else "")


def make_batch_no(when: float | None = None) -> str:
    """批次号：20261227-213045-ab12cd（时间 + 6 位随机，便于口头引用与查库）。"""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(when or time.time()))
    return "%s-%s" % (stamp, secrets.token_hex(3))


# ---------------------------------------------------------------- 筛选
def select_users(users: Iterable[dict[str, Any]], group_id: int = 0,
                 only_enabled: bool = False, expiring_days: int = 0,
                 protocol: str = "", max_sessions_from: int = 0,
                 max_sessions_to: int = 0) -> list[dict[str, Any]]:
    """按账号组 / 启用状态 / 到期天数 / 协议 / 并发区间筛账号。

    全部条件为「且」；条件为空即不过滤。到期天数按「今天起 N 天内到期」算，
    已过期账号也算命中（它们更需要被处理）。
    """
    out: list[dict[str, Any]] = []
    now = time.time()
    deadline = now + int(expiring_days) * 86400 if expiring_days else 0
    for user in users:
        if group_id and int(user.get("group_id") or 0) != int(group_id):
            continue
        if only_enabled and not int(user.get("enabled") or 0):
            continue
        if protocol == "sftp" and not int(user.get("allow_sftp") or 0):
            continue
        if protocol == "ftp" and not int(user.get("allow_ftp") or 0):
            continue
        if protocol == "none" and (int(user.get("allow_sftp") or 0)
                                   or int(user.get("allow_ftp") or 0)):
            continue
        if max_sessions_from or max_sessions_to:
            value = int(user.get("max_sessions") or 0)
            if max_sessions_from and value < int(max_sessions_from):
                continue
            if max_sessions_to and (value > int(max_sessions_to) or value == 0):
                continue
        if expiring_days:
            stamp = parse_expiry(user.get("expires_at"))
            if stamp is None:
                continue  # 永久账号或时间不可解析，不在「快到期」范围里
            if stamp > deadline:
                continue
        out.append(user)
    return out


def parse_expiry(raw: object) -> float | None:
    """把「YYYY-MM-DD[ HH:MM:SS]」转成时间戳；空值或不可解析返回 None。"""
    text = str(raw or "").strip()
    if not text:
        return None
    for fmt, size in (("%Y-%m-%d %H:%M:%S", 19), ("%Y-%m-%d", 10)):
        try:
            return time.mktime(time.strptime(text[:size], fmt))
        except ValueError:
            log.debug("到期时间格式不匹配 fmt=%s text=%s", fmt, text[:19])
    return None


# ---------------------------------------------------------------- 差异
def diff_user(user: dict[str, Any], template: dict[str, Any]) -> list[dict[str, Any]]:
    """算出「把模板套到这个账号」会改哪些字段；空列表表示没有变化。"""
    changes: list[dict[str, Any]] = []
    for field in FIELDS:
        if field not in template:
            continue
        old = user.get(field)
        new = template.get(field)
        if field in BOOL_FIELDS or field in ("max_sessions", "permissions",
                                            "upload_kbps", "download_kbps"):
            same = int(old or 0) == int(new or 0)
        else:
            same = str(old or "") == str(new or "")
        if same:
            continue
        changes.append({"field": field,
                        "label": FIELD_LABELS.get(field, field),
                        "old": field_text(field, old),
                        "new": field_text(field, new),
                        "old_value": old,
                        "new_value": new})
    return changes


def preview(users: Iterable[dict[str, Any]], template: dict[str, Any]) -> dict[str, Any]:
    """差异预览：命中账号数、会变的账号、逐账号变更明细。"""
    items = []
    changed = 0
    for user in users:
        changes = diff_user(user, template)
        if changes:
            changed += 1
        items.append({"id": int(user.get("id") or 0),
                      "username": user.get("username") or "",
                      "group_name": user.get("group_name") or "",
                      "changes": changes})
    return {"template": template.get("name") or "",
            "count": len(items), "changed": changed,
            "unchanged": len(items) - changed, "items": items}


# ---------------------------------------------------------------- 执行
def apply_template(users: Iterable[dict[str, Any]], template: dict[str, Any],
                   admin: str, ip: str = "") -> dict[str, Any]:
    """批量套用模板：先落快照，再按差异改账号，最后记一条批次 + 一条审计。"""
    template = dict(template)
    users = list(users)
    plan = preview(users, template)
    batch_no = make_batch_no()
    snapshot = {"template": template.get("name") or "",
                "template_id": int(template.get("id") or 0),
                "users": [{"id": item["id"], "username": item["username"],
                           "changes": {c["field"]: c["old_value"] for c in item["changes"]}}
                          for item in plan["items"] if item["changes"]]}
    failed: list[str] = []
    done: list[str] = []
    for item in plan["items"]:
        if not item["changes"]:
            continue
        fields = {c["field"]: c["new_value"] for c in item["changes"]}
        try:
            db.update_user(item["id"], **fields)
            done.append(item["username"])
        except Exception:  # noqa: BLE001 - 单个账号失败不能拖垮整批，但要记下来
            failed.append(item["username"])
    summary = "批量套用模板「%s」：命中 %d 个，改动 %d 个，无变化 %d 个" % (
        template.get("name") or "", plan["count"], len(done), plan["unchanged"])
    if failed:
        summary += "，失败 %d 个（%s）" % (len(failed), "、".join(failed[:10]))
    db.create_batch_job(batch_no=batch_no, action="template", admin=admin,
                        target_count=plan["count"], changed_count=len(done),
                        skipped_count=len(failed), summary=summary,
                        snapshot=json.dumps(snapshot, ensure_ascii=False),
                        template_name=template.get("name") or "")
    db.audit("batch_apply", username=admin, ip=ip,
             detail=(summary + "；批次 " + batch_no)[:500], success=not failed)
    return {"batch_no": batch_no, "summary": summary, "changed": len(done),
            "failed": failed, "preview": plan}


def rollback(batch_no: str, admin: str, ip: str = "") -> dict[str, Any]:
    """按批次号回滚：把快照里的「改动前字段值」写回账号。"""
    job = db.get_batch_job(batch_no)
    if not job:
        return {"ok": False, "detail": "批次不存在"}
    if int(job.get("rolled_back") or 0):
        return {"ok": False, "detail": "该批次已经回滚过"}
    try:
        snapshot = json.loads(job.get("snapshot") or "{}")
    except ValueError:
        return {"ok": False, "detail": "批次快照损坏，无法回滚"}
    restored: list[str] = []
    failed: list[str] = []
    for item in snapshot.get("users") or []:
        fields = item.get("changes") or {}
        if not fields:
            continue
        user = db.get_user(int(item.get("id") or 0))
        if not user or user.get("username") != item.get("username"):
            failed.append(item.get("username") or "?")
            continue
        try:
            db.update_user(int(item["id"]), **fields)
            restored.append(item.get("username") or "")
        except Exception:  # noqa: BLE001
            failed.append(item.get("username") or "")
    summary = "回滚批次 %s：还原 %d 个账号" % (batch_no, len(restored))
    if failed:
        summary += "，失败 %d 个（%s）" % (len(failed), "、".join(failed[:10]))
    db.mark_batch_rolled_back(batch_no)
    db.audit("batch_rollback", username=admin, ip=ip,
             detail=(summary + "；原批次 " + batch_no)[:500], success=not failed)
    return {"ok": True, "summary": summary, "restored": len(restored),
            "failed": failed}


def items_csv(job: dict[str, Any]) -> str:
    """把一个批次的逐账号变更导成 CSV 文本（不含表头以外的转义问题）。"""
    try:
        snapshot = json.loads(job.get("snapshot") or "{}")
    except ValueError:
        snapshot = {}
    lines = ["用户名,字段,改前,改后"]
    for item in snapshot.get("users") or []:
        for field, old in (item.get("changes") or {}).items():
            lines.append("%s,%s,%s," % (item.get("username") or "",
                                        FIELD_LABELS.get(field, field),
                                        field_text(field, old)))
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- 批次查询
def list_batches(limit: int = 50) -> list[dict[str, Any]]:
    return db.list_batch_jobs(limit=limit)


def get_batch(batch_no: str) -> dict[str, Any] | None:
    return db.get_batch_job(batch_no)


def describe_batch(job: dict[str, Any]) -> dict[str, Any]:
    """给页面用的批次详情：概要 + 逐账号变更（改前/改后）。"""
    try:
        snapshot = json.loads(job.get("snapshot") or "{}")
    except ValueError:
        snapshot = {}
    users = []
    for item in snapshot.get("users") or []:
        users.append({"username": item.get("username") or "",
                      "fields": [{"label": FIELD_LABELS.get(k, k),
                                  "old": field_text(k, v)}
                                 for k, v in (item.get("changes") or {}).items()]})
    return {"batch_no": job.get("batch_no") or "",
            "action": job.get("action") or "",
            "admin": job.get("admin") or "",
            "summary": job.get("summary") or "",
            "created_at": job.get("created_at") or "",
            "rolled_back": bool(job.get("rolled_back")),
            "target_count": int(job.get("target_count") or 0),
            "changed_count": int(job.get("changed_count") or 0),
            "skipped_count": int(job.get("skipped_count") or 0),
            "template": snapshot.get("template") or "",
            "users": users}
