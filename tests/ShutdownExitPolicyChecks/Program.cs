using MotorPanelHost;

var failures = new List<string>();

void Check(string name, bool condition)
{
    Console.WriteLine($"{(condition ? "PASS" : "FAIL")} {name}");
    if (!condition) failures.Add(name);
}

var offline = ShutdownExitPolicy.CheckBackendAvailability(reachable: false);
Check("后端不可达时关闭被阻止", !offline.ok && offline.message.Contains("无法确认"));

var online = ShutdownExitPolicy.CheckBackendAvailability(reachable: true);
Check("后端可达时允许继续请求安全关闭", online.ok);

Check("进程句柄确认退出时放行", ShutdownExitPolicy.ConfirmProcessExit(() => true));
Check("进程仍运行时不放行", !ShutdownExitPolicy.ConfirmProcessExit(() => false));
Check("进程状态读取异常时不假定已退出",
    !ShutdownExitPolicy.ConfirmProcessExit(() => throw new InvalidOperationException("access denied")));
Check("没有后端 PID 时不假定进程已退出",
    !ShutdownExitPolicy.ConfirmProcessExit((int?)null, _ => true));
Check("外部进程状态访问拒绝时不放行",
    !ShutdownExitPolicy.ConfirmProcessExit(123, _ => throw new UnauthorizedAccessException()));

Console.WriteLine($"结果：{7 - failures.Count}/7 通过");
return failures.Count == 0 ? 0 : 1;
