using System.Diagnostics;
using System.Net.Http;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace MotorPanelHost;

/// <summary>
/// AGD200 控制面板宿主。
///
/// 只用 WinForms + WebView2，不加载 Python、不碰 .NET 与 Python 的互操作：
/// 界面是本地 HTTP 服务渲染的网页，宿主只负责开窗口、必要时把后端拉起来。
/// 之前用 pywebview 的方案在 pythonnet 3.x 上撞了「.NET Framework 解析不到
/// Python.Runtime.Loader.Initialize」，换成纯 C# 就绕开了整条链路。
/// </summary>
internal static class Program
{
    private const int Port = 8080;
    private const string Title = "AGD200 控制面板";

    private static Process? _backend;
    private static int? _shutdownBackendPid;

    [STAThread]
    private static void Main()
    {
        Application.ThreadException += (_, e) => LogError(e.Exception);
        AppDomain.CurrentDomain.UnhandledException += (_, e) => LogError(e.ExceptionObject as Exception);

        try
        {
            ApplicationConfiguration.Initialize();

            if (!PortOpen())
            {
                _backend = StartBackend();
            }

            // 窗口先开，页面自己轮询状态；最多等 8 秒就先把窗口显示出来
            for (var i = 0; i < 80 && !PortOpen(); i++)
            {
                Thread.Sleep(100);
            }

            Application.Run(BuildWindow());
        }
        catch (Exception ex)
        {
            LogError(ex);
            throw;
        }
    }

    /// <summary>窗口模式下看不到控制台，异常一律落盘到 exe 同目录。</summary>
    private static void LogError(Exception? ex)
    {
        try
        {
            var path = Path.Combine(AppContext.BaseDirectory, "error.log");
            File.AppendAllText(path,
                $"{DateTime.Now:yyyy-MM-dd HH:mm:ss} {ex}\r\n\r\n");
        }
        catch
        {
            // 连日志都写不了就放弃，不能因此再抛一次
        }
    }

    private static Form BuildWindow()
    {
        var form = new Form
        {
            Text = Title,
            Width = 1200,
            Height = 820,
            MinimumSize = new Size(940, 640),
            BackColor = Color.FromArgb(10, 10, 9),
            StartPosition = FormStartPosition.CenterScreen,
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? SystemIcons.Application,
        };

        var web = new WebView2 { Dock = DockStyle.Fill };
        form.Controls.Add(web);

        form.Load += async (_, _) =>
        {
            Exception? last = null;

            // WebView2 的用户数据目录要能建、能写、且不被别的进程占着。
            // 这台机器的 %TEMP% 和 %LOCALAPPDATA% 都有写权限问题（Access denied），
            // 所以第一顺位放在程序自己所在的文件夹 —— 那是刚刚安装/发布过的位置，
            // 一定可写。逐个候选试，全失败才提示回浏览器。
            foreach (var dir in UserDataCandidates())
            {
                try
                {
                    Directory.CreateDirectory(dir);
                    var env = await CoreWebView2Environment.CreateAsync(userDataFolder: dir);
                    await web.EnsureCoreWebView2Async(env);

                    web.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
                    web.CoreWebView2.Settings.IsStatusBarEnabled = false;
                    web.CoreWebView2.Navigate($"http://127.0.0.1:{Port}/");
                    return;
                }
                catch (Exception ex)
                {
                    last = ex;
                }
            }

            MessageBox.Show(
                "窗口初始化失败：\n" + (last?.Message ?? "未知错误") +
                "\n\n可以用浏览器打开 http://127.0.0.1:" + Port + " 继续使用。",
                Title, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        };

        form.FormClosing += async (_, e) =>
        {
            if (_allowClose) return;        // 归位成功后放行

            e.Cancel = true;                 // 先拦住，等归位结果
            if (_shuttingDown) return;
            _shuttingDown = true;

            form.Text = "正在归位并退出…";
            form.Enabled = false;
            var (ok, msg) = await ParkAndDisableAsync();

            if (ok)
            {
                // 后端应先完成 CTRL.close()，再退出进程。未确认进程/端口关闭时
                // 不结束窗口，也不强杀后端，避免把控制器会话留在未知状态。
                if (!WaitBackendExit(TimeSpan.FromSeconds(10)))
                {
                    _shuttingDown = false;
                    form.Enabled = true;
                    form.Text = Title;
                    MessageBox.Show(
                        "无法确认安全退出\n\n" +
                        "10 秒内未能确认后端已释放控制器会话并退出。程序将保持打开；" +
                        "请检查后端状态后再重试，不要通过任务管理器强制结束后端。",
                        Title, MessageBoxButtons.OK, MessageBoxIcon.Warning,
                        MessageBoxDefaultButton.Button1);
                    return;
                }

                _allowClose = true;
                form.Close();
            }
            else
            {
                // 停车/卸力没有得到安全确认时，普通关闭只能留在程序中。
                // 软件急停是独立操作，可能导致动子下落，不能作为退出快捷方式。
                _shuttingDown = false;
                form.Enabled = true;
                form.Text = Title;
                MessageBox.Show(
                    "无法确认安全退出\n\n" + msg + "\n\n" +
                    "当前伺服可能仍处于使能状态。为避免动子意外下落，程序将保持打开；" +
                    "请留在程序中人工处理。\n\n" +
                    "软件急停会立即停止并断力，动子可能下落；它不能替代硬件急停和机械防护。",
                    Title, MessageBoxButtons.OK, MessageBoxIcon.Warning,
                    MessageBoxDefaultButton.Button1);
            }
        };
        return form;
    }

    private static bool _shuttingDown;
    private static bool _allowClose;

    /// <summary>
    /// 关窗口时调后端做「归位 + 卸力」，等它确认完再退出。
    ///
    /// 动子没有抱闸，高处卸力会被重力带着往下掉，所以必须退到最下方。
    /// 归位失败或超时就别退出了，把原因显示出来，让人先处理。
    /// </summary>
    private static async Task<(bool ok, string msg)> ParkAndDisableAsync()
    {
        _shutdownBackendPid = null;
        var backendCheck = ShutdownExitPolicy.CheckBackendAvailability(PortOpen());
        if (!backendCheck.ok) return backendCheck;

        var url = $"http://127.0.0.1:{Port}/api/shutdown";
        try
        {
            using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(90) };
            var body = new StringContent("{}", Encoding.UTF8, "application/json");
            var resp = await http.PostAsync(url, body);
            var text = await resp.Content.ReadAsStringAsync();

            using var doc = JsonDocument.Parse(text);
            var root = doc.RootElement;

            var ok = root.TryGetProperty("ok", out var okEl) && okEl.ValueKind == JsonValueKind.True;
            if (ok)
            {
                if (root.TryGetProperty("backend_pid", out var pidEl) &&
                    pidEl.TryGetInt32(out var backendPid) && backendPid > 0)
                {
                    _shutdownBackendPid = backendPid;
                }
                if (root.TryGetProperty("skipped", out var skip) && skip.ValueKind == JsonValueKind.True)
                {
                    var note = root.TryGetProperty("note", out var n) ? n.ToString() : "无需归位";
                    return (true, note);
                }
                var pos = root.TryGetProperty("pos_after", out var p) ? p.ToString() : "—";
                return (true, $"已归位到 {pos} 并卸力");
            }

            var err = root.TryGetProperty("error", out var er) ? er.ToString() : "未知原因";
            var posNow = root.TryGetProperty("pos_after", out var pn) ? pn.ToString() : "未知";
            return (false,
                "归位没有完成，窗口先留着。\n\n原因：" + err +
                "\n当前位置：" + posNow +
                "\n\n可以手动点「退到底再关伺服」处理后再关窗口。");
        }
        catch (TaskCanceledException)
        {
            return (false,
                "归位超时（90 秒没有完成）。\n\n窗口保留，请检查电机是否卡住、" +
                "或在界面上点「退到底再关伺服」处理。");
        }
        catch (Exception ex)
        {
            return (false, "调归位接口出错：" + ex.Message + "\n\n窗口保留，可以手动处理。");
        }
    }

    /// <summary>WebView2 用户数据目录的候选，按可靠性从高到低。</summary>
    private static IEnumerable<string> UserDataCandidates()
    {
        yield return Path.Combine(AppContext.BaseDirectory, "WebView2Data");

        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        if (!string.IsNullOrEmpty(local))
        {
            yield return Path.Combine(local, "Temp", "AGD200Panel_WebView2");
        }

        var temp = Path.GetTempPath();
        if (!string.IsNullOrEmpty(temp))
        {
            yield return Path.Combine(temp, "AGD200Panel_WebView2");
        }
    }

    private static bool PortOpen()
    {
        try
        {
            using var client = new TcpClient();
            client.Connect("127.0.0.1", Port);
            return true;
        }
        catch
        {
            return false;
        }
    }

    private static Process? StartBackend()
    {
        var exe = BackendPath();
        if (exe is null)
        {
            return null;
        }

        var info = new ProcessStartInfo(exe, $"--no-browser --port {Port}")
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            WindowStyle = ProcessWindowStyle.Hidden,
            WorkingDirectory = Path.GetDirectoryName(exe)!,
        };
        try
        {
            return Process.Start(info);
        }
        catch
        {
            return null;
        }
    }

    /// <summary>后端 onedir 的位置：先找同目录，再找项目的 dist。</summary>
    private static string? BackendPath()
    {
        var here = AppContext.BaseDirectory;
        var candidates = new[]
        {
            Path.Combine(here, "AGD200Backend.exe"),
            Path.Combine(here, "..", "AGD200Backend", "AGD200Backend.exe"),
            Path.Combine(here, "..", "dist", "AGD200Backend", "AGD200Backend.exe"),
            @"C:\Users\贾毅然\Desktop\毕业设计\控制资料\motor_panel\dist\AGD200Backend\AGD200Backend.exe",
        };

        foreach (var path in candidates)
        {
            var full = Path.GetFullPath(path);
            if (File.Exists(full))
            {
                return full;
            }
        }
        return null;
    }

    /// <summary>等自己拉起的后端自然退出，返回是否在超时前退干净。</summary>
    private static bool WaitBackendExit(TimeSpan timeout)
    {
        if (_backend is not null)
        {
            var backend = _backend;
            return ShutdownExitPolicy.ConfirmProcessExit(
                () => backend.WaitForExit((int)timeout.TotalMilliseconds));
        }

        // 复用外部后端时没有启动时保存的 Process 句柄，使用成功关闭响应返回的
        // PID 重新取得进程句柄。没有 PID 或不能读取进程状态都不能放行。
        return ShutdownExitPolicy.ConfirmProcessExit(_shutdownBackendPid, pid =>
        {
            try
            {
                using var backend = Process.GetProcessById(pid);
                return backend.WaitForExit((int)timeout.TotalMilliseconds);
            }
            catch (ArgumentException)
            {
                // 返回的 PID 已不存在，是进程退出的确认结果。
                return true;
            }
        });
    }
}
