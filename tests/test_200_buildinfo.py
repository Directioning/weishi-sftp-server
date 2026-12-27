# -*- coding: utf-8 -*-
"""2.0.0 里程碑（#67 代码签名 + 构建信息自证 + 3.12 基线）。

覆盖：

1. 构建信息模块：字段固定、没有 build_info.json 时退回运行环境、坏 JSON 不影响启动；
2. 构建信息写入工具：产物文件名/字段/签名状态继承，未签名时不谎报；
3. 签名工具：证书缺失时安全跳过、--require 时失败、不依赖本机装没装 SDK；
4. 界面：总览有「版本与构建」卡片、页脚有签名徽标、卡片在 content 块内；
5. CI 与文档：矩阵覆盖 3.12、README/CHANGELOG 写明 2.0.0 与推荐 3.12。

全程只读文件与临时目录，不装东西、不连网。
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

from app.config import APP_VERSION  # noqa: E402
from app import buildinfo  # noqa: E402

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
    path = BASE / 'tools' / (name + '.py')
    spec = importlib.util.spec_from_file_location('tool_' + name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def case_info_module():
    print("\n[1] 构建信息模块")
    info = buildinfo.info()
    keys = {'name', 'version', 'frozen', 'mode', 'python', 'platform', 'machine',
            'build_time', 'built_on', 'built_by', 'exe_path', 'exe_mtime',
            'data_dir', 'signed', 'signer', 'sign_reason', 'info_source'}
    check('info() 字段齐备', keys.issubset(set(info)), sorted(keys - set(info)))
    check('版本号取 config.APP_VERSION', info['version'] == APP_VERSION, info['version'])
    check('源码运行时 frozen=False', info['frozen'] is False)
    check('源码运行时 mode=源码运行', info['mode'] == '源码运行', info['mode'])
    check('没有 build_info.json 时 info_source 说明来源',
          '运行环境' in info['info_source'] or info['info_source'].endswith('.json'),
          info['info_source'])
    check('未签名时 reason 非空（不会静默）',
          info['signed'] or bool(info['sign_reason']), info['sign_reason'])

    sign = buildinfo.signed_state({})
    check('空数据视为未签名', sign['signed'] is False)
    check('空数据的默认原因是未配置证书', '证书' in sign['reason'], sign['reason'])
    sign2 = buildinfo.signed_state({'sign': {'signed': True, 'signer': '某某科技'}})
    check('已签名时带出签名者', sign2['signed'] is True and sign2['signer'] == '某某科技')

    tmp = Path(tempfile.mkdtemp(prefix='wsbi_'))
    bad = tmp / buildinfo.BUILD_INFO_NAME
    bad.write_text('{ not json', encoding='utf-8')
    old = buildinfo._exe_dir
    buildinfo._exe_dir = lambda: tmp
    try:
        check('坏 JSON 读成空字典，不抛异常', buildinfo._load() == {})
        bad.write_text(json.dumps([1, 2, 3]), encoding='utf-8')
        check('非 dict 的 JSON 也读成空字典', buildinfo._load() == {})
        bad.write_text(json.dumps({'build_time': '2026-12-27 10:00:00',
                                   'sign': {'signed': True, 'signer': 'S'}}),
                       encoding='utf-8')
        got = buildinfo.info()
        check('读到 build_info.json 的构建时间',
              got['build_time'] == '2026-12-27 10:00:00', got['build_time'])
        check('读到签名状态', got['signed'] is True and got['signer'] == 'S')
    finally:
        buildinfo._exe_dir = old


def case_write_tool():
    print("\n[2] build_info.json 写入工具")
    tool = load_tool('write_build_info')
    tmp = Path(tempfile.mkdtemp(prefix='wswb_'))
    exe = tmp / 'WeishiFTP.exe'
    exe.write_bytes(b'MZ fake exe')
    out = tool.write(str(tmp))
    check('产物落在目标目录内', out.name == buildinfo.BUILD_INFO_NAME and out.parent == tmp, str(out))
    data = json.loads(out.read_text(encoding='utf-8'))
    check('字段含版本与构建时间', data.get('version') == APP_VERSION and data.get('build_time'))
    check('字段含 built_on / built_by / python',
          bool(data.get('built_on')) and bool(data.get('python')))
    check('没有 sign-status.json 时记为未签名',
          data['sign']['signed'] is False and data['sign']['reason'])
    (tmp / buildinfo.SIGN_STATUS_NAME).write_text(json.dumps(
        {'signed': True, 'signer': '唯识科技', 'reason': '', 'checked_at': 'now'},
        ensure_ascii=False), encoding='utf-8')
    out2 = tool.write(str(tmp))
    data2 = json.loads(out2.read_text(encoding='utf-8'))
    check('继承 sign-status.json 的结果', data2['sign']['signed'] is True
          and data2['sign']['signer'] == '唯识科技')
    check('写入是幂等的（覆盖同名文件）', out2 == out)


def case_sign_tool():
    print("\n[3] 代码签名接入（#67）")
    tool = load_tool('sign_build')
    check('能定位 signtool 或明确返回空串',
          isinstance(tool.find_signtool(), str))

    tmp = Path(tempfile.mkdtemp(prefix='wssg_'))
    exe = tmp / 'WeishiFTP.exe'
    exe.write_bytes(b'MZ fake exe')

    saved = {k: os.environ.get(k) for k in
             ('WEISHI_SIGN_CERT', 'WEISHI_SIGN_PASS', 'WEISHI_SIGN_THUMBPRINT')}
    for key in saved:
        os.environ.pop(key, None)
    try:
        status = tool.sign(exe)
        check('没有证书时跳过而不报错', status['signed'] is False)
        check('跳过时写明原因', '证书' in status['reason'] or 'signtool' in status['reason'],
              status['reason'])
        check('跳过也落 sign-status.json', (tmp / buildinfo.SIGN_STATUS_NAME).exists())
        check('目标文件不存在时给出原因',
              '不存在' in tool.sign(tmp / 'nope.exe')['reason'])

        os.environ['WEISHI_SIGN_CERT'] = str(tmp / 'missing.pfx')
        status2 = tool.sign(exe)
        check('证书路径不存在时安全跳过', status2['signed'] is False
              and '不存在' in status2['reason'], status2['reason'])
        rc = 0
        try:
            tool.sign(exe, require=True)
        except SystemExit as exc:
            rc = exc.code or 1
        check('--require 下缺证书退出码非零', rc != 0, rc)
    finally:
        for key, val in saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val

    src = (BASE / 'tools' / 'sign_build.py').read_text(encoding='utf-8')
    check('签名用 sha256 摘要 + 时间戳', '/fd", "sha256' in src and '/tr' in src)
    check('支持证书指纹方式', 'WEISHI_SIGN_THUMBPRINT' in src and '/sha1' in src)
    check('签完会 verify 回读签名者', '"verify"' in src)


def case_ui():
    print("\n[4] 管理台界面")
    tpl = (BASE / 'app' / 'templates' / 'dashboard.html').read_text(encoding='utf-8')
    check('总览有「版本与构建」卡片', '版本与构建' in tpl)
    check('卡片带 id=build-info', 'id="build-info"' in tpl)
    check('展示构建信息来源', '构建信息来源' in tpl)
    check('展示代码签名状态', '代码签名' in tpl)
    check('卡片用 jinja 全局 BUILD_INFO，不依赖单页传参', 'BUILD_INFO' in tpl)
    check('卡片在结尾 endblock 之前（不是掉在块外）',
          tpl.index('版本与构建') < tpl.rindex('{% endblock %}'))
    first_scripts = tpl.find('{% block scripts %}')
    check('卡片位于 scripts 块之前（即 content 块内）',
          first_scripts < 0 or tpl.index('版本与构建') < first_scripts,
          first_scripts)
    blocks = tpl.count('{% block ')
    ends = tpl.count('{% endblock %}')
    check('block/endblock 数量平衡', blocks == ends, '%d/%d' % (blocks, ends))

    base = (BASE / 'app' / 'templates' / 'base.html').read_text(encoding='utf-8')
    check('页脚有签名徽标', 'BUILD_INFO.signed' in base or '已签名' in base)
    check('页脚显示当前版本', 'APP_VERSION' in base)

    fac = (BASE / 'app' / 'web' / 'factory.py').read_text(encoding='utf-8')
    check('factory 注入 BUILD_INFO 全局', 'BUILD_INFO' in fac and '_build_info' in fac)
    check('BUILD_INFO 有缓存变量', '_BUILD_INFO_CACHE' in fac)

    css = (BASE / 'app' / 'static' / 'style.css').read_text(encoding='utf-8')
    check('卡片网格样式存在', '.grid-cards' in css)
    check('构建卡片样式存在', '#build-info' in css)


def case_docs_ci():
    print("\n[5] CI 与文档")
    ci = (BASE / '.github' / 'workflows' / 'ci.yml').read_text(encoding='utf-8')
    check('CI 矩阵含 Python 3.12', '"3.12"' in ci)
    check('CI 仍覆盖 3.8 与 3.13', '"3.8"' in ci and '"3.13"' in ci)
    check('2.0.0 测试脚本已进 CI', 'test_200_buildinfo.py' in ci)

    readme = (BASE / 'README.md').read_text(encoding='utf-8')
    check('README 提到 2.0.0', '2.0.0' in readme)
    check('README 写明推荐 Python 3.12', '3.12' in readme)
    check('README 讲清签名状态口径', '签名' in readme)

    changelog = (BASE / 'CHANGELOG.md').read_text(encoding='utf-8')
    check('CHANGELOG 有 2.0.0 段', '## %s' % APP_VERSION in changelog, APP_VERSION)


def main():
    case_info_module()
    case_write_tool()
    case_sign_tool()
    case_ui()
    case_docs_ci()
    print("\n==== 2.0.0 构建信息与签名：通过 %d 项，失败 %d 项 ===="
          % (TOTAL[0] - len(FAILS), len(FAILS)))
    if FAILS:
        for item in FAILS:
            print("  - %s" % item)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
