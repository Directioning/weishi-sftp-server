"""全局配置与路径解析。"""
from __future__ import annotations

import configparser
import os
import sys
from pathlib import Path

APP_NAME = "唯识科技SFTP"
APP_VERSION = "2.1.28"


def _base_dir() -> Path:
    """源码运行时取项目根目录；PyInstaller 打包后取 exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def _ini_data_dir() -> Path | None:
    """安装器写入的 WeishiFTP.ini；用于把数据目录放到用户选择的位置。"""
    ini = BASE_DIR / "WeishiFTP.ini"
    if not ini.exists():
        return None
    try:
        parser = configparser.ConfigParser()
        parser.read(ini, encoding="utf-8-sig")
        raw = (parser.get("data", "dir", fallback="") or "").strip()
        if not raw:
            return None
        path = Path(os.path.expandvars(os.path.expanduser(raw)))
        if not path.is_absolute():
            path = BASE_DIR / path
        return path
    except Exception:
        return None


def _registry_data_dir() -> Path | None:
    """安装器写入 HKLM 的数据目录；服务以 LocalSystem 运行时也能读取。"""
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"Software\WeishiFTP") as key:
            raw = str(winreg.QueryValueEx(key, "DataDir")[0] or "").strip()
        if raw:
            return Path(os.path.expandvars(os.path.expanduser(raw)))
    except Exception:
        return None
    return None


BASE_DIR = _base_dir()
_INI_DATA_DIR = _ini_data_dir()
_REG_DATA_DIR = _registry_data_dir()
if os.environ.get("SFTP_DATA_DIR"):
    DATA_DIR = Path(os.environ["SFTP_DATA_DIR"])
elif _REG_DATA_DIR is not None:
    DATA_DIR = _REG_DATA_DIR
elif _INI_DATA_DIR is not None:
    DATA_DIR = _INI_DATA_DIR
elif getattr(sys, "frozen", False):
    DATA_DIR = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "WeishiFTP"
else:
    DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "sftp.db"
HOST_KEY_PATH = DATA_DIR / "host_key"
SECRET_KEY_PATH = DATA_DIR / "secret.key"
LOG_PATH = DATA_DIR / "app.log"

# 模板与静态资源（打包后位于解包目录）
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
TEMPLATE_DIR = RESOURCE_DIR / "templates"
STATIC_DIR = RESOURCE_DIR / "static"


DEFAULT_SETTINGS = {
    # SFTP 服务
    "sftp_host": "0.0.0.0",
    "sftp_port": "2222",
    # FTP 服务（默认随服务启动；可在管理台停止，停止后不再自动启动）
    "ftp_enabled": "1",
    "ftp_host": "0.0.0.0",
    "ftp_port": "21",
    "ftp_plain_enabled": "0",      # 0=只允许显式 FTPS；1=同时允许明文 FTP
    "ftp_passive_start": "30000",
    "ftp_passive_end": "30009",
    "ftp_masquerade_address": "",   # NAT 场景填写外网/映射地址
    "ftp_max_conn": "200",
    "ftp_max_conn_per_ip": "10",
    # 安全策略
    "max_auth_tries": "3",        # 单连接认证尝试次数
    "ban_threshold": "5",         # 同 IP 连续失败多少次触发封禁
    "ban_minutes": "15",          # 首次封禁时长；后续按 1/4/96/672 倍递增
    "ban_escalate": "1",          # 递增封禁：15 分钟 → 1 小时 → 24 小时 → 7 天 → 永久
    "max_preauth_per_ip": "8",    # 单 IP 未认证并发连接上限
    "max_preauth_global": "64",   # 全局未认证并发连接上限
    "max_new_conn_per_min": "60", # 单 IP 每分钟新建连接上限
    "max_channels_per_conn": "4", # 单条 SSH 连接最多允许的 session 通道
    "max_server_threads": "128",  # TCP 处理线程硬上限
    "firewall_auto_block": "1",   # 触发封禁时同步写 Windows 防火墙 Block 规则
    "log_connect": "summary",     # FTP 连接记录：off / summary（每 IP 每小时汇总）/ all
    "geo_mode": "off",            # 来源地域：off / cn（仅允许中国大陆）
    "geo_log_policy": "summary",  # 地域拒绝记录：off / summary / all
    "auth_timeout_sec": "10",     # SSH 认证阶段超时（秒）
    "account_lock_threshold": "8",  # 同账号连续失败触发锁定
    "account_lock_minutes": "15",
    "account_lock_scope": "account_ip",  # account_ip：账号+来源 IP；account：全局账号
    "bulk_op_threshold": "50",        # 同一账号 10 分钟内删除/改名/覆盖达到此次数告警
    "bulk_op_window_sec": "600",      # 批量破坏性操作统计窗口（秒）
    "idle_timeout": "900",        # 空闲断连（秒），0 表示不限制
    "max_sessions_per_user": "3",  # 单账号并发连接上限，0 表示不限制
    "max_sessions_global": "0",    # 全站并发连接上限（SFTP+FTP 合计），0 表示不限制
    # 2.0.1：并发超额时先排队等空位再决定放行/拒绝，0 表示像以前一样立刻拒绝
    "admission_wait_seconds": "5",
    # 2.0.8：配额口径 loose（超额放行并告警）/ standard（默认，统计未完成时保守放行）/ strict（统计未完成即拒绝）
    "quota_mode": "standard",
    "upload_limit_mb": "10240",   # 单文件上传上限（MB），0 表示不限制
    "allow_password_auth": "1",
    "min_password_len": "8",
    # 管理界面
    "web_host": "127.0.0.1",
    "web_port": "8080",
    "web_https": "0",
    "web_allowed_ips": "127.0.0.1/32,::1/128,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12",
    "web_ban_threshold": "5",     # 管理台登录：同 IP 失败封禁阈值
    "web_ban_minutes": "10",      # 管理台登录：IP 封禁时长
    "web_account_lock_threshold": "5",
    "web_account_lock_minutes": "10",
    "log_retention_days": "90",
    # 安全告警
    "alert_webhook_url": "",
    "alert_webhook_secret": "",
    "alert_smtp_host": "",
    "alert_smtp_port": "587",
    "alert_smtp_user": "",
    "alert_smtp_password": "",
    "alert_smtp_to": "",
    "alert_smtp_tls": "starttls",
    "alert_min_interval": "300",
    # 2.0.6 告警分级与可观测性：低于该等级的告警不发（P1/P2/P3）；metrics_token 为空则 /metrics 开放
    "alert_min_severity": "P3",
    "metrics_token": "",
    # 2.0.11 可观测性二期：四个告警阈值（0 表示该项不告警，范围由 thresholds.ITEMS 夹取）
    "threshold_disk_free_mb": "2048",
    "threshold_audit_pending": "500",
    "threshold_auth_fail_5m": "50",
    "threshold_alert_queue": "50",
    # 2.0.11 值班轮值与静默策略
    "alert_p1_bypass_silence": "0",
    "alert_rota_enabled": "0",
    "alert_rota_members": "",
    "alert_rota_offset": "0",
    # 回收站 / 上传扫描 / 日志归档
    "recycle_enabled": "1",
    "recycle_retention_days": "30",
    "recycle_single_max_mb": "2048",
    # 2.0.16：账号组文件保留天数（0 表示不启用；组级 retention_days 可覆盖）
    "retention_default_days": "0",
    "version_backup": "1",
    "version_keep": "10",
    # 1.9.4：旧版本备份失败时的策略。0=告警后照旧覆盖，1=拒绝覆盖
    "version_strict": "0",
    # 1.9.16（审查意见 #38）：未完成上传记录保留天数 / 是否连残留文件一起清理
    "pending_keep_days": "7",
    "pending_auto_delete": "0",
    "resume_ttl_hours": "72",
    # 2.0.14 账号生命周期：到期前提醒天数 / 空置判定天数 / 是否自动停用空置账号
    "expire_warn_days": "7",
    "idle_days": "90",
    "lifecycle_auto_disable_idle": "0",
    "upload_scan": "0",
    "upload_scan_action": "quarantine",
    "log_archive_dir": "archive",
    # 2.1.10：日志与归档的「按大小」阈值（MB）与归档卷保留个数
    "log_max_mb": "256",
    "audit_max_mb": "128",
    "log_keep_volumes": "6",
    # 1.9.6：磁盘低空间保护（MB，0=不限制）与每日自动备份
    "min_free_mb": "2048",
    "auto_backup_enabled": "1",
    "auto_backup_hour": "3",
    "auto_backup_keep": "7",
    "auto_backup_dir": "backups",
    # 2.1.0：备份自动验真与时效（每次备份后真跑一次恢复演练；最新备份超过阈值小时数告警）
    "backup_verify_enabled": "1",
    "backup_verify_stale_hours": "36",
    # 2.1.25：单文件版本快照上限（MB，0 = 不限）。2.1.20 执行处已读这个键，
    # 默认值这版才补上，与执行处 get_int_setting 的兜底值保持一致。
    "snapshot_max_mb": "2048",
    # 2.1.21：异地留档提醒（周期天数，0=不提醒；最后登记日期由台账写入）
    "backup_offsite_days": "7",
    "backup_offsite_last": "",
    # 2.1.26：按周还原演练（最新 + 最旧各测一份；日期与结果由 drill 模块写入）
    "backup_drill_enabled": "1",
    "backup_drill_days": "7",
    "backup_drill_last": "",
    "backup_drill_last_ok": "",
    # 2.1.1：看门狗与只读降级（无人值守自愈）
    "watchdog_enabled": "1",
    "watchdog_stale_minutes": "3",
    # 2.1.2：完整性对账（每天一次自检 + 三方对账，异常发 P1/P2）
    "integrity_enabled": "1",
    "integrity_daily": "1",
    # 2.1.3：健康日报（每天固定时刻生成一份，保留 90 天）
    "daily_report_enabled": "1",
    "daily_report_hour": "7",
    # 2.0.3：审计与合规报表（周期 / 落盘目录 / 定时生成与投递）
    "report_dir": "reports",
    "report_schedule_enabled": "0",
    "report_schedule_period": "month",
    "report_schedule_day": "1",
    # 品牌与外观（可在管理台修改，刷新页面即生效；安装包/服务名需用 tools/build-brand.ps1 重新打包）
    "brand_product": APP_NAME,
    "brand_company": "唯识科技",
    "brand_tagline": "安全文件传输",
    "brand_kicker": "WEISHI SECURE TRANSFER",
}


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # 2.1.12：启动就把 secret.key 建好。首次运行没有它时，审计链与 TOTP 加密会各自
    # 临时生成并各告警一次；提前建好，告警就只在「文件真的被人删了」时出现。
    key_path = DATA_DIR / "secret.key"
    if not key_path.exists():
        try:
            from .security import load_or_create_secret
            load_or_create_secret(key_path)
        except Exception:  # noqa: BLE001 - 建不出来也不能拦住启动，后续写入时会再试
            pass







