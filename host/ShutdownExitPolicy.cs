namespace MotorPanelHost;

/// <summary>Fail-closed decisions shared by the WinForms host and offline checks.</summary>
internal static class ShutdownExitPolicy
{
    internal static (bool ok, string message) CheckBackendAvailability(bool reachable)
    {
        return reachable
            ? (true, string.Empty)
            : (false, "后端不可达，无法确认控制器会话是否释放或伺服是否安全。程序将保持打开；请检查后端与控制器状态后再重试。");
    }

    internal static bool ConfirmProcessExit(Func<bool> waitForExit)
    {
        try
        {
            return waitForExit();
        }
        catch
        {
            // 无法读取进程状态不是进程已退出的证据。
            return false;
        }
    }

    internal static bool ConfirmProcessExit(int? processId, Func<int, bool> waitForExit)
    {
        if (!processId.HasValue || processId.Value <= 0) return false;
        return ConfirmProcessExit(() => waitForExit(processId.Value));
    }
}
