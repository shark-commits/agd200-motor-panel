# -*- mode: python ; coding: utf-8 -*-
import os

from PyInstaller.utils.hooks import collect_all

HERE = SPECPATH
API = os.path.join(os.path.dirname(HERE), "api_bridge")

datas = [(os.path.join(HERE, "index.html"), ".")]
binaries = []
hiddenimports = ["agito_bridge", "pythonnet", "clr", "clr_loader"]

for pkg in ("pythonnet", "clr_loader"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    ["server.py"],
    pathex=[API],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "PyQt5", "PySide6", "webview"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

# onedir：依赖和 exe 一起放在文件夹里，启动时不解压临时目录。
# 这台机器的 %TEMP% 被改坏过，onefile 的 bootloader 建临时目录失败，
# onedir 不需要临时目录，正好绕开。
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AGD200Backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="AGD200Backend",
)
