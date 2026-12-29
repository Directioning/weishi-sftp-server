"""1.7.0 FTP/FTPS 专项测试：协议开关、加密要求、权限、配额、封禁与审计。

运行：python tests/test_ftp.py
"""
from __future__ import annotations

import ftplib
import io
import os
import shutil
import socket
import ssl
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
# 2.1.28：允许外部通过 SFTP_DATA_DIR 指定测试数据目录。
# 原来写死在 repo\tests\ftpenv，机器只剩 1.7 GB 时产品的「最小可用空间 2048MB」
# 保护会把上传拒掉，回归就永远红——那是环境问题，不该伪装成代码问题。
_env_dir = os.environ.get("SFTP_DATA_DIR") or ""
TEST_ROOT = (Path(_env_dir) / "ftpenv") if _env_dir else (BASE / "tests" / "ftpenv")
if TEST_ROOT.exists():
    shutil.rmtree(TEST_ROOT, ignore_errors=True)
os.environ["SFTP_DATA_DIR"] = str(TEST_ROOT / "data")
sys.path.insert(0, str(BASE))

import paramiko  # noqa: E402

from app import database as db  # noqa: E402
from app.runtime import Runtime  # noqa: E402
from app.security import PERM_FULL, PERM_READ, PERM_WRITE, hash_password  # noqa: E402

RESULTS: list[tuple[str, str, bool, str]] = []


def record(name: str, expected: str, actual: str, ok: bool = True, extra: bool | None = None) -> None:
    if extra is not None:
        ok = bool(ok) and bool(extra)
    RESULTS.append((name, expected, ok, actual))
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {actual}")
    if not ok:
        print(f"       期望：{expected}")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def send_file(client: ftplib.FTP_TLS, name: str, data: bytes) -> None:
    """上传文件。

    Python 3.8 在 Windows 上对已完成的 TLS 数据通道调用 SSLSocket.unwrap()
    会抛 FileNotFoundError（服务端已收到全部数据并回 226），这里吞掉该
    客户端侧收尾异常；调用方随后会重新建立连接以避免控制通道状态错位。
    """
    try:
        client.storbinary(f"STOR {name}", io.BytesIO(data))
    except OSError:
        time.sleep(0.2)


def ftps_client(port: int, user: str, password: str, timeout: int = 8) -> ftplib.FTP_TLS:
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    client = ftplib.FTP_TLS(context=ctx, timeout=timeout)
    client.encoding = "utf-8"
    client.connect("127.0.0.1", port)
    client.auth()          # 显式 AUTH TLS
    client.prot_p()        # 数据通道加密
    client.login(user, password)
    return client


def main() -> int:
    runtime = Runtime()
    ftp_port = free_port()
    sftp_port = free_port()
    db.set_settings({
        "ftp_enabled": "1", "ftp_host": "127.0.0.1", "ftp_port": str(ftp_port),
        "ftp_plain_enabled": "0", "ftp_passive_start": "30100", "ftp_passive_end": "30109",
        "ftp_max_conn": "100", "ftp_max_conn_per_ip": "20",
        "sftp_host": "127.0.0.1", "sftp_port": str(sftp_port),
        "max_auth_tries": "3", "ban_threshold": "5", "ban_minutes": "1",
        "account_lock_threshold": "8", "idle_timeout": "300",
        "upload_limit_mb": "10240", "upload_scan": "0",
    })
    runtime.sftp.refresh_config()
    runtime.ftp.refresh_config()

    root = TEST_ROOT / "ftp_root"
    root.mkdir(parents=True, exist_ok=True)
    (root / "hello.txt").write_text("hello ftps", encoding="utf-8")
    gid = db.create_group("FTP测试组", str(root), PERM_FULL, 0, "FTP 测试")
    gid_ro = db.create_group("FTP只读组", str(root), PERM_READ, 0, "FTP 只读测试")

    pwd = "Passw0rd123"
    db.create_user("u_both", hash_password(pwd), gid, "inherit", 0, 1, "", 0, "双协议账号",
                   allow_sftp=1, allow_ftp=1)
    db.create_user("u_sftponly", hash_password(pwd), gid, "inherit", 0, 1, "", 0, "仅 SFTP",
                   allow_sftp=1, allow_ftp=0)
    db.create_user("u_readonly", hash_password(pwd), gid_ro, "inherit", 0, 1, "", 0, "只读双协议",
                   allow_sftp=1, allow_ftp=1)

    print("=" * 70)
    print(f"唯识科技SFTP 1.7.0 · FTP/FTPS 专项测试  FTP端口={ftp_port} SFTP端口={sftp_port}")
    print("=" * 70)

    from app.config import DEFAULT_SETTINGS
    record("自动启动", "缺省设置里 FTP 随服务启动", "'1'", DEFAULT_SETTINGS.get("ftp_enabled", ""),
           DEFAULT_SETTINGS.get("ftp_enabled") == "1")
    services = runtime.start_services()
    started = {name for name, ok, _msg in services if ok}
    record("自动启动", "start_services 自动拉起 FTP", "SFTP+FTP", "+".join(sorted(started)),
           {"SFTP", "FTP"} <= started)
    ok_sftp = "SFTP" in started
    msg_sftp = "启动成功"
    ok_ftp = "FTP" in started
    msg_ftp = "FTP 启动成功"
    record("服务", "SFTP 启动", msg_sftp, ok_sftp)
    record("服务", "FTP 启动", msg_ftp, ok_ftp)
    if not (ok_sftp and ok_ftp):
        return 1

    client = None
    try:
        # -------------------------------------------------- 1 基本连通
        client = ftps_client(ftp_port, "u_both", pwd)
        record("连接", "双协议账号 FTPS 登录", "230 登录成功", True)
        record("连接", "控制通道已加密（TLS）", f"{type(getattr(client, 'sock', None)).__name__}",
               isinstance(getattr(client, "sock", None), ssl.SSLSocket))
        names = client.nlst()
        record("目录", "列表包含 hello.txt", "hello.txt", "hello.txt" in " ".join(names), True)

        # FileZilla 默认用 MLSD 列目录；1.7.0 早期缺少 authorizer.get_perms 会 500 断链
        try:
            mlsd = list(client.mlsd())
            mlsd_ok = any(name == "hello.txt" for name, _facts in mlsd)
            mlsd_msg = f"{len(mlsd)} 条"
        except Exception as exc:  # noqa: BLE001
            mlsd_ok, mlsd_msg = False, f"{type(exc).__name__}: {exc}"
        record("目录", "MLSD 列目录可用（FileZilla 兼容）", "包含 hello.txt", mlsd_msg, mlsd_ok)
        try:
            lines = []
            client.retrlines("LIST", lines.append)
            list_ok = any("hello.txt" in line for line in lines)
            list_msg = f"{len(lines)} 行"
        except Exception as exc:  # noqa: BLE001
            list_ok, list_msg = False, f"{type(exc).__name__}: {exc}"
        record("目录", "LIST 列目录可用", "包含 hello.txt", list_msg, list_ok)


        buf = io.BytesIO()
        client.retrbinary("RETR hello.txt", buf.write)
        record("下载", "下载内容一致", "hello ftps", buf.getvalue().decode() == "hello ftps",
               buf.getvalue() == b"hello ftps")

        payload = b"x" * 4096
        send_file(client, "upload.bin", payload)
        record("上传", "上传成功并落盘", "4096 字节",
               (root / "upload.bin").exists() and (root / "upload.bin").stat().st_size == 4096,
               (root / "upload.bin").exists())
        # Windows/Python 3.8 的 TLS unwrap 收尾异常会让控制通道错位，重连后继续
        client.close()
        client = ftps_client(ftp_port, "u_both", pwd)

        client.mkd("subdir")
        time.sleep(0.1)
        record("目录", "新建目录", "存在 subdir", (root / "subdir").is_dir(),
               (root / "subdir").is_dir())
        client.rename("subdir", "renamed")
        time.sleep(0.1)
        record("重命名", "目录重命名", "renamed 存在", (root / "renamed").is_dir(),
               (root / "renamed").is_dir())
        client.rmd("renamed")
        client.delete("upload.bin")
        record("删除", "删除文件", "文件不存在", not (root / "upload.bin").exists(),
               not (root / "upload.bin").exists())

        # -------------------------------------------------- 2 会话统计
        sessions = runtime.ftp.online_sessions()
        record("会话", "在线会话计入 FTP", ">=1 条且协议 FTP",
               len(sessions) >= 1 and all(s["protocol"] == "FTP" for s in sessions),
               len(sessions) >= 1)

        # -------------------------------------------------- 3 明文被拒
        plain = ftplib.FTP(timeout=8)
        plain.connect("127.0.0.1", ftp_port)
        try:
            plain.login("u_both", pwd)
            denied_plain = False
            plain_msg = "登录成功（不符合预期）"
        except ftplib.error_perm as exc:
            denied_plain = True
            plain_msg = str(exc)
        finally:
            plain.close()
        record("加密", "未启用 TLS 时拒绝明文登录", "534/530 拒绝", plain_msg, denied_plain)

        # -------------------------------------------------- 4 协议开关
        blocked = 0
        only_sftp_msg = ""
        try:
            ftps_client(ftp_port, "u_sftponly", pwd).quit()
        except ftplib.error_perm as exc:
            blocked = 1
            only_sftp_msg = str(exc)
        record("协议开关", "仅 SFTP 账号被 FTP 拒绝", "530 拒绝",
               only_sftp_msg if blocked else "登录成功（不符合预期）", bool(blocked))

        sftp_client = paramiko.SSHClient()
        sftp_client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            sftp_client.connect("127.0.0.1", port=sftp_port, username="u_readonly", password=pwd,
                                look_for_keys=False, allow_agent=False, timeout=8)
            sftp_ok = True
        except paramiko.AuthenticationException:
            sftp_ok = False
        finally:
            sftp_client.close()
        record("协议开关", "双协议账号可用 SFTP 登录", "认证通过", "通过" if sftp_ok else "失败", sftp_ok)

        # -------------------------------------------------- 5 只读权限
        ro = ftps_client(ftp_port, "u_readonly", pwd)
        ro_msg = ""
        del_msg = ""
        try:
            ro.storbinary("STOR readonly.txt", io.BytesIO(b"nope"))
            ro_err = 0
        except ftplib.error_perm as exc:
            ro_err = 1
            ro_msg = str(exc)
        record("权限", "只读账号上传被拒绝", "550 拒绝", ro_msg if ro_err else "写入成功（不符合预期）",
               bool(ro_err))
        try:
            ro.delete("hello.txt")
            ro_del = 0
        except ftplib.error_perm as exc:
            ro_del = 1
            del_msg = str(exc)
        record("权限", "只读账号删除被拒绝", "550 拒绝", del_msg if ro_del else "删除成功（不符合预期）",
               bool(ro_del))
        ro.quit()

        # -------------------------------------------------- 6 单文件上限
        runtime.ftp.upload_limit_bytes = 1024
        lim = ftps_client(ftp_port, "u_both", pwd)
        lim_msg = ""
        lim_err = 0
        try:
            send_file(lim, "big.bin", b"y" * 8192)
        except ftplib.error_perm as exc:
            lim_err = 1
            lim_msg = str(exc)
        except OSError as exc:
            lim_err = 1
            lim_msg = f"{type(exc).__name__}: {exc}"
        time.sleep(0.3)
        if lim_err == 0:
            # 部分客户端会在数据通道收尾时吞掉 552，改用控制通道确认
            try:
                lim.voidcmd("NOOP")
            except ftplib.error_perm as exc:
                lim_err = 1
                lim_msg = str(exc)
        lim.close()
        time.sleep(0.5)
        record("限制", "超过单文件上限被拒绝且不留残片", "552 且文件不存在",
               f"{lim_msg if lim_err else '上传成功'} / 存在={ (root / 'big.bin').exists() }",
               bool(lim_err) and not (root / "big.bin").exists())
        runtime.ftp.upload_limit_bytes = 10240 * 1024 * 1024

        # -------------------------------------------------- 7 失败计数与封禁
        for _ in range(5):
            bad = ftplib.FTP_TLS(context=ssl._create_unverified_context(), timeout=5)
            bad.encoding = "utf-8"
            bad.connect("127.0.0.1", ftp_port)
            bad.auth()
            try:
                bad.login("u_both", "wrong-password")
            except ftplib.error_perm:
                pass
            finally:
                bad.close()
        banned, remain = runtime.guard.is_banned("127.0.0.1")
        record("防护", "连续失败触发 IP 封禁", "banned=True", f"banned={banned} remain={remain}", banned)
        try:
            ftps_client(ftp_port, "u_both", pwd).quit()
            after_ban = 0
            ban_msg = "封禁后仍可登录"
        except (ftplib.error_perm, ftplib.error_temp, OSError) as exc:
            after_ban = 1
            ban_msg = f"{type(exc).__name__}: {exc}"
        record("防护", "封禁后拒绝登录", "530/421 拒绝", ban_msg, bool(after_ban))
        runtime.guard.reset_ip("127.0.0.1")

        # -------------------------------------------------- 8 审计
        logs, _ = db.list_logs(page=1, per_page=200)
        ftp_login = [row for row in logs if row.get("event") == "login"
                     and "FTPS" in (row.get("detail") or "")]
        ftp_download = [row for row in logs if row.get("event") == "download"
                        and "FTP 下载" in (row.get("detail") or "")]
        ftp_denied = [row for row in logs if row.get("event") == "login_denied"
                      and "未开启 FTP" in (row.get("detail") or "")]
        record("审计", "记录 FTPS 登录", "存在 detail 含 FTPS 的 login", f"{len(ftp_login)} 条",
               bool(ftp_login))
        record("审计", "记录 FTP 下载", "存在 download 记录", f"{len(ftp_download)} 条",
               bool(ftp_download))
        record("审计", "记录协议拒绝原因", "存在 未开启 FTP 的 login_denied", f"{len(ftp_denied)} 条",
               bool(ftp_denied))

        # -------------------------------------------------- 9 停机
        ok_stop, stop_msg = runtime.ftp.stop()
        record("生命周期", "FTP 停止", "已停止", stop_msg, ok_stop and not runtime.ftp.is_running())
        try:
            ftplib.FTP(timeout=3).connect("127.0.0.1", ftp_port)
            port_closed = False
        except OSError:
            port_closed = True
        record("生命周期", "停止后端口不再监听", "连接被拒绝", "closed" if port_closed else "仍可连接",
               port_closed)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        runtime.ftp.stop()

    passed = sum(1 for item in RESULTS if item[2])
    print("-" * 70)
    print(f"结果：{passed}/{len(RESULTS)} 通过")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
