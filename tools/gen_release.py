# -*- coding: utf-8 -*-
"""发版自动化：从 CHANGELOG 生成发布说明、算 SHA256、上传附件（审查意见 #66）。

一条命令完成过去手工做的四件事：
1. 从 `CHANGELOG.md` 抽出当前版本的段落，拼出发布正文（含下载表）；
2. 对每个附件算 SHA256 与字节数，生成 `SHA256SUMS.txt`（GNU 风格，可 `sha256sum -c` 校验）；
3. 写本地 `RELEASE-<版本>.md`；
4. `--publish` 时建（或更新）GitHub Release 并上传附件，附件已存在则跳过，不会重复上传。

用法：
    python tools/gen_release.py                       # 只生成 RELEASE-x.y.z.md / SHA256SUMS.txt
    python tools/gen_release.py --publish             # 生成并发布
    python tools/gen_release.py --publish --tag v1.9.21
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

OWNER = 'Directioning'
NAME = 'weishi-sftp-server'
ASSET_NAME_ASCII = {
    'pdf': 'manual',          # 上传时用 ASCII 名，避免中文名在各种客户端里出问题
}
CHANGELOG_PATH = BASE / 'CHANGELOG.md'


def changelog_section(version: str, path: Path = None) -> str:
    """从 CHANGELOG.md 里抽出 `## <version>` 到下一个 `## ` 之间的正文。"""
    path = Path(path) if path else CHANGELOG_PATH
    text = io.open(str(path), encoding='utf-8').read()
    pat = re.compile(r'^##\s*%s\b.*?$(.*?)(?=^##\s|\Z)' % re.escape(version),
                     re.M | re.S)
    m = pat.search(text)
    if not m:
        raise SystemExit('CHANGELOG.md 里没有 %s 的段落' % version)
    return m.group(1).strip()


def sha256(path: Path) -> str:
    import hashlib
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def upload_name(name: str, version: str) -> str:
    """上传用的附件名必须是 ASCII：说明书这类中文名换成 manual-<版本>.pdf。

    GitHub 的 assets?name= 参数对非 ASCII 处理不可靠（实测中文被替换成 `SFTP-.-1.9.21.pdf`），
    所以上传一律用 ASCII 名，并让 SHA256SUMS 用同一个名字，避免清单和附件对不上。
    """
    if all(ord(ch) < 128 for ch in name):
        return name
    if name.lower().endswith('.pdf'):
        return 'manual-%s.pdf' % version
    safe = re.sub(r'[^0-9A-Za-z._-]+', '-', name)
    return safe


def collect(assets: list, version: str = '') -> list:
    """返回 [{path, name, upload_name, size, sha256}]。"""
    out = []
    for a in assets:
        p = Path(a)
        if not p.is_absolute():
            p = BASE / a
        if not p.exists():
            raise SystemExit('附件不存在：%s' % p)
        out.append({'path': p, 'name': p.name, 'size': p.stat().st_size,
                    'sha256': sha256(p), 'upload_name': upload_name(p.name, version)})
    return out


def checksums_text(files: list) -> str:
    lines = ['%s  %s' % (f['sha256'], f.get('upload_name') or f['name']) for f in files]
    return '\n'.join(lines) + '\n'


def _human(size: int) -> str:
    return '{:,}'.format(size)


def build_body(version: str, files: list, checksums_name: str = 'SHA256SUMS.txt',
               changelog: Path = None) -> str:
    section = changelog_section(version, changelog)
    rows = []
    for f in files:
        shown = f.get('upload_name') or f['name']
        rows.append('| `%s` | %s 字节 | `%s` |' % (shown, _human(f['size']), f['sha256']))
    table = '| 文件 | 大小 | SHA256 |\n| --- | --- | --- |\n' + '\n'.join(rows)
    body = []
    body.append('# 唯识科技 SFTP %s\n' % version)
    body.append(section)
    body.append('\n## 下载与校验\n')
    body.append(table)
    body.append('\n`%s` 里是同一种格式的校验清单，PowerShell 下可这样核对：\n' % checksums_name)
    body.append('```powershell')
    body.append('Get-FileHash .\\WeishiFTP-Setup-%s.exe -Algorithm SHA256' % version)
    body.append('```')
    return '\n'.join(body).rstrip() + '\n'


def _token() -> str:
    tok = os.environ.get('GITHUB_TOKEN') or os.environ.get('GH_TOKEN')
    if tok:
        return tok.strip()
    raw = subprocess.run([r'D:\tools\git\cmd\git.exe', 'credential', 'fill'],
                         input='protocol=https\nhost=github.com\n\n',
                         capture_output=True, text=True).stdout
    m = re.search(r'password=(.+)', raw)
    if not m:
        raise SystemExit('拿不到 GitHub token（git credential 未配置，也不在环境变量里）')
    return m.group(1).strip()


def api(method: str, path: str, payload=None, token: str = '', raw: bytes = None,
        ctype: str = 'application/json'):
    url = path if path.startswith('http') else 'https://api.github.com' + path
    data = raw if raw is not None else (json.dumps(payload).encode() if payload is not None else None)
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header('Authorization', 'Bearer ' + token)
    req.add_header('Accept', 'application/vnd.github+json')
    if data:
        req.add_header('Content-Type', ctype)
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.loads(r.read().decode() or '{}')


def find_release(tag: str, token: str) -> dict:
    try:
        return api('GET', '/repos/%s/%s/releases/tags/%s' % (OWNER, NAME, tag), token=token)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {}
        raise


def publish(version: str, tag: str, body: str, files: list, sums_path: Path,
            token: str, dry: bool = False) -> dict:
    rel = find_release(tag, token)
    if rel:
        print('Release %s 已存在（id %s），更新正文' % (tag, rel['id']))
        rel = api('PATCH', '/repos/%s/%s/releases/%d' % (OWNER, NAME, rel['id']),
                  {'body': body}, token=token)
    else:
        print('创建 Release %s' % tag)
        rel = api('POST', '/repos/%s/%s/releases' % (OWNER, NAME), {
            'tag_name': tag, 'name': '唯识科技 SFTP %s' % version,
            'body': body, 'draft': False, 'prerelease': False}, token=token)

    existing = {a['name']: a for a in rel.get('assets', [])}
    uploads = [(f['path'], f.get('upload_name') or f['name']) for f in files]
    uploads.append((sums_path, sums_path.name))
    for path, name in uploads:
        if name in existing:
            print('  附件已存在，跳过：%s' % name)
            continue
        if dry:
            print('  [dry-run] 将上传 %s' % name)
            continue
        blob = path.read_bytes()
        # name 已经是 ASCII（见 upload_name），直接拼进 URL；仍 quote 一次防空格
        url = 'https://uploads.github.com/repos/%s/%s/releases/%d/assets?name=%s' % (
            OWNER, NAME, rel['id'], urllib.parse.quote(name, safe=''))
        info = api('POST', url, token=token, raw=blob, ctype='application/octet-stream')
        print('  已上传 %s（%d 字节，asset %s）' % (info['name'], info['size'], info['id']))
        existing[name] = info
    return rel


def main(argv=None) -> int:
    from app.config import APP_VERSION
    version = str(APP_VERSION)
    default_assets = [
        'dist/WeishiFTP.exe',
        'dist/WeishiFTP-Setup-%s.exe' % version,
        'docs/唯识科技SFTP-使用说明书-%s.pdf' % version,
        # 2.0.7：两份 lock 文件随发版公开，任何人都能复现官方构建环境
        'requirements/lock-312.txt',
        'requirements/lock-38.txt',
    ]
    ap = argparse.ArgumentParser(description='发版自动化（正文 + SHA256 + 附件上传）')
    ap.add_argument('--version', default=version)
    ap.add_argument('--tag', default=None, help='默认 v<版本>')
    ap.add_argument('--changelog', default=None, help='CHANGELOG.md 路径（默认仓库根）')
    ap.add_argument('--assets', nargs='*', default=default_assets)
    ap.add_argument('--publish', action='store_true', help='真的建 Release 并上传')
    ap.add_argument('--dry-run', action='store_true', help='--publish 时只打印将要上传的附件')
    args = ap.parse_args(argv)

    version = args.version
    if version != APP_VERSION:
        print('[警告] --version %s 与 config.APP_VERSION %s 不一致' % (version, APP_VERSION))
    tag = args.tag or ('v' + version)

    files = collect(args.assets, version)
    sums = checksums_text(files)
    sums_path = BASE / 'dist' / 'SHA256SUMS.txt'
    sums_path.parent.mkdir(parents=True, exist_ok=True)
    sums_path.write_text(sums, encoding='utf-8')

    body = build_body(version, files, changelog=args.changelog)
    md_path = BASE / ('RELEASE-%s.md' % version)
    md_path.write_text(body, encoding='utf-8')
    print('已生成 %s 与 %s：' % (md_path.name, sums_path.name))
    for f in files:
        print('  %-46s %12s 字节  %s' % (f['name'], _human(f['size']), f['sha256'][:16] + '…'))

    if not args.publish:
        print('（未加 --publish，仅本地生成）')
        return 0
    os.environ.setdefault('ALL_PROXY', os.environ.get('ALL_PROXY', ''))
    rel = publish(version, tag, body, files, sums_path, _token(), dry=args.dry_run)
    print('Release：%s' % rel.get('html_url', '(dry-run)'))
    return 0


if __name__ == '__main__':
    sys.exit(main())

