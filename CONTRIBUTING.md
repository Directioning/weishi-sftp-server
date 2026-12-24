# 参与贡献

感谢你愿意改进唯识科技 SFTP。它是企业内部文件交换的**基础组件**，稳定性优先于功能数量，所以下面几条请务必遵守。

## 开发环境

| 项 | 版本 |
| --- | --- |
| 操作系统 | Windows 10 / 11 / Server 2012 R2 及以上（64 位） |
| Python | 3.8（与打包环境一致，勿用 3.12+ 的新语法） |
| 依赖 | `pip install -r requirements.txt` |
| 打包 | PyInstaller 5.13.2 + Inno Setup 6 |

```powershell
git clone https://github.com/Directioning/weishi-sftp-server.git
cd weishi-sftp-server
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

调试时可用环境变量 `SFTP_DATA_DIR` 指向临时目录，避免污染 `C:\ProgramData\WeishiFTP`。

## 提交前自检

```powershell
# 必须全部通过，当前基线 213 项
python tests\selftest.py
python tests\test_169_features.py
python tests\test_ftp.py
python tests\test_protocol_switch.py
python tests\test_firewall_args.py
python tests\test_log_clear.py
python tests\test_branding.py
python tests\test_geo.py
```

- 新增功能**必须**附带测试，且测试不依赖真实网络对端与真实管理员权限
- 涉及防火墙、服务、注册表的代码，测试里只校验**生成的命令行参数**，不要真的执行
- 保持向后兼容：已有数据库必须能在不丢数据的前提下自动升级（在 `database.py` 的迁移里加，不要改老结构）

## 代码风格

- 纯标准库 + 现有依赖（Paramiko / pyftpdlib / Flask / waitress / openpyxl / pyotp），**不引入新的 Web 框架、ORM 或前端构建链**
- 管理台前端保持「服务端渲染 + 原生 JS」，兼容 IE11 / Chromium 86（不少客户在 Server 2012 R2 上运维）
- 注释与界面文案用中文；变量名、函数名用英文
- 提交信息：`类型: 简短说明`，类型取 `feat` / `fix` / `perf` / `docs` / `test` / `chore`

## 不要提交的东西

> **硬性条款：本仓库不收录客户案例与真实部署截图。**
> 所有截图必须来自程序自带演示数据（临时数据目录 + 合成记录），不允许出现客户单位名称、
> 客户内网拓扑、真实文件路径、真实账号、生产服务器截图。发现即从历史中剔除并重写提交。

- 任何真实公网 IP、内网拓扑、客户名称、生产数据目录路径（示例一律用文档保留地址 `192.0.2.0/24`、`198.51.100.0/24`、`203.0.113.0/24`）
- 数据目录内的 `sftp.db`、`host_key`、`secret.key`、`ftp_cert.pem`、`ftp_key.pem`、`管理员初始密码.txt`
- 编译产物 `dist/`、`build/`（`.gitignore` 已覆盖）

## PR 流程

1. Fork 后从 `main` 拉分支：`feat/geo-ipv6`、`fix/ftp-passive-port`
2. 一个 PR 只做一件事，附上变更目的与影响面（是否影响已有数据库、是否需要重启服务）
3. 界面改动请附截图
4. 安全相关问题**不要**开公开 PR，先看 [SECURITY.md](SECURITY.md)
