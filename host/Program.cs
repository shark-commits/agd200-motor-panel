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
                _allowClose = true;
                // 后端已经自己走完 Disconnect + Shutdown。这里只等，不强杀：
                // 强杀等于硬断连，控制器会话槽位会被占约 150 秒。
                if (!WaitBackendExit(TimeSpan.FromSeconds(10)))
                {
                    MessageBox.Show(
                        "归位已完成，但后端进程 10 秒内没有退出。\n\n" +
                        "窗口照常关闭；如果之后发现连不上控制器，" +
                        "在任务管理器里结束 AGD200Backend.exe 再重开面板。",
                        Title, MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                form.Close();
            }
            else
            {
                // 归位失败不能把窗口卡死。给「仍然退出」兜底：
                // 不强杀后端就不会卸力，伺服保持原状态，动子不会因为关窗口掉下去；
                // 代价是后端若被强杀，控制器会话槽位可能占约 150 秒。
                _shuttingDown = false;
                form.Enabled = true;
                form.Text = Title;
                var choice = MessageBox.Show(
                    msg + "\n\n" +
                    "点「是」仍然退出（伺服状态不变，不会因此卸力；\n" +
                    "但下次开面板可能要等会话释放，或给控制器断电）。\n" +
                    "点「否」留在窗口，先手动处理。",
                    Title, MessageBoxButtons.YesNo, MessageBoxIcon.Warning,
                    MessageBoxDefaultButton.Button2);
                if (choice == DialogResult.Yes)
                {
                    _allowClose = true;
                    StopBackend();
                    form.Close();
                }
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
        if (!PortOpen())
        {
            return (true, "后端没有在运行，直接退出");
        }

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
        if (_backend is null) return true;
        try
        {
            return _backend.WaitForExit((int)timeout.TotalMilliseconds);
        }
        catch
        {
            return true;   // 已经退出或无权访问
        }
    }

    private static void StopBackend()
    {
        // 只结束本窗口拉起的那个。端口本来就有人监听时（复用了别的后端），
        // _backend 为 null，不碰它。
        if (_backend is null) return;
        try
        {
            if (!_backend.HasExited) _backend.Kill(entireProcessTree: true);
        }
        catch
        {
            // 已经被别的方式结束了
        }
    }
}
