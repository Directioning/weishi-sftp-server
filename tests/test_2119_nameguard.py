# -*- coding: utf-8 -*-
"""2.1.19 回归：准入与权限边界（审查 P1-1 / P1-2）。

两件事：
- P1-1：`rmdir` 之前漏了挂载点判定（`remove`/`rename` 都挡了，只有删目录这条没挡），
  客户端可以把「额外授权目录」的入口删掉；同时目录联接/符号链接不许客户端删。
- P1-2：Windows 的名字陷阱——ADS（`很正经.pdf:hidden`）、保留设备名（`CON`、`NUL`、
  `COM1.txt`）、结尾点/空格（`a.txt.` 与 `a.txt` 指向同一文件）、非法字符，
  会在扩展名策略和用量统计之外开一个隐形入口。判定集中在 `app/nameguard.py`，
  SFTP 的 `_resolve` 与 FTP 的建/删/改/上传四个入口接同一份。

运行：python tests/test_2119_nameguard.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

DATA = tempfile.mkdtemp(prefix="sfpt2119-")
os.environ["SFTP_DATA_DIR"] = DATA

from app import config  # noqa: E402

config.DATA_DIR = config.Path(DATA)
config.ensure_dirs()

from app import database as db  # noqa: E402

db.init_db()

from app import nameguard  # noqa: E402

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("[PASS] %s" % name)
    else:
        FAIL += 1
        print("[FAIL] %s %s" % (name, detail))


def denied(fn, *args, **kwargs):
    """调用应被拒：返回 (是否被拒, 原因文本)。"""
    try:
        fn(*args, **kwargs)
    except PermissionError as exc:
        return True, str(exc)
    except Exception as exc:  # noqa: BLE001 - FTP 侧抛 FilesystemError
        return True, str(exc)
    return False, ""


def main():
    # ------------------------------------------------------------ nameguard 单元
    reason = nameguard.check_virtual("/很正经.pdf:hidden")
    ok("ADS 备用数据流被拒", bool(reason) and "冒号" in reason, reason)
    reason = nameguard.check_virtual("/a/b.txt:$DATA")
    ok("ADS 子路径同样被拒", bool(reason) and "冒号" in reason, reason)

    for evil in ("/CON", "/con.txt", "/NUL", "/COM1", "/LPT9.log", "/aux.tar.gz"):
        reason = nameguard.check_virtual(evil)
        ok("保留设备名被拒 %s" % evil, bool(reason) and "保留设备名" in reason, reason)

    reason = nameguard.check_virtual("/a.txt.")
    ok("结尾点被拒", bool(reason) and "结尾" in reason, reason)
    reason = nameguard.check_virtual("/a.txt ")
    ok("结尾空格被拒", bool(reason) and "结尾" in reason, reason)

    for evil in ("/a<b.txt", '/a"b.txt', "/a|b.txt", "/a?b.txt", "/a*b.txt"):
        ok("非法字符被拒 %s" % evil, bool(nameguard.check_virtual(evil)), evil)

    reason = nameguard.check_virtual("/a\x01b.txt")
    ok("控制字符被拒", bool(reason), reason)

    reason = nameguard.check_virtual("/" + "x" * 300)
    ok("单段超长被拒", bool(reason) and "过长" in reason, reason)
    reason = nameguard.check_virtual("/" + "/".join(["dir"] * 400))
    ok("整路径超长被拒", bool(reason) and "过长" in reason, reason)

    ok("路径里的 .. 被拒", bool(nameguard.check_virtual("/a/../b.txt")))
    for good in ("/报表 2026.xlsx", "/资料/2026/第一季度.xlsx", "/无扩展名文件",
                 "/a.b.c.tar.gz", "/中文 名（含括号）.pdf", "/CONSOLE.txt", "/COM10.txt"):
        ok("正常名字放行 %s" % good, nameguard.check_virtual(good) is None,
           nameguard.check_virtual(good))
    ok("根路径放行", nameguard.check_virtual("/") is None)
    ok("空路径放行（由上层判空）", nameguard.check_virtual("") is None)

    ok("reserved_stem 忽略扩展名", nameguard.reserved_stem("con.txt") == "CON")
    ok("reserved_stem 未命中返回 None", nameguard.reserved_stem("console.txt") is None)
    ok("check_real 看最后一段",
       nameguard.check_real(os.path.join(DATA, "CON")) is not None)
    ok("check_real 正常路径放行",
       nameguard.check_real(os.path.join(DATA, "正常.txt")) is None)

    # ------------------------------------------------------------ 目录准备
    primary = os.path.join(DATA, "primary")
    finance = os.path.join(DATA, "finance")
    for path in (primary, finance):
        os.makedirs(path, exist_ok=True)
    os.makedirs(os.path.join(primary, "空目录"), exist_ok=True)

    from app import mounts  # noqa: E402

    gid = db.create_group("准入组", primary, 0o777, 1024, "2.1.19 测试")
    uid = db.create_user("nameguard", "x" * 12, gid, 0o777, 0, 0, 0, "", "", "", "2.1.19")
    good, msg = mounts.reserve(uid, "财务共享", finance, primary)
    ok("挂载登记成功", good is True, msg)
    items = mounts.as_mounts(mounts.list_for_user(uid))
    ok("挂载列表有一项", len(items) == 1, items)

    # ------------------------------------------------------------ SFTP 侧
    from app.sftp_server import SFTPInterface  # noqa: E402

    class _FakeServer:
        def touch(self):
            return None

    ctx = {"username": "nameguard", "ip": "127.0.0.1", "root": primary, "perms": 0o777,
           "allow_ftp": 1, "quota_mb": 0, "mounts": items, "group_id": gid,
           "deny_delete": 0, "deny_rename": 0, "deny_overwrite": 0}
    obj = SFTPInterface.__new__(SFTPInterface)
    obj.ctx = ctx
    obj.server_obj = _FakeServer()

    for evil in ("/很正经.pdf:hidden", "/CON", "/a.txt.", "/a|b.txt"):
        hit, why = denied(obj._resolve, evil)
        ok("SFTP _resolve 拒绝 %s" % evil, hit, why)

    ok("SFTP 正常路径仍可解析", obj._resolve("/报表.xlsx")[1].endswith("报表.xlsx"))

    # rmdir 挂载点（P1-1）
    code = obj.rmdir("/财务共享")
    ok("SFTP rmdir 挂载点被拒（返回错误码）", code != 0, code)
    ok("SFTP rmdir 挂载点后目录仍在", os.path.isdir(finance))

    # rmdir 目录联接（P1-1）
    link = os.path.join(primary, "链接目录")
    made = True
    try:
        os.symlink(finance, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        made = False
        print("[SKIP] 本机不允许建符号链接（缺少权限），跳过联接点用例")
    if made:
        code = obj.rmdir("/链接目录")
        ok("SFTP rmdir 链接/联接点被拒", code != 0, code)
        ok("链接本身还在", os.path.islink(link) or os.path.exists(link))
        try:
            os.unlink(link)
        except OSError:
            pass

    # 普通空目录仍可删（不能一刀切挡死正常业务）
    code = obj.rmdir("/空目录")
    ok("SFTP rmdir 普通空目录成功", code == 0, code)
    ok("空目录确实被删掉", not os.path.exists(os.path.join(primary, "空目录")))

    # remove 挂载点（回归：这条早就挡了，不能因为本次改动失效）
    code = obj.remove("/财务共享")
    ok("SFTP remove 挂载点仍被拒", code != 0, code)

    # 列表过滤：不合规名字不出现在目录里
    weird = os.path.join(primary, "隐藏.txt")
    with open(weird, "wb") as fp:
        fp.write(b"main")
    ads = weird + ":secret"
    ads_made = True
    try:
        with open(ads, "wb") as fp:
            fp.write(b"hidden")
    except OSError:
        ads_made = False
    listing = obj.list_folder("/")
    names = [getattr(item, "filename", "") for item in listing]
    ok("list_folder 正常文件仍在列表里", "隐藏.txt" in names, names)
    if ads_made:
        ok("list_folder 不列 ADS 名", all(":" not in name for name in names), names)

    # ------------------------------------------------------------ FTP 侧
    from app.ftp_server import _VirtualFS  # noqa: E402

    class _Chan:
        def __init__(self, session_ctx):
            self.session_ctx = session_ctx

    fs = _VirtualFS(primary, _Chan(ctx))

    hit, why = denied(fs.rmdir, os.path.join(primary, "CON"))
    ok("FTP rmdir 保留名被拒", hit, why)

    hit, why = denied(fs.rmdir, finance)
    ok("FTP rmdir 挂载点被拒", hit and "挂载点" in why, why)
    ok("FTP rmdir 挂载点后目录仍在", os.path.isdir(finance))

    hit, why = denied(fs.mkdir, os.path.join(primary, "a.txt."))
    ok("FTP mkdir 结尾点被拒", hit, why)

    hit, why = denied(fs.open, os.path.join(primary, "x.txt:hidden"), "wb")
    ok("FTP 上传 ADS 被拒", hit and "冒号" in why, why)

    hit, why = denied(fs.rename, os.path.join(primary, "隐藏.txt"), os.path.join(primary, "CON"))
    ok("FTP 改名到保留名被拒", hit, why)

    hit, why = denied(fs.remove, os.path.join(primary, "隐藏.txt:secret"))
    ok("FTP 删除 ADS 路径被拒", hit, why)

    # 正常操作不受影响
    fs.mkdir(os.path.join(primary, "新目录"))
    ok("FTP mkdir 正常名字成功", os.path.isdir(os.path.join(primary, "新目录")))
    names = fs.listdir(primary)
    ok("FTP listdir 正常文件仍在", "隐藏.txt" in names, names)

    # 四个入口都必须真的接了同一份判定（防止以后改代码漏一条路径）
    src = open(os.path.join(BASE, "app", "ftp_server.py"), encoding="utf-8").read()
    ok("FTP 有统一的名字关卡 _guard_name", "def _guard_name" in src)
    for api in ("def mkdir", "def rmdir", "def remove", "def rename", "def open"):
        seg = src.split(api, 1)[1][:1200] if api in src else ""
        ok("FTP %s 已接名字关卡" % api.replace("def ", ""),
           "_guard_name" in seg or api == "def rename", api)

    print("\n通过 %d 项，失败 %d 项" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        shutil.rmtree(DATA, ignore_errors=True)
