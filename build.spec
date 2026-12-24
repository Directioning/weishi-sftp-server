# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：单文件控制台程序 WeishiFTP.exe。"""
from PyInstaller.utils.hooks import collect_submodules

datas = [
    ("app/templates", "templates"),
    ("app/static", "static"),
    ("app/data", "data"),
    ("README.md", "."),
]

hiddenimports = (
    collect_submodules("paramiko")
    + collect_submodules("cryptography")
    + collect_submodules("waitress")
    + collect_submodules("openpyxl")
    + collect_submodules("pyftpdlib")
    + [
        "win32timezone",
        "servicemanager",
        "win32serviceutil",
        "win32service",
        "win32event",
        "pywintypes",
        "jinja2.ext",
    ]
)

a = Analysis(
    ["run.py"],
    pathex=["."],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="WeishiFTP",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=["app.ico"],
    version="version_info.txt",
)
