# -*- coding: utf-8 -*-
"""1.9.19 SFTP 引擎拆分 + 共用文件管理服务测试（审查意见 #59 / #60）。

覆盖点：
1. app/sftp 包的模块划分与行数上限，app/sftp_server.py 退化为兼容入口；
2. 兼容导出：老代码 `from app.sftp_server import X` 仍然可用，且类来自包内模块；
3. app/fileservice.FileService 的对外能力齐全（权限、归属、配额、写前关卡、覆盖快照、
   删除进回收站、批量告警计数、用量失效）；
4. 共用服务的实际行为：target_root 取最长匹配、mount_point 识别挂载根、
   require 抛 Denied、quota_exceeded 边界、pre_write 受磁盘保护拦截、
   before_overwrite 的 skip / resume 分支、delete_file 的回收站与回退；
5. 两套协议不再各自实现同一套判定（源码里只有 fileservice 出现 check_write /
   check_in_ctx / check_quota）；
6. SFTP 与 FTP 的 target_root 对同一路径给出同一结论。
"""
import io
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.fileservice as fileservice  # noqa: E402
import app.ftp_server as ftp_server  # noqa: E402
import app.sftp as sftp_pkg  # noqa: E402
import app.sftp_server as sftp_compat  # noqa: E402
from app import diskguard, pending, protection  # noqa: E402
from app.fileservice import Denied, FileService  # noqa: E402
from app.security import PERM_DELETE, PERM_READ, PERM_WRITE  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FAILS = []
TOTAL = [0]


def check(name, cond, detail=""):
    TOTAL[0] += 1
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def pkg_files():
    return sorted(Path(list(sftp_pkg.__path__)[0]).glob("*.py"))


def pkg_source():
    return "\n".join(p.read_text(encoding="utf-8") for p in pkg_files())


def case_structure():
    print("\n[1] app/sftp 包与兼容入口（#59）")
    names = {p.name for p in pkg_files()}
    for expected in ("__init__.py", "common.py", "session.py", "handle.py", "interface.py",
                     "auth.py", "transport.py", "app.py"):
        check("包内有 %s" % expected, expected in names, sorted(names))
    sizes = {p.name: len(p.read_text(encoding="utf-8").split("\n")) for p in pkg_files()}
    biggest = max(sizes.values())
    check("单个模块不超过 450 行", biggest <= 450, sizes)
    check("包内总行数接近原单文件", sum(sizes.values()) >= 1000, sum(sizes.values()))

    shim_lines = len(Path(sftp_compat.__file__).read_text(encoding="utf-8").split("\n"))
    check("app/sftp_server.py 退化为兼容入口（≤80 行）", shim_lines <= 80, shim_lines)
    check("兼容入口不再包含认证实现", "verify_password(" not in
          Path(sftp_compat.__file__).read_text(encoding="utf-8"))

    for name in ("SFTPServerApp", "SFTPInterface", "SFTPHandle", "SSHServer", "_Session",
                 "_audit", "_inside", "SFTP_FLAG_READ", "SFTP_FLAG_WRITE"):
        check("兼容导出 %s" % name, hasattr(sftp_compat, name))
    check("SFTPServerApp 来自 app.sftp.app",
          sftp_compat.SFTPServerApp.__module__ == "app.sftp.app",
          sftp_compat.SFTPServerApp.__module__)
    check("SFTPInterface 来自 app.sftp.interface",
          sftp_compat.SFTPInterface.__module__ == "app.sftp.interface",
          sftp_compat.SFTPInterface.__module__)
    check("SSHServer 来自 app.sftp.auth",
          sftp_compat.SSHServer.__module__ == "app.sftp.auth",
          sftp_compat.SSHServer.__module__)
    check("未知属性走包内兜底（_TCPHandler）", hasattr(sftp_compat, "_TCPHandler"))


def case_service_api():
    print("\n[2] 共用服务能力清单（#60）")
    for name in ("perms", "root", "mounts", "quota_mb", "allows", "require", "target_root",
                 "mount_point", "quota_exceeded", "pre_write", "before_overwrite",
                 "delete_file", "scan_upload", "invalidate_usage", "note_destructive"):
        check("FileService.%s" % name, hasattr(FileService, name) or hasattr(
            FileService({}), name))
    check("Denied 带 message / need", issubclass(Denied, Exception)
          and Denied("x", "写").need == "写")


def case_permissions():
    print("\n[3] 权限判定")
    svc = FileService({"perms": PERM_READ})
    check("有读权限", svc.allows(PERM_READ))
    check("无写权限", not svc.allows(PERM_WRITE))
    try:
        svc.require(PERM_WRITE, "/a.txt", "写")
        check("无权限时 require 抛 Denied", False)
    except Denied as exc:
        check("无权限时 require 抛 Denied", "写" in str(exc), str(exc))
    FileService({"perms": PERM_READ | PERM_WRITE}).require(PERM_WRITE, "/a.txt", "写")
    check("有权限时 require 放行", True)


def case_mounts():
    print("\n[4] 归属判断（主目录 / 挂载 / 挂载点）")
    with tempfile.TemporaryDirectory() as tmp:
        primary = os.path.join(tmp, "primary")
        extra = os.path.join(tmp, "extra")
        os.makedirs(os.path.join(primary, "sub"), exist_ok=True)
        os.makedirs(os.path.join(extra, "deep"), exist_ok=True)
        ctx = {"root": primary, "perms": PERM_READ | PERM_WRITE | PERM_DELETE,
               "mounts": [{"name": "extra", "path": extra, "available": True}]}
        svc = FileService(ctx)
        check("主目录内文件归属主目录",
              svc.target_root(os.path.join(primary, "sub", "a.txt")) == primary)
        check("挂载目录内文件归属挂载目录",
              svc.target_root(os.path.join(extra, "deep", "a.txt")) == extra)
        check("挂载根被识别为挂载点", (svc.mount_point(extra) or {}).get("name") == "extra")
        check("普通目录不是挂载点", svc.mount_point(os.path.join(primary, "sub")) is None)
        check("目录以外一律回落主目录", svc.target_root(os.path.join(tmp, "other")) == primary)

        # 两侧协议对同一路径结论一致（都是委托同一个服务）
        sftp_iface = sftp_compat.SFTPInterface.__new__(sftp_compat.SFTPInterface)
        sftp_iface.ctx = dict(ctx)
        sftp_iface.server_obj = None
        ftp_fs = ftp_server._VirtualFS.__new__(ftp_server._VirtualFS)
        ftp_fs.ctx = dict(ctx)
        ftp_fs.root = primary
        target = os.path.join(extra, "deep", "a.txt")
        check("SFTP 与 FTP 归属判断一致",
              sftp_iface._target_root(target) == ftp_fs._target_root(target) == extra,
              "%s / %s" % (sftp_iface._target_root(target), ftp_fs._target_root(target)))


def case_quota():
    print("\n[5] 配额与磁盘")
    check("未设配额时不算超", FileService({"root": tempfile.gettempdir(),
                                            "quota_mb": 0}).quota_exceeded() is False)
    with tempfile.TemporaryDirectory() as tmp:
        svc = FileService({"root": tmp, "quota_mb": 1})
        check("空目录未超 1MB 配额", svc.quota_exceeded() is False)
        with io.open(os.path.join(tmp, "big.bin"), "wb") as fh:
            fh.write(b"x" * (3 * 1024 * 1024))
        from app import storage
        storage.reset_for_tests()
        check("写入 3MB 后超过 1MB 配额", svc.quota_exceeded() is True)

    # 磁盘保护：直接让 diskguard 报告「空间不足」，不触碰数据库设置
    original_check = diskguard.check_write
    diskguard.check_write = lambda root, *a, **k: (False, "磁盘剩余空间不足")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            svc = FileService({"root": tmp, "perms": PERM_READ | PERM_WRITE})
            try:
                svc.pre_write(os.path.join(tmp, "x.txt"), "/x.txt")
                check("磁盘不足时 pre_write 抛 Denied", False)
            except Denied as exc:
                check("磁盘不足时 pre_write 抛 Denied", "磁盘" in str(exc) or "空间" in str(exc),
                      str(exc))
    finally:
        diskguard.check_write = original_check
        diskguard.reset_for_tests()


def case_overwrite_and_delete():
    print("\n[6] 覆盖前快照 / 删除进回收站")
    with tempfile.TemporaryDirectory() as tmp:
        ctx = {"root": tmp, "username": "u1", "ip": "1.2.3.4", "group_id": 0,
               "perms": PERM_READ | PERM_WRITE | PERM_DELETE}
        svc = FileService(ctx)
        # 版本快照本体在 test_199_versions / test_backup_protection 覆盖；这里只验证服务是否调用它
        calls = []
        original_snap = protection.version_snapshot
        protection.version_snapshot = lambda real, vpath, c, **k: calls.append((real, vpath, c))
        missing = os.path.join(tmp, "none.bin")
        check("不存在的文件 skip 快照", svc.before_overwrite(missing, "/none.bin") == "skip")

        half = os.path.join(tmp, "half.bin")
        with io.open(half, "wb") as fh:
            fh.write(b"0123456789")
        original_has = pending.has_unfinished
        pending.has_unfinished = lambda path: os.path.normcase(path) == os.path.normcase(half)
        try:
            check("续传时不重做快照",
                  svc.before_overwrite(half, "/half.bin", resume=True) == "resume")
            check("续传判定优先于快照（stub 未被调用）", calls == [], calls)
            check("非续传即使有半截文件也做快照",
                  svc.before_overwrite(half, "/half.bin", resume=False) == "snapshot")
        finally:
            pending.has_unfinished = original_has

        exists = os.path.join(tmp, "exists.bin")
        with io.open(exists, "wb") as fh:
            fh.write(b"v1")
        calls[:] = []
        action = svc.before_overwrite(exists, "/exists.bin")
        check("普通覆盖会先做版本快照", action == "snapshot", action)
        check("快照拿到真实路径、虚拟路径与上下文",
              len(calls) == 1 and calls[0][0] == exists and calls[0][1] == "/exists.bin"
              and calls[0][2] is ctx, calls)
        protection.version_snapshot = original_snap

        # 回收站可用：走回收（用桩模拟「移入回收站成功」）
        original = protection.recycle_file

        def _recycled(real, vpath, c, action="", **k):
            if os.path.exists(real):
                os.remove(real)
            return True

        protection.recycle_file = _recycled
        try:
            victim = os.path.join(tmp, "victim.bin")
            with io.open(victim, "wb") as fh:
                fh.write(b"bye")
            moved = svc.delete_file(victim, "/victim.bin", "删除")
            check("删除优先移入回收站", moved is True and not os.path.exists(victim))
        finally:
            protection.recycle_file = original

        # 回收站异常：回退真实删除
        protection.recycle_file = lambda *a, **k: (_ for _ in ()).throw(OSError("回收站不可用"))
        try:
            victim2 = os.path.join(tmp, "victim2.bin")
            with io.open(victim2, "wb") as fh:
                fh.write(b"bye2")
            moved2 = svc.delete_file(victim2, "/victim2.bin", "删除")
            check("回收站异常时回退真实删除",
                  moved2 is False and not os.path.exists(victim2))
        finally:
            protection.recycle_file = original


def case_no_duplicate_policy():
    print("\n[7] 同一套判定不再各写一遍")
    sftp_src = pkg_source()
    ftp_src = Path(ftp_server.__file__).read_text(encoding="utf-8")
    fs_src = Path(fileservice.__file__).read_text(encoding="utf-8")
    for token in ("diskguard.check_write", "exts.check_in_ctx", "storage.check_quota",
                  "protection.version_snapshot", "protection.recycle_file"):
        check("共用服务里实现 %s" % token, token in fs_src)
        check("SFTP 侧不再重复 %s" % token, token not in sftp_src)
        check("FTP 侧不再重复 %s" % token, token not in ftp_src)
    check("SFTP 侧调用共用服务", "FileService(" in sftp_src and "pre_write(" in sftp_src)
    check("FTP 侧调用共用服务", "FileService(" in ftp_src and "pre_write(" in ftp_src)
    check("SFTP 侧仍有路径越界校验", "contains_traversal(" in sftp_src)
    check("FTP 侧仍有虚拟路径映射", "def ftp2fs(" in ftp_src)


def case_bulk_counter():
    print("\n[8] 批量破坏性操作计数（跨协议共享）")
    FileService({"username": "bulk-u"}).reset_bulk_state()
    ctx = {"username": "bulk-u", "ip": "9.9.9.9"}
    try:
        counts = [FileService(ctx).note_destructive("删除", "/a") for _ in range(3)]
        check("同账号计数累加", counts == [1, 2, 3], counts)
        check("换协议也计入同一账号", FileService(ctx).note_destructive("覆盖", "/b") == 4)
        check("换账号各自独立", FileService({"username": "bulk-v", "ip": "9.9.9.9"})
              .note_destructive("删除", "/c") == 1)
    finally:
        FileService({"username": "bulk-u"}).reset_bulk_state()
        FileService({"username": "bulk-v"}).reset_bulk_state()


def main():
    case_structure()
    case_service_api()
    case_permissions()
    case_mounts()
    case_quota()
    case_overwrite_and_delete()
    case_no_duplicate_policy()
    case_bulk_counter()
    total = 0
    print("\n==== 1.9.19 引擎拆分与共用文件服务：通过 %d 项，失败 %d 项 ===="
          % (TOTAL[0] - len(FAILS), len(FAILS)))
    if FAILS:
        for item in FAILS:
            print("  - %s" % item)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
