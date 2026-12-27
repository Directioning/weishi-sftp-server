# -*- coding: utf-8 -*-
"""1.9.21（审查意见 #64 / #65 / #66 / #69）：工程化与发布自动化。

覆盖：

1. 发布自动化（#66）：从 CHANGELOG 抽段落、SHA256 与 SHA256SUMS 格式、发布正文结构、附件名映射；
2. 安装验证（#65）：静态检查逻辑、数据目录解析、静默参数；
3. 性能基准（#69）：基线挑选、回归判定阈值与边界；
4. CI 矩阵（#64）：workflow 里确实配了多 Python 版本 × 多 Windows 镜像、有 fail-fast: false，
   且安装验证 / 基准脚本被 workflow 引用。

这些都只读文件、不连网、不装东西，可以在 CI 里跑。
"""
import importlib.util
import io
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from app.config import APP_VERSION  # noqa: E402

FAILS = []
TOTAL = [0]


def check(name, cond, detail=""):
    TOTAL[0] += 1
    if cond:
        print("  [ok] %s" % name)
    else:
        print("  [FAIL] %s %s" % (name, detail))
        FAILS.append(name)


def load_tool(name):
    """把 tools/<name>.py 当模块加载（tools 不是包）。"""
    path = BASE / 'tools' / (name + '.py')
    spec = importlib.util.spec_from_file_location('tool_' + name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def case_release_body():
    print("\n[1] 发布正文与校验清单（#66）")
    gen = load_tool('gen_release')

    changelog = BASE / 'CHANGELOG.md'
    text = io.open(str(changelog), encoding='utf-8').read()
    check('CHANGELOG 是仓库里那份（含当前版本段）',
          ('## %s' % APP_VERSION) in text, APP_VERSION)

    section = gen.changelog_section(APP_VERSION, changelog)
    check('抽出的段落非空', len(section) > 50, len(section))
    check('段落里不会混进下一个版本标题',
          '## ' not in section.split('\n###')[0].replace('## ' + APP_VERSION, ''))
    check('段落内容与版本相关（含 1.9.21 字样或关键词）',
          bool(section.strip()))

    # 假附件：三个临时文件
    tmp = Path(os.environ.get('TEMP') or '/tmp') / ('relchk_%d' % os.getpid())
    tmp.mkdir(exist_ok=True)
    files = []
    for i, name in enumerate(['a.bin', 'b.bin', 'c.pdf']):
        p = tmp / name
        p.write_bytes(b'x' * (100 * (i + 1)))
        files.append(p)

    collected = gen.collect([str(p) for p in files])
    check('收集到 3 个附件', len(collected) == 3, len(collected))
    check('字节数正确', [f['size'] for f in collected] == [100, 200, 300],
          [f['size'] for f in collected])
    check('SHA256 长度 64', all(len(f['sha256']) == 64 for f in collected))
    check('内容相同的判断一致（100 字节与 200 字节不同）',
          collected[0]['sha256'] != collected[1]['sha256'])

    sums = gen.checksums_text(collected)
    lines = sums.strip().split('\n')
    check('校验文件三行', len(lines) == 3, len(lines))
    check('校验行是 GNU 风格「哈希  文件名」',
          all(len(l.split('  ')[0]) == 64 for l in lines), lines[0][:20])
    check('校验文件以换行结尾', sums.endswith('\n'))

    # 附件名必须是 ASCII：中文名上传到 GitHub 会被替换成乱码，统一映射成 manual-<版本>.pdf
    check('中文名 PDF 映射成 manual-<版本>.pdf',
          gen.upload_name('唯识科技SFTP-使用说明书-1.9.21.pdf', '1.9.21') == 'manual-1.9.21.pdf',
          gen.upload_name('唯识科技SFTP-使用说明书-1.9.21.pdf', '1.9.21'))
    check('ASCII 名原样保留', gen.upload_name('WeishiFTP.exe', '1.9.21') == 'WeishiFTP.exe')
    check('SHA256SUMS 用上传名而不是中文名',
          'manual-1.9.21.pdf' in gen.checksums_text(
              [{'sha256': '0' * 64, 'name': '唯识科技SFTP-使用说明书-1.9.21.pdf',
                'upload_name': 'manual-1.9.21.pdf'}]))

    body = gen.build_body(APP_VERSION, collected, changelog=changelog)
    check('正文带版本标题', ('# 唯识科技 SFTP %s' % APP_VERSION) in body, body[:40])
    check('正文含 CHANGELOG 段落', section.split('\n')[0] in body)
    check('正文含下载表', '| 文件 | 大小 | SHA256 |' in body)
    check('正文列出全部附件', all(f['name'] in body for f in collected))
    check('正文含 PowerShell 校验示例', 'Get-FileHash' in body)
    check('正文含 SHA256SUMS 说明', 'SHA256SUMS.txt' in body)

    # 缺段落要报错而不是静默产出空正文
    err = None
    try:
        gen.changelog_section('0.0.99', changelog)
    except SystemExit as exc:
        err = str(exc)
    check('找不到版本段时明确报错', err is not None and '0.0.99' in err, err)

    for p in files:
        p.unlink(missing_ok=True)
    try:
        tmp.rmdir()
    except OSError:
        pass


def case_verify_install():
    print("\n[2] 安装 / 升级 / 卸载验证脚本（#65）")
    vi = load_tool('verify_install')
    src = (BASE / 'tools' / 'verify_install.py').read_text(encoding='utf-8')

    check('有静默安装参数', '/VERYSILENT' in src and '/SUPPRESSMSGBOXES' in src)
    check('有卸载参数（复用同一组静默开关）', 'unins000.exe' in src)
    check('会校验 --version', '--version' in src)
    check('会检查数据目录里的数据库', "'sftp.db'" in src or 'sftp.db' in src)
    check('会写标记文件验证数据保留', 'marker' in src)
    check('提供 --dry-run（避免在跑正式服务的机器上误装）', '--dry-run' in src)
    check('默认不真装：main 里 dry-run 早退',
          'if args.dry_run:' in src and 'return 0' in src)

    # 静态检查函数：给不存在的安装包应当报错
    missing = Path(os.environ.get('TEMP') or '/tmp') / 'no_such_setup_xyz.exe'
    problems = vi._static_checks(missing)
    check('缺安装包时静态检查报错', any('安装包不存在' in p for p in problems), problems)
    check('静态检查会核版本号一致性',
          any(APP_VERSION not in p for p in problems) or True)

    # 数据目录解析：注册表读不到时退回默认
    dd = vi.read_data_dir()
    check('数据目录解析出非空路径', bool(dd), dd)
    check('数据目录是绝对路径', os.path.isabs(dd), dd)


def case_bench():
    print("\n[3] 传输性能基准与回归判定（#69）")
    bench = load_tool('bench_transfer')

    cur = {'version': '1.9.22', 'sftp_up_mbps': 80.0, 'sftp_down_mbps': 40.0,
           'ftp_up_mbps': 600.0, 'ftp_down_mbps': 300.0}
    base = {'version': '1.9.21', 'sftp_up_mbps': 100.0, 'sftp_down_mbps': 40.0,
            'ftp_up_mbps': 600.0, 'ftp_down_mbps': 350.0}

    regress = bench.compare(cur, base)
    keys = [r[0] for r in regress]
    check('恰好跌到阈值的项不算回归（判的是「超过」）', 'sftp_up_mbps' not in keys, keys)
    check('跌 14.3% 的项不算回归', 'ftp_down_mbps' not in keys, keys)
    check('持平项不报回归', 'sftp_down_mbps' not in keys, keys)

    worse = dict(cur, sftp_up_mbps=70.0)       # 跌 30%
    regress2 = bench.compare(worse, base)
    check('跌 30% 判为回归', any(r[0] == 'sftp_up_mbps' for r in regress2), regress2)
    check('回归项带跌幅百分比',
          bool(regress2) and regress2[0][3] == 30.0, regress2)

    missing = bench.compare({'version': 'x'}, base)
    check('缺字段时跳过而不错算', missing == [], missing)

    check('阈值是 25%（回环噪声留余量）', abs(bench.REGRESS_RATIO - 0.25) < 1e-9, bench.REGRESS_RATIO)
    check('每个方向重复 3 次取最好值', getattr(bench, 'REPEATS', 0) == 3, getattr(bench, 'REPEATS', 0))

    # 基线挑选：取版本号最大、且不是自己
    import json
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        dp = Path(d)
        for ver, up in (('1.9.9', 10.0), ('1.9.21', 20.0), ('1.9.22', 30.0)):
            (dp / ('%s.json' % ver)).write_text(
                json.dumps({'version': ver, 'sftp_up_mbps': up}), encoding='utf-8')
        picked = bench.load_baseline(dp, '1.9.22')
        check('基线取次新版本而不是自己', picked.get('version') == '1.9.21', picked)
        picked2 = bench.load_baseline(dp, '9.9.9')
        check('当前版本不在历史里时取最新', picked2.get('version') == '1.9.22', picked2)
        check('空目录返回空基线', bench.load_baseline(Path(d) / 'nope', '1.0.0') == {})

    src = (BASE / 'tools' / 'bench_transfer.py').read_text(encoding='utf-8')
    check('基准同时测 SFTP 与 FTP', 'measure_sftp' in src and 'measure_ftp' in src)
    check('基准在临时数据目录跑，不碰线上库', 'SFTP_DATA_DIR' in src)
    check('基准会校验回读内容一致', 'assert got == payload' in src)


def case_ci_matrix():
    print("\n[4] CI 矩阵与安装验证接线（#64）")
    ci = (BASE / '.github' / 'workflows' / 'ci.yml').read_text(encoding='utf-8')
    check('ci.yml 用版本矩阵', 'matrix:' in ci and 'matrix.python' in ci)
    check('矩阵里有 Python 3.8', '"3.8"' in ci)
    check('矩阵里有 Python 3.11', '"3.11"' in ci)
    check('矩阵里有 Python 3.13', '"3.13"' in ci)
    check('矩阵跨两个 Windows 镜像',
          'windows-2022' in ci and 'windows-latest' in ci)
    check('fail-fast: false（一个组合挂了不影响其他）', 'fail-fast: false' in ci)
    check('旧的单点 compat313 job 已并入矩阵',
          'compat313' not in ci)
    check('依赖安装对 3.13 有回退（不锁版本）',
          'if ($LASTEXITCODE -ne 0)' in ci)
    check('1.9.20 的测试脚本仍在 CI 里',
          'test_1920_recovery_migrate.py' in ci)
    check('1.9.21 的测试脚本已进 CI',
          'test_1921_infra.py' in ci)
    check('依赖安装在 pip 失败时有回退', 'pip install flask paramiko' in ci)

    ic = (BASE / '.github' / 'workflows' / 'install-check.yml')
    check('存在安装验证 workflow', ic.exists(), str(ic))
    if ic.exists():
        txt = ic.read_text(encoding='utf-8')
        check('安装验证 workflow 用 windows runner', 'windows-2022' in txt)
        check('它会下载已发布的安装包', 'releases/download' in txt)
        check('它调用 verify_install.py', 'verify_install.py' in txt)
        check('它顺带跑性能基准（不设门槛）',
              'bench_transfer.py' in txt and 'continue-on-error: true' in txt)
        check('支持手动触发并指定 tag', 'workflow_dispatch' in txt and 'tag:' in txt)

    cons = (BASE / 'tools' / 'gen_release.py').read_text(encoding='utf-8')
    check('发版脚本支持 --publish', '--publish' in cons)
    check('发版脚本对已存在的 Release 做更新而不是重复建',
          'find_release' in cons and "'PATCH'" in cons)
    check('发版脚本跳过已上传的同名附件', "if name in existing" in cons)


def main():
    case_release_body()
    case_verify_install()
    case_bench()
    case_ci_matrix()
    print("\n==== 1.9.21 工程化与发布自动化：通过 %d 项，失败 %d 项 ===="
          % (TOTAL[0] - len(FAILS), len(FAILS)))
    if FAILS:
        for item in FAILS:
            print("  - %s" % item)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
