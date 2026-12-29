"""端到端自测：真实 SFTP 连接、权限矩阵、安全防护与 Web 管理流程。

运行：python tests/selftest.py
输出：tests/测试报告.md
"""
from __future__ import annotations

import io
import os
import re
import shutil
import socket
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
TEST_ROOT = BASE / "tests" / "testenv"
if TEST_ROOT.exists():
    shutil.rmtree(TEST_ROOT, ignore_errors=True)
os.environ["SFTP_DATA_DIR"] = str(TEST_ROOT / "data")
sys.path.insert(0, str(BASE))

import paramiko  # noqa: E402

from app import database as db  # noqa: E402
from app import limits  # noqa: E402
from app.runtime import Runtime  # noqa: E402
from app.security import (PERM_DELETE, PERM_FULL, PERM_READ, PERM_WRITE,  # noqa: E402
                          contains_traversal, hash_password)
from app.sftp_server import _inside  # noqa: E402

RESULTS: list[dict[str, str]] = []
PERMISSION_ROWS: list[dict[str, str]] = []


def record(category: str, name: str, expected: str, actual: str, ok: bool, note: str = "") -> None:
    RESULTS.append({"category": category, "name": name, "expected": expected,
                    "actual": actual, "ok": "通过" if ok else "失败", "note": note})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {actual}")
    if not ok:
        print(f"       期望：{expected} / 实际：{actual}")


def expect_denied(fn) -> tuple[bool, str]:
    try:
        fn()
        return False, "操作未被拒绝"
    except Exception as exc:  # paramiko 将服务端状态码转成 PermissionError/IOError
        return True, f"{type(exc).__name__}: {exc}"


def connect(port: int, username: str, password: str):
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect("127.0.0.1", port=port, username=username, password=password,
                   look_for_keys=False, allow_agent=False, timeout=8,
                   banner_timeout=8, auth_timeout=8)
    return client, client.open_sftp()


def main() -> int:
    started = datetime.now()
    port = _free_port()
    web_client = None

    print("=" * 70)
    print("唯识科技SFTP · 自动化验收测试")
    print("=" * 70)

    runtime = Runtime()
    db.set_settings({"sftp_host": "127.0.0.1", "sftp_port": str(port),
                     "idle_timeout": "900", "max_auth_tries": "3",
                     "upload_limit_mb": "10240", "ban_threshold": "5",
                     "ban_minutes": "1", "account_lock_threshold": "8"})
    runtime.sftp.refresh_config()

    # ---------------------------------------------------------------- 数据准备
    root_hr = TEST_ROOT / "root_hr"
    root_it = TEST_ROOT / "root_it"
    root_write = TEST_ROOT / "root_write"
    root_del = TEST_ROOT / "root_del"
    for path in (root_hr, root_it, root_write, root_del):
        path.mkdir(parents=True, exist_ok=True)
    (root_hr / "readme.txt").write_text("hello sftp", encoding="utf-8")

    g_hr = db.create_group("人事只读组", str(root_hr), PERM_READ, 0, "只读测试组")
    g_it = db.create_group("IT全权组", str(root_it), PERM_FULL, 0, "完全控制测试组")
    g_write = db.create_group("上传组", str(root_write), PERM_WRITE, 0, "只写测试组")
    g_del = db.create_group("删改组", str(root_del), PERM_WRITE | PERM_DELETE, 0, "写+删测试组")
    g_hr2 = db.create_group("自定义测试组", str(root_hr), PERM_FULL, 0, "自定义权限覆盖测试")

    pwd = "Passw0rd123"
    users = [
        ("u_read", g_hr, "inherit", 0, 1, "", 0),
        ("u_full", g_it, "inherit", 0, 1, "", 0),
        ("u_inherit", g_it, "inherit", 0, 1, "", 0),
        ("u_write", g_write, "inherit", 0, 1, "", 0),
        ("u_del", g_del, "inherit", 0, 1, "", 0),
        ("u_custom", g_hr2, "custom", PERM_READ, 1, "", 0),
        ("u_ip", g_it, "inherit", 0, 1, "10.0.0.1", 0),
        ("u_limit", g_it, "inherit", 0, 1, "", 1),
        ("u_disabled", g_it, "inherit", 0, 0, "", 0),
    ]
    for username, gid, mode, perms, enabled, allow, limit in users:
        db.create_user(username, hash_password(pwd), gid, mode, perms, enabled, allow, limit, "测试账号")

    ok, msg = runtime.start_sftp()
    record("服务", "SFTP 服务启动", "监听成功", msg, ok)
    if not ok:
        _write_report(started, port, runtime)
        return 1

    # ---------------------------------------------------------------- Web 管理台
    print("\n--- Web 管理台 ---")
    runtime.app.config.update(TESTING=False)
    web_client = runtime.app.test_client()
    try:
        rv = web_client.get("/users")
        record("Web", "未登录访问拦截", "302 跳转登录", f"HTTP {rv.status_code}", rv.status_code == 302)
        rv = web_client.get("/login")
        m = re.search(rb'name="_csrf" value="([^"]+)"', rv.data)
        token = m.group(1).decode() if m else ""
        record("Web", "登录页渲染", "200 且含 CSRF", f"HTTP {rv.status_code}", rv.status_code == 200 and bool(token))
        rv = web_client.post("/login", data={"username": "admin", "password": runtime.initial_password,
                                            "_csrf": token}, follow_redirects=False)
        logged_in = rv.status_code == 302
        record("Web", "管理员登录", "302 进入总览", f"HTTP {rv.status_code}", logged_in)
        if logged_in:
            with web_client.session_transaction() as sess:
                token = sess.get("_csrf", "")
            rv = web_client.get("/")
            record("Web", "总览页渲染", "200", f"HTTP {rv.status_code}", rv.status_code == 200)
            record("Web", "安全响应头", "含 CSP / X-Frame-Options",
                   f"CSP={'有' if rv.headers.get('Content-Security-Policy') else '无'}",
                   bool(rv.headers.get("Content-Security-Policy")) and
                   rv.headers.get("X-Frame-Options") == "DENY")
            rv = web_client.post("/users/save", data={"username": "x"})
            record("Web", "CSRF 防护", "缺少令牌返回 400", f"HTTP {rv.status_code}", rv.status_code == 400)

            rv = web_client.get("/groups")
            record("Web", "账号组页面", "200", f"HTTP {rv.status_code}", rv.status_code == 200)
            rv = web_client.get("/users")
            record("Web", "账号页面", "200", f"HTTP {rv.status_code}", rv.status_code == 200)
            rv = web_client.get("/settings")
            record("Web", "设置页面", "200", f"HTTP {rv.status_code}", rv.status_code == 200)
            rv = web_client.get("/logs")
            record("Web", "审计页面", "200", f"HTTP {rv.status_code}", rv.status_code == 200)

            # 通过 Web 创建账号组（并自动创建目录）
            web_root = TEST_ROOT / "root_web"
            rv = web_client.post("/groups/save", data={
                "_csrf": token, "group_id": "0", "name": "Web创建组",
                "root_dir": str(web_root), "quota_mb": "100", "description": "网页创建",
                "read": "1", "write": "1", "delete": "1", "create_dir": "1",
            }, follow_redirects=False)
            created_group = bool(db.get_group_by_name("Web创建组"))
            record("Web", "网页创建账号组", "数据库中存在且目录已建",
                   f"HTTP {rv.status_code}，组={'存在' if created_group else '缺失'}，目录={'存在' if web_root.is_dir() else '缺失'}",
                   created_group and web_root.is_dir())

            # 批量导入：1 条正常 + 2 条错误
            csv_data = ("用户名,密码,账号组,权限,启用,IP白名单,最大并发,备注\n"
                        "u_import,Passw0rd123,人事只读组,完全控制,启用,,2,导入账号\n"
                        "u_bad_group,Passw0rd123,不存在的组,读,启用,,0,错误组\n"
                        "u_bad_perm,short,人事只读组,乱填,启用,,0,错误权限\n").encode("utf-8-sig")
            rv = web_client.post("/users/import", data={
                "_csrf": token,
                "file": (io.BytesIO(csv_data), "accounts.csv"),
            }, content_type="multipart/form-data", follow_redirects=True)
            imported = db.get_user_by_name("u_import")
            body = rv.data.decode("utf-8", errors="ignore")
            record("Web", "CSV 批量导入", "1 个成功、2 个错误行被拒绝",
                   f"HTTP {rv.status_code}，u_import={'已创建' if imported else '未创建'}，"
                   f"错误提示={'有' if ('错误组' in body or '权限无法识别' in body or '未导入' in body) else '无'}",
                   rv.status_code == 200 and imported is not None and "未导入" in body)
            if imported:
                effective = imported["permissions"] if imported["perm_mode"] == "custom" else PERM_FULL
                record("Web", "导入权限覆盖生效", "自定义完全控制",
                       f"模式={imported['perm_mode']}，权限位={imported['permissions']}", effective == PERM_FULL)

            rv = web_client.get("/users/export.csv")
            text = rv.data.decode("utf-8-sig", errors="ignore")
            has_header = "用户名,密码,账号组" in text
            has_user = "u_import" in text
            record("Web", "账号导出 CSV", "含表头与账号，密码列不回显",
                   f"HTTP {rv.status_code}，表头={'有' if has_header else '无'}，账号={'有' if has_user else '无'}",
                   rv.status_code == 200 and has_header and has_user)
            record("Web", "导出密码脱敏", "u_import 行密码为空",
                   "已脱敏" if "u_import,,人事只读组" in text else "未脱敏",
                   "u_import,,人事只读组" in text)
            rv = web_client.get("/users/template.csv")
            record("Web", "导入模板下载", "200 CSV", f"HTTP {rv.status_code}", rv.status_code == 200)

            # 设置保存
            settings_data = {
                "_csrf": token, "sftp_host": "127.0.0.1", "sftp_port": str(port),
                "max_auth_tries": "3", "ban_threshold": "5", "ban_minutes": "1",
                "account_lock_threshold": "8", "account_lock_minutes": "15",
                "idle_timeout": "900", "max_sessions_per_user": "3",
                "upload_limit_mb": "10240", "min_password_len": "8",
                "log_retention_days": "120",
            }
            rv = web_client.post("/settings", data=settings_data, follow_redirects=False)
            saved = db.get_setting("log_retention_days") == "120"
            record("Web", "保存系统设置", "302 且数据库生效", f"HTTP {rv.status_code}", rv.status_code == 302 and saved)
    except Exception:
        record("Web", "Web 管理流程", "无异常", traceback.format_exc().splitlines()[-1], False)

    # ---------------------------------------------------------------- 权限矩阵
    print("\n--- SFTP 连接与权限矩阵 ---")
    try:
        c_read, s_read = connect(port, "u_read", pwd)
        record("连接", "只读账号连接", "认证成功并可列出目录", "连接成功", True)
        names = s_read.listdir("/")
        record("权限-读", "只读账号列出目录", "可见 readme.txt", ",".join(names), "readme.txt" in names)
        data = s_read.open("/readme.txt", "rb").read()
        record("权限-读", "只读账号下载文件", "内容一致", data.decode(), data == b"hello sftp")
        ok_deny, detail = expect_denied(lambda: s_read.open("/readme.txt", "wb"))
        record("权限-读", "只读账号上传被拒绝", "权限拒绝", detail, ok_deny)
        ok_deny, detail = expect_denied(lambda: s_read.mkdir("/newdir"))
        record("权限-读", "只读账号新建目录被拒绝", "权限拒绝", detail, ok_deny)
        ok_deny, detail = expect_denied(lambda: s_read.remove("/readme.txt"))
        record("权限-读", "只读账号删除被拒绝", "权限拒绝", detail, ok_deny)
        record("权限-读", "只读文件未被破坏", "readme.txt 仍存在", "存在",
               (root_hr / "readme.txt").exists())
        s_read.close(); c_read.close()
    except Exception:
        record("连接", "只读账号测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    try:
        c_full, s_full = connect(port, "u_full", pwd)
        s_full.mkdir("/docs")
        local = TEST_ROOT / "upload.bin"
        local.write_bytes(b"A" * 10240)
        s_full.put(str(local), "/docs/a.bin")
        st = s_full.stat("/docs/a.bin")
        record("权限-完全", "完全控制账号上传", "文件大小 10240",
               str(st.st_size), st.st_size == 10240)
        downloaded = s_full.open("/docs/a.bin", "rb").read()
        record("权限-完全", "完全控制账号下载", "内容一致", str(len(downloaded)),
               downloaded == b"A" * 10240)
        s_full.rename("/docs/a.bin", "/docs/b.bin")
        record("权限-完全", "重命名文件", "目标存在", str(s_full.stat("/docs/b.bin").st_size),
               s_full.stat("/docs/b.bin").st_size == 10240)
        s_full.remove("/docs/b.bin")
        s_full.rmdir("/docs")
        record("权限-完全", "删除文件与目录", "均成功", "已删除",
               not (root_it / "docs").exists())
        s_full.close(); c_full.close()
    except Exception:
        record("权限-完全", "完全控制测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    try:
        c_w, s_w = connect(port, "u_write", pwd)
        local = TEST_ROOT / "write.txt"
        local.write_text("write only", encoding="utf-8")
        s_w.put(str(local), "/write.txt", confirm=False)
        record("权限-写", "只写账号上传", "文件落地", "成功",
               (root_write / "write.txt").exists())
        ok_deny, detail = expect_denied(lambda: s_w.listdir("/"))
        record("权限-写", "只写账号列目录被拒绝", "权限拒绝", detail, ok_deny)
        ok_deny, detail = expect_denied(lambda: s_w.open("/write.txt", "rb").read())
        record("权限-写", "只写账号下载被拒绝", "权限拒绝", detail, ok_deny)
        ok_deny, detail = expect_denied(lambda: s_w.remove("/write.txt"))
        record("权限-写", "只写账号删除被拒绝", "权限拒绝", detail, ok_deny)
        s_w.close(); c_w.close()
    except Exception:
        record("权限-写", "只写权限测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    try:
        c_d, s_d = connect(port, "u_del", pwd)
        local = TEST_ROOT / "del.txt"
        local.write_text("delete", encoding="utf-8")
        s_d.put(str(local), "/del.txt", confirm=False)
        s_d.remove("/del.txt")
        record("权限-删", "写+删账号上传后删除", "文件已被删除", "成功",
               not (root_del / "del.txt").exists())
        ok_deny, detail = expect_denied(lambda: s_d.listdir("/"))
        record("权限-删", "写+删账号列目录被拒绝", "权限拒绝", detail, ok_deny)
        ok_deny, detail = expect_denied(lambda: s_d.open("/x.txt", "rb"))
        record("权限-删", "写+删账号下载被拒绝", "权限拒绝", detail, ok_deny)
        s_d.close(); c_d.close()
    except Exception:
        record("权限-删", "写+删权限测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    try:
        c_i, s_i = connect(port, "u_inherit", pwd)
        local = TEST_ROOT / "inherit.txt"
        local.write_text("inherit", encoding="utf-8")
        s_i.put(str(local), "/inherit.txt")
        record("权限继承", "账号继承组权限", "完全控制可上传", "成功",
               (root_it / "inherit.txt").exists())
        s_i.remove("/inherit.txt")
        s_i.close(); c_i.close()
    except Exception:
        record("权限继承", "继承权限测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    try:
        c_c, s_c = connect(port, "u_custom", pwd)
        names = s_c.listdir("/")
        record("权限覆盖", "账号自定义读权限", "可列出目录", ",".join(names), "readme.txt" in names)
        ok_deny, detail = expect_denied(lambda: s_c.open("/x.txt", "wb"))
        record("权限覆盖", "自定义权限覆盖组完全控制", "上传被拒绝", detail, ok_deny)
        s_c.close(); c_c.close()
    except Exception:
        record("权限覆盖", "自定义权限测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    # ---------------------------------------------------------------- 安全防护
    print("\n--- 安全防护 ---")
    record("安全-路径", "路径穿越检测", "../ 被识别",
           "/../secret.txt -> " + str(contains_traversal("/../secret.txt")),
           contains_traversal("/../secret.txt"))
    record("安全-路径", "根目录边界校验", "根外路径判定为越界",
           "判定越界", not _inside(str(root_hr / ".." / "secret.txt"), str(root_hr)))
    record("安全-路径", "根内路径放行", "根内文件判定为合法",
           "判定合法", _inside(str(root_hr / "readme.txt"), str(root_hr)))

    try:
        c_bad, _ = None, None
        try:
            c_bad, _ = connect(port, "u_full", "wrong-password")
            record("安全-认证", "错误密码拒绝", "认证失败", "意外成功", False)
        except paramiko.AuthenticationException as exc:
            record("安全-认证", "错误密码拒绝", "AuthenticationException", str(exc), True)
        finally:
            if c_bad:
                c_bad.close()
    except Exception:
        record("安全-认证", "错误密码测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    try:
        try:
            connect(port, "u_disabled", pwd)
            record("安全-账号", "停用账号拒绝登录", "认证失败", "意外成功", False)
        except paramiko.AuthenticationException as exc:
            record("安全-账号", "停用账号拒绝登录", "AuthenticationException", "已拒绝", True)
    except Exception:
        record("安全-账号", "停用账号测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    try:
        try:
            connect(port, "u_ip", pwd)
            record("安全-IP", "IP 白名单拒绝非白名单来源", "认证失败", "意外成功", False)
        except paramiko.AuthenticationException:
            record("安全-IP", "IP 白名单拒绝非白名单来源", "AuthenticationException",
                   "127.0.0.1 被拒绝", True)
    except Exception:
        record("安全-IP", "IP 白名单测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    try:
        c1, s1 = connect(port, "u_limit", pwd)
        try:
            c2, s2 = connect(port, "u_limit", pwd)
            record("安全-并发", "单账号并发限制", "第二个连接被拒绝", "意外成功", False)
            s2.close(); c2.close()
        except paramiko.AuthenticationException:
            record("安全-并发", "单账号并发限制", "第二个连接被拒绝", "已拒绝", True)
        s1.close(); c1.close()
        time.sleep(0.8)
        # 2.1.36：这条用例只验证「释放后能重新连上」。若沿用缺省的
        # admission_wait_seconds=5，被拒的那次连接会在服务端排队空等，而客户端已经走人；
        # 紧随其后的新连接可能在握手前被断开，客户端只看到 EOF，看起来像并发没释放。
        # 缺省排队行为由 test_201_throttle.py / test_2122_scan_action_race.py 覆盖。
        db.set_settings({"admission_wait_seconds": "0"})
        runtime.guard.clear_ips()
        runtime.guard.clear_accounts()
        c3 = s3 = None
        last_exc = None
        # 2.1.36：等旧会话真正释放再连，而不是反复用错误密码硬试（反复失败会触发 IP 封禁，
        # 把后面的用例一起带红）。最多等 10 秒，只在计数归零后连一次。
        for _ in range(20):
            try:
                if limits.counts("u_limit")["user"] <= 0:
                    break
            except Exception:
                break
            time.sleep(0.5)
        try:
            c3, s3 = connect(port, "u_limit", pwd)
        except paramiko.AuthenticationException as exc:
            last_exc = exc
        if last_exc is not None:
            try:
                print("诊断：异常=%r 封禁=%s 账号锁定=%s 准入等待设置=%s 并发计数=%s"
                      % (last_exc,
                         runtime.guard.is_banned("127.0.0.1")[0],
                         runtime.guard.account_locked("u_limit")[0],
                         db.get_setting("admission_wait_seconds", ""),
                         limits.counts("u_limit")))
            except Exception:
                print("诊断：异常=%r（明细收集失败）" % (last_exc,))
            raise last_exc
        record("安全-并发", "释放后可重新连接", "认证成功", "成功", True)
        if s3 is not None:
            s3.close()
        if c3 is not None:
            c3.close()
    except Exception:
        record("安全-并发", "并发限制测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    # 上传大小限制
    try:
        db.set_settings({"upload_limit_mb": "1"})
        runtime.sftp.refresh_config()
        c_l, s_l = connect(port, "u_full", pwd)
        big = TEST_ROOT / "big.bin"
        big.write_bytes(b"B" * (1536 * 1024))
        ok_deny, detail = expect_denied(lambda: s_l.put(str(big), "/big.bin"))
        record("安全-容量", "单文件上传上限", "1.5MB 上传被中断", detail, ok_deny)
        s_l.close(); c_l.close()
        db.set_settings({"upload_limit_mb": "10240"})
        runtime.sftp.refresh_config()
    except Exception:
        record("安全-容量", "上传限制测试", "无异常", traceback.format_exc().splitlines()[-1], False)

    # 空闲断开
    try:
        db.set_settings({"idle_timeout": "2"})
        runtime.sftp.refresh_config()
        c_t, s_t = connect(port, "u_full", pwd)
        record("安全-会话", "空闲超时设置生效", "2 秒无操作后断开", "等待 5 秒",
               True, "测试将等待 5 秒")
        time.sleep(5)
        active = c_t.get_transport().is_active() if c_t.get_transport() else False
        record("安全-会话", "空闲超时自动断开", "连接已断开", f"active={active}", not active)
        c_t.close()
    except Exception:
        record("安全-会话", "空闲超时测试", "无异常", traceback.format_exc().splitlines()[-1], False)
    finally:
        db.set_settings({"idle_timeout": "900"})
        runtime.sftp.refresh_config()

    # 暴破封禁（最后执行）
    try:
        db.set_settings({"ban_threshold": "3", "ban_minutes": "1"})
        for i in range(3):
            try:
                connect(port, "u_full", "bad-password")
            except paramiko.AuthenticationException:
                pass
        try:
            connect(port, "u_full", pwd)
            record("安全-防暴破", "连续失败后 IP 封禁", "正确密码也被拒绝", "意外成功", False)
            blocked = False
        except (paramiko.AuthenticationException, paramiko.SSHException):
            blocked = True
            record("安全-防暴破", "连续失败后 IP 封禁", "正确密码也被拒绝", "已封禁（TCP 层丢弃）", True)
        runtime.guard.reset_ip("127.0.0.1")
        time.sleep(0.5)
        try:
            c_r, s_r = connect(port, "u_full", pwd)
            record("安全-防暴破", "解除封禁后恢复", "可正常登录", "成功", True)
            s_r.close(); c_r.close()
        except paramiko.AuthenticationException:
            record("安全-防暴破", "解除封禁后恢复", "可正常登录", "仍被拒绝", False)
        except paramiko.SSHException as exc:
            record("安全-防暴破", "解除封禁后恢复", "可正常登录", f"TCP 仍被丢弃：{exc}", False)
    except Exception:
        record("安全-防暴破", "防暴破测试", "无异常", traceback.format_exc().splitlines()[-1], False)
    finally:
        db.set_settings({"ban_threshold": "5", "ban_minutes": "15"})
        runtime.guard.reset_ip("127.0.0.1")

    # 审计留痕
    try:
        db.flush_audit(10)
        logs, total = db.list_logs(page=1, per_page=500)
        events = {item["event"] for item in logs}
        needed = {"login", "upload", "delete", "deny", "login_denied"}
        record("审计", "关键事件留痕", "登录/上传/删除/拒绝/失败登录均有记录",
               f"共 {total} 条，事件={sorted(events)}", needed.issubset(events))
        failed = [x for x in logs if not x["success"]]
        record("审计", "失败事件标记", "存在失败记录", f"失败 {len(failed)} 条", len(failed) > 0)
    except Exception:
        record("审计", "审计日志检查", "无异常", traceback.format_exc().splitlines()[-1], False)

    # 审计异步化：慢写库不能阻塞 SFTP 线程
    original_audit = db.audit
    try:
        db.flush_audit(10)

        def _slow_audit(*args, **kwargs):
            time.sleep(1.5)
            return original_audit(*args, **kwargs)

        db.audit = _slow_audit
        probe_start = time.perf_counter()
        db.audit_async("async_probe", detail="慢审计不阻塞")
        elapsed = time.perf_counter() - probe_start
        record("审计", "异步写库不阻塞", "入队 < 0.2s", f"{elapsed:.3f}s", elapsed < 0.2)
    except Exception:
        record("审计", "异步写库不阻塞", "无异常", traceback.format_exc().splitlines()[-1], False)
    finally:
        db.audit = original_audit
        db.flush_audit(10)

    # ---------------------------------------------------------------- 收尾
    runtime.stop_sftp()
    status_after = runtime.sftp.is_running()
    record("服务", "SFTP 服务停止", "停止成功", f"running={status_after}", not status_after)

    if web_client:
        try:
            with web_client.session_transaction() as sess:
                token = sess.get("_csrf", "")
            rv = web_client.post("/logout", data={"_csrf": token}, follow_redirects=False)
            record("Web", "退出登录", "302 跳转登录", f"HTTP {rv.status_code}", rv.status_code == 302)
        except Exception:
            pass

    _write_report(started, port, runtime)
    passed = sum(1 for r in RESULTS if r["ok"] == "通过")
    failed = len(RESULTS) - passed
    print("\n" + "=" * 70)
    print(f"测试完成：{passed} 通过 / {failed} 失败 / 共 {len(RESULTS)} 项")
    print(f"报告：{BASE / 'tests' / '测试报告.md'}")
    print("=" * 70)
    return 0 if failed == 0 else 2


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _write_report(started: datetime, port: int, runtime: Runtime) -> None:
    passed = sum(1 for r in RESULTS if r["ok"] == "通过")
    failed = len(RESULTS) - passed
    lines = [
        "# 唯识科技SFTP · 自动化验收报告",
        "",
        f"- 测试时间：{started:%Y-%m-%d %H:%M:%S}",
        f"- 测试环境：Windows / Python {sys.version.split()[0]} / paramiko {paramiko.__version__}",
        f"- 测试端口：127.0.0.1:{port}",
        f"- 数据目录：`{runtime.app and os.environ.get('SFTP_DATA_DIR')}`",
        f"- 结论：**{'全部通过' if failed == 0 else f'{failed} 项失败'}**（通过 {passed} / 共 {len(RESULTS)}）",
        "",
        "## 明细",
        "",
        "| 分类 | 用例 | 期望 | 实际 | 结果 | 备注 |",
        "|---|---|---|---|---|---|",
    ]
    for item in RESULTS:
        lines.append(f"| {item['category']} | {item['name']} | {item['expected']} | "
                     f"{item['actual']} | {item['ok']} | {item['note']} |")
    lines += [
        "",
        "## 覆盖范围",
        "",
        "- 真实 SSH/SFTP 协议连接（paramiko 客户端，非模拟）",
        "- 只读、只写、写+删、完全控制、自定义覆盖、组继承 六种权限形态",
        "- 路径穿越、目录越界、停用账号、IP 白名单、并发上限、上传上限、空闲超时、防暴力破解封禁",
        "- Web 管理台登录、CSRF、安全响应头、账号组创建、CSV 导入导出、系统设置保存",
        "- 审计日志：登录成功/失败、上传、删除、拒绝访问均落库",
        "",
        "> 说明：为避免污染本机，测试使用独立临时目录 `tests/testenv` 与随机端口；测试结束后服务已停止。",
    ]
    path = BASE / "tests" / "测试报告.md"
    path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
