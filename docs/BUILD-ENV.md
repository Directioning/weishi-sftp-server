# 打包工具链记录（体积对比口径）

每次发版都往这张表里加一行，体积出现同量级跳变时先比这里，再怀疑代码。

| 版本 | 解释器 | 来源 | PyInstaller | 依赖锁 | WeishiFTP.exe | Setup |
| --- | --- | --- | --- | --- | --- | --- |
| 2.1.13 | Python 3.12（旧工具链，来源未记录） | — | 6.22.3 / hooks 2026.11 | lock-312.txt | 20,302,296 | 58,428,178 |
| 2.1.14 | Python 3.12.10（embeddable amd64） | `python-3.12.10-embed-amd64.zip`（python.org 官方 embeddable 包，因 `tools\py312` 被误删后重建） | 6.22.3 / hooks 2026.11 | lock-312.txt | 19,849,014 | 57,975,753 |
| 2.1.15 | Python 3.12.10（embeddable amd64，同上） | 同上 | 6.22.3 / hooks 2026.11 | lock-312.txt | 19,851,000 | 57,976,949 |

说明：

- 2.1.14 比 2.1.13 小 453,282 字节。已核对：PyInstaller 版本、contrib hooks 版本、打包日志里收集到的
  第三方包集合**完全一致**（diff 为空），差异只能来自解释器本体（上一版的 3.12 解释器来源没有记录，
  这次是 python.org 的 3.12.10 embeddable）。功能已用 `WeishiFTP.exe --version` 与
  `tools/verify_install.py --dry-run` 验证，但体积变化当时**没有**给出「已解释」的结论。
- 从 2.1.15 起口径固定：解释器一律用 python.org 官方 embeddable 包，来源与版本写在本表里；
  `tools\py38`（3.8.10 embeddable，Win7 线）同样记录在这里。
- 同步开发目录时**禁止对 `tools` 用 `robocopy /MIR`**：会连 py38 / py312 一起删掉（2.1.14 踩过）。
