# -*- coding: utf-8 -*-
"""客户端文件名护栏（2.1.19 / 审查 P1-1：ADS 与保留名）。

背景：账号能写什么名字，之前只受「扩展名策略」约束，而扩展名策略看的是**最后一段**。
Windows 上三种名字能绕开它、也绕开用量统计与管理台可见性：

1. **备用数据流（ADS）**：`报告.pdf:hidden` 会写进 `报告.pdf` 的另一个数据流——
   目录列表里看不见、体积不计入主文件、扩展名策略看到的是 `pdf:hidden` 这种怪东西，
   等于在共享盘里开了个隐形储物间，还带着「据说是 PDF」的伪装；
2. **保留设备名**：`CON`、`NUL`、`COM1`、`LPT1`、`AUX`、`PRN`（带不带扩展名都算），
   Win32 会把它当设备，创建/删除行为与普通文件不同，客户端容易出现「删不掉、看不见、
   但占地方」的怪状态；
3. **结尾的点或空格**：`a.txt.`、`a.txt ` 会被系统悄悄去掉结尾的点/空格，
   于是 `a.txt` 与 `a.txt.` 指向同一个文件——两个人各写各的，最后一个覆盖前一个，
   事后从审计里对不出来。

原则与 `pathguard` 一致：**只硬拒绝、不自动改名**，拒绝理由写清楚给人看。
判定放在两处入口：SFTP 的虚拟路径解析、FTP 的写/建/删/改名，两条协议同一套规则。
"""
from __future__ import annotations

import os
import re

# Windows 保留设备名（不区分大小写，带扩展名同样保留，例如 CON.txt 也是设备）
RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    # 2.1.25：COM0 / LPT0 也是现行保留名（Muse 复审补充），漏掉会被当成普通文件名
    "COM0", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT0", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    "CONIN$", "CONOUT$",
}

# Windows 文件名里不允许的字符（`:` 单独说明：它是 ADS 分隔符）
FORBIDDEN = set('<>"|?*')

MAX_COMPONENT = 255
MAX_PATH = 1024

_SPLIT = re.compile(r"[\\/]+")


def split_parts(path: str) -> list[str]:
    """把客户端路径拆成一段一段（`/` 与 `\\` 都当分隔符）。

    注意：**不做 strip**——结尾的空格本身就是要拦的东西，先 strip 掉就漏判了。
    """
    text = str(path or "")
    return [part for part in _SPLIT.split(text) if part not in ("", ".")]


def reserved_stem(name: str) -> str | None:
    """命中保留设备名时返回命中的名字（大写），否则 None。

    Windows 判定保留名时忽略扩展名：`CON.txt` 仍然是 `CON` 设备。
    """
    if not name:
        return None
    stem = name.split(".", 1)[0].strip().upper()
    return stem if stem in RESERVED else None


def check_component(name: str) -> str | None:
    """单段文件名的判定；返回拒绝原因，合规返回 None。"""
    if not name:
        return "文件名不能为空。"
    if len(name) > MAX_COMPONENT:
        return "文件名过长（超过 %d 个字符）。" % MAX_COMPONENT
    if ":" in name:
        return ("文件名不能包含冒号（`:`）：Windows 会把它当成「备用数据流」，"
                "写进去的内容在目录里看不见、也不计入用量，共享盘里等于多出一个隐形文件。")
    bad = sorted(set(name) & FORBIDDEN)
    if bad:
        return "文件名不能包含这些字符：%s" % "、".join(bad)
    if any(ord(ch) < 0x20 for ch in name):
        return "文件名不能包含控制字符。"
    if name != name.rstrip(" ."):
        return ("文件名不能以空格或点结尾：Windows 会自动去掉结尾的点/空格，"
                "`a.txt` 与 `a.txt.` 会指向同一个文件，两次上传互相覆盖。")
    hit = reserved_stem(name)
    if hit:
        return ("`%s` 是 Windows 保留设备名，不能用作文件名（带扩展名也一样，如 %s.txt）。"
                % (hit, hit))
    return None


def check_virtual(path: str) -> str | None:
    """客户端虚拟路径（`/a/b.txt` 或 `\\a\\b.txt`）的判定；返回拒绝原因或 None。"""
    text = str(path or "")
    if len(text) > MAX_PATH:
        return "路径过长（超过 %d 个字符）。" % MAX_PATH
    for part in split_parts(text):
        if part == "..":
            return "路径包含越界字符（`..`）。"
        reason = check_component(part)
        if reason:
            return reason
    return None


def check_real(path: str) -> str | None:
    """真实路径的判定：只看最后一段（上层目录由 pathguard 负责）。"""
    try:
        base = os.path.basename(os.path.normpath(str(path or "")))
    except (OSError, ValueError):
        return "路径无法解析。"
    return check_component(base)


def is_reparse_point(path: str) -> bool:
    """是不是重解析点（目录联接 / 符号链接 / 挂载点）。

    `os.path.islink` 对 NTFS 目录联接不一定认，直接看文件属性最稳。
    非 Windows 上退回 `os.path.islink`。
    """
    if os.name != "nt":
        return os.path.islink(path)
    try:
        import stat
        st = os.lstat(path)
    except OSError:
        return False
    attr = getattr(st, "st_file_attributes", 0)
    if attr & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        return True
    return os.path.islink(path)
