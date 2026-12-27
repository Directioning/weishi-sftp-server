# -*- coding: utf-8 -*-
"""1.9.13 README 更新：版本号、测试项数、说明书页数、安装包名、特性条目。"""
from pathlib import Path

REPO = Path(r"C:\Users\EDY\Doubao\chats\2026-11-24\new-chat\weishi-sftp-server")
p = REPO / "README.md"
text = p.read_text(encoding="utf-8")

text = text.replace("badge/version-1.9.12", "badge/version-1.9.13")
text = text.replace("badge/tests-1001%20passed", "badge/tests-944%20passed")
text = text.replace("v1.9.12-2ea44f?style=for-the-badge", "v1.9.13-2ea44f?style=for-the-badge")
text = text.replace("使用说明书-1.9.12.pdf", "使用说明书-1.9.13.pdf")
text = text.replace("使用说明书（47 页 PDF）", "使用说明书（50 页 PDF）")
text = text.replace("WeishiFTP-Setup-1.9.12.exe", "WeishiFTP-Setup-1.9.13.exe")

bullet = (
    "- **运行体检：端口、磁盘、数据库与证书**（1.9.13）：左侧导航新增「运行体检」，一次看清 SFTP / FTP / 管理台"
    "三个配置端口是否在监听、实际绑定地址与端口占用进程（服务没起却被别的程序占端口时直接判异常，并指出 PID 与程序名）；"
    "按盘符报告数据目录与各账号组根目录的剩余空间；数据库检查主库 / WAL / 空闲页 / 读取测试 / 审计写入；"
    "启用 HTTPS 时显示证书到期日与剩余天数（30 天内提醒）。页面只读，不写库、不改配置、不启停服务。"
    "在线连接补上协议、来源 IP 与已连接时长并按连接时长倒序；对应 1.9.3 审查意见 #42 / #43 / #44 / #45\n"
    "- **统一测试运行器**（1.9.13）：`tools/run_tests.py` 一次跑完所有测试脚本并输出唯一口径的「脚本数 / 合计项数」，"
    "README 与 CHANGELOG 引用它的输出，避免徽章数字与正文对不上\n"
)
anchor = "- **账号流量统计与三级并发限制**（1.9.12）"
idx = text.find(anchor)
if idx < 0:
    raise SystemExit("MISS anchor")
end = text.find("\n", idx) + 1
text = text[:end] + bullet + text[end:]

p.write_text(text, encoding="utf-8")
print("README updated:", p.stat().st_size)
