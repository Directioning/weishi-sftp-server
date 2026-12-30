"""运行装配：数据库初始化、SFTP、Web 管理台与日志。"""
from __future__ import annotations

import logging
import os
import secrets
import string
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from . import database as db
from .config import APP_NAME, APP_VERSION, DATA_DIR, LOG_PATH
from . import autobackup, diskguard, heartbeat, limits, sessionreclaim, storage
from .maintenance import MaintenanceLoop
from .monitor import start_samples
from .security import LoginGuard, hash_password
from .sftp_server import SFTPServerApp
from .ftp_server import FTPServerApp
from .web import create_app

log = logging.getLogger("runtime")
ADMIN_PASSWORD_FILE = DATA_DIR / "管理员初始密码.txt"


def setup_logging() -> None:
    if logging.getLogger().handlers:
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                            datefmt="%Y-%m-%d %H:%M:%S")
    file_handler = RotatingFileHandler(LOG_PATH, maxBytes=8 * 1024 * 1024, backupCount=5,
                                       encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console)
    logging.getLogger("paramiko").setLevel(logging.WARNING)
    logging.getLogger("waitress").setLevel(logging.WARNING)


def generate_password(length: int = 14) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def write_admin_password(password: str, note: str = "", username: str = "admin",
                          https: bool = False) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    scheme = "https" if https else "http"
    content = (
        f"{APP_NAME} 管理员初始密码\n"
        f"生成时间：{now}\n"
        f"管理台地址：{scheme}://127.0.0.1:8080\n"
        f"管理员账号：{username}\n"
        f"初始密码：{password}\n"
        f"InitialPassword: {password}\n"
        f"{note}\n"
        "提示：登录后请立即到「管理员密码」页面修改，并删除本文件。\n"
    )
    ADMIN_PASSWORD_FILE.write_text(content, encoding="utf-8")
    try:
        os.chmod(ADMIN_PASSWORD_FILE, 0o600)
    except Exception:
        log.debug("runtime.py:72 except Exception:", exc_info=True)
    return ADMIN_PASSWORD_FILE


def ensure_web_certificate() -> tuple[str, str]:
    """生成/复用管理台自签证书，返回 (cert, key)。"""
    cert_path = DATA_DIR / "web_cert.pem"
    key_path = DATA_DIR / "web_key.pem"
    if cert_path.exists() and key_path.exists():
        return str(cert_path), str(key_path)
    from datetime import timedelta
    from cryptography import x509
    from cryptography.x509.oid import NameOID
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "WeishiFTP"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Weishi Technology"),
    ])
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(datetime.now() - timedelta(days=1))
            .not_valid_after(datetime.now() + timedelta(days=820))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost"),
                                                        x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1"))]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    try:
        os.chmod(key_path, 0o600)
    except Exception:
        log.debug("runtime.py:107 except Exception:", exc_info=True)
    return str(cert_path), str(key_path)


class Runtime:
    def __init__(self):
        setup_logging()
        # 2.1.1：先记账再干活——上次是不是崩溃退出、连续第几次、这次为什么启动，
        # 都写进 boot.json；心跳线程随后每 30 秒续命一次，供看门狗判断死活。
        reason = (os.environ.get("SFTP_START_REASON") or "服务启动").strip()
        self.boot = heartbeat.begin_start(reason=reason)
        self._hb_stop = threading.Event()
        self._hb_thread: threading.Thread | None = None
        # 2.1.38：会话回收兜底——登记表里有、连接其实已经不在的会话，每 30 秒对账一次
        self._rc_stop = threading.Event()
        self._rc_thread: threading.Thread | None = None
        # 1.9.0：恢复包必须在初始化数据库之前落盘，否则会被已存在的库覆盖
        from .backup import apply_pending_restore
        restored = apply_pending_restore()
        # 2.1.4：升级回退时暂存的数据库在这里换上来（比 init_db 早，避免迁移跑在被回退的库上）
        from .upgrade import apply_pending_db
        self.db_rollback = apply_pending_db()
        info = db.init_db()
        # 2.1.1：连续崩溃到阈值才降级，降级后必须人来解除（附原因），不会自己溜走
        if int(self.boot.get("crash_streak") or 0) >= heartbeat.MAX_CRASH_STREAK:
            heartbeat.set_degrade(
                "连续 %d 次启动都没撑过 %d 分钟，已自动降级为只读，避免反复崩溃扩大损失"
                % (int(self.boot.get("crash_streak") or 0),
                   heartbeat.CRASH_WINDOW_SECONDS // 60), actor="system")
        # 2.1.4：版本变了就跑一次升级后自检，有异常自动回退到最近一份快照（只读等人工确认）
        try:
            from . import upgrade as upgrade_mod
            self.upgrade_state = upgrade_mod.on_startup()
        except Exception:  # noqa: BLE001 - 升级自检失败不应拦住服务启动
            log.debug("升级后自检执行失败", exc_info=True)
            self.upgrade_state = {"changed": False, "error": "自检执行失败"}
        if restored is not None:
            db.audit("restore_applied", username="system",
                     detail=("已从备份恢复：" + str(restored.get("backup_created_at", ""))
                             if restored.get("ok") else
                             "恢复失败：" + str(restored.get("detail", ""))),
                     success=bool(restored.get("ok")))
        self.restore_result = restored
        if info.get("created_admin"):
            created = info["created_admin"]
            write_admin_password(created["password"], note="首次初始化自动生成")
            self.initial_password = created["password"]
        else:
            self.initial_password = ""
        self.guard = LoginGuard(
            lambda: db.get_int_setting("ban_threshold", 5),
            lambda: db.get_int_setting("ban_minutes", 15),
            lambda: db.get_int_setting("account_lock_threshold", 8),
            lambda: db.get_int_setting("account_lock_minutes", 15),
            scope="sftp",
        )
        self.web_guard = LoginGuard(
            lambda: db.get_int_setting("web_ban_threshold", 5),
            lambda: db.get_int_setting("web_ban_minutes", 10),
            lambda: db.get_int_setting("web_account_lock_threshold", 5),
            lambda: db.get_int_setting("web_account_lock_minutes", 10),
            scope="web",
        )
        self.sftp = SFTPServerApp(self.guard)
        self.ftp = FTPServerApp(self.guard)
        self.app = create_app(self.sftp, self.guard, self.web_guard, runtime=self, ftp_app=self.ftp)
        self.web_server = None
        self.web_thread: threading.Thread | None = None
        self._web_lock = threading.Lock()
        self.web_host = db.get_setting("web_host", "127.0.0.1")
        self.web_port = db.get_int_setting("web_port", 8080)
        start_samples()
        # 1.9.14：上一进程留下的 running 上传记录都是被中断的，先转成 broken 再展示
        leftover = 0
        try:
            from . import pending
            leftover = pending.mark_restarted()
            if leftover:
                log.info("发现 %d 条被中断的上传记录，已标记为未完成", leftover)
        except Exception:  # noqa: BLE001
            log.debug("重置未完成上传状态失败", exc_info=True)
        # 1.9.20（#68）：启动自检（库完整性 / 磁盘余量 / 结构版本），任何问题都不阻断启动
        try:
            from . import recovery
            self.recovery_report = recovery.startup_check(interrupted=leftover)
        except Exception:  # noqa: BLE001
            log.debug("启动自检异常", exc_info=True)
            self.recovery_report = {}
        # 2.1.6：崩溃后的账要对平——记录有磁盘没有 / 磁盘有半截记录已删，两类偏差只报告不动文件
        try:
            from . import reconcile as reconcile_mod
            self.reconcile_report = reconcile_mod.scan(trigger="startup")
            if not self.reconcile_report.get("ok"):
                log.warning("启动对账有偏差：%s", self.reconcile_report.get("headline"))
        except Exception:  # noqa: BLE001 - 对账失败不应拦住服务启动
            log.debug("启动对账执行失败", exc_info=True)
            self.reconcile_report = {}
        self.maintenance = MaintenanceLoop(self._maintenance_tasks(), interval=3600.0)
        self.maintenance.start()
        self._start_heartbeat()
        self._start_reclaim()

    # ---------------------------------------------------- 会话回收（2.1.38）
    def _start_reclaim(self, interval: float = 30.0) -> None:
        """独立的回收线程：定期探一遍登记表，把幽灵会话放回去。

        不复用心跳线程：心跳的职责是「只写心跳文件」，它得在被卡死时诚实暴露真相，
        探套接字可能阻塞，不能拖累它。
        """
        if self._rc_thread and self._rc_thread.is_alive():
            return
        self._rc_stop.clear()

        def _loop() -> None:
            while not self._rc_stop.is_set():
                try:
                    info = sessionreclaim.reconcile()
                    if info.get("reaped"):
                        log.warning("会话回收：本轮清掉 %d 条幽灵会话（检查 %d 条）",
                                    len(info["reaped"]), int(info.get("checked") or 0))
                except Exception:  # noqa: BLE001 - 回收失败不能拖垮进程
                    log.exception("会话回收执行失败")
                self._rc_stop.wait(interval)
            log.info("会话回收线程已停止")

        self._rc_thread = threading.Thread(target=_loop, name="session-reclaim", daemon=True)
        self._rc_thread.start()
        log.info("会话回收已启动（每 %d 秒对账一次）", int(interval))

    def _stop_reclaim(self, timeout: float = 3.0) -> None:
        thread = self._rc_thread
        self._rc_thread = None
        if thread is None:
            return
        self._rc_stop.set()
        if thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    # ---------------------------------------------------- 心跳（2.1.1）
    def kick_user_everywhere(self, username: str) -> int:
        """2.1.12（审查 P0-5）：停用 / 删除 / 改密后，SFTP 与 FTP 两侧会话一起断。"""
        total = 0
        for name, app_obj in (("SFTP", self.sftp), ("FTP", self.ftp)):
            try:
                total += int(app_obj.kick_user(username) or 0)
            except Exception:  # noqa: BLE001 - 踢会话失败不该打断维护任务
                log.exception("%s 侧断开账号 %s 失败", name, username)
        return total

    def _start_heartbeat(self, interval: float = float(heartbeat.DEFAULT_INTERVAL_SECONDS)) -> None:
        """独立的续命线程：只写心跳文件，别的什么都不做，卡死时也不影响它暴露真相。"""
        if self._hb_thread and self._hb_thread.is_alive():
            return
        self._hb_stop.clear()

        def _loop() -> None:
            while not self._hb_stop.is_set():
                extra: dict[str, Any] = {}
                try:
                    extra["sftp_running"] = bool(self.sftp.status().get("running"))
                except Exception:  # noqa: BLE001 - 心跳不能因为取状态失败就停
                    log.debug("心跳取 SFTP 状态失败", exc_info=True)
                try:
                    extra["web_running"] = bool(self.web_server)
                except Exception:  # noqa: BLE001
                    log.debug("心跳取管理台状态失败", exc_info=True)
                try:
                    extra["maintenance_runs"] = int(self.maintenance.status().get("runs") or 0)
                except Exception:  # noqa: BLE001
                    log.debug("心跳取维护状态失败", exc_info=True)
                heartbeat.beat(extra)
                self._hb_stop.wait(interval)
            log.info("心跳线程已停止")

        self._hb_thread = threading.Thread(target=_loop, name="heartbeat", daemon=True)
        self._hb_thread.start()
        log.info("心跳已启动（每 %d 秒一次，连续崩溃 %d 次会自动降级只读）",
                 int(interval), heartbeat.MAX_CRASH_STREAK)

    def _stop_heartbeat(self, timeout: float = 3.0) -> None:
        self._hb_stop.set()
        thread = self._hb_thread
        self._hb_thread = None
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=timeout)

    def heartbeat_summary(self) -> dict[str, Any]:
        try:
            return heartbeat.summary()
        except Exception:  # noqa: BLE001
            log.exception("读取心跳汇总失败")
            return {"heartbeat": {"state": "missing"}, "boot": {}, "degrade": {},
                    "degraded": False, "watchdog": {}, "healthy": False}

    # ---------------------------------------------------- 服务
    def start_sftp(self) -> tuple[bool, str]:
        return self.sftp.start()

    def start_ftp(self) -> tuple[bool, str]:
        return self.ftp.start()

    def start_services(self) -> list[tuple[str, bool, str]]:
        """按设置启动 SFTP 与 FTP（FTP 默认关闭，需在管理台开启）。"""
        from . import alerts
        results: list[tuple[str, bool, str]] = []
        ok, msg = self.sftp.start()
        results.append(("SFTP", ok, msg))
        if ok:
            alerts.resolve_event("service_down", username="system", detail="SFTP")
        else:
            # 2.0.6：服务起不来属于 P1，直接进告警队列（同源合并，不会把邮箱打爆）
            db.audit("service_down", username="system",
                     detail=("SFTP 启动失败：%s" % msg)[:200], success=False)
        if db.get_setting("ftp_enabled", "0") == "1":
            ok_ftp, msg_ftp = self.ftp.start()
            results.append(("FTP", ok_ftp, msg_ftp))
            if ok_ftp:
                alerts.resolve_event("service_down", username="system", detail="FTP")
            else:
                db.audit("service_down", username="system",
                         detail=("FTP 启动失败：%s" % msg_ftp)[:200], success=False)
        self.record_ports()
        return results

    def _maintenance_tasks(self) -> list[tuple[str, Any]]:
        """1.9.6：维护任务清单，每个任务单独记录结果，互不影响。"""
        from . import protection

        def purge_recycle() -> str:
            removed = protection.purge_recycle()
            return f"清理 {removed} 个过期文件" if removed else "无过期文件"

        def prune_logs() -> str:
            # 2.1.10：从「只按天数」升级为双阈值——文件日志轮转进 archive（带 .sha256）、
            # 归档卷校验后只留最近 N 卷、审计日志按天数 + 估算大小两条线清理。
            from . import logdiet
            result = logdiet.diet()
            logdiet.record(result)
            prefix = "" if db.get_int_setting("log_retention_days", 90) > 0 else "未启用按天清理；"
            return ("%s轮转 %d 个日志，淘汰归档卷 %d 个%s，审计删 %d 行，占用 %s → %s"
                    % (prefix, len(result.get("rotated") or []),
                       len((result.get("volumes") or {}).get("removed") or []),
                       ("（%d 个校验不过未删）" % len((result.get("volumes") or {}).get("skipped") or []))
                       if (result.get("volumes") or {}).get("skipped") else "",
                       int((result.get("audit") or {}).get("removed") or 0),
                       (result.get("before") or {}).get("total_text"),
                       (result.get("after") or {}).get("total_text")))

        def auto_backup() -> str:
            result = autobackup.run_backup()
            if result.get("skipped"):
                return f"跳过：{result.get('reason', '')}"
            from . import alerts
            if not result.get("ok"):
                raise RuntimeError(result.get("error", "自动备份失败"))
            alerts.resolve_event("auto_backup_fail", username="system", detail="自动备份")
            return f"已备份 {Path(result['file']).name}（{result['size']} 字节）"

        def backup_verify() -> str:
            # 2.1.0：自动备份之后对最新一份真跑一次恢复演练，结论进备份台账；
            # 同时检查备份时效（过旧发 P2），验真失败发 P1，恢复后自动「已恢复」。
            from . import backupwatch
            result = backupwatch.verify_after_backup()
            backupwatch.notify()
            if result.get("skipped"):
                return f"跳过：{result.get('reason', '')}"
            if not result.get("ok"):
                raise RuntimeError(result.get("detail") or "备份验真未通过")
            return ("验真 %s：%s 项检查通过，%s 秒"
                    % (result.get("name", ""), result.get("checks", 0),
                       result.get("seconds", 0)))

        def restore_drill() -> str:
            # 2.1.26：按周在副本上真恢复一遍（最新 + 最旧各一份），结论进健康日报。
            # 失败发 P1、长期没跑成功发 P2，成功自动「已恢复」。
            from . import drill
            result = drill.run()
            if result.get("skipped"):
                return f"跳过：{result.get('reason', '')}"
            if not result.get("ok"):
                raise RuntimeError(result.get("headline") or "还原演练未通过")
            return str(result.get("headline", ""))

        def expire_accounts() -> str:
            # 1.9.7：到期账号自动禁用，避免「已到期但还显示启用」的状态漂移
            # 2.0.14：停用时补一条原因（到期），生命周期页按原因分组
            # 2.1.12（审查 P0-5）：停用后把 SFTP / FTP 在线会话一起踢掉
            from . import lifecycle
            done = lifecycle.expire_and_disable()
            for name in done:
                self.kick_user_everywhere(name)
            return f"禁用 {len(done)} 个到期账号：{', '.join(done[:5])}" if done else "无到期账号"

        def check_disk() -> str:
            paths = [("数据目录", str(DATA_DIR))]
            try:
                for group in db.list_groups():
                    paths.append((f"账号组「{group['name']}」", str(group["root_dir"])))
            except Exception:  # noqa: BLE001
                log.exception("读取账号组目录失败，仅检查数据目录")
            low = diskguard.alert_if_low(paths)
            from . import alerts
            if low:
                return "低空间：" + "，".join(f"{i['label']} {i['free_text']}" for i in low)
            # 2.0.6：空间回升后发「已恢复」，避免一直挂着一条 P2
            alerts.resolve_event("disk_low", username="system", detail="磁盘空间")
            return "磁盘空间正常"

        def recover_audit() -> str:
            # 1.9.8：数据库恢复后把应急落盘文件里的事件回读入库（按 uid 去重）
            restored = db.recover_spilled_audit()
            return f"回读 {restored} 条应急审计" if restored else "无需回读"

        def db_integrity() -> str:
            # 1.9.10：完整性检查 + WAL 过大时截断检查点，结果在总览页可见
            result = db.db_integrity_check()
            if not result.get("ok"):
                raise RuntimeError(result.get("detail") or "数据库完整性检查未通过")
            note = "数据库完整性检查通过"
            cp = result.get("checkpoint")
            if cp:
                note += "，WAL 已检查点" if cp.get("ok") else "，WAL 检查点未完成（有长事务）"
            return note

        def audit_watch() -> str:
            """2.0.6：审计一旦没落账就是 P2，恢复后自动发「已恢复」。"""
            from . import alerts
            state = db.audit_health()
            if state.get("healthy"):
                alerts.resolve_event("audit_unhealthy", username="system", detail="审计落账")
                return "审计全部落账"
            detail = ("审计未落账：失败 %s 次，待补写 %s 条，丢弃入队 %s 条，应急文件 %s 份"
                      % (state.get("fail_total"), state.get("pending"),
                         state.get("dropped"), state.get("spill_pending")))
            db.audit("audit_unhealthy", username="system", detail=detail[:200], success=False)
            return detail

        def cleanup_pending() -> str:
            # 1.9.14（审查意见 #38）：未完成上传按保留天数清理记录，可选一并删残留文件
            from . import pending
            days = db.get_int_setting("pending_keep_days", 7)
            auto = db.get_setting("pending_auto_delete", "0") == "1"
            result = pending.cleanup(days, delete_files=auto)
            if not result["records"] and not result["files"]:
                return f"无需清理（保留 {days} 天）"
            return (f"清理记录 {result['records']} 条、残留文件 {result['files']} 个"
                    f"（保留 {days} 天{'，自动删文件' if auto else '，只删记录'}）")

        def resume_reconcile() -> str:
            # 2.0.12：续传残片按小时级 TTL（默认 72 小时）对账；默认只清记录不删文件
            from . import resume
            result = resume.reconcile(delete_files=False)
            if not (result["expired"] or result["records"] or result["files"]):
                return f"无需对账（保留 {result['ttl_hours']} 小时）"
            return ("续传对账：过期 %d 条、清记录 %d 条、清文件 %d 个（TTL %d 小时）"
                    % (result["expired"], result["records"], result["files"],
                       result["ttl_hours"]))

        def retention_sweep() -> str:
            # 2.0.16：按账号组保留天数把到期文件移入回收站，并检查 80/90/100% 三档空间告警
            from . import retention
            result = retention.sweep(dry_run=False)
            retention.notify_bands()
            if not result["matched"]:
                return "无到期文件"
            note = ("保留策略到期：匹配 %d 个文件，移入回收站 %d 个（%d 字节）"
                    % (result["matched"], result["moved"], result["bytes"]))
            if result["blocked"]:
                note += "，%d 个被回收站策略拦下未删" % result["blocked"]
            return note

        def scheduled_report() -> str:
            # 2.0.3：到生成日自动出一份审计报表并按已配通道投递，跨重启按日期标记去重
            from . import report
            result = report.run_scheduled()
            if result.get("skipped"):
                return f"跳过：{result.get('reason', '')}"
            if not result.get("ok"):
                raise RuntimeError("；".join(result.get("errors") or ["报表生成失败"])[:200])
            delivered = result.get("delivered") or {}
            note = f"已生成 {result.get('name', '')}"
            note += "，已投递" if delivered.get("ok") else "，投递未完成"
            return note

        def warn_expiring_accounts() -> str:
            # 2.0.14：到期前 N 天提醒一次（站内告警 + 已配邮件 / Webhook），同一账号只提醒一次
            from . import lifecycle
            done = lifecycle.warn_expiring()
            if not done:
                return f"无即将到期账号（提醒窗口 {lifecycle.warn_days()} 天）"
            return ("提醒 %d 个即将到期账号（窗口 %d 天）：%s"
                    % (len(done), lifecycle.warn_days(), ", ".join(done[:5])))

        def idle_accounts_watch() -> str:
            # 2.0.14：空置账号盘点；默认只在结果里报告，不自动停用
            from . import lifecycle
            names = lifecycle.idle_accounts()
            if not names:
                return f"无空置账号（判定 {lifecycle.idle_days()} 天）"
            if lifecycle.auto_disable_idle():
                done = lifecycle.disable_idle(dry_run=False)
                return ("自动停用 %d 个空置账号（判定 %d 天）：%s"
                        % (len(done), lifecycle.idle_days(), ", ".join(done[:5])))
            return ("发现 %d 个空置账号（判定 %d 天，未自动停用）：%s"
                    % (len(names), lifecycle.idle_days(),
                       ", ".join([u["username"] for u in names[:5]])))

        def integrity_check() -> str:
            # 2.1.2：每天一次完整体检（数据库 quick_check + 审计链复核 + 三方对账），
            # 结论进 data/integrity.json，数据库/审计链异常发 P1，对账偏差发 P2。
            from . import integrity as _integrity
            result = _integrity.run_daily()
            if result.get("skipped"):
                return f"跳过：{result.get('reason', '')}"
            report = result.get("report") or {}
            drift = report.get("drift") or {}
            if not report.get("ok"):
                raise RuntimeError("完整性体检未通过：%s" % (report.get("db") or {}).get("detail", ""))
            return ("体检通过：审计链 %s 行，对账偏差 %s 项，耗时 %s ms"
                    % ((report.get("audit") or {}).get("checked", 0),
                       drift.get("total", 0), report.get("elapsed_ms", 0)))

        def daily_report() -> str:
            # 2.1.3：到点且当天还没有日报时生成一份，顺手清掉超过 90 天的旧日报
            from . import dailyreport as _dailyreport
            result = _dailyreport.run_daily()
            if result.get("skipped"):
                return f"跳过：{result.get('reason', '')}"
            if result.get("error"):
                raise RuntimeError(result["error"])
            report = result.get("report") or {}
            pruned = result.get("pruned") or 0
            text = ("生成 %s 健康日报：%s" % (report.get("day", ""),
                                           "正常" if report.get("ok")
                                           else "；".join((report.get("warnings") or [])[:2])))
            return text + (f"；清理 {pruned} 份过期日报" if pruned else "")

        def sweep_reservations() -> str:
            """2.1.12（审查 Q4）：回收连接异常中断后遗留的配额预留，避免空间永远少一块。"""
            result = storage.sweep_orphans()
            if not result.get("removed"):
                return "无超时上传预留"
            return "回收超时上传预留 %d 个（%d 字节）" % (result["removed"], result["bytes"])

        return [("purge_recycle", purge_recycle), ("prune_logs", prune_logs),
                ("auto_backup", auto_backup), ("backup_verify", backup_verify),
                # 2.1.26：按周真恢复演练（最新 + 最旧各一份），放在验真之后
                ("restore_drill", restore_drill),
                ("integrity_check", integrity_check),
                ("daily_report", daily_report),
                ("expire_accounts", expire_accounts),
                ("warn_expiring", warn_expiring_accounts),
                ("idle_watch", idle_accounts_watch),
                ("check_disk", check_disk), ("recover_audit", recover_audit),
                ("db_integrity", db_integrity), ("audit_watch", audit_watch),
                ("cleanup_pending", cleanup_pending), ("resume_reconcile", resume_reconcile),
                ("retention_sweep", retention_sweep),
                ("sweep_reservations", sweep_reservations),
                ("scheduled_report", scheduled_report)]

    def maintenance_status(self) -> dict[str, Any]:
        try:
            return self.maintenance.status()
        except Exception:  # noqa: BLE001
            log.exception("读取维护状态失败")
            return {"running": False, "healthy": False, "tasks": {}, "last_error": "状态不可用"}

    def stop_sftp(self) -> None:
        self.sftp.stop()

    # ---------------------------------------------------- 端口记账（2.1.48）
    @staticmethod
    def _listen_addr(server: Any) -> str:
        """从一个已起来的 server 对象上取「真正在用的 host:port」，取不到回空串。"""
        try:
            sock = getattr(server, "socket", None)
            if sock is not None:
                addr = sock.getsockname()
                return "%s:%s" % (addr[0], addr[1])
        except Exception:  # noqa: BLE001 - 取不到不影响服务
            log.debug("读取监听地址失败", exc_info=True)
        host = getattr(server, "effective_host", None)
        port = getattr(server, "effective_port", None)
        if host is not None and port is not None:
            return "%s:%s" % (host, port)
        return ""

    def record_ports(self) -> dict:
        """2.1.48：把本次真正在用的监听地址记进 boot.json（Muse 2026-12-30 派活 1）。

        只抢在服务起来之后记一次实际绑定结果，不改任何设置；和上次不一样就写审计
        ``port_changed``。这样「升级后端口悄悄变了」这件事现场能一眼看见。
        """
        ports: dict[str, str] = {}
        for key, name in (("sftp", "sftp"), ("ftp", "ftp")):
            server = getattr(getattr(self, name, None), "_server", None)
            if server is not None:
                text = self._listen_addr(server)
                if text:
                    ports[key] = text
        if self.web_server is not None:
            text = self._listen_addr(self.web_server)
            if text:
                ports["web"] = text
        try:
            return heartbeat.record_ports(ports, version=APP_VERSION)
        except Exception:  # noqa: BLE001 - 记账失败不能影响服务
            log.debug("端口记账失败", exc_info=True)
            return {"effective": ports, "changed": []}

    def start_web(self, block: bool = False) -> tuple[bool, str]:
        if self.web_server:
            return True, "管理台已在运行"
        https = db.get_setting("web_https", "0") == "1"
        try:
            if https:
                from werkzeug.serving import make_server
                cert, key = ensure_web_certificate()
                # 1.9.6 / #11：waitress 2.1 不支持 TLS（官方建议前置反向代理），
                # 本机/内网场景继续用 werkzeug 的 threaded 服务器，但把 TLS 收紧：
                # 只允许 TLS 1.2 以上、禁用压缩与不安全重协商，避免默认套件里的弱算法。
                import ssl
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.minimum_version = ssl.TLSVersion.TLSv1_2
                context.options |= ssl.OP_NO_COMPRESSION
                context.options |= getattr(ssl, "OP_NO_RENEGOTIATION", 0)
                context.load_cert_chain(cert, key)
                server = make_server(self.web_host, self.web_port, self.app,
                                     threaded=True, ssl_context=context)
                target = server.serve_forever
            else:
                from waitress import create_server
                server = create_server(self.app, host=self.web_host, port=self.web_port, threads=8)
                target = server.run
        except OSError as exc:
            log.error("管理台启动失败：%s", exc)
            return False, f"管理台端口监听失败：{exc}"
        self.web_server = server
        self.record_ports()
        self.web_thread = threading.Thread(target=target, name="admin-web", daemon=True)
        self.web_thread.start()
        log.info("管理台已启动 %s://%s:%s", "https" if https else "http", self.web_host,
                 self.web_port)
        return True, "管理台启动成功"

    def stop_web(self) -> None:
        server = self.web_server
        thread = self.web_thread
        self.web_server = None
        self.web_thread = None
        if server:
            try:
                if hasattr(server, "shutdown"):
                    server.shutdown()
                else:
                    server.close()
            except Exception:
                log.debug("runtime.py:311 except Exception:", exc_info=True)
            try:
                if hasattr(server, "server_close"):
                    server.server_close()
            except Exception:
                log.debug("runtime.py:316 except Exception:", exc_info=True)
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3)

    def restart_web_async(self, delay: float = 0.8) -> None:
        """在响应返回后重启管理台监听，用于切换本机/局域网访问。"""
        threading.Thread(target=self._restart_web, args=(delay,),
                         name="admin-web-restart", daemon=True).start()

    def _restart_web(self, delay: float) -> None:
        time.sleep(max(0.0, delay))
        with self._web_lock:
            self.stop_web()
            self.web_host = db.get_setting("web_host", "127.0.0.1")
            self.web_port = db.get_int_setting("web_port", 8080)
            ok, msg = False, ""
            for attempt in range(3):
                ok, msg = self.start_web()
                if ok:
                    break
                time.sleep(1.0)
            if ok:
                log.info("管理台监听已切换为 %s:%s", self.web_host, self.web_port)
            else:
                log.error("管理台监听切换失败：%s", msg)

    def shutdown(self) -> None:
        # 2.1.1：先标记干净退出，再停心跳——否则看门狗会把正常重启当成崩溃
        try:
            heartbeat.end_clean("服务停止")
        except Exception:  # noqa: BLE001
            log.exception("标记干净退出失败")
        try:
            self._stop_heartbeat()
        except Exception:  # noqa: BLE001
            log.exception("停止心跳线程失败")
        try:
            self._stop_reclaim()
        except Exception:  # noqa: BLE001
            log.exception("停止会话回收线程失败")
        # 1.9.6：先停维护线程，避免它在关库之后还去写数据库或备份文件
        try:
            self.maintenance.stop(timeout=5)
        except Exception:  # noqa: BLE001
            log.exception("停止维护线程失败")
        # 1.9.4：关停顺序固定为「先停止接收连接 → 再等审计落地 → 最后收尾」，
        # 且必须检查 flush_audit 的返回值，没写完的事件落盘，不能静默丢。
        self.stop_sftp()
        try:
            self.ftp.stop()
        except Exception:
            log.exception("停止 FTP 服务失败")
        self.stop_web()
        # 1.9.12：把内存里还没落库的流量增量写进 traffic_daily，避免重启丢统计
        try:
            rows = limits.flush(force=True)
            if rows:
                log.info("关停时已落库 %s 组流量统计", rows)
        except Exception:  # noqa: BLE001
            log.exception("关停时落库流量统计失败")
        try:
            flushed = db.flush_audit(timeout=8)
            if not flushed:
                spilled = db.drain_audit_to_disk()
                log.warning("审计队列在关停时未清空，已落盘 %s 条", spilled)
            db.flush_suppressed()
            health = db.audit_health()
            if not health.get("healthy"):
                log.warning("关停时审计状态不健康：失败 %s 次，待补写 %s 条，丢弃入队 %s 条，"
                            "应急落盘文件 %s",
                            health.get("fail_total"), health.get("pending"),
                            health.get("dropped"), health.get("spill_path"))
        except Exception:
            log.exception("关停时收尾审计失败")

    def certificate_info(self) -> dict[str, Any]:
        """1.9.6：管理台证书到期情况，设置页与总览页用来提醒续期。"""
        cert_path = DATA_DIR / "web_cert.pem"
        info: dict[str, Any] = {"exists": cert_path.exists(), "path": str(cert_path),
                                "not_after": "", "days_left": None, "warning": ""}
        if not cert_path.exists():
            info["warning"] = "尚未生成证书（首次启用 HTTPS 时自动生成）"
            return info
        try:
            from cryptography import x509
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            not_after = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after
            days = (not_after - datetime.now(not_after.tzinfo)).days
            info["not_after"] = not_after.strftime("%Y-%m-%d")
            info["days_left"] = days
            if days < 0:
                info["warning"] = "证书已过期，请更换证书后重启管理台"
            elif days < 30:
                info["warning"] = f"证书将在 {days} 天后到期，建议尽快更换"
        except Exception as exc:  # noqa: BLE001
            info["warning"] = f"证书解析失败：{type(exc).__name__}"
        return info

    def web_url(self) -> str:
        host = "127.0.0.1" if self.web_host in {"0.0.0.0", "::"} else self.web_host
        scheme = "https" if db.get_setting("web_https", "0") == "1" else "http"
        return f"{scheme}://{host}:{self.web_port}"

    def reset_admin(self) -> str:
        password = generate_password()
        admin = db.get_primary_admin() or {}
        username = str(admin.get("username") or "admin")
        db.update_admin_password(username, hash_password(password))
        write_admin_password(password, note="通过 --reset-admin 重置", username=username,
                             https=db.get_setting("web_https", "0") == "1")
        db.audit("admin_password", username=username, detail="命令行重置管理员密码")
        return password

    def run_forever(self, stop_event: threading.Event | None = None) -> None:
        stop_event = stop_event or threading.Event()
        try:
            while not stop_event.is_set():
                stop_event.wait(1)
        except KeyboardInterrupt:
            log.debug("runtime.py:422 except KeyboardInterrupt:", exc_info=True)
        finally:
            self.shutdown()
