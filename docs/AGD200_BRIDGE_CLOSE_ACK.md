# 厂商桥接的会话释放确认接口

`motor_panel` 仓库不包含上级目录中的 `api_bridge/agito_bridge.py`，也不包含控制器 SDK。上位机关闭时需要桥接层提供明确的断连结果，不能仅凭 `Controller.__exit__()` 没有抛异常就认定控制器会话已释放。

## 上位机要求的接口

桥接模块需要实现：

```python
last_session_close_result() -> {"ok": bool, "error": str | None}
```

- `Disconnect(controller)` 返回 `False` 或抛异常时，结果必须为 `ok=False`。
- 桥接服务 `Shutdown(controller)` 抛异常时，结果必须为 `ok=False`。
- 只有所需清理操作完成且未报告失败时，结果才能为 `ok=True`。
- 清理失败时应保留桥接内部活动会话记录，不能把未知状态改写成“已断开”。

`Controller.close()` 在缺少该接口、读取结果失败或结果未成功时都会返回失败并保留连接状态；后端退出线程因此不会调用 `os._exit(0)`。使用未更新的桥接会使正常程序退出保持阻塞，这是刻意的失败闭锁。

## 当前工作区依赖状态

本工作区的 `../api_bridge/agito_bridge.py` 已实现上述结果接口，并将断连返回失败改为显式错误。但该文件不属于 `agd200-motor-panel` Git 仓库，本次分支无法携带它；部署或克隆环境必须同步这一桥接变更，并将桥接源码纳入其自身的版本管理。GitHub CI 使用 Fake 桥接验证上位机的失败闭锁，不会加载厂商 SDK，也不能替代对该外部桥接实现的独立审查。
