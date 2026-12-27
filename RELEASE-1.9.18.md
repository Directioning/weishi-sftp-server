# 唯识科技 SFTP 1.9.18

发布日期：2026-12-27 · 类型：工程可维护性（无协议 / 配置 / 数据库变更）

本版把管理台 Web 层拆成包、把异常与日志统一收口。对外表现只有一处变化：**出问题时能看到更清楚的原因**。

## 下载

| 文件 | 大小 | SHA256 |
| --- | --- | --- |
| `WeishiFTP.exe` | 13,213,725 字节 | `A0D4204F5E95C1EE9EE70334E7B33199F8FF65C152CCB0A3DBDB98087DAA747A` |
| `WeishiFTP-Setup-1.9.18.exe` | 51,415,529 字节 | `522DC46F115C3A6D119C770645584CACBFE6AA2BF4FC69F51CF178E116CE225D` |
| `唯识科技SFTP-使用说明书-1.9.18.pdf` | 61 页 | — |

## 统一异常处理（审查意见 #61）

- 新增 `AppError` 家族：`ValidationError`(400) / `PermissionDeniedError`(403) / `NotFoundError`(404) / `ConflictError`(409)，应用层统一捕获。
- 接口失败固定返回 `{"ok": false, "error": {"code", "message", "detail"}}`，前端提示条直接显示 `message`，不再把整页刷成 JSON。
- 页面动作失败停留在原页并弹出提示条；未预料的 500 显示带编号的错误页，编号同时写入日志。

## 日志规范（审查意见 #61）

- 全仓 **70 处** `except: pass / continue` 改为 `log.debug(..., exc_info=True)` 后继续：INFO 下不吵，DEBUG 下可看到失败原因与堆栈。
- 每条记录带 `文件:行` 定位；新增 `app/errlog.py` 作为后续统一入口。

## Web 层拆分（审查意见 #58）

- `app/web.py`（3,148 行 / 86 条路由）拆为 `app/web/` 包：`factory.py`（装配与错误处理）、`helpers.py`（公共辅助）、`routes/`（dashboard / auth / users / groups / files / logs / security / settings / ops / api 十个模块）。
- 函数体逐字保留，路由表 `rule / endpoint / methods` 与 1.9.17 快照逐条比对完全一致（87 条含 static），对外 URL 不变。
- `from app.web import create_app` 等导入方式保持可用。

## 测试

- 新增 `tests/test_1918_web_split.py`（65 项）：路由表快照比对、单文件行数上限、静默 except 扫描、AppError 错误码行为。
- 全量回归：**31 个脚本 / 1376 项**，Python 3.8 与 Python 3.13 双运行时全绿。
- CI 主矩阵与 3.13 兼容任务均加入本测试。

## 升级注意

- 配置项、数据库结构、SFTP / FTP 协议行为、界面功能均无变化，覆盖安装即可，无需迁移，客户端无感知。
- 需要看被静默忽略的异常时，把日志级别调为 DEBUG。
