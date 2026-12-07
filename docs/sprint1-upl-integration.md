# Sprint 1：UPL 集成基线

基线为 `codex/safety-and-sampling` 的 `b44841d`。现有 `server.py` 使用 12.1.1 的 `agito_bridge.session`，现有 `agd_link.Link` 使用 14.0 的 CommAPI 并自行取得进程间连接锁。`upl_build.build` 也自行创建 CommAPI 和连接，因此目前没有统一会话。不要同时运行面板与这些工具。

## 目标接口及状态

- `AACommSession` 应独占一个 CommAPI，串行化连接、SendReceive、编译及下载，只有确认断开后释放会话锁。需要适配当前的 bulk 状态读取、模拟输入与窗口退出状态机，不能直接将 `server.py` 的 12.1.1 API 替换为字符串读写。尚未实现。
- `UPLBuildService.compile(source_path, output_dir)` 当前只提供隔离进程中的离线编译，调用现有工具的 `--offline`，不连接控制器。结果包括日志、源码与产物 SHA-256。既有工具使用固定固件 3.0.42，在线读取能力参数与会话复用尚未实现。
- `UPLDownloadService.download(binary_path)` 当前始终拒绝执行。`get_download_status()` 返回 locked。现有 `upl_build.download_program` 吞掉停车检查异常，且回调不辨成功失败，不能作为安全下载实现。
- `UPLRuntimeManager` 的启动、停止、状态读取与参数写入尚未接入。软件状态和物理停止必须分别回读确认。

## 流程

```mermaid
flowchart TD
 A[选择源码] --> B[隔离离线编译]
 B --> C[日志与产物哈希]
 C --> D{下载安全门禁已验证?}
 D -->|否| E[拒绝下载]
 D -->|是，未来实现| F[共享会话发起异步下载]
 F --> G[等待并解析完成回调]
 G --> H[确认结果后释放会话]
```

## 当前 UPL 数据协议

依据 `07_控制器程序/probe_test.pup2`，源码 SHA-256 `A38329906F7AE76CCDA9BAFE0FCB72A6EB5134C8BD2266E31C93590FF1C4EF28`，接口版本 `AGenData[34]=5`。`[1]` 为命令（0 空闲、1 开始、2 停止），`[8]` 为状态（0 空闲、1 下探、2 保持、3 停止态），`[9]` 压降 mV，`[10]` 循环计数，`[17]` 参考位置，`[33]` 停止原因。源码将 `AAInPort[1]` 用于 mV 压降计算，单位和标定应继续核验。完整映射以源码注释和实际运行程序版本为准。

命令 2 在运行状态下将目标设置为当前 PosRef，清零命令并把状态设为 0，主循环继续执行。这个行为不是已验证的停稳、脱离接触或安全退回。通信断开后程序仍可能运行，不能以断连代替停机确认。

## 构建环境

Windows x64，Python 3.13、pythonnet/CoreCLR、PCSuite 14，`api_bridge/_about/5/1.4.0/ControllerMessagesList.xml`。现有脚本写死 `E:\\PCSuite` 和固件 3.0.42，目标设备固件必须现场核验。文件版本与 SHA-256：

- AAComm.dll 14.0.0.0 `CFE0B138D8C623CCA24D8D019FE1E91EB9D84603929919756F3C44453327FC18`
- AACommServer.exe 14.0.0.0 `F0B7C1354B6CC12B5445656CBDBFAA4D7122EB1EE0B6388D204E90023660A115`
- UPLCompiler.dll 文件版本 0.0.0.0 `3A5A2766377072618A0046539A2DB4B2A2E5ABC7AE355D91D0A6E847989931F4`

厂商文件由合法安装提供，不放入仓库。构建产物命名使用源码哈希前 16 位，记录完整源码与产物哈希、编译日志、工具链和固件版本。源码引用的常量文件也应纳入后续构建清单，单独的源码哈希不足以标识完整构建输入。

## 离线与现场验证计划

离线覆盖成功与错误源码、缺少编译器、输出文件缺失、回调超时与失败、并发会话、断线清理及未知状态拒绝下载。真实设备下载、程序启停、受控退回和失联处理要在停车安全条件及独立的现场验证流程确认后进行。当前不宣称这些流程已经验收。

## 本轮会话接口进展

`core/aa_comm_session.py` 定义了注入式 transport 的串行化和生命周期接口。Fake 测试覆盖重复连接、并发收发、断开未确认和失败后的清理。此接口尚未连接 14.0 SDK，也未接入 `server.py` 或 `agd_link.py`，目前不提供进程间唯一性保证。

`agd_link.Link.close()` 在断连失败时仍释放 `connection_guard`，迁移到实际 14.0 transport 前必须修正并验证跨进程失败闭锁。状态、模拟输入、运动命令和 12.1.1 API 的语义差异仍需逐项对照；当前阶段不修改现有设备路径。

## Sprint 1.3 机器级所有权原型

`core/aa_comm/process_lock.py` 使用 ProgramData 下的 AGD200/locks/controller.lock。独占文件锁只约束采用同一路径和协议的进程。锁内持久标记 0 表示上次确认释放，1 表示已有会话或状态未知。首次创建、空文件及非 0 均视为未知并拒绝。取得锁后先写入并同步 1，只有调用方取得可信的断连确认后才能调用 `confirm_closed()` 写入 0。进程崩溃释放 OS 锁但保留 1。

这是离线原型，尚未接到 `agd_link.py`、旧桥接或安装版，也没有生产恢复命令。新部署的初始状态和崩溃后的核验恢复流程、ProgramData 多账户 ACL 配置、身份与防篡改必须先设计验证。不要手工写入 0 冒充远端断连确认。非参与方例如 PCSuite 不受此锁约束。不同目录的测试使用隔离的临时锁目录和源码副本，不连接控制器。

## Sprint 1.4 仓库内桥接试接入

`bridge/agd_link.py` 是纳入仓库的 14.0 桥接副本，连接前取得机器级所有权，只有确认断连后清除状态并放锁。Fake 多进程测试不依赖仓库外桥接文件。真实连接仍需 `upl_build.py` 和合法安装的 PCSuite，尚未打包到安装版。旧版 `server.py`、项目外 `api_bridge/agd_link.py` 与已安装面板仍不使用此协议，不能据此保证跨版本互斥。

生产默认路径固定为 ProgramData/AGD200/locks/controller.lock。目录或状态文件缺失、损坏、读写权限不足、状态为未知时拒绝连接。安装初始化和恢复尚未实现，不自动创建或清除状态文件；多账户 ACL 及实际安装互斥尚未验证。

## Sprint 1.5 项目外入口迁移状态

项目外 `api_bridge/agd_link.py` 已改为从本仓库的 `bridge.agd_link` 导入 Link，缺少仓库时直接报错，不回退到旧连接实现。该入口依赖预先经过受控初始化的 ProgramData 状态文件；当前初始化和恢复尚未实现，因此默认拒绝真实连接。项目外兼容文件本身不在本 Git 仓库，部署到其他电脑还需要单独纳入安装流程。

旧 `server.py` 的 12.1.1 `agito_bridge.session`、项目外 `upl_build.py` 在线连接以及已安装版本仍有旧锁入口。旧桥接以 contextmanager 实现关闭，断连异常会退出生成器，不能简单外包新锁后声称支持断连重试。需先重构其会话生命周期并覆盖 Fake 故障注入，再迁移和部署所有入口。现阶段跨版本不具备统一锁保证。

## Sprint 1.5-A 兼容入口与后端迁移审查

项目外 `api_bridge/agd_link.py` 转发到本仓库 `bridge.agd_link.Link`。Link 增加连接、断连中、断连未知和断开状态；`is_connected` 在未知时返回 None。连接、收发和关闭由同一对象的可重入锁串行，断连异常保持 API、机器级锁和待重试对象。兼容入口文件位于仓库外，需要后续纳入安装和版本化分发。

`server.py` 当前使用 12.1.1 的 `ab.session`、`read_value`、`action`、`bulk_read`、`ctl.GetIO(axis)`，还通过 `call_raw` 调用 SDK 的使能、模式、清故障与 SetPosition 方法。14.0 Link 当前只提供文本 SendReceive，并未证明批量响应、模拟输入的 mV 语义、各模式及动作返回值与上述接口等价。不能简单替换 import 或把读取失败解释成 0。迁移需先为这些入口建立可注入适配器、明确逐项映射和错误传播，验证采集时序及原有退出安全测试，再接入 14.0 实现。仍需协调 UPL 状态未知时的退出策略。当前服务依然使用旧桥接，机器级所有权尚未覆盖。

基线提交 `9df28488e0165390fec4082f8a531a0c682131bb` 已执行 GitHub Actions workflow_dispatch，运行 47766868396 成功。该结果不覆盖此后本地修改。
