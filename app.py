# -*- coding: utf-8 -*-
"""AGD200 控制面板 · 原生窗口入口。

进程结构（刻意分成两个）：
  · 窗口进程（本文件）：pythonnet 加载 .NET Framework CLR → pywebview → WinForms
    + WebView2 渲染。任务栏独立图标，没有地址栏和标签页。
  · 后端进程（server.py）：pythonnet 加载 coreclr，跑控制器连接和 HTTP 服务。

为什么不能合成一个进程：一个进程只能挂一个 CLR。控制器那套 DLL 是 .NET 8
（coreclr），WinForms 要 .NET Framework（netfx），同进程必然一边起不来。

开发运行：python app.py
打包：见 build_exe.py
"""

import os
import socket
import subprocess
import sys
import tempfile
import time

def _pick_tmpdir(root):
    """挑一个能写的临时目录，同时改 tempfile 与进程环境变量。

    原因详见 server.py 同名函数：本机 %TEMP% 指向的目录不可写，会连带
    让 .NET 的 GetTempFileName 和 pycparser 的语法表缓存一起失败。
    """
    for cand in (os.path.join(root, "motor_panel", "_runtime_tmp"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Temp"),
                 os.path.join(os.path.expanduser("~"), "AppData", "Local", "Temp")):
        if not cand:
            continue
        try:
            os.makedirs(cand, exist_ok=True)
        except Exception:
            continue
        tempfile.tempdir = cand
        os.environ["TEMP"] = cand
        os.environ["TMP"] = cand
        return cand
    return None


def _patch_tempdir_cleanup():
    """clr_loader 清理临时目录失败会连带把 .NET 运行时创建打断，这里静默。"""
    orig = tempfile.TemporaryDirectory

    class _QuietTemporaryDirectory(orig):
        def cleanup(self):
            try:
                super().cleanup()
            except Exception:
                pass

    tempfile.TemporaryDirectory = _QuietTemporaryDirectory


PORT = 8080
TITLE = "AGD200 控制面板"


def _app_dir():
    """后端文件所在目录。

    打包成 onefile 后 __file__ 指向临时解压目录，那里没有 server.py；
    优先用 exe 同目录，其次回落到源码目录。
    """
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
        if os.path.isfile(os.path.join(base, "server.py")):
            return base
        fallback = os.path.join(os.path.expanduser("~"), "Desktop", "毕业设计",
                                "控制资料", "motor_panel")
        if os.path.isfile(os.path.join(fallback, "server.py")):
            return fallback
        return base
    return os.path.dirname(os.path.abspath(__file__))


_HERE = _app_dir()

# 临时目录在加载 .NET 之前定好
_TMPDIR = _pick_tmpdir(os.path.dirname(_HERE) if _HERE else os.getcwd())
_patch_tempdir_cleanup()
if getattr(sys, "frozen", False) and _TMPDIR:
    try:
        os.chdir(_TMPDIR)
    except Exception:
        pass


def port_open(port, timeout=0.25):
    try:
        socket.create_connection(("127.0.0.1", port), timeout).close()
        return True
    except OSError:
        return False


def backend_cmd():
    """后端解释器。

    打包成 exe 后 sys.executable 就是 exe 自己，不能再当 python 用；这里按
    优先级找：随包附带的 _runtime/python.exe → 本机已装 pythonnet 的解释器。
    """
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
        for cand in (
            os.path.join(base, "_runtime", "python.exe"),
            os.path.join(os.path.expanduser("~"), ".workbuddy", "binaries",
                         "python", "versions", "3.13.12", "python.exe"),
        ):
            if os.path.isfile(cand):
                return cand
        return "python"
    return sys.executable


def backend_exe():
    """优先用打包好的后端 exe，省掉对 python 解释器的依赖。"""
    cands = [os.path.join(os.path.dirname(os.path.abspath(sys.executable)),
                          "AGD200Backend.exe")] if getattr(sys, "frozen", False) else []
    cands += [
        os.path.join(_HERE, "AGD200Backend.exe"),
        # onedir 版本：exe 在 dist/AGD200Backend/ 里面
        os.path.join(_HERE, "dist", "AGD200Backend", "AGD200Backend.exe"),
        os.path.join(_HERE, "dist", "AGD200Backend.exe"),
    ]
    for cand in cands:
        if os.path.isfile(cand):
            return cand
    return None


def start_backend():
    if port_open(PORT):
        return None
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    exe = backend_exe()
    cmd = ([exe] if exe else
           [backend_cmd(), os.path.join(_HERE, "server.py")])
    return subprocess.Popen(
        cmd + ["--no-browser", "--port", str(PORT)],
        cwd=_HERE, creationflags=flags,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def main():
    backend = start_backend()
    for _ in range(100):
        if port_open(PORT):
            break
        time.sleep(0.1)

    # 必须在 import webview 之前初始化 CLR，否则 winforms 后端拿到的 clr 是空壳。
    #
    # 原来用 load("netfx") 走 .NET Framework，但 pythonnet 3.x 的
    # Python.Runtime.dll 是 netstandard2.0 构建，在 netfx 上加载得到
    # 「Failed to resolve Python.Runtime.Loader.Initialize」。
    # 改成 coreclr + Microsoft.WindowsDesktop 运行时：WinForms 在 .NET 8 里
    # 属于 WindowsDesktop 共享框架，用 runtimeconfig 显式声明即可。
    from pythonnet import load

    cfg = os.path.join(_HERE, "winforms.runtimeconfig.json")
    if os.path.isfile(cfg):
        load("coreclr", runtime_config=cfg)
    else:
        load("netfx")

    import webview

    webview.create_window(
        TITLE, "http://127.0.0.1:%d" % PORT,
        width=1200, height=820, min_size=(940, 640),
        background_color="#0e1014",
    )
    webview.start(gui="winforms")

    if backend is not None:
        backend.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
