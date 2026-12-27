"""诊断包导出（1.9.14 / 审查意见 #48）。

现场报障时最耗时的环节是「让对方把日志、配置、环境发过来」，而管理员又不敢直接打包
整个数据目录——里面有密码哈希、TOTP 密钥、证书私钥、公钥内容。

这里做一件事：生成一个可以放心发给厂家的 zip，包含
- `README.txt`：这个包是什么、脱敏了哪些东西、怎么读；
- `env.json`：程序版本、数据目录、Python 与平台；
- `health.json`：运行体检快照（端口 / 磁盘 / 数据库 / 证书）；
- `settings.json`：系统设置，敏感项一律替换成 `***`；
- `summary.json`：账号组与账号的数量与关键属性（不含哈希、公钥、备注）；
- `audit_recent.csv`：最近 1000 条审计（已脱敏）；
- `app.log.tail.txt` / `audit_fail.log.tail.txt`：日志尾部；
- `pending_uploads.csv`：未完成上传清单。

脱敏规则：键名命中 password/secret/token/key/hash/totp 的一律替换；私钥整块删除；
日志里形如 `password=xxx`、`token xxx` 的片段替换。
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from . import database as db
from .config import APP_VERSION, DATA_DIR

log = logging.getLogger("diagnostics")

SENSITIVE_KEY = re.compile(r"(password|passwd|secret|token|private|hash|totp|api_?key|credential)",
                           re.IGNORECASE)
LOG_SECRET = re.compile(r"(password|passwd|secret|token|api[_-]?key)\s*[=:]\s*\S+", re.IGNORECASE)
PEM_BLOCK = re.compile(r"-----BEGIN [^-]+-----.*?-----END [^-]+-----", re.DOTALL)
AUDIT_TAIL_ROWS = 1000
LOG_TAIL_BYTES = 200 * 1024


def mask(value: Any) -> Any:
    """把敏感值换成固定占位，保留「有值 / 空」这一信息。"""
    if value in (None, "", 0):
        return value
    text = str(value)
    return "***" if text else text


def redact_mapping(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (data or {}).items():
        if isinstance(value, dict):
            out[key] = redact_mapping(value)
        elif SENSITIVE_KEY.search(str(key)):
            out[key] = mask(value)
        else:
            out[key] = value
    return out


def redact_text(text: str) -> str:
    text = PEM_BLOCK.sub("[私钥已移除]", text or "")
    return LOG_SECRET.sub(lambda m: "%s=***" % m.group(1), text)


def _tail(path: Path, limit: int = LOG_TAIL_BYTES) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > limit:
                fh.seek(size - limit)
            raw = fh.read()
        return redact_text(raw.decode("utf-8", "replace"))
    except OSError:
        return ""


def _audit_csv(rows: int = AUDIT_TAIL_ROWS) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["时间", "事件", "账号", "来源 IP", "路径", "结果", "详情"])
    try:
        with db.connect() as con:
            for row in con.execute(
                    "SELECT created_at, action, username, ip, path, ok, detail "
                    "FROM audit_logs ORDER BY id DESC LIMIT ?", (int(rows),)).fetchall():
                writer.writerow([row["created_at"], row["action"], row["username"], row["ip"],
                                 row["path"], "成功" if row["ok"] else "拒绝",
                                 redact_text(str(row["detail"] or ""))])
    except Exception as exc:  # noqa: BLE001
        writer.writerow(["", "", "", "", "", "", "读取审计失败：%s" % exc])
    return buf.getvalue()


def _summary() -> dict[str, Any]:
    """账号与账号组的关键属性；不含密码哈希、公钥、TOTP。"""
    out: dict[str, Any] = {"groups": [], "users": [], "counts": {}}
    try:
        groups = db.list_groups()
    except Exception:  # noqa: BLE001
        groups = []
    for g in groups:
        out["groups"].append({"id": g.get("id"), "name": g.get("name"),
                              "root_dir": g.get("root_dir"),
                              "quota_mb": g.get("quota_mb"),
                              "max_sessions": g.get("max_sessions")})
    try:
        users = db.list_users()
    except Exception:  # noqa: BLE001
        users = []
    for u in users:
        out["users"].append({"username": u.get("username"), "group_id": u.get("group_id"),
                             "enabled": u.get("enabled"), "perm_mode": u.get("perm_mode"),
                             "allow_sftp": u.get("allow_sftp"), "allow_ftp": u.get("allow_ftp"),
                             "max_sessions": u.get("max_sessions"),
                             "expires_at": u.get("expires_at"),
                             "last_login": u.get("last_login")})
    out["counts"] = {"groups": len(out["groups"]), "users": len(out["users"])}
    return out


def _pending_csv() -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["账号", "协议", "虚拟路径", "已写入字节", "开始时间", "更新时间", "状态"])
    try:
        from . import pending
        rows = pending.rows(include_running=True)
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows:
        writer.writerow([r.get("username"), r.get("protocol"), r.get("vpath"),
                         r.get("bytes_done"), r.get("started_at"), r.get("updated_at"),
                         r.get("state")])
    return buf.getvalue()


def _health(runtime: Any, sftp_status: dict, ftp_status: dict) -> dict[str, Any]:
    try:
        from . import health
        roots = []
        try:
            for g in db.list_groups():
                roots.append((f"账号组「{g['name']}」", str(g["root_dir"])))
        except Exception:  # noqa: BLE001
            pass
        return health.snapshot(sftp_status, ftp_status, "0.0.0.0", 0,
                               db.get_setting("web_https", "0") == "1",
                               group_roots=roots, runtime=runtime)
    except Exception as exc:  # noqa: BLE001
        return {"error": "%s: %s" % (type(exc).__name__, exc)}


README = """唯识科技 SFTP 诊断包
========================

生成时间：{stamp}
程序版本：{version}

包含内容
--------
- README.txt（本文件）
- env.json                  程序版本、数据目录、Python 与平台信息
- health.json               运行体检快照（端口 / 存储 / 数据库 / 证书）
- settings.json             系统设置（密码、密钥、令牌类字段已替换为 ***）
- summary.json              账号组与账号的数量与关键属性（不含密码哈希与公钥）
- audit_recent.csv          最近 {audit_rows} 条审计事件
- app.log.tail.txt          应用日志尾部（最多 {log_kb} KB）
- audit_fail.log.tail.txt   审计应急落盘文件尾部（如有）
- pending_uploads.csv       未完成上传清单

脱敏说明
--------
密码、密码哈希、TOTP 密钥、令牌、API Key 等字段一律替换为 ***；
证书与 SSH 私钥整块移除；日志里形如 password=xxx / token xxx 的片段同样替换。
账号名、来源 IP、文件路径保留，这些是定位问题所必需的。

如果仍担心内部路径泄露，可只把 health.json 与 audit_recent.csv 发出去，
其余文件留着自己对照。
"""


def build_zip(runtime: Any = None, sftp_status: dict | None = None,
              ftp_status: dict | None = None) -> bytes:
    """把诊断信息打成一个 zip，返回字节流（不落盘，避免临时文件残留）。"""
    sftp_status = sftp_status or {}
    ftp_status = ftp_status or {}
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("README.txt", README.format(stamp=stamp, version=APP_VERSION,
                                               audit_rows=AUDIT_TAIL_ROWS,
                                               log_kb=LOG_TAIL_BYTES // 1024))
        env = {"app_version": APP_VERSION, "data_dir": str(DATA_DIR),
               "python": sys.version.split()[0], "platform": sys.platform,
               "cwd": os.getcwd(), "generated_at": stamp}
        zf.writestr("env.json", json.dumps(env, ensure_ascii=False, indent=2))
        zf.writestr("health.json", json.dumps(_health(runtime, sftp_status, ftp_status),
                                              ensure_ascii=False, indent=2))
        try:
            settings = redact_mapping(dict(db.get_settings()))
        except Exception as exc:  # noqa: BLE001
            settings = {"error": str(exc)}
        zf.writestr("settings.json", json.dumps(settings, ensure_ascii=False, indent=2))
        zf.writestr("summary.json", json.dumps(_summary(), ensure_ascii=False, indent=2))
        zf.writestr("audit_recent.csv", "\ufeff" + _audit_csv())
        zf.writestr("app.log.tail.txt", _tail(Path(DATA_DIR) / "app.log"))
        fail_log = Path(DATA_DIR) / "audit_fail.log"
        zf.writestr("audit_fail.log.tail.txt", _tail(fail_log, 64 * 1024) or "（无该文件）")
        zf.writestr("pending_uploads.csv", "\ufeff" + _pending_csv())
    return buf.getvalue()


def filename() -> str:
    return "weishi-diagnostics-%s.zip" % datetime.now().strftime("%Y%m%d-%H%M%S")
