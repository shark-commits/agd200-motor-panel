# -*- coding: utf-8 -*-
"""点动状态机的离线测试：不连控制器，用假数据覆盖乱序/读数丢失/停止失败。

跑法：python _test_jog_logic.py
"""

import sys
import time
import types
import os

# 离线回归测试只验证控制逻辑，不加载 pythonnet、.NET CLR 或厂商 SDK。
os.environ["AGD200_OFFLINE_TEST"] = "1"
fake_bridge = types.ModuleType("agito_bridge")
fake_bridge.DEFAULT_IP = "127.0.0.1"
fake_bridge.CONFLT_TEXT = {0: "无故障"}
fake_bridge.session = lambda *_args, **_kwargs: None
fake_bridge.connection_hint = lambda: "离线测试桥接"
fake_bridge.read_value = lambda *_args, **_kwargs: {"value": None, "raw": "offline"}
fake_bridge.action = lambda *_args, **_kwargs: (False, "离线测试未配置命令")
fake_bridge.bulk_read = lambda *_args, **_kwargs: []
fake_bridge._close_result = {"ok": True}
fake_bridge.last_session_close_result = lambda: dict(fake_bridge._close_result)
sys.modules["agito_bridge"] = fake_bridge

import server as S


class Fake:
    """模拟控制器返回。"""

    def __init__(self):
        self.pos = 0
        self.rev = -100000
        self.fwd = 60
        self.motor = 1
        self.stat = 0
        self.vel = 0
        self.read_fail = False       # 读位置失败
        self.reject_stop = False     # AStop 被拒
        self.ignore_stop = False     # AStop 了但还在动
        self.ain = 17                # 模拟输入工程单位 mV
        self.ain_fail = False        # GetIO 读失败
        self.reject_disable = False  # AMotorOn=0 被拒
        self.ignore_disable = False  # 命令接受但伺服仍使能
        self.move_target = None      # ABegin 后逐步靠向这个位置
        self.actions = []


class FakeCtl:
    """只实现模拟输入需要的 GetIO 接口。"""

    def __init__(self, outer):
        self.outer = outer

    def GetIO(self, axis):
        outer = self.outer

        class Port:
            def __getitem__(self, i):
                if outer.ain_fail:
                    raise RuntimeError("通讯断开")
                return outer.ain

        class Io:
            AInPort = Port()

        return Io()


class FakeAxis:
    A = object()


F = Fake()


def fake_read_value(api, ctl, key):
    if key == "APos":
        if F.read_fail:
            return {"value": None, "raw": "ERR"}
        if F.move_target is not None and F.stat == 1:
            # 每读一次靠近目标一点，模拟真实运动
            step = 500 if F.move_target > F.pos else -500
            if abs(F.move_target - F.pos) <= abs(step):
                F.pos = F.move_target
                F.stat = 0
            else:
                F.pos += step
        return {"value": F.pos, "raw": str(F.pos)}
    table = {"ARevPLim": F.rev, "AFwdPLim": F.fwd, "AMotorOn": F.motor,
             "AMotionStat": F.stat, "AVelRef": F.vel, "AMotorCurr": 10,
             "APosErr": 0, "AConFlt": 0, "AControlMode": 8, "AForce": 0,
             "AMaxVel": 20000}
    v = table.get(key)
    return {"value": v, "raw": str(v)}


def fake_action(api, ctl, cmd):
    F.actions.append(cmd)
    if cmd == "AStop":
        if F.reject_stop:
            return False, "ERR 8 拒绝"
        if not F.ignore_stop:
            F.stat = 0
            F.move_target = None
        return True, "OK"
    if cmd.startswith("ASpeed="):
        return True, "OK"
    if cmd == "ABegin":
        F.stat = 1
        return True, "OK"
    if cmd.startswith("AMotorOn="):
        value = int(cmd.split("=")[1])
        if value == 0 and F.reject_disable:
            return False, "ERR 8 拒绝下使能"
        if not (value == 0 and F.ignore_disable):
            F.motor = value
        return True, "OK"
    return True, "OK"


S.ab.read_value = fake_read_value
S.ab.action = fake_action
S.ab.bulk_read = lambda api, ctl, keys: [fake_read_value(api, ctl, k)["value"]
                                         for k in keys]
S.ab.CONFLT_TEXT = {0: "无故障"}


def fresh():
    F.pos = 0
    F.rev = -100000
    F.fwd = 60
    F.motor = 1
    F.stat = 0
    F.read_fail = False
    F.reject_stop = False
    F.ignore_stop = False
    F.ain_fail = False
    F.reject_disable = False
    F.ignore_disable = False
    F.move_target = None
    F.actions = []
    c = S.Controller("127.0.0.1")
    c.connected = True
    c.api = object()
    c.ctl = FakeCtl(F)
    c.ar = FakeAxis()
    c._collect_sample_locked()
    return c


results = []


def check(name, cond, detail=""):
    results.append((name, cond, detail))
    print(("  PASS  " if cond else "  FAIL  ") + name + (("  <- " + detail) if not cond else ""))


# ---------- 1. 正常点动与停止 ----------
c = fresh()
r = c.jog_start(-1, 6000, jog_id="A")
check("1a 正常启动返回 id", r.get("id") == "A", str(r))
r = c.jog_stop("A")
check("1b 停止确认已停", r.get("stopped") is True and r.get("accepted") is True, str(r))

# ---------- 2. 请求乱序：停止先到，启动后到 ----------
c = fresh()
r = c.jog_stop("B")
check("2a 停止先到被记下", r.get("stopped") is True and ("启动" in (r.get("note") or "") or "动作" in (r.get("note") or "")), str(r))
try:
    c.jog_start(-1, 6000, jog_id="B")
    check("2b 迟到的启动被拒绝", False, "没有抛异常")
except RuntimeError as exc:
    check("2b 迟到的启动被拒绝", "取消" in str(exc), str(exc))

# ---------- 3. 启动时读不到位置 ----------
c = fresh()
F.read_fail = True
try:
    c.jog_start(-1, 6000, jog_id="C")
    check("3 无位置时拒绝启动", False, "没有抛异常")
except RuntimeError as exc:
    check("3 无位置时拒绝启动", "读不到位置" in str(exc), str(exc))
check("3b 拒绝后没有发 ABegin", "ABegin" not in F.actions, str(F.actions))

# ---------- 4. 点动中读不到位置 -> 自动停 ----------
c = fresh()
c.jog_start(-1, 6000, jog_id="D")
F.read_fail = True
time.sleep(0.5)
stopped = "AStop" in F.actions
check("4 点动中丢位置自动停止", stopped, "动作：" + str(F.actions))
check("4b 给出停止原因", bool(c.guard_msg) and "读不到位置" in (c.guard_msg or ""), str(c.guard_msg))

# ---------- 5. AStop 被拒 ----------
c = fresh()
c.jog_start(-1, 6000, jog_id="E")
F.reject_stop = True
r = c.jog_stop("E")
check("5 AStop 被拒时 stopped=False", r.get("stopped") is False, str(r))
check("5b 原因含拒绝", "拒绝" in (r.get("reason") or ""), str(r.get("reason")))

# ---------- 6. 停止命令发了但仍在运动 ----------
c = fresh()
c.jog_start(-1, 6000, jog_id="F")
F.ignore_stop = True
r = c.jog_stop("F")
check("6 仍在运动时 stopped=False", r.get("stopped") is False, str(r))
check("6b 原因含仍在运动", "仍在运动" in (r.get("reason") or ""), str(r.get("reason")))

# ---------- 7. 心跳只认发起者 ----------
c = fresh()
c.jog_start(-1, 6000, jog_id="G")
t0 = c._last_poll
time.sleep(0.05)
c.status(jog_id="别人")
check("7a 别人的轮询不续心跳", abs(c._last_poll - t0) < 1e-6, "t0=%s now=%s" % (t0, c._last_poll))
time.sleep(0.05)
c.status(jog_id="G")
check("7b 发起者轮询会续心跳", c._last_poll > t0, "t0=%s now=%s" % (t0, c._last_poll))
c.jog_stop("G")

# ---------- 8. 关窗口：已在最下方 ----------
# 测试可临时模拟完成停车距离实测；产品默认值保持未验证并锁定卸力。
check("7c 未验证前默认锁定正常卸力", S.PARK_VERIFIED is False, str(S.PARK_VERIFIED))
S.PARK_VERIFIED = True
S.PARK_POSITION_TOLERANCE_COUNTS = 300
c = fresh()
F.pos = 0          # fwd=60，gap=60 很小
r = c.shutdown()
check("8 贴底时直接卸力", r.get("ok") is True and r.get("moved_to_bottom") is False, str(r))

# ---------- 9. 关窗口：高处先归位 ----------
c = fresh()
F.pos = -50000
F.move_target = F.fwd - 200
r = c.shutdown()
check("9 高处先归位再卸力", r.get("ok") is True and r.get("moved_to_bottom") is True,
      str(r) + " actions=" + str(F.actions[:6]))
check("9b 卸力后 AMotorOn=0", F.motor == 0, "motor=%s" % F.motor)
S.PARK_VERIFIED = False
S.PARK_POSITION_TOLERANCE_COUNTS = 0

# ---------- 10. 负停车间隙（APos 越过正向软限位）禁止卸力 ----------
c = fresh()
F.pos = F.fwd + 1
try:
    c.disable()
    check("10 越过正向限位禁止卸力", False, "没有拒绝")
except RuntimeError as exc:
    check("10 越过正向限位禁止卸力", "超出软限位" in str(exc), str(exc))
check("10b 越限时未发送下使能", "AMotorOn=0" not in F.actions, str(F.actions))

c = fresh()
r = c.shutdown()
check("10c 未验证归底参数时拒绝自动归底卸力", not r["ok"]
      and "验证" in r.get("error", "") and "ABegin" not in F.actions
      and "AMotorOn=0" not in F.actions, str(r))

# ---------- 11. 关窗口：归位失败要报错 ----------
S.PARK_VERIFIED = True
S.PARK_POSITION_TOLERANCE_COUNTS = 300
c = fresh()
F.pos = 0
F.motor = 1
F.fwd = None          # 读不到正向限位
r = c.shutdown()
check("11 读不到限位时报错", r.get("ok") is False and "位置未知" in (r.get("error") or ""), str(r))
S.PARK_VERIFIED = False
S.PARK_POSITION_TOLERANCE_COUNTS = 0

# ---------- 11. 自动停止失败时必须说"未确认" ----------
c = fresh()
c.jog_start(-1, 6000, jog_id="H")
F.read_fail = True          # 触发"连续读不到位置"
F.reject_stop = True        # 而且 AStop 还被拒
time.sleep(0.55)
msg = c.guard_msg or ""
check("11 自动停止失败时明确报警", "未确认" in msg or "失败" in msg, msg)
check("11b 不谎称已停止", "已确认停止" not in msg, msg)

# ---------- 12. 读不到伺服状态时不能假装卸力了 ----------
c = fresh()
F.motor = None
r = c.shutdown()
check("12 伺服状态未知时拒绝放行", r.get("ok") is False, str(r))
check("12b 说明原因", "读不到伺服状态" in (r.get("error") or ""), str(r))

# ---------- 13. 急停回读验证命令响应、停止状态和伺服状态 ----------
c = fresh()
r = c.estop()
check("13 急停确认停止与失能", r["ok"] and r["motion_after"] == 0
      and r["motor_after"] == 0, str(r))
c = fresh()
F.ignore_disable = True
r = c.estop()
check("13b 下使能未生效时急停不报成功", not r["ok"] and not r["disable_confirmed"]
      and "未全部确认" in r.get("error", ""), str(r))

c = fresh()
S.PARK_VERIFIED = True
S.PARK_POSITION_TOLERANCE_COUNTS = 300
F.ignore_disable = True
try:
    c.disable()
    check("13c 普通下使能回读仍使能时报告失败", False)
except RuntimeError as exc:
    check("13c 普通下使能回读仍使能时报告失败", "未确认" in str(exc), str(exc))
S.PARK_VERIFIED = False
S.PARK_POSITION_TOLERANCE_COUNTS = 0

# ---------- 14. 并发连接只允许一个真正进入 ----------
import threading as _th

c = fresh()
c.connected = False
c._connecting = False
entered = []


def slow_session(ip):
    entered.append(1)
    time.sleep(0.4)
    raise RuntimeError("假的建连失败")


S.ab.session = slow_session
outs = []


def worker():
    outs.append(c.connect())


ts = [_th.Thread(target=worker) for _ in range(4)]
for t in ts:
    t.start()
for t in ts:
    t.join()

waiting = sum(1 for ok_, msg in outs if ok_ is False and "还在进行" in msg)
check("13 并发连接只有一个进入建连", len(entered) == 1, "进入次数=%d 结果=%s" % (len(entered), outs))
check("13b 其余请求被明确挡回", waiting >= 2, str(outs))

# ---------- 15. 模拟输入读数与过期标记 ----------
c = fresh()
st = c.status()
check("15 模拟输入原始值直接作为 mV", st["ain_mv"] == 17, str(st.get("ain_mv")))
check("15b 正常读数不标过期", st["ain_stale"] is False, str(st))
check("15c 带原始 mV 与 UTC 时间戳", st["ain_raw"] == 17 and st["ain_ts"] > 0
      and st["sample_time_utc"].endswith("+00:00"), str(st))
check("15d 状态与输入位于同一采样记录", st["pos"] == F.pos and st["sample_seq"] == 1
      and st["sample_mono_s"] is not None and st["ain_read_offset_ms"] >= 0, str(st))

c._sample_last_mono = time.monotonic() - 0.041
c._collect_sample_locked()
st_period = c.status()
check("15e 周期和漏周期统计", st_period["sample_interval_ms_mean"] >= 40
      and st_period["sample_missed_periods"] >= 1, str(st_period))

F.ain_fail = True           # 拔掉通信
old_failures = c._sample_failures
c._collect_sample_locked()
st2 = c.status()
check("15 读失败时保留旧 mV", st2["ain_mv"] == st["ain_mv"], str(st2))
check("15b 读失败明确标过期", st2["ain_stale"] is True and "通讯断开" in (st2["ain_err"] or ""), str(st2))
check("15f 失败计数增加", st2["sample_failures"] > old_failures and st2["sample_failed"], str(st2))

F.ain_fail = False
time.sleep(S.SAMPLE_STALE_AFTER_S + 0.02)
check("15g 超过时限的缓存样本标记过期", c.status()["ain_stale"] is True)
c._collect_sample_locked()
st3 = c.status()
check("16 恢复采样后过期标记清除", st3["ain_stale"] is False and st3["ain_raw"] == 17, str(st3))

# ---------- 17. 未连接时关窗口必须放行（关不掉的回归测试） ----------
S.CTRL = fresh()                 # dispatch 读的是全局 CTRL
S.CTRL.connected = False
h = object.__new__(S.Handler)
h._spawn_backend_exit = lambda: None          # 测试里不要真退出
r = h.dispatch("/api/shutdown", {})
check("17 未连接时 shutdown 放行", r.get("ok") is True, str(r))
check("17b 明确说明跳过归位", r.get("skipped") is True and "无需归位" in (r.get("note") or ""), str(r))
r2 = h.dispatch("/api/enable", {})       # 仍未连接
check("17c 其它接口照常拒绝", r2.get("ok") is False and "未连接" in (r2.get("error") or ""), str(r2))
S.CTRL.connected = True

c = fresh()
c.connected = False
c._connecting = True
S.CTRL = c
exit_requests = []
h._spawn_backend_exit = lambda: exit_requests.append(True)
r = h.dispatch("/api/shutdown", {})
check("17c1 建连未完成时不跳过后端会话", not r.get("ok")
      and "建连" in r.get("error", "") and not exit_requests, str(r))

# ---------- 17d 未验证停车时退出被拒绝，保持后端和伺服状态 ----------
c = fresh()
S.CTRL = c
S.PARK_VERIFIED = False
S.PARK_POSITION_TOLERANCE_COUNTS = 0
F.pos = 0
F.fwd = 10000
exit_requests = []
h._spawn_backend_exit = lambda: exit_requests.append(True)
r = h.dispatch("/api/shutdown", {})
check("17d 未验证停车时正常退出被拒绝", not r.get("ok")
      and "验证" in r.get("error", ""), str(r))
check("17e 退出被拒后不卸力且不结束后端", F.motor == 1
      and "AMotorOn=0" not in F.actions and not exit_requests,
      "motor=%s actions=%s exits=%s" % (F.motor, F.actions, exit_requests))

# ---------- 17f 后端退出流程先关闭会话，再退出进程 ----------
class FakeSession:
    def __init__(self, fail=False):
        self.fail = fail

    def __exit__(self, *_args):
        if self.fail:
            raise RuntimeError("模拟 Disconnect 失败")
        return False

c = fresh()
c.ctx = FakeSession()
fake_bridge._close_result = {"ok": True}
r_close = c.close()
check("17f close 确认会话关闭后清除连接状态",
      r_close.get("ok") is True and c.connected is False and c.ctx is None, str(r_close))

c = fresh()
c.ctx = FakeSession(fail=True)
fake_bridge._close_result = {"ok": True}
ctx_before = c.ctx
r_close = c.close()
check("17g 会话释放异常时保留连接状态",
      r_close.get("ok") is False and c.connected is True and c.ctx is ctx_before, str(r_close))

c = fresh()
c.ctx = FakeSession()
fake_bridge._close_result = {"ok": False, "error": "模拟 Disconnect 返回失败"}
ctx_before = c.ctx
r_close = c.close()
check("17g1 桥接报告断连失败时保留连接状态",
      r_close.get("ok") is False and c.connected is True and c.ctx is ctx_before, str(r_close))
fake_bridge._close_result = {"ok": True}

c = fresh()
c.ctx = FakeSession()
close_status_fn = fake_bridge.last_session_close_result
del fake_bridge.last_session_close_result
ctx_before = c.ctx
r_close = c.close()
fake_bridge.last_session_close_result = close_status_fn
check("17g2 旧桥接缺少断连确认接口时失败闭锁",
      r_close.get("ok") is False and c.connected is True and c.ctx is ctx_before, str(r_close))

closed = []
def close_success():
    closed.append("session_closed")
    return {"ok": True}

S.CTRL = types.SimpleNamespace(close=close_success)
exit_codes = []
old_exit, old_sleep = S.os._exit, S.time.sleep
S.os._exit = lambda code: exit_codes.append(code)
S.time.sleep = lambda _seconds: None
try:
    worker = S.Handler._spawn_backend_exit()
    worker.join()
    check("17h 会话确认释放后结束后端", closed == ["session_closed"]
          and exit_codes == [0], "closed=%s exit=%s" % (closed, exit_codes))

    exit_codes.clear()
    c = fresh()
    c.ctx = FakeSession()
    fake_bridge._close_result = {"ok": False, "error": "模拟断连失败"}
    S.CTRL = c
    worker = S.Handler._spawn_backend_exit()
    worker.join()
    check("17i 会话释放失败时后端保持运行",
          exit_codes == [] and c.connected is True and c.ctx is not None,
          "exit=%s connected=%s" % (exit_codes, c.connected))
    fake_bridge._close_result = {"ok": True}
finally:
    S.os._exit, S.time.sleep = old_exit, old_sleep

class FakeInterruptServer:
    def __init__(self):
        self.calls = 0

    def serve_forever(self):
        self.calls += 1
        if self.calls == 1:
            raise KeyboardInterrupt()

close_results = iter([{"ok": False, "error": "模拟断连失败"}, {"ok": True}])
close_attempts = []
S.CTRL = types.SimpleNamespace(
    close=lambda: (close_attempts.append(True), next(close_results))[1])
fake_srv = FakeInterruptServer()
r = S._serve_forever_safe(fake_srv)
check("17j 控制台退出断连失败时后端继续监听并重试",
      r is True and fake_srv.calls == 2 and len(close_attempts) == 2,
      "serve=%d closes=%d" % (fake_srv.calls, len(close_attempts)))


# ---------- 18. 卸力和归位失败必须保持伺服 ----------
c = fresh()
S.PARK_VERIFIED = True
S.PARK_POSITION_TOLERANCE_COUNTS = 300
F.read_fail = True
try:
    c.disable()
    check("18 位置未知禁止卸力", False)
except RuntimeError:
    check("18 位置未知禁止卸力", "AMotorOn=0" not in F.actions)

c = fresh()
F.fwd = 10000
F.reject_stop = True
F.move_target = 9800
r = c.shutdown()
check("19 归位停止被拒时禁止卸力", not r["ok"] and "AMotorOn=0" not in F.actions, str(r))

c = fresh()
F.fwd = 10000
F.move_target = None
th = _th.Thread(target=lambda: (time.sleep(0.25), c._park_cancel.set()))
th.start()
r = c.shutdown()
th.join()
check("20 急停信号中断归位且不自动卸力", not r["ok"] and "中断" in r.get("error", "") and "AMotorOn=0" not in F.actions, str(r))
S.PARK_VERIFIED = False
S.PARK_POSITION_TOLERANCE_COUNTS = 0

c = fresh()
F.motor = None
try:
    c.park_and_disable()
    check("21 底部伺服状态未知拒绝归位", False)
except RuntimeError as exc:
    check("21 底部伺服状态未知拒绝归位", "伺服状态" in str(exc))

c = fresh()
F.fwd = 10000
try:
    c.zero()
    check("22 高处禁止调零", False)
except RuntimeError as exc:
    check("22 未验证停车参数时禁止调零", "停车" in str(exc), str(exc))

c = fresh()
F.stat = None
try:
    c.zero()
    check("23 运动状态未知禁止调零", False)
except RuntimeError:
    check("23 运动状态未知禁止调零", True)

S.CTRL = fresh()
S.CTRL.shutdown = lambda: {"ok": False, "error": "模拟失败"}
exits = []
h._spawn_backend_exit = lambda: exits.append(True)
r = h.dispatch("/api/shutdown", {})
check("24 归位失败保持后端运行", not r["ok"] and not exits, str(r))

c = fresh()
old_bulk = S.ab.bulk_read
S.ab.bulk_read = lambda api, ctl, keys: [None if k == "AConFlt" else fake_read_value(api, ctl, k)["value"] for k in keys]
c._collect_sample_locked()
st = c.status()
S.ab.bulk_read = old_bulk
check("25 故障读数未知不报无故障", st["fault"] is None and "未知" in st["fault_text"], str(st))

print()
ok = sum(1 for _, c_, _ in results if c_)
print("结果：%d/%d 通过" % (ok, len(results)))
sys.exit(0 if ok == len(results) else 1)
