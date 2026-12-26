# 唯识科技 SFTP

**一套可安装的 Windows SFTP / FTP 服务端，带中文 Web 管理台。** 面向企业内部文件交换：账号组目录隔离、读/写/删细粒度权限、审计日志哈希链、防暴力破解、封禁联动 Windows 防火墙。

<p align="left">
  <img alt="Platform" src="https://img.shields.io/badge/platform-Windows%208.1%20%7C%2010%20%7C%2011%20%7C%20Server%202012R2%2B-0078D6?logo=windows&logoColor=white">
  <img alt="Python" src="https://img.shields.io/badge/python-3.8-3776AB?logo=python&logoColor=white">
  <img alt="Version" src="https://img.shields.io/badge/version-1.9.2-2ea44f">
  <a href="https://github.com/Directioning/weishi-sftp-server/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Directioning/weishi-sftp-server/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Tests" src="https://img.shields.io/badge/tests-257%20passed-2ea44f">
  <img alt="License" src="https://img.shields.io/badge/license-MIT-blue">
  <img alt="SFTP" src="https://img.shields.io/badge/SFTP-2222-4B5563">
  <img alt="FTPS" src="https://img.shields.io/badge/FTPS-21-4B5563">
</p>

<p align="left">
  <a href="https://github.com/Directioning/weishi-sftp-server/releases/latest"><img alt="Download" src="https://img.shields.io/badge/%E2%AC%87%20%E4%B8%8B%E8%BD%BD-Windows%20%E5%AE%89%E8%A3%85%E5%8C%85%20v1.8.0-2ea44f?style=for-the-badge"></a>
  <a href="#快速开始"><img alt="Quickstart" src="https://img.shields.io/badge/%E6%BA%90%E7%A0%81%E8%BF%90%E8%A1%8C-Python%203.8-3776AB?style=for-the-badge"></a>
</p>

📘 [使用说明书（36 页 PDF）](docs/唯识科技SFTP-使用说明书-1.9.2.pdf) · 📋 [变更日志](CHANGELOG.md) · 🔒 [安全策略](SECURITY.md) · 🛠 [构建与打包](#构建安装包)

> 不是「装完就黑盒」的网盘，而是一台你自己完全掌控的 Windows 文件服务器：账号、目录、权限、审计全部落在本地 SQLite，不依赖任何云服务。

---

## 目录

- [为什么用这个](#为什么用这个)
- [功能特性](#功能特性)
- [界面预览](#界面预览)
- [快速开始](#快速开始)
- [架构](#架构)
- [目录结构](#目录结构)
- [权限模型](#权限模型)
- [安全设计](#安全设计)
- [两个白名单，到底该加哪个](#两个白名单到底该加哪个)
- [配置说明](#配置说明)
- [测试](#测试)
- [构建安装包](#构建安装包)
- [常见问题](#常见问题)
- [贡献](#贡献)
- [许可证](#许可证)

---

## 为什么用这个

| 场景 | 常见做法 | 本项目 |
| --- | --- | --- |
| 给外包 / 财务 / 备份方开文件交换通道 | 装个 FTP 服务器，权限只能到目录 | 账号组 + 读/写/删位 + 单账号覆盖，目录外不可见、不可跳盘 |
| 服务器被境外扫描器撞库 | 只能事后翻日志 | 认证失败熔断、递增封禁、永久封禁池、自动写防火墙 Block 规则 |
| 出了事要追责 | 日志随手可改 | 审计表 HMAC 哈希链，逐行校验，篡改能定位到具体行号 |
| 运维不想天天开 RDP | 只能命令行改配置 | 中文 Web 管理台：账号、组、日志、封禁、设置全在浏览器里 |
| 传大文件时审计拖慢传输 | 每次写盘同步入库 | 审计后台队列 + SQLite WAL，上传不等审计 |

## 功能特性

### 传输协议

- **SFTP**（SSH 文件传输，默认端口 `2222`），基于 Paramiko，支持密码与公钥登录、仅公钥模式
- **FTP / FTPS**（端口 `21`），基于 pyftpdlib，默认只接受显式 FTPS（`AUTH TLS`），明文 FTP 需手动开启
- 两种协议共用账号、账号组目录、权限位、配额、回收站、版本快照、上传扫描与封禁策略
- 账号级「接入协议」开关：`SFTP` / `FTP` / `SFTP+FTP`，老账号升级后默认仅 SFTP
- 被动数据通道可配置范围（默认 `30000-30009`），支持 NAT 场景指定外网映射地址

### 账号与权限

- **账号组**：一组账号共享目录与默认权限，组内账号默认继承
- **权限位**：读 / 写 / 删 三位组合，外加「完全控制」
- **单账号覆盖**：组是「完全控制」时，可把某个外包账号单独压到「只写」
- **备份防篡改**：账号级「禁止删除 / 禁止重命名 / 禁止覆盖已有文件」
- **IP 白名单**：账号级、管理台级两级来源限制
- **批量导入导出**：CSV / XLSX，单次最多 3000 行，导入前做字段与权限校验

### 审计与追溯

- 全量操作审计：登录、认证失败、上传、下载、删除、重命名、封禁、设置变更
- **HMAC 哈希链**：每条记录带行哈希，可一键校验整链，失败时定位到具体行
- **连接类事件降噪**（1.8.0）：同一来源每小时只留 1 条原始事件 + 1 条汇总，境外扫描器不再刷屏
- 审计表后台队列写入、WAL 模式，上传下载不阻塞
- **审计检索**（1.9.0）：按事件、账号、来源 IP 前缀、路径/详情关键字、起止日期组合筛选，导出复用同一条件
- **来源白名单在线维护**（1.9.1）：设置页直接查看/编辑服务级 `geo_allow.txt`，显示条数与生效网段，逐行校验后原子替换、即时生效
- **白名单试算**（1.9.2）：输入任意来源 IP，同时给出「仅允许中国大陆来源」与「仅允许白名单 IP」两种模式下的放行/拒绝结论、原因与命中条目，只演算不改配置
- 日志按天保留、gzip 归档、CSV 导出（含公式注入清洗）

### 安全防护

- 认证失败熔断：单连接最多试 N 次，超限即断
- **递增封禁**：15 分钟 → 1 小时 → 24 小时 → 7 天 → 永久，第 5 次自动进永久池
- **防火墙联动**：封禁同时写 Windows 防火墙 Block 规则（覆盖 21 / 2222 / FTP 被动段），并校验规则是否生效
- 账号锁定范围可选「账号 + 来源 IP」，避免多 IP 撞同一账号把正常客户端全局锁死
- 单 IP / 全局未认证并发上限、每分钟新连接限速、认证阶段超时
- **来源地域过滤**（1.8.0）：内置约 7,500 条中国大陆 IPv4 段，握手前直接断开境外来源；支持 `geo_allow.txt` 白名单旁路，1.9.1 起可在系统设置页在线维护（逐行校验、即时生效）。⚠️ 它和账号级 IP 白名单是两回事，见 [两个白名单，到底该加哪个](#两个白名单到底该加哪个)
- **双因素认证**（TOTP）、主机密钥指纹展示与轮换
- 管理台：CSRF 令牌、来源 IP 白名单、登录失败封禁、自签 HTTPS
- 告警：Webhook（HMAC 签名）与 SMTP 邮件，同类告警自动抑制

### 数据保护

- **回收站**：删除进回收站，可恢复，按天数与单文件大小限制
- **版本快照**：覆盖前保留旧版本，按文件保留 N 个版本
- **上传扫描**：可选接入 Windows Defender，检出后按「隔离 / 删除 / 仅记录」处理
- **一键备份与恢复**（1.9.0）：生成含 sftp.db 在线快照、host_key、secret.key 与 manifest 的 .wftpbackup 包；恢复时逐文件校验 SHA256，重启服务后原子替换并保留回滚目录
- 配额与单文件上限，超限回明确的协议错误码
- 服务默认以 LocalSystem 运行，可用 `tools\harden-service.ps1` 降权为专用低权限账号

### 运维体验

- 中文 Web 管理台：总览（CPU / 内存 / 存储增量图表）、账号组、账号、审计日志、安全封禁、回收站、设置、功能说明
- **多管理员与角色**（1.9.0）：拥有者（owner）与只读审计员（auditor），审计员只能看与导出，写操作服务端拒绝并记审计；强制保留至少一个拥有者
- 总览实时显示在线会话，可按会话踢出、查看单会话详情
- 服务随 Windows 开机自启，异常退出 5 秒自动重启；桌面快捷方式可在服务被结束后一键拉起
- 数据目录可选（默认 `C:\ProgramData\WeishiFTP`），覆盖安装自动迁移
- **品牌可替换**：运行期改产品名 / 公司名 / 标语，编译期用 `tools\build-brand.ps1` 换安装包品牌

## 界面预览

> 截图位于 `docs/screenshots/`，由程序自带演示数据（临时数据目录 + 合成审计记录）渲染，**不含任何客户环境信息**。本项目不公开客户案例与真实部署截图。

| 登录页 | 服务总览 |
| --- | --- |
| ![登录页](docs/screenshots/login.png) | ![服务总览](docs/screenshots/dashboard.png) |

**系统设置 · 接入控制** — 1.8.0 新增的来源地域限制与连接记录降噪：

![系统设置 · 接入控制](docs/screenshots/settings-geo.png)

**系统设置 · 来源白名单** — 1.9.1 新增，服务级 `geo_allow.txt` 可直接在线查看与编辑：

![来源白名单](docs/screenshots/settings-allow.png)

| 审计日志 | 账号管理 |
| --- | --- |
| ![审计日志](docs/screenshots/logs.png) | ![账号管理](docs/screenshots/users.png) |

| 数据备份与恢复（1.9.0） | 管理员与角色（1.9.0） |
| --- | --- |
| ![数据备份](docs/screenshots/backup.png) | ![管理员](docs/screenshots/admins.png) |

## 快速开始

### 方式一：安装包（推荐给生产环境）

1. 从 [Releases](https://github.com/Directioning/weishi-sftp-server/releases/latest) 下载 `WeishiFTP-Setup-1.8.0.exe`，右键以管理员身份运行
2. 选择数据目录（建议服务器本地数据盘，如 `D:\WeishiFTPData`；**不要**放网络盘或同步盘）
3. 选择管理台访问方式：仅本机（`127.0.0.1:8080`）或允许局域网
4. 安装完成后用 `admin` + 初始密码登录管理台，**立即改密码并删除 `管理员初始密码.txt`**

安装器会自动注册 Windows 服务 `WeishiFTP`（自启 + 异常重启）、放行防火墙端口、创建开始菜单与桌面快捷方式。

### 方式二：源码运行（开发 / 调试）

```powershell
git clone https://github.com/Directioning/weishi-sftp-server.git
cd weishi-sftp-server
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt

# 前台运行，管理台 http://127.0.0.1:8080
python run.py
```

> 建议 Python 3.8（与打包环境一致）。首次启动会在数据目录生成数据库、主机密钥与管理员初始密码。

### 客户端连接

| 客户端 | 配置 |
| --- | --- |
| WinSCP | 文件协议 `SFTP`，端口 `2222` |
| FileZilla | 协议 `SFTP - SSH File Transfer Protocol`，端口 `2222` |
| 命令行 | `sftp -P 2222 用户名@服务器IP` |
| FTPS | 协议 `FTP - 显式 FTPS`，端口 `21` |

登录后根目录即所属账号组配置的文件夹，看不到上级目录，也不能切换到其他盘符。

## 架构

```
                    ┌──────────────────────────────┐
   SFTP 客户端 ────▶ │  sftp_server.py (Paramiko)   │──┐
   port 2222        │  握手前：地域 / 封禁 / 并发    │  │
                    └──────────────────────────────┘  │
                                                      ├──▶ 权限引擎 (protection.py)
                    ┌──────────────────────────────┐  │    读/写/删位、配额、
   FTP/FTPS 客户端─▶ │  ftp_server.py (pyftpdlib)   │──┘    防篡改、回收站、版本快照
   port 21          │  on_connect：地域 / 封禁      │
                    └──────────────────────────────┘
                                                      │
   Web 管理台 ─────▶ web.py (Flask + waitress)        ▼
   port 8080         登录 / CSRF / IP 白名单 / TOTP   SQLite (sftp.db, WAL)
                                                     审计哈希链 / 账号 / 组 / 封禁池
                                                      │
                                        ┌─────────────┴─────────────┐
                                        ▼                           ▼
                                 firewall.py (netsh)         alerts.py (Webhook/SMTP)
                                 封禁写 Block 规则
```

关键模块：

| 模块 | 职责 |
| --- | --- |
| `app/sftp_server.py` | SFTP 服务端、SSH 握手、会话与通道、认证 |
| `app/ftp_server.py` | FTP/FTPS 服务端、显式 TLS、被动端口管理 |
| `app/protection.py` | 路径沙箱、权限判定、配额、回收站、版本快照 |
| `app/security.py` | 登录守卫、密码哈希、TOTP、审计哈希链 |
| `app/firewall.py` | Windows 防火墙规则增删与状态校验 |
| `app/geo.py` | 离线 CIDR 地域过滤（1.8.0） |
| `app/netlog.py` | 连接类事件按来源小时聚合（1.8.0） |
| `app/backup.py` | 数据备份打包、校验与重启期恢复（1.9.0） |
| `app/policy.py` | 5 秒 TTL 的设置快照，改设置免重启 |
| `app/database.py` | SQLite 封装、迁移、审计队列 |
| `app/web.py` | 管理台全部路由与表单校验 |

## 目录结构

```
weishi-sftp-server/
├── app/
│   ├── config.py            # 版本、路径、默认设置
│   ├── database.py          # SQLite、审计队列、哈希链
│   ├── security.py          # 登录守卫、TOTP、密码
│   ├── protection.py        # 权限、配额、回收站、版本
│   ├── sftp_server.py       # SFTP 服务
│   ├── ftp_server.py        # FTP/FTPS 服务
│   ├── firewall.py          # 防火墙联动
│   ├── geo.py               # 地域过滤
│   ├── netlog.py            # 连接日志降噪
│   ├── policy.py            # 设置快照
│   ├── alerts.py            # Webhook / 邮件告警
│   ├── monitor.py           # CPU / 内存 / 存储采集
│   ├── runtime.py           # 服务运行时
│   ├── service.py           # Windows 服务封装
│   ├── web.py               # 管理台路由
│   ├── data/cn_ip_list.txt  # 中国大陆 IPv4 段（离线数据）
│   ├── static/              # 样式与前端脚本
│   └── templates/           # Jinja2 页面
├── tests/                   # 213 项自动化测试
├── tools/                   # 打包、品牌替换、服务加固、预览生成
├── docs/                    # 使用说明书与截图
├── build.spec               # PyInstaller 打包脚本
├── installer.iss            # Inno Setup 安装脚本
├── requirements.txt
└── run.py                   # 本地运行入口
```

## 权限模型

权限由三个位组合，账号组给默认值，账号可覆盖：

| 权限 | 含义 | 允许的操作 |
| --- | --- | --- |
| 读 | 列出与下载 | 列目录、查看属性、下载、读取 |
| 写 | 上传与修改 | 上传、覆盖、追加、新建目录、改属性 |
| 删 | 删除 | 删除文件、删除空目录 |
| 完全控制 | 读 + 写 + 删 | 以上全部，并允许重命名 |

- 目录沙箱按账号组根目录做路径归一化与符号链接拦截，`..\` 与绝对路径无法越界
- 删除账号组前必须先迁走或删除组内账号；删除组不会删服务器上的文件夹

## 两个白名单，到底该加哪个

> 这是本项目最容易被搞混的一处，我们自己也踩过：把 IP 加进了「账号 IP 白名单」，连接照样被 `geo_block` 拒掉。
> 一句话结论：**两个白名单是两道不同的门，都要过；先看审计日志报的是哪道门，再去对应页面加。**

一个连接要成功，必须依次通过四关：

```text
TCP 握手 ──▶ ① 服务级来源过滤：系统设置 → 来源地域限制 + 来源白名单 geo_allow.txt
        ──▶ ② 账号认证：密码 / 公钥
        ──▶ ③ 账号级 IP 白名单：账号管理 → 编辑账号 → 并发 / IP 白名单
        ──▶ ④ 目录权限、协议开关、配额
```

第 ① 关在**握手前**就判断，所以它拦下的连接连用户名都不会被记录；第 ③ 关在**认证通过后**才判断，拦下时对方已经知道账号存在。

| | 账号级「并发 / IP 白名单」 | 服务级「来源白名单 geo_allow.txt」 |
| --- | --- | --- |
| 位置 | 账号管理 → 编辑账号 | 系统设置 → 页面底部「来源白名单 geo_allow.txt」 |
| 作用范围 | 仅**这一个账号** | **所有账号、所有协议**（SFTP 2222 / FTP 5621） |
| 判断时机 | 密码通过之后 | 连接建立阶段，比登录更早 |
| 留空含义 | 不限制该账号来源 | 没有额外放行 |
| 被拦时的审计事件 | `login_fail`，详情「来源 IP 不在白名单（…）」 | `geo_block`，详情「来源不在白名单 geo_allow.txt 内…」或「来源不在允许地域（非中国大陆）」 |
| 能否替代对方 | 否 | 否 |

### 按审计日志决定加在哪

| 审计事件 / 详情 | 说明 | 去哪加 |
| --- | --- | --- |
| `geo_block` · 来源不在白名单 geo_allow.txt 内 | 服务级没放行（`ip` 模式只认这个文件） | 系统设置 → 来源白名单 |
| `geo_block` · 来源不在允许地域（非中国大陆） | `cn` 模式下判定为境外 | 需要放行就加服务级白名单；不需要就说明拦截正常 |
| `login_fail` · 来源 IP 不在白名单 | 账号级不匹配 | 账号管理 → 该账号 → 并发 / IP 白名单 |
| `login_fail` · 账号或密码错误 | 与白名单无关 | 核对密码 / 公钥 |
| 以上都没记录，仍连不上 | 被 ④ 拦住 | 查目录权限、协议开关、配额 |

### 推荐的四种配法（选一个，别叠着折腾）

1. **只服务国内客户/员工（最常见）**：来源地域限制选「仅允许中国大陆来源」，服务级白名单**留空**。国内 IP 天然放行，零维护。
2. **有海外分支 / 港澳台 / 跨境专线**：仍是「仅允许中国大陆来源」，只把这些**出口 IP** 写进服务级白名单当例外，一条一个。
3. **想限制某个账号只能从公司出口登录**（防密码外泄被异地使用）：这时才用账号级白名单，填公司出口 IP。
4. **「仅允许白名单 IP」模式**：它**不参考内置中国段**，等于每个来源都要你手写，漏一个就断——只在来源极少且固定的场景用。

> 注意：家庭宽带、4G/5G、部分移动出口的公网 IP 会变。写死 `/32` 早晚失效，这种情况要么写整个运营商网段，要么直接用 `cn` 模式，别用 `ip` 模式。

### 白名单文件格式

```text
# 海外分支 / 固定公网出口
203.0.113.10          # 单个 IP
198.51.100.0/24       # 网段
192.0.2.1-192.0.2.9   # 连续区间
```

1.9.1 起无需手工找文件：系统设置页的「来源白名单 geo_allow.txt」卡片会显示**是否存在、条数、最后修改时间、生效网段数**，并可直接编辑保存——

- 逐行校验，任一行无法识别则**整次拒绝**并指出行号，不会写坏现有文件；
- 原子替换后**立即生效，无需重启**；
- `#` 注释与空行原样保留；每次保存写一条 `settings_update` 审计（操作人、条数）。

也可以直接改数据目录下的 `geo_allow.txt`（默认 `C:\ProgramData\WeishiFTP\geo_allow.txt`），保存后按修改时间自动重载。

## 安全设计

### 威胁模型

| 威胁 | 缓解措施 |
| --- | --- |
| 公网撞库 | 单连接尝试上限、IP 封禁、递增封禁、永久池、账号锁定（账号 + IP） |
| 境外扫描器刷日志 | 地域过滤（握手前断开）+ 连接事件小时聚合 |
| 内部人员抵赖 | 审计 HMAC 哈希链，逐行校验，可定位篡改行 |
| 误删 / 勒索覆盖 | 回收站 + 覆盖前版本快照 + 账号级禁止删除 / 重命名 / 覆盖 |
| 日志被本地篡改 | 哈希链 + 数据目录权限最小化（`tools\harden-service.ps1` 降权运行） |
| 管理台被扫 | 默认仅本机监听、来源 IP 白名单、CSRF、登录封禁、可选 HTTPS |

### 明确不做什么

- **不是网络层防火墙**：TCP 三次握手由 Windows 内核完成，应用层只能「连上即断」。真正的来源限制请做在路由器 / 防火墙 ACL 上
- **不是防病毒软件**：上传扫描只是调用本机 Windows Defender，不做特征库维护
- **不提供云同步 / 外网穿透**：所有数据只留在你的服务器上

### 部署建议

1. 不要把 `2222` / `21` / `8080` 直接暴露到公网；管理台走 VPN 或前置 Nginx HTTPS
2. 数据目录（含 `host_key`、`secret.key`、`sftp.db`）设为仅 SYSTEM 与管理员可读写
3. 生产环境把服务降权运行：`tools\harden-service.ps1`
4. 定期导出审计 CSV 或 gzip 归档，异地留存

## 配置说明

默认值来自 `app/config.py` 的 `DEFAULT_SETTINGS`，全部可在「系统设置」页修改。多数项目**保存即生效**（`policy.py` 5 秒 TTL 快照），端口与监听地址需重启对应服务。

| 项 | 默认 | 说明 |
| --- | --- | --- |
| SFTP 端口 | `2222` | 改后需同步防火墙与客户端 |
| FTP 端口 | `21` | 明文 FTP 默认关闭，仅显式 FTPS |
| FTP 被动端口 | `30000-30009` | 公网部署建议收窄到已映射端口 |
| 管理台监听 | `127.0.0.1:8080` | 可一键开放局域网并加防火墙规则 |
| 管理台来源白名单 | 本机 + 内网段 | 支持 CIDR，仅 IPv4 |
| 单连接认证尝试 | `3` | 超过即断开 |
| IP 封禁阈值 / 时长 | `5 次 / 15 分钟` | 开启递增后阶梯升级至永久 |
| 账号锁定 | `8 次 / 15 分钟`，账号 + IP | 可改为全局账号 |
| 未认证并发 | `8 / IP`，`64 / 全局` | 挡扫描 |
| 空闲断开 | `900` 秒 | 0 表示不断 |
| 日志保留 | `90` 天 | 0 表示永久 |
| **FTP 连接记录** | 按来源每小时汇总 | `off` / `summary` / `all`（1.8.0） |
| **来源地域限制** | 不限制 | `off` / `cn` / `ip`（1.8.0） |
| **地域拒绝记录** | 按来源每小时汇总 | `off` / `summary` / `all`（1.8.0） |

### 地域过滤的白名单旁路

`geo_allow.txt` 的格式与生效规则见 [两个白名单，到底该加哪个](#两个白名单到底该加哪个)。一句话：`cn` 模式下它是**额外放行**，`ip` 模式下它是**唯一放行依据**（文件为空会拒绝全部公网来源，内网与回环始终放行），改动即时生效、无需重启。

## 测试

全部为进程内测试，不依赖外部服务，覆盖协议、权限矩阵、封禁、防火墙参数、日志、品牌、地域与降噪：

```powershell
python tests\selftest.py             # 57 项  服务端内核与权限矩阵
python tests\test_169_features.py    # 37 项  安全特性
python tests\test_ftp.py             # 28 项  FTP/FTPS 协议
python tests\test_protocol_switch.py # 20 项  协议开关
python tests\test_firewall_args.py   # 13 项  防火墙规则参数
python tests\test_log_clear.py       # 6 项   日志清空与链校验
python tests\test_branding.py        # 13 项  品牌自定义
python tests\test_geo.py             # 39 项  地域过滤与连接降噪
```

当前基线：**213 项全部通过**。CI 在 Windows + Python 3.8 上跑完整套件（见 `.github/workflows/ci.yml`）。

## 构建安装包

```powershell
# 1. 打包 exe（PyInstaller 5.13.2，配置见 build.spec）
python -m PyInstaller --noconfirm build.spec

# 2. 生成安装包（Inno Setup 6）
& "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" installer.iss

# 可选：换客户品牌后重打包
.\tools\build-brand.ps1 -ProductName "示例文件交换平台" -Company "示例科技" -Build
```

## 常见问题

**Q：管理台打不开？**
服务被结束后管理台会一起停。双击桌面「启动唯识科技SFTP服务」，或管理员命令行 `sc start WeishiFTP`。

**Q：IP 明明加到白名单了，还是被拦？**
两个白名单不是一回事，见 [两个白名单，到底该加哪个](#两个白名单到底该加哪个)。最简判断：审计日志是 `geo_block` 就加到**系统设置 → 来源白名单**；是 `login_fail / 来源 IP 不在白名单` 才加到**账号管理 → 该账号**。另外「仅允许白名单 IP」模式不认内置中国大陆段，国内 IP 也必须列进去。

**Q：审计日志里出现大量「FTP 连接建立」？**
境外扫描器只做 TCP 建连、不试密码。把「FTP 连接记录」设为「不记录」，或启用「来源地域限制 = 仅允许中国大陆来源」。

**Q：同步工具报 `LIBSSH2_ERROR_TIMEOUT`？**
1.6.5 起审计已改为后台队列 + WAL。若仍出现，先排查账号「禁止覆盖 / 重命名」策略与同步工具临时文件改名是否冲突。

**Q：升级后账号还在吗？**
覆盖安装保留数据库、主机密钥与账号；只有主动变更数据目录时才复制迁移。

## 贡献

欢迎 Issue 与 PR。提交前请：

1. 跑一遍 `tests\` 下的全部套件，保持 213 项通过
2. 新增功能附带对应测试
3. 遵循现有代码风格（纯标准库 + 上述依赖，不引入新的 Web 框架）
4. 不要在提交中包含任何真实 IP、密钥、生产数据目录

详见 [CONTRIBUTING.md](CONTRIBUTING.md)。安全问题请按 [SECURITY.md](SECURITY.md) 私下报告，不要公开提 Issue。

## 许可证

[MIT](LICENSE) © 2026 唯识科技

软件按「现状」提供，不附带任何明示或默示担保。部署前请阅读 [使用须知](docs/使用须知.md) 中的部署与安全要求，尤其是数据目录权限、端口暴露与账号权限最小化要求。
