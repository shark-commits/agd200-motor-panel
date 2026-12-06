# -*- coding: utf-8 -*-
"""AGD200 手动控制面板（本地 Web）。

零依赖：只用 Python 标准库 + 项目里的 agito_bridge（pythonnet）。
启动后自动打开浏览器；后端独占一条控制器连接，页面所有按钮都走 HTTP，
避免反复建连踩 AGD200「只留一个会话槽位」的坑。

用法：
  python server.py                 # 127.0.0.1:8765，自动开浏览器
  python server.py --port 9000
  python server.py --host 0.0.0.0  # 允许手机/平板访问，注意同网段安全

接口：
  GET  /api/status
  POST /api/connect            POST /api/enable      POST /api/disable
  POST /api/jog/start          POST /api/jog/stop
  POST /api/move               POST /api/mode        POST /api/fault/clear
  POST /api/estop              POST /api/speed
"""

import argparse
from collections import deque
from datetime import datetime, timezone
import json
import os
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

def _pick_tmpdir(root):
    """挑一个能写的临时目录，并把 tempfile 与进程环境变量一起钉过去。

    本机用户环境变量里的 TEMP 被改成 C:\\AdamsTemp，那个目录当前进程写不进去。
    后果有三层：
      1. tempfile 回落到「当前工作目录」，clr_loader 建的临时目录清理时报
         WinError 5，整个 coreclr 创建失败；
      2. AAComm 内部调 .NET 的 Path.GetTempFileName()，它读进程环境变量，
         会拿着 C:\\AdamsTemp 去建文件并被拒；
      3. pycparser 的 PLY 语法表写不进 cwd，每次启动都要重新生成 LALR 表，
         几十秒起步，看起来就像连接卡死。
    所以三件事一起做：改 tempfile、改进程环境变量、把 cwd 切到可写目录。

    优先用项目内的 _runtime_tmp —— 那是打包时刚写过的目录，一定可写；
    系统临时目录放在后面兜底。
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
    """让临时目录清理失败不再拖垮主流程。

    clr_loader 建一个 TemporaryDirectory 放 runtimeconfig.json，.NET 运行时
    加载后会锁住里面的文件，退出 with 块时 cleanup() 抛
    PermissionError: [WinError 5]，异常直接把「创建 coreclr 运行时」这条
    路打断。清理失败本身无害（系统会自己回收），这里改成静默。
    """
    orig = tempfile.TemporaryDirectory

    class _QuietTemporaryDirectory(orig):
        def cleanup(self):
            try:
                super().cleanup()
            except Exception:
                pass

    tempfile.TemporaryDirectory = _QuietTemporaryDirectory


PROJECT_FALLBACK = os.path.join(os.path.expanduser("~"), "Desktop",
                                "毕业设计", "控制资料")


def _find_project_root(start):
    """从 start 逐级向上找含 api_bridge/agito_bridge.py 的目录。"""
    d = os.path.abspath(start)
    for _ in range(6):
        if os.path.isfile(os.path.join(d, "api_bridge", "agito_bridge.py")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def _locate():
    """定位 (面板目录, 控制资料目录)。

    打包成 onefile 后 __file__ 指向临时解压目录，不能用它推路径；改为从
    exe 所在目录向上找 api_bridge，找不到再用桌面的项目路径兜底。
    """
    if getattr(sys, "frozen", False):
        starts = [os.path.dirname(sys.executable)]
    else:
        starts = [os.path.dirname(os.path.abspath(__file__))]
    starts.append(PROJECT_FALLBACK)
    for start in starts:
        root = _find_project_root(start)
        if root:
            return os.path.join(root, "motor_panel"), root
    base = starts[0]
    return base, os.path.dirname(base)


_HERE, _ROOT = _locate()

# 离线控制逻辑测试不会加载 .NET / 厂商 SDK，也不应改写测试进程临时目录。
_OFFLINE_TEST = os.environ.get("AGD200_OFFLINE_TEST") == "1"

# 临时目录必须在 import agito_bridge（进而 pythonnet）之前定下来
_TMPDIR = None if _OFFLINE_TEST else _pick_tmpdir(_ROOT)
if not _OFFLINE_TEST:
    _patch_tempdir_cleanup()
if not _OFFLINE_TEST and getattr(sys, "frozen", False) and _TMPDIR:
    try:
        os.chdir(_TMPDIR)   # 让 PLY 的语法表能落盘，避免每次重算
    except Exception:
        pass

# index.html：打包后用它内置的那份，源码运行时用目录里的
_BUNDLE = getattr(sys, "_MEIPASS", None)
_HTML_DIR = (_BUNDLE if (_BUNDLE and
                         os.path.isfile(os.path.join(_BUNDLE, "index.html")))
             else _HERE)

# 必须在 import agito_bridge 之前指定：E:\PCSuite 那份与 AAMotion 9.1.1 不配套，
# Connect 会一直返回 False；用项目里同目录同版本的 AACommServer 才连得上。
_SERVER_EXE = os.path.join(_ROOT, "controller", "bin", "Debug",
                           "net10.0-windows", "AACommServer.exe")
if os.path.isfile(_SERVER_EXE):
    os.environ.setdefault("AACommServer_PATH", _SERVER_EXE)

sys.path.insert(0, os.path.join(_ROOT, "api_bridge"))
import agito_bridge as ab

# 冻结打包时模块 __file__ 在 _internal；厂商库始终使用项目根下的配套版本。
ab.DLL_DIR = os.path.join(_ROOT, "controller", "bin", "Debug", "net10.0-windows")

SPEED_MIN, SPEED_MAX = 200, 20000
DEFAULT_SPEED = 5000
SOFT_MARGIN = 500          # 点动时距软限位保留的 counts
# 动子没有抱闸，卸力后靠重力往位置变小的方向滑。所以「离最低点不超过这么多
# counts」才算停稳，可以安全卸力；超过就必须先退回去。
PARK_BAND = 3000           # 150 μm
PARK_SPEED = 4000          # 归位用的低速，别用高速冲撞
# 正向停车距离尚未在本机实测确认；默认禁止正常自动归底后卸力。
# 完成双向停车距离验证后，才可设置为 True 并填写实测容差。
PARK_VERIFIED = False
PARK_POSITION_TOLERANCE_COUNTS = 0
PARK_TARGET_OFFSET_COUNTS = 200  # 仅为待验证的初始目标偏移，不代表安全停车距离
SAMPLE_STALE_AFTER_S = 0.1
# 实测停止距离（2026-12-04，反向点动后发 AStop 到停稳）：
#   4 000 counts/s 滑 1 143，8 000 滑 2 536，16 000 滑 5 051
# 换算下来滑行时间约 0.30~0.32 s，与速度基本无关。留 1.2 倍余量。
STOP_TIME = 0.32
# 页面刷新与采集解耦。20 ms 是首轮主机采样目标，实际周期和耗时由遥测给出。
SAMPLE_PERIOD_S = 0.020
AIN_CHANNEL = 1          # AInPort[1]：力反馈用的那一路
PAGE_TIMEOUT = 2.5
CONNECT_TIMEOUT = 40     # 超过这个时长就认为会话被占，提示断电

# 速度用 AVelRef：实测 AVel[1] 在运动中固定在 -16384 或掉成 0，不是速度反馈；
# AVelRef 在指令 -8000 时读到 -7376~-12420，停止后回 -52，这才是跟随运动的那路。
def _stop_margin(v):
    """按速度算刹车距离，单位 counts。"""
    return max(300, int(abs(v) * STOP_TIME * 1.2))


def _clean_vel(v):
    """静止时 AVelRef 会残留 -50 左右的小值，显示成 0 更干净。"""
    if isinstance(v, int) and abs(v) < 200:
        return 0
    return v

STATUS_KEYS = ["APos", "AVelRef", "AMotorCurr", "APosErr", "AMotionStat",
               "AMotorOn", "AConFlt", "AControlMode", "AForce",
               "AMaxVel", "ARevPLim", "AFwdPLim"]

BUILD = str(int(time.time()))   # 服务启动时间戳，页面据此自动刷新 HTML
VERBOSE = False                 # --verbose：把每个 HTTP 请求都打到控制台


def out(msg):
    """pythonw 下 sys.stdout 是 None，直接 print 会让进程崩掉。"""
    try:
        if sys.stdout is not None:
            print(msg, flush=True)
    except Exception:
        pass


def num(raw):
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return None


class Controller:
    """独占一条会话，所有读写都串行。"""

    def __init__(self, ip):
        self.ip = ip
        self.lock = threading.RLock()
        self._park_cancel = threading.Event()
        self.ctx = None
        self.api = self.ct = self.ar = self.ctl = None
        self.connected = False
        self.jog_ev = None          # 点动看守线程的停止事件
        self.guard_msg = None       # 看守触发原因，status 取一次后清空
        self._connecting = False
        # 页面心跳：点动中浏览器一断（崩溃/断网/关标签），电机不能没人管，
        # 超过 PAGE_TIMEOUT 没轮询就自动停。只停不卸力——高处卸力会掉下去。
        self._last_poll = 0.0
        self._connect_start = 0.0
        self._connect_lock = threading.Lock()
        self._jogging = False
        # 点动用一次性 ID 绑定：按下生成、松开带着它回来。
        # 网络乱序时会出现「停止先到、启动后到」，靠 _jog_cancelled 把迟到的启动丢掉。
        self._jog_id = None
        self._jog_cancelled = set()
        self._jog_owner = None
        # 模拟输入读数缓存：读取失败时保留最后一次成功值，但标记过期，
        # 免得界面上还显示一个看起来很新的数。
        self._ain_raw = None
        self._ain_ts = 0.0
        self._ain_err = None
        self._sample_thread = None
        self._sample_stop = threading.Event()
        self._sample_seq = 0
        self._sample_latest = None
        self._sample_intervals = deque(maxlen=500)
        self._sample_missed = 0
        self._sample_failures = 0
        self._sample_last_mono = None
        threading.Thread(target=self._page_watchdog, daemon=True).start()

    # ---------- 会话 ----------
    def connect(self, force=False):
        """建连可能要 1~12 秒，不能放在 lock 里，否则页面状态请求会被一起卡住。

        控制器只保留一个客户端会话。上一次异常退出后槽位可能还占着，这时
        连接线程会一直重试，界面上永远显示「正在连接」。所以这里给个上限：
        超过 CONNECT_TIMEOUT 就放弃这次尝试并明确告诉用户去断电。
        """
        if self.connected:
            return True, "已连接"
        # 「检查是否在连接」和「标记开始连接」必须在同一把锁里，
        # 否则两个并发请求会同时通过检查、各起一个连接任务去抢唯一的会话槽位。
        with self._connect_lock:
            if self.connected:
                return True, "已连接"
            if self._connecting:
                elapsed = time.time() - self._connect_start
                return False, ("上一次连接还在进行（已 %.0f 秒）。控制器只有一个会话槽位，"
                               "等它结束再试；超过 %d 秒仍不通，就给控制器断电 5 秒再上电。"
                               % (elapsed, CONNECT_TIMEOUT))
            self._connecting = True
            self._connect_start = time.time()
        try:
            try:
                ctx = ab.session(self.ip)
                api, ct, ar, ctl, ok = ctx.__enter__()
            except Exception as exc:
                return False, "%s: %s" % (type(exc).__name__, exc)
            if not ok:
                try:
                    ctx.__exit__(None, None, None)
                except Exception:
                    pass
                return False, ab.connection_hint()
            with self.lock:
                self.ctx, self.api, self.ct, self.ar, self.ctl = ctx, api, ct, ar, ctl
                self.connected = True
                self._sample_seq = 0
                self._sample_latest = None
                self._sample_intervals.clear()
                self._sample_missed = 0
                self._sample_failures = 0
                self._sample_last_mono = None
                self._ain_raw = None
                self._ain_ts = 0.0
                self._ain_err = None
                self._sample_stop.clear()
                self._sample_thread = threading.Thread(
                    target=self._sample_loop, name="agd200-sampler", daemon=True)
                self._sample_thread.start()
            return True, "已连接 %s" % self.ip
        finally:
            self._connecting = False

    def close(self):
        self._sample_stop.set()
        worker = self._sample_thread
        if worker and worker is not threading.current_thread():
            worker.join(timeout=2.0)
            if worker.is_alive():
                return {"ok": False, "error": "采集线程未能在超时内停止，控制器会话保持打开"}
        with self.lock:
            if self.ctx is None:
                if self.connected:
                    return {"ok": False, "error": "连接状态仍为已连接，但会话句柄缺失"}
                return {"ok": True, "already_closed": True}
            try:
                self.ctx.__exit__(None, None, None)
            except Exception as exc:
                # 清理失败时保留 ctx/connected，不能向调用方谎报断连成功。
                return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
            close_status = getattr(ab, "last_session_close_result", None)
            if not callable(close_status):
                return {"ok": False, "error": "厂商桥接不支持确认控制器会话是否已释放"}
            try:
                result = close_status()
            except Exception as exc:
                return {"ok": False, "error": "读取会话释放结果失败：%s: %s" %
                        (type(exc).__name__, exc)}
            if not isinstance(result, dict) or not result.get("ok"):
                detail = result.get("error", "桥接未确认会话已释放") if isinstance(result, dict) else repr(result)
                return {"ok": False, "error": detail}
            self.ctx = None
            self.connected = False
            return {"ok": True}

    def _emergency_stop(self, reason):
        """自动停止的统一入口（页面失联 / 逼近限位 / 读不到位置）。

        必须检查 AStop 的返回值并回读运动状态，否则会误报"已停止"。
        """
        ok, resp = self.act("AStop")
        self._jogging = False
        self._jog_id = None
        if self.jog_ev is not None:
            self.jog_ev.set()
            self.jog_ev = None
        time.sleep(0.12)
        try:
            stat = self.n("AMotionStat")
        except Exception:
            stat = None
        confirmed = bool(ok) and stat == 0
        if confirmed:
            self.guard_msg = "%s，已确认停止（伺服保持开启）" % reason
        else:
            self.guard_msg = ("%s，但自动停止未确认：AStop 返回「%s」，运动状态「%s」。"
                              "动子可能仍在运动，请立刻手动处理！" % (reason, resp, stat))
        return confirmed

    def _page_watchdog(self):
        """页面失联就停点动。只发 AStop，不碰使能。"""
        while True:
            time.sleep(0.3)
            if not self._jogging:
                continue
            if time.time() - self._last_poll <= PAGE_TIMEOUT:
                continue
            try:
                done = self._emergency_stop(
                    "页面超过 %.1f 秒没有响应" % PAGE_TIMEOUT)
                print("[watchdog] 页面失联，自动停止%s" % ("已确认" if done else "未确认"),
                      flush=True)
            except Exception as exc:
                self.guard_msg = "页面失联后自动停止时出错：%s" % exc

    # ---------- 基础读写 ----------
    # AAComm 的 .NET 对象不是线程安全的：看守线程读位置、HTTP 轮询读状态、
    # 主线程发指令，三者并发会让协议错乱（实测出现过点动刚启动就被意外 AStop）。
    # 所有底层读写一律走同一把可重入锁串行化。
    def rd(self, key):
        with self.lock:
            return ab.read_value(self.api, self.ctl, key)

    def n(self, key):
        return self.rd(key).get("value")

    def act(self, cmd):
        with self.lock:
            ok, resp = ab.action(self.api, self.ctl, cmd)
        return bool(ok), str(resp).strip()

    def need(self, cmd):
        ok, resp = self.act(cmd)
        if not ok:
            raise RuntimeError("%s 被拒：%s" % (cmd, resp))
        return resp

    def call_raw(self, name, *a):
        fn = getattr(self.api, name, None)
        if fn is None:
            raise RuntimeError("API 没有 %s" % name)
        return fn(self.ctl, self.ar.A, *a)

    def call(self, name):
        return str(self.call_raw(name))

    # ---------- 状态 ----------
    def _collect_sample_locked(self):
        """一次串行采集：状态 bulk read 与 AInPort 读数共用该记录时间戳。"""
        started = time.monotonic()
        wall = time.time()
        vals = ab.bulk_read(self.api, self.ctl, STATUS_KEYS)
        if vals is not None and len(vals) == len(STATUS_KEYS):
            d = dict(zip(STATUS_KEYS, vals))
        else:
            d = {k: self.rd(k).get("value") for k in STATUS_KEYS}
        ain_err = None
        ain_read_started = time.monotonic()
        try:
            io = self.ctl.GetIO(self.ar.A)
            ain = int(getattr(io, "AInPort")[AIN_CHANNEL])
        except Exception as exc:
            ain = None
            ain_err = "%s: %s" % (type(exc).__name__, exc)
        finished = time.monotonic()
        interval = None if self._sample_last_mono is None else (started - self._sample_last_mono)
        if interval is not None and interval > 0:
            self._sample_intervals.append(interval)
            if interval > SAMPLE_PERIOD_S:
                self._sample_missed += max(0, round(interval / SAMPLE_PERIOD_S) - 1)
        self._sample_last_mono = started
        self._sample_seq += 1
        comm_ms = (finished - started) * 1000.0
        failed = ain is None or any(d.get(k) is None for k in
                                    ("APos", "AMotorOn", "AConFlt", "AMotionStat"))
        if failed:
            self._sample_failures += 1
        if ain is not None:
            self._ain_raw = ain
            self._ain_ts = wall
            self._ain_err = None
        if ain_err:
            self._ain_err = ain_err
        self._sample_latest = {
            **d,
            "ain_raw": self._ain_raw,
            # AInPort[1] is already in mV per the 2026-12-04 measured calibration.
            "ain_mv": self._ain_raw,
            "ain_ts": self._ain_ts,
            "ain_err": self._ain_err,
            "sample_seq": self._sample_seq,
            "sample_time_utc": datetime.fromtimestamp(wall, timezone.utc).isoformat(),
            "sample_mono_s": started,
            "comm_ms": round(comm_ms, 3),
            "ain_read_offset_ms": round((ain_read_started - started) * 1000.0, 3),
            "sample_failed": failed,
        }

    def _sample_loop(self):
        """独立采集节拍；所有 SDK 调用仍由 self.lock 串行化。"""
        deadline = time.monotonic()
        while not self._sample_stop.is_set():
            with self.lock:
                if not self.connected or self.ctl is None:
                    break
                try:
                    self._collect_sample_locked()
                except Exception as exc:
                    self._sample_failures += 1
                    self._ain_err = "%s: %s" % (type(exc).__name__, exc)
            deadline += SAMPLE_PERIOD_S
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                deadline = time.monotonic()
            else:
                self._sample_stop.wait(remaining)

    def status(self, jog_id=None):
        """jog_id 匹配当前点动时才续心跳。

        这样第二个页面（或任何别的轮询）没法替发起者"保命"，
        发起页面一关，点动照样会被看门狗停掉。
        """
        if self._jog_id is None or (jog_id is not None and jog_id == self._jog_id):
            self._last_poll = time.time()
        with self.lock:
            if not self.connected:
                return {"connected": False, "error": "未连接控制器"}
            d = self._sample_latest or {}
            intervals = sorted(self._sample_intervals)
            if intervals:
                p95 = intervals[min(len(intervals) - 1, int((len(intervals) - 1) * 0.95))]
                interval_mean = sum(intervals) / len(intervals)
            else:
                p95 = interval_mean = None
            ain_age_s = None if self._ain_ts <= 0 else max(0.0, time.time() - self._ain_ts)
            ain_stale = (bool(self._ain_err) or self._ain_raw is None
                         or ain_age_s is None or ain_age_s > SAMPLE_STALE_AFTER_S)
            fault = d.get("AConFlt")
            pos = d.get("APos")
            rev, fwd = d.get("ARevPLim"), d.get("AFwdPLim")
            outside = (pos is not None and
                       ((rev is not None and pos < rev) or (fwd is not None and pos > fwd)))
            guard, self.guard_msg = self.guard_msg, None
            return {
                "connected": True,
                "build": BUILD,
                "pos": pos,
                "outside_limit": outside,
                "guard": guard,
                "vel": _clean_vel(d.get("AVelRef")),
                "curr": d.get("AMotorCurr"),
                "pos_err": d.get("APosErr"),
                "motion": d.get("AMotionStat"),
                "motor": d.get("AMotorOn"),
                "fault": fault,
                "fault_text": "故障状态未知" if fault is None else (ab.CONFLT_TEXT.get(fault, "未收录") if fault else "无故障"),
                "mode": d.get("AControlMode"),
                "force": d.get("AForce"),
                "maxvel": d.get("AMaxVel"),
                "rev": rev,
                "fwd": fwd,
                "park_verified": PARK_VERIFIED,
                "park_tolerance_counts": PARK_POSITION_TOLERANCE_COUNTS,
                "park_confirmed": self._park_confirmed(None if pos is None or fwd is None else fwd - pos),
                "ain_raw": self._ain_raw,
                "ain_mv": d.get("ain_mv"),
                "ain_ts": self._ain_ts,
                "ain_age_ms": None if ain_age_s is None else round(ain_age_s * 1000, 1),
                "ain_stale": ain_stale,
                "ain_err": self._ain_err,
                "sample_seq": d.get("sample_seq"),
                "sample_time_utc": d.get("sample_time_utc"),
                "sample_mono_s": d.get("sample_mono_s"),
                "sample_age_ms": (None if d.get("sample_mono_s") is None else
                                  round((time.monotonic() - d["sample_mono_s"]) * 1000, 1)),
                "comm_ms": d.get("comm_ms"),
                "ain_read_offset_ms": d.get("ain_read_offset_ms"),
                "sample_failed": d.get("sample_failed"),
                "sample_interval_ms_mean": (None if interval_mean is None else round(interval_mean * 1000, 2)),
                "sample_interval_ms_p95": (None if p95 is None else round(p95 * 1000, 2)),
                "sample_missed_periods": self._sample_missed,
                "sample_failures": self._sample_failures,
            }

    def guard_motion(self):
        if self.n("AMotorOn") != 1:
            raise RuntimeError("伺服未开启，先点「伺服开」")
        fault = self.n("AConFlt")
        if fault is None:
            raise RuntimeError("读不到故障状态，不能启动运动")
        if fault:
            raise RuntimeError("当前故障 %d，先清故障" % fault)

    # ---------- 动作 ----------
    def enable(self):
        with self.lock:
            self.need("AMotorOn=1")
            time.sleep(0.45)
            fault = self.n("AConFlt") or 0
            on = self.n("AMotorOn")
            if fault:
                self.act("AMotorOn=0")
                raise RuntimeError("使能失败，报 %d（%s）"
                                   % (fault, ab.CONFLT_TEXT.get(fault, "未收录")))
            if on != 1:
                raise RuntimeError("使能未生效，AMotorOn=%s" % on)
            return {"motor": 1, "pos": self.n("APos")}

    def _park_gap(self):
        """当前位置离「最下方」还有多少 counts。

        这台是音圈直驱、动子朝下压、没有抱闸：位置增大 = 往下压 = 往最下方。
        所以最下方是正向限位那一端（探针顶在工件/挡块上），不是反向。
        读不到返回 None。
        """
        pos = self.n("APos")
        rev = self.n("ARevPLim")
        fwd = self.n("AFwdPLim")
        if pos is None or rev is None or fwd is None:
            return None, pos, fwd
        if not (rev <= pos <= fwd):
            return None, pos, fwd
        return fwd - pos, pos, fwd

    @staticmethod
    def _park_confirmed(gap):
        return bool(PARK_VERIFIED and gap is not None
                    and 0 <= gap <= PARK_POSITION_TOLERANCE_COUNTS)

    @staticmethod
    def _require_park_validation():
        if not PARK_VERIFIED:
            raise RuntimeError("正向归底停车距离尚未完成实测验证，正常卸力已锁定")

    def disable(self):
        """卸力。高处卸力动子会自由下落，所以先检查是不是停在最低处。"""
        with self.lock:
            self._stop_watch()
            motor = self.n("AMotorOn")
            if motor is None:
                raise RuntimeError("读不到伺服状态，不能确认卸力状态")
            if motor == 0:
                return {"motor": 0, "pos": self.n("APos"), "already_disabled": True}
            gap, pos, rev = self._park_gap()
            if gap is None:
                raise RuntimeError("位置未知或超出软限位，不能卸力")
            self._require_park_validation()
            if self.n("AMotionStat") != 0:
                raise RuntimeError("无法确认电机已停止，不能卸力")
            if not self._park_confirmed(gap):
                raise RuntimeError(
                    "位置 %d 距正向限位 %d counts，不满足已验证停车容差，禁止卸力。"
                    % (pos, gap))
            self.need("AMotorOn=0")
            time.sleep(0.25)
            motor_after = self.n("AMotorOn")
            if motor_after != 0:
                raise RuntimeError("伺服关闭未确认，AMotorOn=%s" % motor_after)
            return {"motor": motor_after, "pos": self.n("APos")}

    def _move_to_bottom(self):
        """低速压到最下方（不卸力），返回最终位置。"""
        self._require_park_validation()
        gap, pos, fwd = self._park_gap()
        if gap is None:
            raise RuntimeError("位置未知或超出软限位")
        if self._park_confirmed(gap):
            return pos

        # 归位期间急停请求先设置事件；每次读写仍由同一把锁串行。
        target = fwd - PARK_TARGET_OFFSET_COUNTS
        self._stop_watch()
        self.need("AMotionMode=0")
        self.need("ASpeed=%d" % PARK_SPEED)
        self.need("ABegin")
        reached = False
        failure = None
        try:
            deadline = time.monotonic() + 90
            missed = 0
            while time.monotonic() < deadline:
                if self._park_cancel.wait(0.1):
                    failure = "归位已被急停中断"
                    break
                now = self.n("APos")
                if now is None:
                    missed += 1
                    if missed >= 3:
                        failure = "归位中连续读不到位置"
                        break
                    continue
                missed = 0
                if now >= target:
                    reached = True
                    break
            if not reached and failure is None:
                failure = "归位超时，未到达目标"
        finally:
            stopped, response = self.act("AStop")
            time.sleep(0.25)
        if not stopped:
            raise RuntimeError("归位停止命令未确认：%s" % response)
        if self.n("AMotionStat") != 0:
            raise RuntimeError("归位后无法确认电机已停止")
        if failure or self._park_cancel.is_set():
            raise RuntimeError(failure or "归位已被急停中断")
        gap, final, _ = self._park_gap()
        if not self._park_confirmed(gap):
            raise RuntimeError("归位后位置未落入已验证停车容差，禁止卸力")
        return final

    def park_and_disable(self):
        """低速压到最下方，再卸力。"""
        with self.lock:
            on = self.n("AMotorOn")
            if on is None:
                raise RuntimeError("读不到伺服状态，无法确认是否已经卸力")
            if on == 0:
                return {"parked": False, "moved": False, "pos": self.n("APos"),
                        "motor": 0, "note": "伺服已经关闭"}
            gap, pos, fwd = self._park_gap()
            if gap is None:
                raise RuntimeError("位置未知或超出软限位")
            self._require_park_validation()

            # 已经停在最下方：不需要再接伺服，直接确认即可
            if self._park_confirmed(gap):
                on = self.n("AMotorOn")
                if on is None:
                    raise RuntimeError("读不到伺服状态，无法确认是否已经卸力")
                if self.n("AMotionStat") != 0:
                    raise RuntimeError("无法确认电机已停止，不能卸力")
                if on == 1:
                    self.need("AMotorOn=0")
                    time.sleep(0.25)
                motor = self.n("AMotorOn")
                if motor != 0:
                    raise RuntimeError("无法确认伺服已关闭")
                return {"parked": True, "moved": False,
                        "pos": pos, "motor": motor,
                        "note": "已经在最下方"}

            self.guard_motion()
            self._park_cancel.clear()
            final = self._move_to_bottom()
            self.need("AMotorOn=0")
            time.sleep(0.25)
            motor = self.n("AMotorOn")
            if motor != 0:
                raise RuntimeError("归位后无法确认伺服已关闭，AMotorOn=%s" % motor)
            return {"parked": True, "moved": True,
                    "from": pos, "pos": final,
                    "motor": self.n("AMotorOn")}

    def _stop_watch(self):
        if self.jog_ev is not None:
            self.jog_ev.set()
            self.jog_ev = None

    def _jog_watch(self, v, rev, fwd, ev, jog_id=None):
        """点动看守：Jog 不吃软限位，只能自己盯着。

        只检查「正在走的方向」前方那道限位——位置已经越界时，反向走回来
        不能被立刻掐断。
        """
        margin = _stop_margin(v)
        missed = 0
        while not ev.is_set():
            pos = self.n("APos")
            if pos is None:
                missed += 1
                if missed >= 3:
                    self._emergency_stop("点动中连续读不到位置，为防止失控")
                    return
            else:
                missed = 0
                hit = None
                if v > 0 and fwd is not None and pos >= fwd - margin:
                    hit = ("正向", fwd)
                elif v < 0 and rev is not None and pos <= rev + margin:
                    hit = ("反向", rev)
                if hit:
                    self._emergency_stop("点动接近%s软限位 %d（位置 %d）"
                                         % (hit[0], hit[1], pos))
                    return
            time.sleep(0.06)

    def jog_start(self, direction, speed, jog_id=None):
        """启动点动。jog_id 由页面按下时生成，用于丢弃乱序的迟到请求。"""
        with self.lock:
            self.guard_motion()

            # 这个 ID 已经先收到过停止（请求乱序），不能再启动
            if jog_id is not None and jog_id in self._jog_cancelled:
                self._jog_cancelled.discard(jog_id)
                raise RuntimeError("这次点动已被取消（停止请求先到了），没有启动")

            speed = max(SPEED_MIN, min(int(speed), SPEED_MAX))
            v = speed if direction > 0 else -speed

            # 启动前必须读到有效位置和两个软限位，否则宁可不启动
            pos = self.n("APos")
            rev = self.n("ARevPLim")
            fwd = self.n("AFwdPLim")
            if pos is None or rev is None or fwd is None:
                raise RuntimeError(
                    "读不到位置或软限位（位置=%s 反向=%s 正向=%s），不能启动点动"
                    % (pos, rev, fwd))

            margin = _stop_margin(v)
            if v > 0 and pos > fwd - margin:
                raise RuntimeError(
                    "离正向软限位 %s 只剩 %d counts，以 %d counts/s 停下会滑约 %d，"
                    "不允许启动（位置 %s）" % (fwd, fwd - pos, abs(v), margin, pos))
            if v < 0 and pos < rev + margin:
                raise RuntimeError(
                    "离反向软限位 %s 只剩 %d counts，以 %d counts/s 停下会滑约 %d，"
                    "不允许启动（位置 %s）" % (rev, pos - rev, abs(v), margin, pos))

            # 上一个点动如果还在跑，先停掉（同一时刻只允许一个）
            if self._jog_id is not None and self._jog_id != jog_id:
                self.act("AStop")
                time.sleep(0.1)

            self._stop_watch()
            self.need("AMotionMode=0")
            self.need("ASpeed=%d" % v)
            self.need("ABegin")

            self._jog_id = jog_id
            self._jog_owner = jog_id
            self._last_poll = time.time()   # 给页面一个心跳宽限
            self._jogging = True
            self.jog_ev = threading.Event()
            threading.Thread(target=self._jog_watch,
                             args=(v, rev, fwd, self.jog_ev, jog_id),
                             daemon=True).start()
            return {"speed": v, "id": jog_id, "from": pos}

    def jog_stop(self, jog_id=None):
        """停止点动，三种结果分开报告。

        accepted：停止请求已收到
        stopped：确认已经停下（运动状态回到 0）
        只有 stopped 为真才算真停下，界面据此显示「已停止」而不是「停止中」。
        """
        with self.lock:
            if jog_id is not None and self._jog_id != jog_id:
                # 不是当前这次点动：记下来，挡住可能迟到的启动
                self._jog_cancelled.add(jog_id)
                if len(self._jog_cancelled) > 32:
                    self._jog_cancelled = set(list(self._jog_cancelled)[-16:])
                # 可能是"从没启动过"，也可能是"看守已自动停掉"，两者都无需再停
                note = "该点动已结束或未启动，不会有动作"
                return {"accepted": True, "stopped": True, "note": note,
                        "pos": self.n("APos")}

            self._jog_id = None
            self._jogging = False
            self._stop_watch()

            ok, resp = self.act("AStop")
            if not ok:
                return {"accepted": True, "stopped": False,
                        "reason": "停止命令被驱动器拒绝：%s" % resp,
                        "pos": self.n("APos")}

            # 回读运动状态，确认真的停了
            pos = None
            for _ in range(12):
                time.sleep(0.06)
                stat = self.n("AMotionStat")
                pos = self.n("APos")
                if stat == 0:
                    return {"accepted": True, "stopped": True, "pos": pos}
            return {"accepted": True, "stopped": False,
                    "reason": "停止命令已发出，但 %0.2f 秒后仍在运动（AMotionStat=%s）"
                              % (12 * 0.06, stat),
                    "pos": pos}

    def move(self, target, speed):
        with self.lock:
            self.guard_motion()
            rev, fwd = self.n("ARevPLim"), self.n("AFwdPLim")
            target = int(target)
            if rev is not None and target < rev + SOFT_MARGIN:
                raise RuntimeError("目标 %d 超出反向软限位 %s" % (target, rev))
            if fwd is not None and target > fwd - SOFT_MARGIN:
                raise RuntimeError("目标 %d 超出正向软限位 %s" % (target, fwd))
            speed = max(SPEED_MIN, min(int(speed), SPEED_MAX))
            self.need("AMotionMode=1")
            self.need("ASpeed=%d" % speed)
            self.need("AAbsTrgt=%d" % target)
            self.need("ABegin")
            return {"target": target, "speed": speed, "from": self.n("APos")}

    def set_mode(self, mode):
        table = {"pos": "GoToPosMode", "curr": "GoToCurrMode",
                 "force": "GoToForceMode"}
        if mode not in table:
            raise RuntimeError("未知模式 %s" % mode)
        with self.lock:
            motor = self.n("AMotorOn")
            if motor not in (0, 1):
                raise RuntimeError("读不到伺服状态，不能切换模式")
            was_on = motor == 1
            if was_on:
                # 换模式必须先卸力；高处卸力会掉下来，所以先退回最低点
                gap, _, _ = self._park_gap()
                if gap is None:
                    raise RuntimeError("位置未知或超出软限位，不能切换模式")
                self._require_park_validation()
                if not self._park_confirmed(gap):
                    self._park_cancel.clear()
                    self._move_to_bottom()
                if self.n("AMotionStat") != 0:
                    raise RuntimeError("无法确认电机已停止，不能切换模式")
                self.need("AMotorOn=0")
                time.sleep(0.25)
            ret = self.call(table[mode])
            time.sleep(0.25)
            fault_before = self.n("AConFlt") or 0
            enabled = False
            if was_on and not fault_before:
                self.act("AMotorOn=1")
                time.sleep(0.45)
                enabled = self.n("AMotorOn") == 1
            fault = self.n("AConFlt") or 0
            out = {"mode": mode, "return": ret, "fault": fault,
                   "fault_text": ab.CONFLT_TEXT.get(fault, "未收录") if fault else "无故障",
                   "motor": self.n("AMotorOn"), "enabled_again": enabled}
            if fault:
                out["warning"] = ("切到 %s 后报 %d。%s" %
                                  (mode, fault, ab.CONFLT_TEXT.get(fault, "")))
                self.act("AMotorOn=0")
            return out

    def clear_fault(self):
        with self.lock:
            before = self.n("AConFlt") or 0
            steps = []
            if before == 0:
                return {"before": 0, "after": 0, "note": "无故障"}
            ok, resp = self.act("AClearFlt")
            steps.append({"cmd": "AClearFlt", "ok": ok, "response": resp})
            time.sleep(0.2)
            after = self.n("AConFlt") or 0
            if after:
                self.act("AMotorOn=1")
                time.sleep(0.4)
                self.act("AMotorOn=0")
                time.sleep(0.3)
                steps.append({"cmd": "AMotorOn=1 → 0", "ok": True})
                after = self.n("AConFlt") or 0
            return {"before": before, "after": after, "steps": steps}

    def zero(self):
        """把当前位置设为 0，软限位同步平移。

        SetPosition 有一条禁止条件：新值必须落在 RevPLim~FwdPLim 之内，
        所以不能直接设 0——先把上下限一起挪到以当前位置为零点，
        再写 SetPosition。失败就回滚限位。
        """
        with self.lock:
            if self.n("AMotionStat") != 0:
                raise RuntimeError("电机还在运动，停稳后再调零")
            pos = self.n("APos")
            rev, fwd = self.n("ARevPLim"), self.n("AFwdPLim")
            if pos is None or rev is None or fwd is None:
                raise RuntimeError("读不到位置或软限位")
            if not self._park_confirmed(fwd - pos):
                raise RuntimeError("停车距离尚未验证或当前位置不满足停车判据，禁止调零")
            if not (rev <= pos <= fwd):
                raise RuntimeError("当前位置 %d 已在软限位 %d ~ %d 之外，"
                                   "先退回到范围内再调零" % (pos, rev, fwd))
            if pos == 0:
                return {"zeroed": True, "old_pos": 0, "pos": 0,
                        "rev": rev, "fwd": fwd, "note": "已经是零点"}
            new_rev, new_fwd = rev - pos, fwd - pos
            self.need("ARevPLim=%d" % new_rev)
            self.need("AFwdPLim=%d" % new_fwd)
            time.sleep(0.15)
            try:
                ok = bool(self.call_raw("SetPosition", 0))
            except Exception:
                ok = False
            time.sleep(0.25)
            now = self.n("APos")
            if not ok or now is None or abs(now) > 5:
                self.act("ARevPLim=%d" % rev)
                self.act("AFwdPLim=%d" % fwd)
                raise RuntimeError("调零失败（位置读回 %s），软限位已回滚" % now)
            return {"zeroed": True, "old_pos": pos, "pos": now,
                    "rev": self.n("ARevPLim"), "fwd": self.n("AFwdPLim")}

    def estop(self):
        """急停：不再等归位，立刻断力。

        高处断力动子会往下掉，但急停的语义就是「马上停」，只能事后提示。
        """
        with self.lock:
            self._stop_watch()
            ok1, r1 = self.act("AStop")
            ok2, r2 = self.act("AMotorOn=0")
            gap, pos, _ = self._park_gap()
            time.sleep(0.12)
            motion_after = self.n("AMotionStat")
            motor_after = self.n("AMotorOn")
            out = {"stop": r1, "disable": r2,
                   "stop_confirmed": ok1 and motion_after == 0,
                   "disable_confirmed": ok2 and motor_after == 0,
                   "ok": ok1 and ok2 and motion_after == 0 and motor_after == 0,
                   "motion_after": motion_after, "motor_after": motor_after,
                   "pos": pos, "fault": self.n("AConFlt")}
            if gap is None or gap > PARK_BAND:
                out["warning"] = ("位置 %s 不在最低点，断力后动子可能因重力下落"
                                  % pos)
            if not out["ok"]:
                out["error"] = "急停后的停止/失能状态未全部确认，请立即检查设备"
            return out

    def shutdown(self):
        """关窗口时调用：先把动子压到最下方再卸力，返回是否确认完成。

        只有确认卸力成功才允许窗口退出；失败时窗口留着，把原因显示出来。
        """
        with self.lock:
            out = {"parked": False, "disabled": False, "ok": False}
            try:
                pos = self.n("APos")
                fwd = self.n("AFwdPLim")
                out["pos_before"] = pos
                gap = None if (pos is None or fwd is None) else fwd - pos
                out["gap"] = gap

                on = self.n("AMotorOn")
                if on is None:
                    # 读不到就不能猜"已经卸力了"，否则关窗口时电机会带着力被丢下
                    out["error"] = ("读不到伺服状态（AMotorOn），无法确认是否已经卸力，"
                                    "先不要关窗口")
                    return out
                if on == 1:
                    if gap is None:
                        out["error"] = "位置未知或超出软限位，无法判断停车位置"
                        return out
                    try:
                        self._require_park_validation()
                    except RuntimeError as exc:
                        out["error"] = str(exc)
                        return out
                    if not self._park_confirmed(gap):
                        out["moved_to_bottom"] = True
                        self._park_cancel.clear()
                        self._move_to_bottom()
                        out["parked"] = True
                    else:
                        out["moved_to_bottom"] = False
                        out["parked"] = True
                    if self.n("AMotionStat") != 0:
                        raise RuntimeError("无法确认电机已停止，不能卸力")
                    self.need("AMotorOn=0")
                    time.sleep(0.3)
                    motor_after = self.n("AMotorOn")
                    out["disabled"] = motor_after == 0
                    if not out["disabled"]:
                        raise RuntimeError("卸力未确认，AMotorOn=%s" % motor_after)
                else:
                    out["parked"] = True
                    out["disabled"] = True

                out["pos_after"] = self.n("APos")
                out["ok"] = bool(out["parked"] and out["disabled"])
                if not out["ok"]:
                    out["error"] = "卸力后回读 AMotorOn=%s" % self.n("AMotorOn")
            except Exception as exc:
                out["error"] = "%s: %s" % (type(exc).__name__, exc)
            return out

    def set_speed(self, speed):
        with self.lock:
            speed = max(SPEED_MIN, min(int(speed), SPEED_MAX))
            self.need("AMaxVel=%d" % speed)
            return {"maxvel": self.n("AMaxVel")}


CTRL = None


def _serve_forever_safe(srv):
    """A console shutdown only exits after controller-session release is confirmed."""
    while True:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            out("收到控制台退出请求")
        try:
            result = CTRL.close()
        except Exception as exc:
            result = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}
        if isinstance(result, dict) and result.get("ok"):
            out("控制器会话已确认释放，后端退出")
            return True
        detail = result.get("error", "关闭函数未确认成功") if isinstance(result, dict) else repr(result)
        out("控制器会话未确认释放，后端继续运行并保持监听：%s" % detail)


class Handler(BaseHTTPRequestHandler):
    server_version = "AGD200Panel/1.0"
    # 默认 HTTP/1.0 每次请求都新建 TCP 连接，浏览器 400 ms 轮询会明显发卡。
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *a):
        if sys.stderr is None:      # pythonw
            return
        msg = fmt % a
        # 页面每 200 ms 轮询一次，200 全打会把控制台刷满；异常状态仍然保留。
        if not VERBOSE and " 200 " in msg:
            return
        try:
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
        except Exception:
            pass

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, name):
        path = os.path.join(_HTML_DIR, name)
        if not os.path.isfile(path):
            return self._json({"error": "缺少 %s" % name}, 500)
        data = open(path, "rb").read()
        self.send_response(200)
        ctype = "text/html; charset=utf-8" if name.endswith(".html") else "application/octet-stream"
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            return self._file("index.html")
        if p == "/api/status":
            try:
                jog_id = None
                for kv in urlparse(self.path).query.split("&"):
                    if kv.startswith("id="):
                        jog_id = kv[3:] or None
                return self._json(CTRL.status(jog_id=jog_id))
            except Exception as exc:
                return self._json({"connected": False,
                                   "error": "%s: %s" % (type(exc).__name__, exc)})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        p = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            body = {}
        if p == "/api/estop":
            CTRL._park_cancel.set()
        try:
            return self._json(self.dispatch(p, body))
        except RuntimeError as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        except Exception as exc:
            return self._json({"ok": False,
                               "error": "%s: %s" % (type(exc).__name__, exc)}, 500)

    @staticmethod
    def _spawn_backend_exit():
        """先回 HTTP，再确认释放控制器会话，最后结束后端进程。

        会话释放失败时保留后端，让宿主的等待超时路径阻止窗口退出。
        """
        def _bye():
            time.sleep(0.7)
            try:
                result = CTRL.close()
            except Exception as exc:
                out("后端退出中断：关闭控制器会话时异常：%s: %s" %
                    (type(exc).__name__, exc))
                return
            if not isinstance(result, dict) or not result.get("ok"):
                detail = result.get("error", "关闭函数未确认成功") if isinstance(result, dict) else repr(result)
                out("后端退出中断：控制器会话未确认释放：%s" % detail)
                return
            os._exit(0)

        worker = threading.Thread(target=_bye, name="agd200-backend-exit", daemon=True)
        worker.start()
        return worker

    def dispatch(self, p, body):
        if p == "/api/connect":
            ok, msg = CTRL.connect(force=bool(body.get("force")))
            return {"ok": ok, "message": msg}
        if p == "/api/shutdown":
            # 建连线程尚未返回时，不能把“尚未 connected”误当成“没有会话”，
            # 否则后端退出可能与建连竞态，造成控制器会话未释放。
            if CTRL._connecting:
                return {"ok": False,
                        "error": "控制器仍在建连，暂不能安全退出；请等待连接状态确定后重试"}
            # 确认没有控制器会话时无需归位，可释放后端并退出。
            if not CTRL.connected:
                out = {"ok": True, "skipped": True,
                       "note": "未连接控制器，无需归位",
                       "backend_pid": os.getpid()}
                self._spawn_backend_exit()
                return out
            out = CTRL.shutdown()
            if out.get("ok"):
                out["will_exit"] = True
                out["backend_pid"] = os.getpid()
                self._spawn_backend_exit()
            return out
        if not CTRL.connected:
            return {"ok": False, "error": "未连接控制器"}
        if p == "/api/enable":
            return dict(CTRL.enable(), ok=True)
        if p == "/api/disable":
            return dict(CTRL.disable(), ok=True)
        if p == "/api/park":
            return dict(CTRL.park_and_disable(), ok=True)
        if p == "/api/jog/start":
            return dict(CTRL.jog_start(int(body.get("dir", 1)),
                                       int(body.get("speed", DEFAULT_SPEED)),
                                       jog_id=body.get("id")), ok=True)
        if p == "/api/jog/stop":
            out = CTRL.jog_stop(jog_id=body.get("id"))
            out["ok"] = True
            return out
        if p == "/api/move":
            return dict(CTRL.move(int(body["pos"]), int(body.get("speed", DEFAULT_SPEED))),
                        ok=True)
        if p == "/api/mode":
            return dict(CTRL.set_mode(str(body.get("mode", "pos"))), ok=True)
        if p == "/api/fault/clear":
            return dict(CTRL.clear_fault(), ok=True)
        if p == "/api/zero":
            return dict(CTRL.zero(), ok=True)
        if p == "/api/estop":
            return CTRL.estop()
        if p == "/api/speed":
            return dict(CTRL.set_speed(int(body.get("speed", DEFAULT_SPEED))), ok=True)
        return {"ok": False, "error": "not found"}


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--ip", default=ab.DEFAULT_IP, help="控制器 IP")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--verbose", action="store_true", help="打印每个 HTTP 请求")
    args = ap.parse_args()

    global CTRL, VERBOSE
    CTRL = Controller(args.ip)
    VERBOSE = args.verbose

    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    url = "http://%s:%d" % ("127.0.0.1" if args.host == "0.0.0.0" else args.host,
                            args.port)
    out("面板已启动：%s" % url)
    out("正在连接控制器 %s …" % args.ip)

    def warmup():
        ok, msg = CTRL.connect()
        out(("连接成功：" if ok else "连接失败：") + msg)
        if not ok:
            out("页面里点「重连」可再试。")

    # 后台建连：先让页面能打开，连接过程不挡 HTTP。
    threading.Thread(target=warmup, daemon=True).start()
    if not args.no_browser:
        threading.Thread(target=lambda: (time.sleep(0.8), webbrowser.open(url)),
                         daemon=True).start()
    try:
        _serve_forever_safe(srv)
    finally:
        srv.server_close()


if __name__ == "__main__":
    sys.exit(main())
