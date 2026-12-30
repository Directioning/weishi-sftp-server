# -*- coding: utf-8 -*-
"""长稳归档与 Release 资产联动核对（2.1.50）。

为什么做（ROADMAP 2.1.50）：72 小时长稳的证据归档里有一份 `manifest.json`，
写着「测的是哪个 exe（SHA-256 / 版本）」，而发版清单 `SHA256SUMS.txt` 又写着
「这个版本发布的 exe 是哪个 SHA-256」。两处都是人写的，没有任何东西保证它们指同一个
二进制——最坏的情况是：拿 A 版 exe 跑完长稳，归档里记 A，Release 上传的却是 B，
半年后拿这份证据去证明 B 稳定，谁都发现不了。

这个工具只做比对，不改任何文件、不发任何请求：

1. **归档自检**：`manifest.files` 里每个文件都在归档目录里、字节数与 SHA-256 都对得上
   （拷贝丢文件、磁盘坏块、粘错版本的文件，这一层拦住）；
2. **实测对象落地**：`subject_check` 存在、`ok=True` 且有实测 SHA-256
   （2.1.44/2.1.45 的口径：要么摸到实际 exe，要么明确是源码运行时），否则判「证据不足」；
3. **exe 与资产一致**：`measured_sha256` / `measured_version` 与资产里 `WeishiFTP.exe`
   的实际 SHA-256 与 PE 版本一致；
4. **清单与资产一致**：`SHA256SUMS.txt` 里 `WeishiFTP.exe` 那一行必须等于资产实际 SHA-256，
   且 `WeishiFTP-Setup-<版本>.exe` 的版本要与归档版本一致；
5. **清单与归档一致**：清单里的 exe 哈希必须等于归档 manifest 里实测 exe 的 SHA-256
   ——这是这条联动最核心的一条。

退出码：`0` 全对；`2` 有明确矛盾（不一致）；`3` 证据不足（缺输入 / 缺字段，不猜）。
用法：

    python tools/soak_release_check.py --archive <归档目录> --assets <dist 目录>

    python tools/soak_release_check.py --archive <归档目录> --exe <WeishiFTP.exe> --sums <SHA256SUMS.txt>
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

try:  # 版本资源读取复用长稳工具里的同一实现，避免两套口径
    from tools.longrun import exe_version
except ImportError:  # 单独拷出来跑时（cwd 不在仓库根）
    exe_version = None

MANIFEST_NAME = "manifest.json"
SUMS_NAME = "SHA256SUMS.txt"
EXE_NAME = "WeishiFTP.exe"
SETUP_RE = re.compile(r"^WeishiFTP-Setup-(\d+(?:\.\d+){1,3})\.exe$", re.I)
SUMS_LINE_RE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?([^\s]+)\s*$")

LEVELS = {"ok": 0, "mismatch": 2, "insufficient": 3}


def sha256(path) -> str:
    """分块算 SHA-256（exe 有 20 MB，不一次读进内存）。"""
    digest = hashlib.sha256()
    with open(str(path), "rb") as fp:
        for block in iter(lambda: fp.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def parse_sums(text: str) -> dict:
    """解析 GNU 风格 `sha256sum` 清单：`<64 位哈希>  [*]<文件名>`。

    容忍 BOM、CRLF、空行、`#` 注释、文件名前的二进制标记 `*`、连续空格。
    解析不出来的行不抛异常，记进 `bad`——由调用方决定算红还是算证据不足。
    """
    lines = {}
    bad = []
    for raw in str(text or "").replace("\ufeff", "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = SUMS_LINE_RE.match(line)
        if not m:
            bad.append(line)
            continue
        lines[m.group(2)] = m.group(1).lower()
    return {"lines": lines, "bad": bad}


def load_manifest(archive_dir) -> dict:
    """读归档目录的 manifest.json；缺文件 / 坏 JSON / 不是对象都给一句人话的 ValueError。"""
    path = Path(archive_dir) / MANIFEST_NAME
    if not path.is_file():
        raise ValueError("归档目录里没有 %s：%s" % (MANIFEST_NAME, path))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("%s 读不出来或不是合法 JSON：%s" % (MANIFEST_NAME, exc))
    if not isinstance(data, dict):
        raise ValueError("%s 顶层不是对象（实际是 %s）" % (MANIFEST_NAME, type(data).__name__))
    return data


def _item(key, ok, detail, hard=True):
    """一条判据。`hard=True` 表示「不通过就是明确矛盾」，`False` 表示「只是核不到」。"""
    return {"key": key, "ok": bool(ok), "detail": detail, "hard": bool(hard)}


def check_archive_files(archive_dir, manifest) -> list:
    """归档自检：manifest 里登记的每个文件都得在、大小与 SHA-256 都对得上。"""
    items = []
    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        items.append(_item("archive.files", False, "manifest 里没有 files 段，核准不了归档完整性",
                           hard=False))
        return items
    root = Path(archive_dir)
    for entry in entries:
        if not isinstance(entry, dict) or not str(entry.get("name") or ""):
            items.append(_item("archive.files", False, "files 段里有条目没写 name", hard=False))
            continue
        name = str(entry["name"])
        target = root / name
        if not target.is_file():
            items.append(_item("archive.file:%s" % name, False, "%s 不在归档目录里" % name))
            continue
        actual_size = target.stat().st_size
        expect_size = entry.get("size")
        if isinstance(expect_size, int) and actual_size != expect_size:
            items.append(_item("archive.file:%s" % name, False,
                               "%s 字节数 %d 与 manifest 记的 %d 不一致"
                               % (name, actual_size, expect_size)))
            continue
        expect_hash = str(entry.get("sha256") or "").lower()
        if not expect_hash:
            items.append(_item("archive.file:%s" % name, False,
                               "%s 在 manifest 里没有 SHA-256" % name, hard=False))
            continue
        actual_hash = sha256(target).lower()
        if actual_hash != expect_hash:
            items.append(_item("archive.file:%s" % name, False,
                               "%s 的 SHA-256 与 manifest 不一致（现算 %s… / 记的 %s…）"
                               % (name, actual_hash[:12], expect_hash[:12])))
            continue
        items.append(_item("archive.file:%s" % name, True,
                           "%s %d 字节，SHA-256 一致" % (name, actual_size)))
    return items


def measured_subject(manifest) -> dict:
    """从 manifest 取「实测 exe」的可核验字段（兼容 2.1.44 之前没有 subject_check 的归档）。"""
    check = manifest.get("subject_check")
    if not isinstance(check, dict) or not check:
        return {"ok": False, "why": "没有 subject_check 段（2.1.44 之前的证据核不到实测对象）",
                "sha256": "", "version": "", "exe": ""}
    sha = str(check.get("measured_sha256") or "").lower()
    ver = str(check.get("measured_version") or "")
    exe = str(check.get("exe_path") or "")
    if not sha:
        return {"ok": False, "why": "subject_check 里没有实测 SHA-256（核不到具体二进制）",
                "sha256": "", "version": ver, "exe": exe}
    if not check.get("ok"):
        why = "subject_check 判不通过：%s" % "；".join(check.get("problems") or ["原因未记录"])
        return {"ok": False, "why": why, "sha256": sha, "version": ver, "exe": exe}
    return {"ok": True, "why": "", "sha256": sha, "version": ver, "exe": exe}


def check_exe(subject, exe_path) -> list:
    """资产里的 exe 与归档记录的实测 exe 是不是同一个二进制。"""
    items = []
    path = Path(exe_path) if exe_path else None
    if not path or not path.is_file():
        items.append(_item("asset.exe", False, "没给可核对的 exe：%s" % (exe_path or "（未给）"),
                           hard=False))
        return items
    actual = sha256(path)
    if not subject["sha256"]:
        items.append(_item("asset.exe", False, "归档里没有实测 exe 的 SHA-256，无法比对", hard=False))
    elif actual != subject["sha256"]:
        items.append(_item("asset.exe", False,
                           "资产 exe 的 SHA-256（%s…）与归档实测的（%s…）不是同一个二进制"
                           % (actual[:12], subject["sha256"][:12])))
    else:
        items.append(_item("asset.exe", True,
                           "资产 exe 与归档实测 exe 的 SHA-256 一致（%s…）" % actual[:12]))
    if subject["version"] and exe_version is not None:
        ver = exe_version(path) or ""
        if not ver:
            items.append(_item("asset.exe.version", True,
                               "资产 exe 版本读不出来（非 Windows 或无版本资源），跳过版本比对",
                               hard=False))
        elif ver != subject["version"]:
            items.append(_item("asset.exe.version", False,
                               "资产 exe 的版本 %s 与归档记的 %s 不一致" % (ver, subject["version"])))
        else:
            items.append(_item("asset.exe.version", True, "版本 %s 一致" % ver))
    return items


def check_sums(sums, manifest, subject, exe_path) -> list:
    """发版清单与归档 / 资产三方对齐：清单里的 exe 哈希、Setup 版本名。"""
    items = []
    lines = sums.get("lines") or {}
    for line in sums.get("bad") or []:
        items.append(_item("sums.format", False, "清单里有解析不了的行：%s" % line))
    if not lines:
        items.append(_item("sums.present", False, "清单里没有任何一行可用的哈希"))
        return items
    listed = lines.get(EXE_NAME, "")
    if not listed:
        items.append(_item("sums.exe", False, "清单里没有 %s 这一行" % EXE_NAME))
    elif subject["sha256"] and listed != subject["sha256"]:
        items.append(_item("sums.exe", False,
                           "清单里的 %s 哈希（%s…）与归档实测的（%s…）不一致"
                           % (EXE_NAME, listed[:12], subject["sha256"][:12])))
    elif not subject["sha256"]:
        items.append(_item("sums.exe", False, "归档里没有实测 SHA-256，清单与归档对不上", hard=False))
    else:
        items.append(_item("sums.exe", True,
                           "清单里的 %s 哈希与归档实测一致（%s…）" % (EXE_NAME, listed[:12])))
    if listed and exe_path and Path(exe_path).is_file():
        actual = sha256(exe_path)
        if actual != listed:
            items.append(_item("sums.exe.asset", False,
                               "清单里的 %s 哈希与资产实际文件不一致（清单 %s… / 实际 %s…）"
                               % (EXE_NAME, listed[:12], actual[:12])))
        else:
            items.append(_item("sums.exe.asset", True, "清单与资产实际文件一致"))
    version = str(manifest.get("version") or "")
    setups = [(n, h) for n, h in lines.items() if SETUP_RE.match(n)]
    if not setups:
        items.append(_item("sums.setup", False, "清单里没有 WeishiFTP-Setup-<版本>.exe 这一行"))
    elif not version:
        items.append(_item("sums.setup", False, "归档 manifest 没写版本，Setup 名字核不了", hard=False))
    else:
        for name, _hash in setups:
            got = SETUP_RE.match(name).group(1)
            if got != version:
                items.append(_item("sums.setup", False,
                                   "安装包名里的版本 %s 与归档版本 %s 不一致" % (got, version)))
            else:
                items.append(_item("sums.setup", True, "安装包名版本 %s 与归档一致" % got))
    return items


def compare(archive_dir, exe_path="", sums_path="") -> dict:
    """跑完整比对，返回 `{level, exit_code, items}`。

    `level`：`ok`（全对）/ `mismatch`（有明确矛盾）/ `insufficient`（缺字段、核不到）。
    没给 `exe_path` / `sums_path` 时对应判据按「证据不足」计，不猜。
    """
    try:
        manifest = load_manifest(archive_dir)
    except ValueError as exc:
        return {"level": "insufficient", "exit_code": LEVELS["insufficient"],
                "items": [_item("manifest", False, str(exc), hard=False)]}
    items = check_archive_files(archive_dir, manifest)
    subject = measured_subject(manifest)
    if subject["ok"]:
        items.append(_item("subject.measured", True,
                           "实测对象可核验（exe %s%s）"
                           % (subject["exe"] or "?", "，版本 %s" % subject["version"]
                              if subject["version"] else "")))
    else:
        items.append(_item("subject.measured", False, subject["why"], hard=False))
    if exe_path:
        items.extend(check_exe(subject, exe_path))
    else:
        items.append(_item("asset.exe", False, "没给 exe 路径，跳过与资产 exe 的比对", hard=False))
    if sums_path:
        try:
            text = Path(sums_path).read_text(encoding="utf-8")
        except OSError as exc:
            items.append(_item("sums.read", False, "清单读不出来：%s" % exc, hard=False))
        else:
            items.extend(check_sums(parse_sums(text), manifest, subject, exe_path))
    else:
        items.append(_item("sums.present", False, "没给 SHA256SUMS.txt，跳开发版清单比对", hard=False))
    failed = [i for i in items if not i["ok"]]
    hard = [i for i in failed if i.get("hard")]
    level = "mismatch" if hard else ("insufficient" if failed else "ok")
    return {"level": level, "exit_code": LEVELS[level], "items": items}


def render(result: dict) -> str:
    """渲染成给人看的几行，结论一句在最前。"""
    head = {"ok": "全对：归档、实测对象、发版清单指同一个 exe",
            "mismatch": "不一致：归档与发版清单 / 资产对不上，先查清再引用这份证据",
            "insufficient": "证据不足：缺字段或没给资产，无法确认三方指同一个 exe"}[result["level"]]
    lines = ["结论：%s" % head]
    for item in result["items"]:
        lines.append("  %s %-26s %s" % ("[OK]" if item["ok"] else "[!!]", item["key"], item["detail"]))
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="唯识科技SFTP 长稳归档与 Release 资产联动核对")
    parser.add_argument("--archive", required=True, help="长稳归档目录（含 manifest.json）")
    parser.add_argument("--assets", default="", help="资产目录（从中学取 WeishiFTP.exe 与 SHA256SUMS.txt）")
    parser.add_argument("--exe", default="", help="指定 exe 路径（优先于 --assets 推断）")
    parser.add_argument("--sums", default="", help="指定 SHA256SUMS.txt（优先于 --assets 推断）")
    args = parser.parse_args(argv)
    assets = Path(args.assets) if args.assets else None
    exe = args.exe or (str(assets / EXE_NAME) if assets else "")
    sums = args.sums or (str(assets / SUMS_NAME) if assets else "")
    if exe and not Path(exe).is_file():
        exe = ""
    if sums and not Path(sums).is_file():
        sums = ""
    result = compare(args.archive, exe, sums)
    print(render(result))
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
