# -*- coding: utf-8 -*-
"""README 追加 2.0.8 特性条目（放在 2.0.7 条目之后）。"""
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PATH = os.path.join(ROOT, "README.md")
ANCHOR = "- **3.12 打包链**（2.0.2）："
ENTRY = (
    "- **配额与并发一致性**（2.0.8）：配额判定从「先查后写」改成一次性原子准入"
    "（`storage.admit()` 在一把锁里算完含本块的在途量、按口径判定、通过即登记预留），"
    "SFTP 与 FTP 只认同一本账，两个大文件同时上传不会一起写爆；"
    "判定口径做成三档可配——宽松（超额只告警放行）/ 标准（默认，行为与 1.9.8 起一致）/ "
    "严格（用量统计没扫完就直接拒绝写入），保存即生效、重启按库里的值恢复；"
    "在途量拆成「已写 + 已预留」两段可查，新增 `wftp_quota_mode{mode}` 与 "
    "admitted / rejected / loose_allowed / strict_guarded 五个指标；"
    "顺带把 2.0.6 漏接保存逻辑的「告警最低等级」与「/metrics 访问令牌」补上校验与保存\n"
)


def main():
    with io.open(PATH, "r", encoding="utf-8") as fh:
        text = fh.read()
    if "配额与并发一致性**（2.0.8）" in text:
        print("README 已有 2.0.8 条目，跳过")
        return 0
    if ANCHOR not in text:
        print("[失败] README 找不到 3.12 打包链条目")
        return 1
    text = text.replace(ANCHOR, ENTRY + ANCHOR, 1)
    with io.open(PATH, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    print("README 已追加 2.0.8 条目")
    return 0


if __name__ == "__main__":
    sys.exit(main())
