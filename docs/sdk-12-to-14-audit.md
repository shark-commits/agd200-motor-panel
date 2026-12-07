# Sprint 1.5-B-0：SDK 接口语义审计

审计基线为 `motor_panel` 分支 `codex/upl-session-sprint1` 的 `3a16a62`。本审计只读取代码和程序集元数据，不建立设备会话，也不发命令。反射只能证明签名存在，不能证明设备行为等价。

证据来源：`server.py`；仓库外 `api_bridge/agito_bridge.py`；仓库内 `bridge/agd_link.py`；`api_bridge/upl_build.py`、`probe_run.py`、`probe_record.py`；安装版 `AAMotion.dll` 和 `E:\PCSuite\AAComm.dll` 的本机反射。14.0 `AAComm.dll` 文件版本 14.0.0.0，SHA-256 `CFE0B138D8C623CCA24D8D019FE1E91EB9D84603929919756F3C44453327FC18`。此处“12.1.1”指现有通道约定，不能仅凭反射断言每个程序集版本。

## 完整调用清单与兼容性矩阵

| 旧入口及参数 | 旧返回值与调用位置 | 14.0 已有证据 | 审计结论 |
|---|---|---|---|
| `ab.session(ip)`、`ctx.__enter__()` | `(api, ControllerType, AxisRef, controller, ok)`；失败可能抛异常；`connect()` 保留 context | `CommAPI.Connect(ConnectionData, Boolean) -> ConnectResult`，`IsConnected -> Boolean`；Link 使用枚举字符串和 IsConnected | **需专门会话适配器**。Connect 枚举与 bool 不能互换；异常、连接中、所有权及释放需完整保留 |
| `ctx.__exit__()`、`ab.last_session_close_result()` | 关闭与状态字典 `{ok,error}`；`Controller.close()` 在失败时保留状态 | `CommAPI.Disconnect() -> Void`，存在 `IsConnected`；Link 在异常时保锁并保留 API | **需专门适配器**。必须确认 SDK 的真实断连语义，UPL 状态未知不能当作安全停止 |
| `ab.connection_hint()`、`ab.DEFAULT_IP`、`ab.CONFLT_TEXT` | 连接提示、默认 IP、故障码到文本的静态数据 | 14.0 类型反射不能证明旧提示及映射 | **本地配置/映射**，保留未知故障码，不能默认无故障 |
| `ab.read_value(api,ctl,key)` | 输入参数名，输出 `{key,ok,raw,value}`；`value` 是严格 `int`，异常时 None | `SendReceive(AACommMessage) -> AACommEventArgs`；Link 取 `MsgReceived` 字符串 | **需响应解析器**。确认错误码、空值、超时、布尔传输结果和数值格式；不可用 `Link.num()` 默认 0 掩盖错误 |
| `ab.action(api,ctl,cmd)` | 输入文本命令，返回 `(bool, response)`；实际动作见下表 | `Link.action/wr` 返回响应字符串 | **需专门适配器**。字符串 `ERR` 不会自动抛异常；确认控制器接受与动作完成要分开 |
| `ab.bulk_read(api,ctl,keys)` | 以 `;` 连接，12.1.1 `SendBulkCommandString` 返回 `(bool,out string)`；`>` 分割且数量必须一致，异常/ERR/非整数返回 None，后端逐项回退 | 本机 14.0 反射确认 `SendReceive` 存在，尚未证明同格式批量读取或原子性 | **暂不支持直接映射**。需验证批量语法、分隔、顺序、错误、速率；逐条读会改变采样时间和一致性 |
| `ctl.GetIO(ar.A).AInPort[1]` | SDK IO 对象及通道索引，转 int；失败保留旧值并标过期 | 现有 14.0 脚本 `rd('AAInPort[1]')`；项目记录把值视为 mV | **待验证**。名称、通道、范围、单位及延迟需对照，不等同证明；保持时间戳和过期语义 |
| `api.GoToPosMode/GoToCurrMode/GoToForceMode(ctl, ar.A)` | 反射确认均返回 Boolean；调用方 `str()` 化结果 | 14.0 CommAPI 的反射未发现这些同名高层调用；文本映射及条件无证据 | **暂不支持**，确认协议命令与回读、模式切换条件后才可适配 |
| `api.SetPosition(ctl, ar.A, Int32)` | Boolean；调零逻辑同步移动限位并尝试回滚 | 没有已证实的 14.0 等价方法及回滚保证 | **暂不支持**。须验证限位检查、坐标与部分失败处理 |

## 业务命令与采样范围

状态批量读取 12 项：`APos`, `AVelRef`, `AMotorCurr`, `APosErr`, `AMotionStat`, `AMotorOn`, `AConFlt`, `AControlMode`, `AForce`, `AMaxVel`, `ARevPLim`, `AFwdPLim`。单读还包括这组中的位置、限位、运动、伺服和故障字段；`AAInPort[1]` 经旧 SDK IO 对象另读。全部通过 `Controller.lock` 与周期采样串行。

受控写入或动作有 `AMotorOn=0/1`、`AMotionMode=0/1`、`ASpeed=<signed int>`、`ABegin`、`AStop`、`AAbsTrgt=<int>`、`AMaxVel=<int>`、`ARevPLim=<int>`、`AFwdPLim=<int>`、`AClearFlt`。出现于使能、点动、绝对定位、停机、归位、换模式、调零、清故障及速度设置。它们通过旧 `action -> SendCommandString`，返回的 bool 是旧 SDK 的返回值，不足以独立证明设备物理动作完成。14.0 同名文本命令及 ERR/ACK 语义均需验证，不推断等价。

`call_raw(name,*a)` 实际只调用 `SetPosition(...,0)`；`call(name)` 的名称来自三个 GoTo 模式。`last_session_close_result` 是自定义桥接确认接口，不是厂商 SDK 方法。

## 本机程序集签名证据

12.1.1 通道的安装版 AAMotion 反射：`Initialize(ControllerType) -> MotionController`；`Connect(MotionController,String,Boolean,Boolean) -> Boolean`；`Disconnect(MotionController) -> Boolean`；`Shutdown(MotionController) -> Void`；`SendCommandString` 和 `SendBulkCommandString` 均为 `(MotionController,String,String ByRef) -> Boolean`；三个 `GoTo*Mode(MotionController,AxisRef) -> Boolean`；`SetPosition(MotionController,AxisRef,Int32) -> Boolean`。`GetIO` 的签名尚未独立反射核验。

14.0 `E:\PCSuite\AAComm.dll` 反射：`Connect(ConnectionData,Boolean) -> ConnectResult`；`IsConnected -> Boolean`；`SendReceive(AACommMessage) -> AACommEventArgs`；`Disconnect() -> Void`；`AACommDownloadUP.DownloadUserProgram(CommAPI,String) -> Void`，`OnProcessEnded` 类型为 `Action<String>`。观察到的方法签名不证明异步下载成功条件及回调生命周期。

## 状态契约与风险

`True` 为已连接，`False` 仅能在明确断开时用于重连决策，`None` 代表断连未知，禁止使用 `if not link.is_connected` 合并两者。通讯断开不代表 UPL 程序停止。设备、运动或 IO 状态不可读时不得转成成功或安全值。

审计基线中 14.0 `Link.num` 默认参数为 0，解析 `ERR 21` 返回 0；Sprint 1.5-B-1 已改为解析失败抛错、保留小数；旧 `action` 可能返回 `(True,'ERR 21')`，因此 `server.need()` 只看 bool 的既有行为也需单独审查。旧 `clear_fault` 和模式切换存在 `fault or 0`，可能将未知故障变成零。旧零点调整的第二次限位写入失败时，已有第一次写入未必回滚。旧 `session` 在断连异常时生成器清理结束，与可重试关闭之间的关系需要修复。上述发现是源码风险，不是已在设备上复现。

## Fake 测试与后续验收

`python -m unittest discover -s tests -p test_sdk_audit_fake.py -v` 注入 Fake 12.1.1/14.0 SDK，检查整数、ERR、批量长度、原始动作返回和默认值差异。目前使用仓库内的 12.1.1 包装器行为 fixture，不依赖仓库外源码。Fixture 是审计时记录的行为，不能证明它与未来的旧桥接修改始终一致；Fake 不能证明真实 SDK 或硬件语义。已有安全回归覆盖现有后端逻辑，不代表跨版本兼容。

下一步先建立不连接设备的适配器契约和双向测试，覆盖超时、响应格式、通信丢失、采样陈旧、命令拒绝、部分写入和关闭失败。现场验证前保持 `PARK_VERIFIED=False`、下载锁定，未证实接口不映射为可操作功能。

## Sprint 1.5-B-1 适配层状态

`core/aa_comm/adapter` 定义读取和动作结果、解析函数及能力状态。单读、批量、IO、动作、模式和调零均为 unverified，LegacyAdapter 直接拒绝设备操作。`classify_action` 对传输失败或 ERR 返回失败，对其他回复保持未知，不声称控制器接受或物理动作完成。`read_response` 将超时等异常转换为无效读取结果。结果解析与真实设备验证相互独立。

`Link.num(key)` 现在返回有限浮点数，空值、ERR、非数值与非有限数值抛 ValueError，通信异常继续向上传递。原有 `default` 参数和整数截断行为已移除，调用方必须处理错误并按业务决定整数转换。当前项目外检索未发现使用 `Link.num(key, default)` 的调用；外部第三方兼容性未知。

审计 Fake 测试使用仓库内 `tests/fixtures/legacy_contract.py`，该 fixture 是根据旧桥接记录的契约示例，不能证明实际设备或者未来旧桥接版本的等价性。旧版 `server.py` 尚未接入适配器。
