// 启动程序 FingerprintBrowser.exe：打开图形界面（fp.ps1 -Ui），不出现控制台窗口。
//
// 它只做一件事：用系统自带的 Windows PowerShell 5.1 运行同目录的 fp.ps1 -Ui，并等它结束。界面、环境、内核的全部逻辑都在脚本里，
// 再次打开时由脚本把已有窗口提到前面。脚本出错退出时弹窗说明原因；它自己已经弹过窗的（退出码 3）不再弹第二次。
// 由 packaging\build.ps1 用 .NET Framework 自带的 csc.exe 编译（C# 5 语法），版本号取自 fp.ps1 的 $FpVersion。
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace FingerprintBrowser {
    static class Launcher {
        const string Title = "指纹浏览器";
        const int AlreadyShown = 3;

        [DllImport("user32.dll")] static extern bool AllowSetForegroundWindow(int processId);

        [STAThread]
        static int Main() {
            Application.EnableVisualStyles();
            try { return Run(); }
            catch (Exception e) { return Fail("没能启动：" + e.Message); }
        }

        static int Run() {
            string root = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
            string script = Path.Combine(root, "fp.ps1");
            if (!File.Exists(script)) return Fail("安装不完整，缺少 fp.ps1。请重新运行安装程序。");
            string shell = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe");
            if (!File.Exists(shell)) return Fail("这台电脑没有 Windows PowerShell 5.1（找不到 " + shell + "），无法运行。");

            var info = new ProcessStartInfo(shell, "-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File \"" + script + "\" -Ui") {
                UseShellExecute = false,
                CreateNoWindow = true,
                WorkingDirectory = root,
                RedirectStandardError = true,
                StandardErrorEncoding = Encoding.Default,
            };
            // 从 PowerShell 7 里启动时会带着它的模块路径，5.1 按那个路径会装错模块：去掉后由 5.1 自己取默认值
            info.EnvironmentVariables.Remove("PSModulePath");
            using (var process = new Process { StartInfo = info }) {
                var errors = new StringBuilder();
                process.ErrorDataReceived += (sender, e) => { if (e.Data != null) lock (errors) { if (errors.Length < 2000) errors.AppendLine(e.Data); } };
                process.Start();
                process.BeginErrorReadLine();
                // 让脚本打开的窗口（或它提到前面的已有窗口）能拿到焦点
                AllowSetForegroundWindow(process.Id);
                process.WaitForExit();
                int code = process.ExitCode;
                if (code == 0 || code == AlreadyShown) return code;
                string detail;
                lock (errors) detail = errors.ToString().Trim();
                if (detail.Length == 0) detail = "Windows PowerShell 退出码 " + code + "。";
                return Fail("指纹浏览器的界面没能启动，或意外退出了。\n\n" + detail + "\n\n如果公司策略禁止运行 PowerShell 脚本，请联系管理员放行安装目录。");
            }
        }

        static int Fail(string message) {
            MessageBox.Show(message, Title, MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
