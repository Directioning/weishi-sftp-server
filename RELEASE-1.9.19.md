# 唯识科技 SFTP 1.9.19

发布日期：2026-12-27 · 类型：工程可维护性（无协议 / 配置 / 数据库变更）

本版拆开 SFTP 传输引擎，并把 SFTP 与 FTP 的判定收进同一套服务。对外表现只有一处变化：**同一个文件，
用 SFTP 传和用 FTP 传，被拦的原因和提示一致了**。

## 下载

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `WeishiFTP.exe` | 13,224,893 字节 | `81C0EE2C99F88A3AF4E8F5BCA688EED6AD99F818B5D4CFD5E92C144BA58400DF` |
| `WeishiFTP-Setup-1.9.19.exe` | 51,427,414 字节 | `8503898463D2C30F82CD011855045FEE46C644BFEDCD09838280E1B3C54B6357` |
| `唯识科技SFTP-使用说明书-1.9.19.pdf` | 61 页 | — |

## 共用文件管理服务（审查意见 #60）

- 新增 `app/fileservice.py`（`FileService` / `Denied`），把原先两套协议各写一遍的判定收成一处：权限、路径归属与挂载根识别（最长匹配）、配额、磁盘余量、扩展名策略、覆盖前版本快照、回收站删除、批量破坏性操作计数、删除后用量缓存失效。
- `app/ftp_server.py` 的 `_VirtualFS` 改为委托该服务；上传途中的配额判定也从内联实现改为 `quota_exceeded`。
- 结果是同一账号同一路径在 SFTP 与 FTP 下结论一致：FTP 覆盖不再漏做版本快照、删除同样先进回收站、批量删除/覆盖计数跨协议累计。

## SFTP 引擎拆分（审查意见 #59）

- `app/sftp_server.py`（1,276 行）拆为 `app/sftp/` 包：`common`(33) / `session`(26) / `handle`(193) / `interface`(≈380) / `auth`(267) / `transport`(111) / `app`(277)。
- `app/sftp_server.py` 退化为约 30 行兼容入口：`SFTPServerApp` / `SFTPInterface` / `SFTPHandle` / `SSHServer` / `_Session` / `_audit` / `_inside` / `SFTP_FLAG_*` 等导出名全部保留，未识别属性经 `__getattr__` 转发。
- 机械迁移、不顺带改逻辑，拆分与行为变化分开可归因。

## 行为变化

- 判定顺序统一为「权限 → 扩展名 / 配额 / 磁盘 → 覆盖前快照」；FTP 侧提示文字未改，只是判定先后调整。
- `SFTPInterface.fs` / `_VirtualFS.fs` 改为 property，每次新建、直接引用账号上下文。

## 测试

- 新增 `tests/test_1919_split_service.py`（83 项）：包结构与行数上限、兼容导出与所属模块、服务能力清单、权限与归属（含两协议对同一路径结论一致）、配额边界与磁盘保护拦截、覆盖快照三态、回收站与回退真删、跨协议批量计数、「同一判定不再各写一遍」源码扫描。
- 同步调整 `tests/test_197_users.py`（按包拼接源码）与 `tests/test_stability_196.py`（磁盘保护检查点移到 `fileservice`）。
- 全量回归：**32 个脚本 / 1,460 项**，Python 3.8 与 Python 3.13 双运行时全绿。
- CI 主矩阵与 3.13 兼容任务均加入本测试。

## 升级注意

- 配置项、数据库结构、界面功能、协议行为均无变化，覆盖安装即可，无需迁移，客户端无感知。
- 二次开发若 `from app.sftp_server import xxx`，用法不变；也可直接用 `from app.fileservice import FileService` 复用同一套判定。
