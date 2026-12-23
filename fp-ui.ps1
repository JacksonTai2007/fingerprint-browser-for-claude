<#
指纹浏览器的图形界面。由 fp.ps1 -Ui 在自己的作用域里点源（dot-source），直接用 fp.ps1 的函数和规则。

本机服务（接口约定见 ui/js/mock-api.js 开头，界面一侧的传输见 ui/js/api.js 开头）：
- 只监听 127.0.0.1 的随机端口（TcpListener，不经 HTTP.sys，不需要管理员权限，局域网连不上）。
- 每次启动生成 32 字节随机令牌，只放进界面地址的 # 片段交给界面（片段不会发给服务器）；本服务不写日志、不落盘。
- 静态文件：只提供 ui/ 里白名单上的文件。任何请求的 Host 都必须正好是 127.0.0.1:<端口>，挡住 DNS 重绑定。
- 接口：只接受 POST /api/<函数名>；Origin 必须是本服务自己的地址，X-FP-Token 必须等于令牌，
  Content-Type 必须是 application/json，否则 403 / 401 / 415。从不返回 Access-Control-Allow-* 头，预检一律拒绝。
- 所有输入在这里按 fp.ps1 的同一套规则重新校验，不信任界面。
界面窗口：用当前内核以 --app 模式打开，浏览器数据放在安装目录的 ui-data 里，与环境分开；窗口全部关闭后服务退出。
每个安装目录同时只有一个界面：再次打开时把已有窗口提到前面。
#>

if (-not ('FingerprintBrowser.UiServer' -as [type])) {
    Add-Type -ReferencedAssemblies System.Security -TypeDefinition @'
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Globalization;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;

namespace FingerprintBrowser {
    // 请求里的代理密码（JSON 里名为 remoteProxyPassword 的键）在交给 PowerShell 之前就换成 Windows 用当前用户加密（DPAPI）后的值，
    // 也就是写进 fingerprint.json 的值：明文不进脚本的变量，开着 PowerShell 日志时也不会记下来。
    static class UiSecrets {
        const string Key = "remoteProxyPassword";
        static readonly byte[] Entropy = Encoding.UTF8.GetBytes("FingerprintBrowser.RemoteProxy.v1");   // 与 fp.ps1 的 $FpSecretEntropy 相同
        public static string Seal(string json) {
            var sb = new StringBuilder();
            int copied = 0;
            for (int i = 0; i < json.Length; ) {
                if (json[i] != '"') { i++; continue; }
                int start = i, end = EndOfString(json, start);
                if (end < 0) break;
                int next = Skip(json, end + 1);
                i = end + 1;
                if (next >= json.Length || json[next] != ':' || Unescape(json, start, end) != Key) continue;
                int from = Skip(json, next + 1), to = from < json.Length && json[from] == '"' ? EndOfString(json, from) : -1;
                if (to < 0) { i = next + 1; continue; }
                sb.Append(json, copied, from - copied).Append('"').Append(Protect(Unescape(json, from, to))).Append('"');
                copied = i = to + 1;
            }
            return copied == 0 ? json : sb.Append(json, copied, json.Length - copied).ToString();
        }
        // 给 PowerShell 一侧看的结果：''（清除密码）、dpapi:…，或 invalid（太长、含控制字符）、failed（Windows 没能加密）
        static string Protect(string plain) {
            if (plain == null) return "invalid";
            if (plain.Length == 0) return "";
            foreach (char c in plain) if (char.IsControl(c)) return "invalid";
            byte[] data;
            try { data = new UTF8Encoding(false, true).GetBytes(plain); } catch (EncoderFallbackException) { return "invalid"; }
            if (data.Length > 255) return "invalid";
            try { return "dpapi:" + Convert.ToBase64String(ProtectedData.Protect(data, Entropy, DataProtectionScope.CurrentUser)); }
            catch (CryptographicException) { return "failed"; }
        }
        static int Skip(string s, int i) { while (i < s.Length && (s[i] == ' ' || s[i] == '\t' || s[i] == '\r' || s[i] == '\n')) i++; return i; }
        static int EndOfString(string s, int start) {
            for (int i = start + 1; i < s.Length; i++) { if (s[i] == '\\') i++; else if (s[i] == '"') return i; }
            return -1;
        }
        // start、end 是首尾引号的位置；转义写错时返回 null
        static string Unescape(string s, int start, int end) {
            var sb = new StringBuilder();
            for (int i = start + 1; i < end; i++) {
                if (s[i] != '\\') { sb.Append(s[i]); continue; }
                char c = s[++i];
                int k = "\"\\/bfnrt".IndexOf(c), code;
                if (k >= 0) sb.Append("\"\\/\b\f\n\r\t"[k]);
                else if (c == 'u' && i + 4 < end && int.TryParse(s.Substring(i + 1, 4), NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out code)) { sb.Append((char)code); i += 4; }
                else return null;
            }
            return sb.ToString();
        }
    }

    // 一个已读完的请求。只在 PowerShell 主线程里处理和回复，每个连接只回复一次，回复后关闭（Connection: close）。
    public sealed class UiRequest {
        internal readonly Dictionary<string, string> headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        internal TcpClient Client;
        int responded;
        public string Method { get; internal set; }
        public string Path { get; internal set; }
        public byte[] Body { get; internal set; }
        public string Header(string name) { string v; return headers.TryGetValue(name, out v) ? v : null; }
        // 严格的 UTF-8：坏字节抛异常，而不是悄悄换成替换字符。里面的代理密码已经加密（UiSecrets）
        public string Text() { return Body == null || Body.Length == 0 ? "" : UiSecrets.Seal(new UTF8Encoding(false, true).GetString(Body)); }
        public void Respond(int status, string contentType, byte[] body, string[] extraHeaders) {
            if (Interlocked.Exchange(ref responded, 1) != 0) return;
            try {
                var sb = new StringBuilder();
                sb.Append("HTTP/1.1 ").Append(status).Append(' ').Append(Reason(status)).Append("\r\n");
                if (contentType != null) sb.Append("Content-Type: ").Append(contentType).Append("\r\n");
                sb.Append("Content-Length: ").Append(body == null ? 0 : body.Length).Append("\r\n");
                sb.Append("Connection: close\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n");
                if (extraHeaders != null) {
                    foreach (var h in extraHeaders) {
                        if (!string.IsNullOrEmpty(h) && h.IndexOf('\r') < 0 && h.IndexOf('\n') < 0) sb.Append(h).Append("\r\n");
                    }
                }
                sb.Append("\r\n");
                var head = Encoding.UTF8.GetBytes(sb.ToString());
                var s = Client.GetStream();
                s.Write(head, 0, head.Length);
                if (body != null && body.Length > 0 && Method != "HEAD") s.Write(body, 0, body.Length);
                s.Flush();
            } catch { } finally { try { Client.Close(); } catch { } }
        }
        static string Reason(int status) {
            switch (status) {
                case 200: return "OK"; case 400: return "Bad Request"; case 401: return "Unauthorized"; case 403: return "Forbidden";
                case 404: return "Not Found"; case 405: return "Method Not Allowed"; case 409: return "Conflict";
                case 413: return "Payload Too Large"; case 415: return "Unsupported Media Type"; case 503: return "Service Unavailable";
                default: return "Error";
            }
        }
    }

    // 只绑定 127.0.0.1 的随机端口。后台线程接受连接并读完请求，放进队列；主线程用 Next() 逐个取出处理。
    public sealed class UiServer : IDisposable {
        // 接口的请求体一般只有几 KB；导入配置（importProfiles）的文件最多 60 KB，放进 JSON 后引号、换行要转义，
        // 最多约两倍，所以上限 128 KB。同时在读的连接有上限，每个连接必须在 ReadDeadlineMs 内送完整个请求
        public const int MaxHeader = 16384, MaxBody = 131072, MaxReading = 64, ReadDeadlineMs = 10000;
        readonly TcpListener listener;
        readonly BlockingCollection<UiRequest> queue = new BlockingCollection<UiRequest>(256);
        readonly SemaphoreSlim reading = new SemaphoreSlim(MaxReading);
        volatile bool stopped;
        public int Port { get; private set; }
        public UiServer() {
            listener = new TcpListener(IPAddress.Loopback, 0);
            listener.ExclusiveAddressUse = true;
            listener.Start(64);
            Port = ((IPEndPoint)listener.LocalEndpoint).Port;
            var t = new Thread(AcceptLoop);
            t.IsBackground = true;
            t.Start();
        }
        void AcceptLoop() {
            while (!stopped) {
                TcpClient c;
                try { c = listener.AcceptTcpClient(); } catch { if (stopped) return; continue; }
                if (!reading.Wait(0)) { try { c.Close(); } catch { } continue; }
                ThreadPool.QueueUserWorkItem(_ => { try { Read(c); } finally { reading.Release(); } });
            }
        }
        // 预连接、半截请求、一点一点送的请求，最多占一个读线程 ReadDeadlineMs，不会挡住主线程
        void Read(TcpClient c) {
            try {
                c.NoDelay = true;
                c.SendTimeout = 15000;
                var clock = System.Diagnostics.Stopwatch.StartNew();
                var s = c.GetStream();
                var buf = new byte[MaxHeader];
                int len = 0, end = -1;
                while (end < 0) {
                    if (len == buf.Length || !Arm(c, clock)) { c.Close(); return; }
                    int n = s.Read(buf, len, buf.Length - len);
                    if (n <= 0) { c.Close(); return; }
                    len += n;
                    end = HeaderEnd(buf, len);
                }
                var lines = Encoding.ASCII.GetString(buf, 0, end).Split(new[] { "\r\n" }, StringSplitOptions.None);
                var first = lines[0].Split(' ');
                if (first.Length != 3 || !first[2].StartsWith("HTTP/1.", StringComparison.Ordinal) || first[1].Length == 0 || first[1][0] != '/') { c.Close(); return; }
                var req = new UiRequest { Method = first[0], Client = c };
                int q = first[1].IndexOf('?');
                req.Path = q < 0 ? first[1] : first[1].Substring(0, q);
                for (int i = 1; i < lines.Length; i++) {
                    int k = lines[i].IndexOf(':');
                    if (k <= 0) { c.Close(); return; }
                    string name = lines[i].Substring(0, k).Trim(), value = lines[i].Substring(k + 1).Trim();
                    // 重复的 Host、Origin、令牌、长度一律拒绝，免得两处取到不同的值
                    if (req.headers.ContainsKey(name)) { c.Close(); return; }
                    req.headers[name] = value;
                }
                if (req.Header("Transfer-Encoding") != null) { req.Respond(400, null, null, null); return; }
                int bodyLen = 0;
                var cl = req.Header("Content-Length");
                if (cl != null && !int.TryParse(cl, NumberStyles.None, CultureInfo.InvariantCulture, out bodyLen)) { req.Respond(400, null, null, null); return; }
                if (bodyLen > MaxBody) { req.Respond(413, null, null, null); return; }
                var body = new byte[bodyLen];
                int have = Math.Min(len - end - 4, bodyLen);
                Buffer.BlockCopy(buf, end + 4, body, 0, have);
                while (have < bodyLen) {
                    if (!Arm(c, clock)) { c.Close(); return; }
                    int n = s.Read(body, have, bodyLen - have);
                    if (n <= 0) { c.Close(); return; }
                    have += n;
                }
                req.Body = body;
                if (!queue.TryAdd(req, 5000)) req.Respond(503, null, null, null);
            } catch { try { c.Close(); } catch { } }
        }
        // 下一次读最多只等到整体时限；已经超时返回 false
        static bool Arm(TcpClient c, System.Diagnostics.Stopwatch clock) {
            long left = ReadDeadlineMs - clock.ElapsedMilliseconds;
            if (left <= 0) return false;
            c.ReceiveTimeout = (int)Math.Max(1, left);
            return true;
        }
        static int HeaderEnd(byte[] b, int len) {
            for (int i = 3; i < len; i++) if (b[i - 3] == 13 && b[i - 2] == 10 && b[i - 1] == 13 && b[i] == 10) return i - 3;
            return -1;
        }
        public UiRequest Next(int timeoutMs) {
            UiRequest r;
            return queue.TryTake(out r, timeoutMs) ? r : null;
        }
        public void Dispose() { stopped = true; try { listener.Stop(); } catch { } }
    }

    // 关闭环境（closeProfiles）：给一个进程的可见顶层窗口里类名以 Chrome_WidgetWin_ 开头的发 WM_CLOSE，
    // 与点窗口的 × 相同（网页可以弹出离开确认）。只发消息，从不结束进程。返回发出的消息数。
    public static class UiWindows {
        delegate bool EnumWindowsProc(IntPtr hwnd, IntPtr lParam);
        [DllImport("user32.dll")] static extern bool EnumWindows(EnumWindowsProc callback, IntPtr lParam);
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint processId);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr hwnd, StringBuilder name, int size);
        [DllImport("user32.dll")] static extern bool PostMessage(IntPtr hwnd, uint msg, IntPtr wParam, IntPtr lParam);
        [DllImport("shell32.dll", SetLastError = true)] static extern IntPtr CommandLineToArgvW([MarshalAs(UnmanagedType.LPWStr)] string cmdLine, out int numArgs);
        [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr mem);
        [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, int processId);
        [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
        const uint WM_CLOSE = 0x0010;
        // 按 Windows 的规则把命令行拆成参数（引号里的空格不拆开，引号去掉）；空命令行返回空数组
        public static string[] SplitArgs(string commandLine) {
            if (string.IsNullOrEmpty(commandLine)) return new string[0];
            int n;
            IntPtr argv = CommandLineToArgvW(commandLine, out n);
            if (argv == IntPtr.Zero) return new string[0];
            try {
                var args = new string[n];
                for (int i = 0; i < n; i++) args[i] = Marshal.PtrToStringUni(Marshal.ReadIntPtr(argv, i * IntPtr.Size));
                return args;
            } finally { LocalFree(argv); }
        }
        // 拿住一个进程（SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION）：句柄关掉前，进程号不会分给别的程序。拿不到返回 IntPtr.Zero
        public static IntPtr Hold(int processId) { return processId > 0 ? OpenProcess(0x00100000 | 0x1000, false, processId) : IntPtr.Zero; }
        public static void Release(IntPtr handle) { if (handle != IntPtr.Zero) CloseHandle(handle); }
        public static int Close(int processId) {
            if (processId <= 0) return 0;
            var found = new List<IntPtr>();
            EnumWindowsProc visit = (hwnd, lParam) => {
                uint owner;
                GetWindowThreadProcessId(hwnd, out owner);
                if (owner != (uint)processId || !IsWindowVisible(hwnd)) return true;
                var name = new StringBuilder(256);
                if (GetClassName(hwnd, name, name.Capacity) > 0 && name.ToString().StartsWith("Chrome_WidgetWin_", StringComparison.Ordinal)) found.Add(hwnd);
                return true;
            };
            EnumWindows(visit, IntPtr.Zero);
            GC.KeepAlive(visit);
            int posted = 0;
            foreach (var hwnd in found) if (PostMessage(hwnd, WM_CLOSE, IntPtr.Zero, IntPtr.Zero)) posted++;
            return posted;
        }

        // ---- 管理界面自己的窗口 ----
        [DllImport("user32.dll")] static extern bool IsIconic(IntPtr hwnd);
        [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr hwnd, int command);
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr hwnd);
        [DllImport("shell32.dll")] static extern int SHGetPropertyStoreForWindow(IntPtr hwnd, ref Guid iid, [MarshalAs(UnmanagedType.Interface)] out IPropertyStore store);
        [DllImport("ole32.dll")] static extern int PropVariantClear(ref PropVariant value);
        [StructLayout(LayoutKind.Sequential, Pack = 4)] struct PropertyKey { public Guid Format; public uint Id; }
        [StructLayout(LayoutKind.Sequential)] struct PropVariant { public ushort Type; ushort r1, r2, r3; public IntPtr Value; IntPtr extra; }
        [ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IPropertyStore {
            [PreserveSig] int GetCount(out uint count);
            [PreserveSig] int GetAt(uint index, out PropertyKey key);
            [PreserveSig] int GetValue(ref PropertyKey key, out PropVariant value);
            [PreserveSig] int SetValue(ref PropertyKey key, ref PropVariant value);
            [PreserveSig] int Commit();
        }
        // System.AppUserModel.*：2 RelaunchCommand、3 RelaunchIconResource、4 RelaunchDisplayNameResource、5 ID
        static readonly Guid AppUserModel = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3");

        // 一个进程的可见 Chrome 主窗口（Chrome_WidgetWin_1，有标题）；没有返回 IntPtr.Zero
        public static IntPtr MainWindow(int processId) {
            IntPtr main = IntPtr.Zero;
            EnumWindowsProc visit = (hwnd, lParam) => {
                uint owner;
                GetWindowThreadProcessId(hwnd, out owner);
                if (owner != (uint)processId || !IsWindowVisible(hwnd)) return true;
                var name = new StringBuilder(64);
                if (GetClassName(hwnd, name, name.Capacity) <= 0 || name.ToString() != "Chrome_WidgetWin_1" || GetWindowTextLength(hwnd) <= 0) return true;
                main = hwnd;
                return false;
            };
            if (processId > 0) EnumWindows(visit, IntPtr.Zero);
            GC.KeepAlive(visit);
            return main;
        }
        [DllImport("user32.dll")] static extern int GetWindowTextLength(IntPtr hwnd);

        public static bool Activate(IntPtr hwnd) {
            if (IsIconic(hwnd)) ShowWindow(hwnd, 9);   // SW_RESTORE
            return SetForegroundWindow(hwnd);
        }

        static string GetText(IPropertyStore store, uint id) {
            var key = new PropertyKey { Format = AppUserModel, Id = id };
            PropVariant v;
            if (store.GetValue(ref key, out v) != 0) return null;
            try { return v.Type == 31 ? Marshal.PtrToStringUni(v.Value) : null; } finally { PropVariantClear(ref v); }
        }
        static void SetText(IPropertyStore store, uint id, string text) {
            var key = new PropertyKey { Format = AppUserModel, Id = id };
            var v = new PropVariant { Type = 31, Value = Marshal.StringToCoTaskMemUni(text) };   // VT_LPWSTR
            try { Marshal.ThrowExceptionForHR(store.SetValue(ref key, ref v)); } finally { PropVariantClear(ref v); }
        }
        // 任务栏上的身份：按自己的 AppUserModelID 分组，固定到任务栏后再点时运行 command（而不是内核记下的、带一次性令牌的本机地址）。
        // 已经是这个身份时什么都不做；返回是否已经设好
        public static bool SetIdentity(IntPtr hwnd, string appId, string command, string displayName, string icon) {
            var iid = new Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99");
            IPropertyStore store;
            if (hwnd == IntPtr.Zero || SHGetPropertyStoreForWindow(hwnd, ref iid, out store) != 0) return false;
            try {
                if (GetText(store, 5) == appId && GetText(store, 2) == command) return true;
                // 重新启动的三项要先于 ID 设置：外壳在 ID 变化时读它们
                SetText(store, 2, command);
                SetText(store, 4, displayName);
                SetText(store, 3, icon);
                SetText(store, 5, appId);
                store.Commit();
                return true;
            } catch { return false; } finally { Marshal.ReleaseComObject(store); }
        }
        public static string GetIdentity(IntPtr hwnd) {
            var iid = new Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99");
            IPropertyStore store;
            if (hwnd == IntPtr.Zero || SHGetPropertyStoreForWindow(hwnd, ref iid, out store) != 0) return null;
            try { return GetText(store, 5); } finally { Marshal.ReleaseComObject(store); }
        }
    }
}
'@
}

# Windows PowerShell 5.1 给数组加了扩展属性，经过管道的数组会被 ConvertTo-Json 写成 {"value":[...],"Count":n}
try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch {}

$UiDir = Join-Path $Root 'ui'
$UiData = Join-Path $Root 'ui-data'
$UiSettingsFile = Join-Path $UiData 'settings.json'
$UiCsp = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; " +
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
$UiTypes = @{ '.html' = 'text/html; charset=utf-8'; '.css' = 'text/css; charset=utf-8'; '.js' = 'text/javascript; charset=utf-8'
              '.svg' = 'image/svg+xml'; '.png' = 'image/png' }
# 只提供这些文件；路径区分大小写。mock-api.js 是给浏览器预览用的模拟数据，这里不提供，界面换成 api.js。
$UiStatic = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([StringComparer]::Ordinal)
$UiStatic['/'] = 'index.html'
foreach ($f in 'index.html', 'img/logo.svg', 'img/icon.png', 'css/tokens.css', 'css/app.css', 'js/theme-boot.js', 'js/icons.js',
               'js/rules.js', 'js/api.js', 'js/util.js', 'js/proxy.js', 'js/app.js', 'js/editor.js', 'js/pages.js', 'js/main.js') {
    if (-not (Test-Path -LiteralPath (Join-Path $UiDir $f) -PathType Leaf)) { throw "界面文件不完整，缺少 ui\$f；请重新运行安装程序。" }
    $UiStatic["/$f"] = $f
}
# 列表里的内核（顺序与 fp.ps1 选择内核的顺序相同，第一个是最新内核），只用于显示
$UiEngines = @(
    [pscustomobject]@{ Id = 'chromium-privacy-150'; Label = '150 隐私内核'; Natural = $true
                       Features = @('Canvas 修复', 'CJK 字体过滤', '自带字体不随机隐藏', '系统界面字体', '语音按语言过滤') }
    [pscustomobject]@{ Id = 'chromium-canvas-font-fixed-150'; Label = '150 修复内核（Canvas + CJK 字体）'; Natural = $false; Features = @('Canvas 修复', 'CJK 字体过滤') }
    [pscustomobject]@{ Id = 'chromium-canvas-fixed-150'; Label = '150 修复内核（Canvas）'; Natural = $false; Features = @('Canvas 修复') }
    [pscustomobject]@{ Id = 'chromium'; Label = '原版内核（Canvas 伪装禁用）'; Natural = $false; Features = @() }
)
$UiFieldNames = @('seed', 'platform', 'brand', 'timezone', 'lang', 'canvas', 'hardwareConcurrency', 'textContrast', 'textGamma', 'deviceMemory',
                  'gpu', 'fullVersion', 'localProxy', 'requireProxy', 'remoteProxy', 'remoteProxyUser', 'remoteProxyPassword', 'engine', 'group', 'note')
# 代理密码（加密后的值也一样）从不返回给界面，只说有没有存（hasRemoteProxyPassword）
$UiProfileKeys = @($UiFieldNames | Where-Object { $_ -cne 'remoteProxyPassword' }) + 'created'
# 这些字段传 '' 等同于 null（新建时不写，修改时删除）
$UiOptional = @('canvas', 'hardwareConcurrency', 'textContrast', 'textGamma', 'deviceMemory', 'localProxy', 'remoteProxy', 'remoteProxyUser',
                'remoteProxyPassword', 'engine', 'group', 'note')
# 启动器不读分组和备注：补丁里只有这两个键时，正在运行的环境也可以改
$UiMetaKeys = @('group', 'note')
$UiRequired = @{ seed = '种子不能为空'; timezone = '时区不能为空'; lang = '语言不能为空' }
# 语言的格式（与 fp.ps1 Test-FpLang 相同）；有没有语言包由 Test-FpLang 按环境实际用的内核核对
$UiLangPattern = '^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2}\z'
$UiColumns = @('platform', 'region', 'hw', 'render', 'group', 'note', 'network', 'engine', 'created', 'last')
# 批量新建的模板只能给这些字段：种子、CPU、文字参数每个环境单独生成
$UiTemplateKeys = @('platform', 'brand', 'timezone', 'lang', 'canvas', 'gpu', 'fullVersion', 'deviceMemory', 'group', 'note',
                    'engine', 'localProxy', 'requireProxy')
# 导出 / 导入的配置只含这些键（区分大小写）：不含代理的账号密码、旧 proxy、未知键和浏览器数据
$UiExportKeys = @('seed', 'platform', 'brand', 'timezone', 'lang', 'canvas', 'hardwareConcurrency', 'textContrast', 'textGamma',
                  'deviceMemory', 'gpu', 'fullVersion', 'engine', 'localProxy', 'requireProxy', 'remoteProxy', 'group', 'note', 'created')
$UiExportFormat = 'fingerprint-browser.profiles'
# 导入文件最多 60 KB、100 个环境（界面按同样的限制挑文件）
$UiImportMaxChars = 61440
$UiImportMaxProfiles = 100
# 「查看新版本」打开的发布页：由系统默认浏览器打开，启动器自己不联网、不自动检查更新
$UiReleasePage = 'https://github.com/JacksonTai2007/fingerprint-browser-for-claude/releases'
# 任务栏上的身份；安装器建的快捷方式用同一个 ID（packaging\FingerprintBrowser.iss）
$UiAppId = 'FingerprintBrowser.Manager'
$UiTitle = '指纹浏览器'
# 在本机构建最新内核（New-FpEngineBuild 才编译 C#，点源不花时间）；$UiBuild 是进行中或最近一次的构建
. (Join-Path $Root 'fp-engine.ps1')
$UiBuild = $null

# ---------- 校验 ----------
function New-UiValidation($fields) {
    $e = New-FpError 'INVALID_CONFIG' ([string]@($fields.Values)[0])
    $e.Data['FpFields'] = $fields
    return $e
}

function Get-UiNumber($value, [double]$min, [double]$max, [switch]$Integer) {
    # 数字或数字文本（与 fp.ps1 Test-NumberInRange 相同的解析），布尔值、数组、对象都不算
    if ($null -eq $value -or $value -is [bool] -or -not ($value -is [string] -or $value -is [ValueType])) { return $null }
    $n = 0.0
    if (-not [double]::TryParse([string]$value, [Globalization.NumberStyles]::Float, $Invariant, [ref]$n)) { return $null }
    # TryParse 也认 "NaN"、"Infinity"，NaN 与任何数比较都为假：写成“在范围内”才算（与 Test-NumberInRange 相同），非有限数都过不去
    if (-not ($n -ge $min -and $n -le $max) -or ($Integer -and $n -ne [math]::Floor($n))) { return $null }
    return $n
}

function Test-UiField([string]$Key, $Value) {
    # 返回 { Value; Error }：Value 是写进 fingerprint.json 的值。规则与 fp.ps1 启动前的检查相同；时区、语言直接用
    # fp.ps1 的 Test-FpTimezone / Test-FpLang（这里的 lang 按自动选出的内核核对，环境固定了内核时见 Test-UiCombination）。
    $ok = { param($v) [pscustomobject]@{ Value = $v; Error = '' } }
    $bad = { param($m) [pscustomobject]@{ Value = $null; Error = $m } }
    switch -CaseSensitive ($Key) {
        'seed' { if (Test-Seed $Value) { return & $ok ([long]"$Value") }; return & $bad '种子必须是 1 – 9223372036854775807 的整数' }
        'platform' {
            # 先转小写再严格匹配，与 fp.ps1 相同（否则 'WİNDOWS' 这类值能过这里、过不了启动）
            if ($Value -is [string] -and $Value.ToLowerInvariant() -cmatch '^(windows|macos|linux)?\z') { return & $ok $Value.ToLowerInvariant() }
            return & $bad '平台只能是 Windows、macOS、Linux 或不指定'
        }
        # 新建和修改只接受内核认识的品牌（区分大小写）；已有配置里的其他品牌启动器照常传，只提醒
        'brand' { if ($Value -is [string] -and $Value -cin '', 'Chrome', 'Edge') { return & $ok $Value }; return & $bad '品牌只能是 Chrome、Edge 或不指定' }
        'timezone' {
            if (-not ($Value -is [string] -and $Value -cmatch '^[A-Za-z0-9_+/-]+\z')) { return & $bad '时区格式无效，例如 America/New_York' }
            # 内核遇到不认识的时区不报错，而是悄悄回落到本机时区：必须区分大小写地在内核名单里
            $m = Test-FpTimezone $Value
            if ($m) { return & $bad $m }
            return & $ok $Value
        }
        'lang' { $m = Test-UiLang $Value $null; if ($m) { return & $bad $m }; return & $ok $Value }
        # fp.ps1 用 -eq 'noise' 比较（不分大小写）；其他文字都表示自然模式
        'canvas' { if ($Value -is [string]) { return & $ok $(if ($Value -match '^noise\z') { 'noise' } else { $null }) }; return & $bad 'canvas 只能是 noise 或留空' }
        'hardwareConcurrency' { $n = Get-UiNumber $Value 1 1024 -Integer; if ($null -ne $n) { return & $ok ([int]$n) }; return & $bad 'CPU 线程取 1 – 1024 的整数' }
        'textContrast' { $n = Get-UiNumber $Value 0 1; if ($null -ne $n) { return & $ok $n }; return & $bad 'contrast 取值 0 – 1' }
        'textGamma' { $n = Get-UiNumber $Value 1 2.2; if ($null -ne $n) { return & $ok $n }; return & $bad 'gamma 取值 1 – 2.2' }
        'deviceMemory' { $n = Get-UiNumber $Value 0.25 32; if ($null -ne $n) { return & $ok $n }; return & $bad '内存取值 0.25 – 32 GB' }
        'gpu' { if ($Value -is [string] -and $Value -cmatch '^(real|seed)\z') { return & $ok $Value }; return & $bad 'WebGL 显卡只能是 real（真实显卡）或 seed（按种子档案）' }
        'fullVersion' { if ($Value -is [string] -and $Value -cmatch '^(engine|seed)\z') { return & $ok $Value }; return & $bad '完整版本号只能是 engine（与内核一致）或 seed（按种子）' }
        # 只指向本机端口（fp.ps1 Get-FpLocalProxyPort）：凭据和远程主机留在代理客户端里，不会出现在命令行上
        'localProxy' { if (Get-FpLocalProxyPort $Value) { return & $ok $Value }; return & $bad '本机代理只能是 http:// 或 socks5:// 加 127.0.0.1:端口（1 – 65535）' }
        # 自己的代理：地址、账号、密码分开存。密码到这里已经是加密后的值（C# 的 UiSecrets）
        'remoteProxy' { if (Get-FpRemoteProxy $Value) { return & $ok $Value }; return & $bad '代理要写成 http://、https:// 或 socks5:// 加“主机:端口”（端口 1 – 65535），账号密码单独填' }
        'remoteProxyUser' { $m = Test-FpProxyUser $Value; if ($m) { return & $bad $m }; return & $ok $Value }
        'remoteProxyPassword' {
            if (Test-FpProxySecret $Value) { return & $ok $Value }
            return & $bad $(if ($Value -is [string] -and $Value -ceq 'failed') { 'Windows 没能加密代理密码，没有保存' } else { '代理密码最多 255 个字节，不能包含控制字符' })
        }
        'requireProxy' { if ($Value -is [bool]) { return & $ok $Value }; return & $bad '只能是 true 或 false' }
        'engine' { if ($Value -is [string] -and $FpEngineIds -ccontains $Value) { return & $ok $Value }; return & $bad "内核只能是自动或 $($FpEngineIds -join '、') 之一" }
        'group' {
            if ($Value -isnot [string]) { return & $bad '分组必须是文字' }
            $t = $Value.Trim()
            if ($t.Length -lt 1 -or $t.Length -gt 32) { return & $bad '分组去掉首尾空白后取 1 – 32 个字符' }
            if ($t -match '\p{Cc}') { return & $bad '分组不能包含控制字符' }
            return & $ok $t
        }
        'note' {
            # \r\n 存成 \n；控制字符只允许换行
            if ($Value -isnot [string]) { return & $bad '备注必须是文字' }
            $t = $Value.Replace("`r`n", "`n")
            if ($t.Length -gt 500) { return & $bad '备注最多 500 个字符' }
            if ($t -match '[\x00-\x09\x0B-\x1F\x7F-\x9F]') { return & $bad '备注里只能换行，不能有制表符等控制字符' }
            return & $ok $t
        }
    }
    return & $bad '不支持的字段'
}

function Test-UiLang($Value, $Engine) {
    # 返回 '' 或错误提示。先查格式，再用环境实际用的内核（$Engine 为 engine 字段的值：固定的内核，空则自动选出的内核）
    # 的 locales\ 核对语言包（fp.ps1 Test-FpLang）。固定的内核不在本机时没有语言包可查，只查格式：启动时会报 ENGINE_MISSING。
    if (-not ($Value -is [string] -and $Value -cmatch $UiLangPattern)) { return '语言格式无效，例如 en-US' }
    try { $resolved = Resolve-FpEngine ([pscustomobject]@{ engine = $Engine }) } catch { return '' }
    return [string](Test-FpLang $Value $resolved.Dir)
}

function Test-UiCombination($Merged, [string[]]$Changed, $Errors) {
    # 跨字段规则，按合并后的配置（$Merged：字段名 → 值，不分大小写）查，只查这次改到的组合；问题写进 $Errors。
    # 与 fp.ps1 启动前的检查相同：gpu 为 real 时平台不能是 macOS / Linux；自己的代理和本机代理端口只能用一个，代理的账号密码
    # 不能没有地址、密码不能没有账号；lang 要在环境实际用的内核里有语言包，换内核时已有的语言也要重新核对。
    if (($Changed -ccontains 'gpu' -or $Changed -ccontains 'platform') -and -not $Errors.Contains('gpu') -and -not $Errors.Contains('platform')) {
        if ($Merged['gpu'] -ceq 'real' -and "$($Merged['platform'])".ToLowerInvariant() -in 'macos', 'linux') {
            $Errors['gpu'] = 'macOS / Linux 平台的 WebGL 显卡只能按种子档案：真实显卡配 macOS / Linux 的 UA 更容易被识破'
        }
    }
    $net = @('remoteProxy', 'remoteProxyUser', 'remoteProxyPassword', 'localProxy')
    if (@($Changed | Where-Object { $net -ccontains $_ }).Count -and @($net | Where-Object { $Errors.Contains($_) }).Count -eq 0) {
        if ($Merged['remoteProxy'] -and $Merged['localProxy']) { $Errors['remoteProxy'] = '自己的代理和本机代理端口只能用一个' }
        elseif (-not $Merged['remoteProxy'] -and ($Merged['remoteProxyUser'] -or $Merged['remoteProxyPassword'])) { $Errors['remoteProxy'] = '请填写代理地址' }
        elseif ($Merged['remoteProxyPassword'] -and -not $Merged['remoteProxyUser']) { $Errors['remoteProxyUser'] = '填了代理密码也要填账号' }
    }
    $lang = $Merged['lang']
    if ($Changed -ccontains 'lang') {
        # engine 这次给错了时 $Merged 里是原来的内核（新建时是自动选出的内核）
        $m = Test-UiLang $lang $Merged['engine']
        if ($m) { $Errors['lang'] = $m }
    } elseif ($Changed -ccontains 'engine' -and -not $Errors.Contains('engine') -and $lang -is [string] -and $lang -cmatch $UiLangPattern) {
        # 只换了内核：已有的语言也要在新内核里有语言包
        $m = Test-UiLang $lang $Merged['engine']
        if ($m) {
            $id = if ($Merged['engine']) { $Merged['engine'] } else { (Resolve-FpEngine $null).Id }
            $Errors['engine'] = "内核 $($id)：$m"
        }
    }
}

# 名称里不能有的字符按码点查（代理对算一个字符），规则与 ui/js/rules.js 相同。Default_Ignorable_Code_Point 的全部区间
# （首尾成对）：零宽字符、方向控制符、组合字形连接符、变体选择符、韩文填充符、标签字符等，显示为空白或什么都不显示，
# 能做出和别的环境看起来一样的名字。
$UiIgnorable = [int[]]@(0x00AD, 0x00AD, 0x034F, 0x034F, 0x061C, 0x061C, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180F,
                        0x200B, 0x200F, 0x202A, 0x202E, 0x2060, 0x206F, 0x3164, 0x3164, 0xFE00, 0xFE0F, 0xFEFF, 0xFEFF,
                        0xFFA0, 0xFFA0, 0xFFF0, 0xFFF8, 0x1BCA0, 0x1BCA3, 0x1D173, 0x1D17A, 0xE0000, 0xE0FFF)
$UiInvisibleCategories = @([Globalization.UnicodeCategory]::Control, [Globalization.UnicodeCategory]::Format,
                           [Globalization.UnicodeCategory]::LineSeparator, [Globalization.UnicodeCategory]::ParagraphSeparator,
                           [Globalization.UnicodeCategory]::Surrogate)

function Get-UiNameCharError([string]$Name) {
    # 逐个码点查：控制、格式、行 / 段分隔符、孤立的代理项、Default_Ignorable 都算不可见；空格只能是 U+0020；私用区和
    # 字符表里没有的码点也拒绝（.NET Framework 的字符表较旧，较新的字符例如新表情会落到这里）。返回 '' 或提示。
    for ($i = 0; $i -lt $Name.Length; $i++) {
        $cat = [Globalization.CharUnicodeInfo]::GetUnicodeCategory($Name, $i)
        $cp = [int]$Name[$i]
        if ([char]::IsHighSurrogate($Name[$i]) -and $i + 1 -lt $Name.Length -and [char]::IsLowSurrogate($Name[$i + 1])) {
            $cp = [char]::ConvertToUtf32($Name[$i], $Name[$i + 1])
            $i++
        }
        for ($k = 0; $k -lt $UiIgnorable.Length; $k += 2) {
            if ($cp -ge $UiIgnorable[$k] -and $cp -le $UiIgnorable[$k + 1]) { return '不能包含控制字符或零宽、方向控制等不可见字符' }
        }
        if ($UiInvisibleCategories -contains $cat) { return '不能包含控制字符或零宽、方向控制等不可见字符' }
        if ($cat -eq [Globalization.UnicodeCategory]::SpaceSeparator -and $cp -ne 0x20) { return '不能包含全角空格、不换行空格等特殊空格，只能用普通空格' }
        if ($cat -eq [Globalization.UnicodeCategory]::PrivateUse -or $cat -eq [Globalization.UnicodeCategory]::OtherNotAssigned) {
            return '不能包含私用区字符或系统字符表里没有的字符（例如较新的表情符号）'
        }
    }
    return ''
}

function Get-UiNameError($Name) {
    # fp.ps1 Test-ProfileName，另加界面上的限制：不可见字符和特殊空格、规范化（NFC）、长度、首尾空格、末尾的点、Windows 保留名
    if ($Name -isnot [string] -or [string]::IsNullOrWhiteSpace($Name)) { return '请输入环境名称' }
    if ($Name.IndexOfAny([IO.Path]::GetInvalidFileNameChars()) -ge 0) { return '不能包含 \ / : * ? " < > | 等字符' }
    # 启动器的参数检查不放过控制字符（这样的环境永远打不开）；零宽字符、方向控制符等能做出和别的环境看起来一样的名字
    $bad = Get-UiNameCharError $Name
    if ($bad) { return $bad }
    # 同一个字可以有组合前后两种写法（é 与 e + U+0301），磁盘上是两个目录：只收规范化（NFC）的写法。
    # 不能用 -cne 比较：PowerShell 的字符串比较按文化规则，把这两种写法当成相等
    $nfc = $false
    try { $nfc = $Name.IsNormalized([Text.NormalizationForm]::FormC) } catch {}
    if (-not $nfc) { return '名称含未规范化的组合字符' }
    if ($Name -match '^\.+$') { return '名称不能只由点组成' }
    if ($Name.Length -gt 64) { return '最多 64 个字符' }
    if ($Name -cne $Name.Trim() -or $Name.EndsWith('.')) { return '名称不能以空格开头或结尾，也不能以点结尾' }
    if ($Name -match '^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$') { return '不能使用 Windows 保留的名称（CON、NUL、COM1 等）' }
    if (-not (Test-ProfileName $Name)) { return '环境名称不合法' }
    return ''
}

function Test-UiRoundTrip([IO.FileSystemInfo]$Item) {
    # 名字能原样往返：Win32 路径规范化之后还是这个名字。名字以点或空格结尾的目录（WSL、\\?\ 路径或别的系统拷来的）会被
    # 规范成旁边去掉点 / 空格的那个目录，对它读配置、改名、回收都会落到别的目录上
    try { return [string]::Equals([IO.Path]::GetFileName([IO.Path]::GetFullPath($Item.FullName)), $Item.Name, [StringComparison]::Ordinal) }
    catch { return $false }
}

function Get-UiTakenNames([string]$Except) {
    # profiles 下已占用的名字（文件和目录，含隐藏项），不分大小写，另记规范化（NFC）后的写法；$Except 是不算在内的目录名
    # （改名时的原目录）。新建、改名、导入的重名检查用它：profiles 按目录区分大小写时，Test-Path 只认完全相同的名字，
    # 挡不住只差大小写的新目录
    $taken = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    if (-not (Test-Path -LiteralPath $ProfilesDir -PathType Container)) { return , $taken }
    foreach ($e in ([IO.DirectoryInfo]$ProfilesDir).EnumerateFileSystemInfos()) {
        if ($Except -and [string]::Equals($e.Name, $Except, [StringComparison]::Ordinal)) { continue }
        [void]$taken.Add($e.Name)
        try { [void]$taken.Add($e.Name.Normalize()) } catch {}
    }
    return , $taken
}

function Test-UiNameTaken([string]$Name, $Taken) {
    # $Taken 是 Get-UiTakenNames 的结果；Test-Path 另外挡住 8.3 短名这类 Windows 认作同一项的别名
    return $Taken.Contains($Name) -or (Test-Path -LiteralPath (Join-Path $ProfilesDir $Name))
}

function Get-UiProfileDir($Name) {
    # 已有环境的目录：名称合法、就在 profiles 下一层、有 fingerprint.json，并且就是磁盘上的目录名（只允许大小写不同），
    # 否则一律“没有这个环境”。只认名字能原样往返的目录（Test-UiRoundTrip）：Windows 会把结尾的点或空格、8.3 短名换成
    # 别的目录，这些别名都不算。按目录区分大小写的 profiles 里可以有只差大小写的几个目录：这时哪个都不取（运行检查、
    # 关闭都不分大小写，会作用到另一个上），按名称有歧义拒绝。
    # 返回的目录用磁盘上的真实名字（结果里的名称、改名和回收站用的路径都与目录完全一致）。
    $missing = New-FpError 'NOT_FOUND' "没有环境「$Name」"
    if ($Name -isnot [string] -or -not (Test-ProfileName $Name)) { throw $missing }
    $dir = Join-Path $ProfilesDir $Name
    $parent = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($dir))
    if ($parent -ne [IO.Path]::GetFullPath($ProfilesDir).TrimEnd('\')) { throw $missing }
    if (-not (Test-Path -LiteralPath $ProfilesDir -PathType Container)) { throw $missing }
    $found = @(([IO.DirectoryInfo]$ProfilesDir).EnumerateDirectories() |
        Where-Object { [string]::Equals($_.Name, $Name, [StringComparison]::OrdinalIgnoreCase) -and (Test-UiRoundTrip $_) })
    if ($found.Count -gt 1) {
        $list = @($found | ForEach-Object { "「$($_.Name)」" }) -join '、'
        throw (New-FpError 'NOT_FOUND' "名称有歧义：profiles 里有只差大小写的多个目录（$list），不知道指的是哪一个，没有动其中任何一个。请先在资源管理器里把其中一个改成别的名字")
    }
    if ($found.Count -eq 0 -or -not (Test-Path -LiteralPath (Join-Path $found[0].FullName 'fingerprint.json') -PathType Leaf)) { throw $missing }
    return $found[0]
}

# ---------- 环境 ----------
function Get-UiChromeCommandLines {
    return @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | ForEach-Object { [string]$_.CommandLine })
}

function Get-UiChromeProcesses {
    # 本机的 chrome.exe 进程（只读）：[{ ProcessId, CommandLine }]
    return @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" |
        ForEach-Object { [pscustomobject]@{ ProcessId = [int]$_.ProcessId; CommandLine = [string]$_.CommandLine } })
}

function Test-UiRunning([string]$Dir, $CommandLines) {
    # 与 fp.ps1 相同：进程命令行里出现这个环境的 data 目录就算在运行
    $pattern = [regex]::Escape((Join-Path $Dir 'data'))
    foreach ($c in $CommandLines) { if ($c -match $pattern) { return $true } }
    return $false
}

function ConvertTo-UiSeed($Value) {
    # 接口里的种子一律是字符串：JSON 数字超过 2^53 会在界面里丢精度
    if ($Value -is [ValueType] -and $Value -isnot [bool]) { return [string]::Format($Invariant, '{0}', $Value) }
    return $Value
}

function Get-UiConfigReadError($Exception) {
    # 读 fingerprint.json 失败时给界面的说明。PS 5.1 的 ConvertFrom-Json 报错常把整段文件附在消息里（旧 proxy 字段常带
    # 账号密码）：只转述带类别的消息（启动器 Read-Config 抛的 INVALID_CONFIG 不含文件内容），其余一律换成固定文字
    if ($Exception -and $Exception.Data['FpCode']) { return [string]$Exception.Message }
    return 'fingerprint.json 读不了或不是有效的 JSON'
}

function ConvertTo-UiFinite($Value) {
    # 手改的 fingerprint.json 可以写裸 NaN / Infinity（PS 5.1 的 ConvertFrom-Json 照收），ConvertTo-Json 又原样写出，界面
    # 解析不了整个响应、列表变空。这样的数与启动器一样当作无效值：视图里为 null（数组、对象里的也一样）
    if ($Value -is [double] -or $Value -is [single]) {
        if ([double]::IsNaN($Value) -or [double]::IsInfinity($Value)) { return $null }
        return $Value
    }
    if ($Value -is [array]) {
        $list = New-Object System.Collections.ArrayList
        foreach ($x in $Value) { [void]$list.Add((ConvertTo-UiFinite $x)) }
        return , $list.ToArray()
    }
    if ($Value -is [System.Management.Automation.PSCustomObject]) {
        $o = [ordered]@{}
        foreach ($p in $Value.PSObject.Properties) { $o[$p.Name] = ConvertTo-UiFinite $p.Value }
        return [pscustomobject]$o
    }
    return $Value
}

function Get-UiDigest([string]$Text) {
    # 文字的 SHA-256（大写十六进制）
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($Text))).Replace('-', '') } finally { $sha.Dispose() }
}

function Get-UiExitKey($Cfg) {
    # 这个环境现在用的代理：exit.json 里记的是哪个代理的出口，换了代理就不算数（文件里只存它的摘要，不存账号）。没有代理、配置不对时为 ''
    if ($Cfg -isnot [System.Management.Automation.PSCustomObject]) { return '' }
    try { $proxy = Get-FpProxyLogin $Cfg } catch { return '' }
    if ($proxy) { return $proxy.Key }
    if (Get-FpLocalProxyPort $Cfg.localProxy) { return [string]$Cfg.localProxy }
    return ''
}

function Read-UiExit([string]$Dir, $Cfg) {
    # profiles\<名称>\exit.json：上次「检测代理」看到的出口 { ip, country, region, city, org, timezone, checkedAt }；没有、读不了、
    # 或那以后换了代理时返回 $null
    $key = Get-UiExitKey $Cfg
    $file = Join-Path $Dir 'exit.json'
    if (-not $key -or -not (Test-Path -LiteralPath $file -PathType Leaf)) { return $null }
    try { $saved = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json } catch { return $null }
    if ($saved -isnot [System.Management.Automation.PSCustomObject] -or $saved.proxy -isnot [string] -or $saved.proxy -cne (Get-UiDigest $key) -or
        -not ($saved.checkedAt -is [int] -or $saved.checkedAt -is [long]) -or $saved.ip -isnot [string]) { return $null }
    $exit = [ordered]@{}
    foreach ($k in 'ip', 'country', 'region', 'city', 'org', 'timezone') { $exit[$k] = [string]$saved.$k }
    $exit['checkedAt'] = [long]$saved.checkedAt
    return $exit
}

function ConvertTo-UiProfile([IO.DirectoryInfo]$Dir, $CommandLines) {
    # fingerprint.json 里启动器认识的字段（$UiProfileKeys）原样返回（非有限的数为 null），另加 name、running、lastLaunched、
    # lastEngine、derived、hasRemoteProxyPassword、exit（上次「检测代理」看到的出口）；读不了时带 configError（不含文件内容）。
    # 其他键（旧版的 proxy 常带账号密码、未知键）不返回：界面用不到，它们原样留在文件里。
    $o = [ordered]@{}
    $cfg = $null
    $problem = $null
    try { $cfg = Read-Config $Dir.FullName } catch { $problem = Get-UiConfigReadError $_.Exception }
    if (-not $problem -and $cfg -isnot [System.Management.Automation.PSCustomObject]) { $problem = '内容不是 JSON 对象' }
    if ($cfg -is [System.Management.Automation.PSCustomObject]) {
        foreach ($p in $cfg.PSObject.Properties) {
            # fp.ps1 读字段不分大小写（手改成 "Timezone" 也照样生效）：按规范名返回，界面看到的就是启动器实际用的值
            $known = $UiProfileKeys | Where-Object { $_ -eq $p.Name } | Select-Object -First 1
            if ($known) { $o[$known] = ConvertTo-UiFinite $p.Value }
        }
    }
    if ($o.Contains('seed')) { $o['seed'] = ConvertTo-UiSeed $o['seed'] }
    # 手改时写坏的代理地址（启动器会拒绝）里可能有账号密码：除非只是“主机:端口”的样子，否则不原样返回
    $address = $o['remoteProxy']
    if ($null -ne $address -and $address -cne '' -and -not (Get-FpRemoteProxy $address) -and "$address" -notmatch '^(\w+://)?[^\s:@/]*(:[0-9]*)?/?\z') {
        $o['remoteProxy'] = $(if ("$address" -match '^\w+://') { $Matches[0] } else { '' }) + '***'
    }
    $o['hasRemoteProxyPassword'] = $null -ne $cfg -and [bool]$cfg.remoteProxyPassword
    $o['exit'] = Read-UiExit $Dir.FullName $cfg
    $o['name'] = $Dir.Name
    $o['running'] = Test-UiRunning $Dir.FullName $CommandLines
    # 上次成功打开的时间和内核（state.json，fp.ps1 每次启动后写入）；没有记录或读不了时为 null
    $state = Read-FpLaunchState $Dir.FullName
    $o['lastLaunched'] = $(if ($state) { $state.lastLaunched } else { $null })
    $o['lastEngine'] = $(if ($state) { $state.engine } else { $null })
    if ($cfg -is [System.Management.Automation.PSCustomObject] -and (Test-Seed $cfg.seed)) {
        $t = Get-DerivedTextParams ([long]$cfg.seed)
        $o['derived'] = [ordered]@{ hardwareConcurrency = Get-DerivedConcurrency ([long]$cfg.seed); textContrast = $t.Contrast; textGamma = $t.Gamma }
    } else {
        $o['derived'] = [ordered]@{ hardwareConcurrency = $null; textContrast = $null; textGamma = $null }
    }
    $o.Remove('configError')
    if ($problem) { $o['configError'] = $problem }
    return $o
}

function Get-UiProfileDirs {
    # 列表里的环境目录：profiles 下一层、名字能原样往返（Test-UiRoundTrip）、有 fingerprint.json。名字以点或空格结尾的
    # 目录读到的是旁边那个目录的配置，不列出
    return @(Get-ChildItem -LiteralPath $ProfilesDir -Directory -ErrorAction SilentlyContinue |
        Where-Object { (Test-UiRoundTrip $_) -and (Test-Path -LiteralPath (Join-Path $_.FullName 'fingerprint.json') -PathType Leaf) })
}

function Get-UiProfiles {
    $cmd = Get-UiChromeCommandLines
    $list = New-Object System.Collections.ArrayList
    foreach ($d in Get-UiProfileDirs) { [void]$list.Add((ConvertTo-UiProfile $d $cmd)) }
    return , $list.ToArray()
}

function Get-UiRunning {
    $cmd = Get-UiChromeCommandLines
    $names = New-Object System.Collections.ArrayList
    foreach ($d in Get-UiProfileDirs) { if (Test-UiRunning $d.FullName $cmd) { [void]$names.Add($d.Name) } }
    return , [string[]]$names.ToArray()
}

function Test-UiNewFields($Given, $Errors) {
    # 新建环境的字段（$Given：字段名 → 值，不含 name）：逐个校验，再按合并了默认平台的配置查跨字段规则。
    # 返回校验后的值（[ordered]，没给的字段不在里面）；问题写进 $Errors，有问题时返回值不能用。
    $v = [ordered]@{}
    foreach ($k in $UiFieldNames) {
        if (-not $Given.Contains($k)) { continue }
        $value = $Given[$k]
        # 数字字段、canvas、本机代理、内核、分组、备注传 '' 等同于不传
        if ($null -eq $value -or ($value -is [string] -and $value -eq '' -and $UiOptional -contains $k)) { continue }
        # 语言包要按环境用的内核核对，放到 Test-UiCombination 里查
        if ($k -ceq 'lang') { $v[$k] = $value; continue }
        $r = Test-UiField $k $value
        if ($r.Error) { $Errors[$k] = $r.Error } else { $v[$k] = $r.Value }
    }
    foreach ($k in $UiRequired.Keys) { if (-not $v.Contains($k) -and -not $Errors.Contains($k)) { $Errors[$k] = $UiRequired[$k] } }
    $merged = @{ platform = 'windows' }
    foreach ($k in $v.Keys) { $merged[$k] = $v[$k] }
    Test-UiCombination $merged ([string[]]@($v.Keys)) $Errors
    return $v
}

function New-UiConfig($Values, [string]$Dir, [hashtable]$Used = $null) {
    # 新环境的 fingerprint.json：字段、默认值和顺序与 fp.ps1 新建环境相同。没给的 CPU / 文字参数按种子生成
    # （New-Concurrency / New-TextParams，避开其他环境在用的文字参数）；windows / 本机平台默认用真实显卡（gpu: real），
    # 完整版本号默认与内核一致（fullVersion: engine）；macOS 不写 CPU，macOS / Linux 不写 gpu（内核按种子档案）。
    # -Used：批量新建 / 导入时调用方读好的已用文字参数（见 New-TextParams、Add-UiUsedText），省略时现读。
    $v = $Values
    $seed = $v['seed']
    $platform = if ($v.Contains('platform')) { $v['platform'] } else { 'windows' }
    $text = if ($v.Contains('textContrast') -and $v.Contains('textGamma')) { $null } else { New-TextParams $seed $Dir -Used $Used }
    $cfg = [ordered]@{
        seed     = $seed
        platform = $platform
        brand    = $(if ($v.Contains('brand')) { $v['brand'] } else { 'Chrome' })
        timezone = $v['timezone']
        lang     = $v['lang']
    }
    if ($platform -ne 'macos') { $cfg['hardwareConcurrency'] = $(if ($v.Contains('hardwareConcurrency')) { $v['hardwareConcurrency'] } else { New-Concurrency $seed }) }
    $cfg['textContrast'] = $(if ($v.Contains('textContrast')) { $v['textContrast'] } else { $text.Contrast })
    $cfg['textGamma'] = $(if ($v.Contains('textGamma')) { $v['textGamma'] } else { $text.Gamma })
    if ($v.Contains('deviceMemory')) { $cfg['deviceMemory'] = $v['deviceMemory'] }
    if ($v['canvas'] -eq 'noise') { $cfg['canvas'] = 'noise' }
    if ($v.Contains('gpu')) { $cfg['gpu'] = $v['gpu'] } elseif ($platform -ceq '' -or $platform -ceq 'windows') { $cfg['gpu'] = 'real' }
    $cfg['fullVersion'] = $(if ($v.Contains('fullVersion')) { $v['fullVersion'] } else { 'engine' })
    foreach ($k in 'engine', 'localProxy', 'remoteProxy', 'remoteProxyUser', 'remoteProxyPassword') { if ($v.Contains($k)) { $cfg[$k] = $v[$k] } }
    if ($v['requireProxy'] -eq $true) { $cfg['requireProxy'] = $true }
    foreach ($k in 'group', 'note') { if ($v.Contains($k)) { $cfg[$k] = $v[$k] } }
    $cfg['created'] = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    return [pscustomobject]$cfg
}

function Get-UiUsedText {
    # 批量新建 / 导入开始时读一次全部现有环境在用的文字参数（Get-OtherTextParams；排除的是一个不存在的目录）
    return Get-OtherTextParams (Join-Path $ProfilesDir ([guid]::NewGuid().ToString('N')))
}

function Add-UiUsedText([hashtable]$Used, $Cfg, [string]$Name, [bool]$Auto) {
    # 刚写好的新环境：文字参数生效时（规则同 Get-OtherTextParams：按它实际用的内核判断，noise 不算）记进 $Used，
    # 这一批后面的环境避开它。结果与每建一个都把 profiles 重读一遍相同。$Auto：自动选出的内核是否自然模式
    $p = Get-EffectiveTextParams $Cfg (Test-FpEngineNatural $Cfg $Auto)
    if ($p) { $Used["$(Format-Number $p.Contrast)/$(Format-Number $p.Gamma)"] = $Name }
}

function New-UiProfile($Fields) {
    # 新建一个环境：先查名称和全部字段，都通过才建目录、写配置
    if ($Fields -isnot [System.Management.Automation.PSCustomObject]) { throw (New-UiValidation ([ordered]@{ name = '参数无效' })) }
    $errors = [ordered]@{}
    $given = @{}
    foreach ($p in $Fields.PSObject.Properties) {
        if ($p.Name -ceq 'name' -or $UiFieldNames -ccontains $p.Name) { $given[$p.Name] = $p.Value } else { $errors[$p.Name] = '不支持的字段' }
    }
    $name = $given['name']
    $given.Remove('name')
    $nameError = Get-UiNameError $name
    if (-not $nameError -and (Test-UiNameTaken $name (Get-UiTakenNames))) { $nameError = '已有同名环境' }
    if ($nameError) { $errors['name'] = $nameError }
    $v = Test-UiNewFields $given $errors
    if ($errors.Count) { throw (New-UiValidation $errors) }
    $dir = Join-Path $ProfilesDir $name
    $cfg = New-UiConfig $v $dir
    [void][IO.Directory]::CreateDirectory($dir)
    Save-Config $dir $cfg
    return ConvertTo-UiProfile (Get-Item -LiteralPath $dir) (Get-UiChromeCommandLines)
}

function Update-UiProfile($Name, $Patch, $CommandLines) {
    # 局部修改：出现的键覆盖，值为 null 的键删除，其余键（包括旧的 proxy）原样保留；不能改名（renameProfile）。
    # 运行中拒绝（与 [E] 相同），只改分组 / 备注时例外：启动器不读这两个键。$CommandLines 省略时现查进程。
    $dir = Get-UiProfileDir $Name
    if ($Patch -isnot [System.Management.Automation.PSCustomObject]) { throw (New-UiValidation ([ordered]@{ patch = '参数无效' })) }
    if ($null -eq $CommandLines) { $CommandLines = @(Get-UiChromeCommandLines) }
    # 与目录名相同的 name 不算修改
    $keys = @($Patch.PSObject.Properties | Where-Object { -not ($_.Name -ceq 'name' -and $_.Value -is [string] -and $_.Value -ceq $dir.Name) } |
        ForEach-Object { $_.Name })
    $metaOnly = $keys.Count -gt 0 -and @($keys | Where-Object { $UiMetaKeys -cnotcontains $_ }).Count -eq 0
    if (-not $metaOnly -and (Test-UiRunning $dir.FullName $CommandLines)) {
        throw (New-FpError 'RUNNING' "环境「$($dir.Name)」正在运行，请先关闭该浏览器窗口再修改配置（分组和备注随时可以改）。")
    }
    try { $cfg = Read-Config $dir.FullName } catch { throw (New-FpError 'INVALID_CONFIG' "环境「$($dir.Name)」的配置无法读取：$(Get-UiConfigReadError $_.Exception)") }
    if ($cfg -isnot [System.Management.Automation.PSCustomObject]) { throw (New-FpError 'INVALID_CONFIG' "环境「$($dir.Name)」的 fingerprint.json 不是 JSON 对象，请手动修复。") }
    $errors = [ordered]@{}
    $set = [ordered]@{}
    $drop = New-Object System.Collections.ArrayList
    foreach ($p in $Patch.PSObject.Properties) {
        $k = $p.Name
        $value = $p.Value
        if ($k -ceq 'name') { if (-not ($value -is [string] -and $value -ceq $dir.Name)) { $errors['name'] = '环境名称就是目录名，改名请用「重命名」' }; continue }
        if ($UiFieldNames -cnotcontains $k) { $errors[$k] = '不支持的字段'; continue }
        if ($value -is [string] -and $value -eq '' -and $UiOptional -contains $k) { $value = $null }
        if ($null -eq $value) {
            if ($UiRequired.ContainsKey($k)) { $errors[$k] = $UiRequired[$k] } else { [void]$drop.Add($k) }
            continue
        }
        # 语言包要按环境用的内核核对，放到 Test-UiCombination 里查
        if ($k -ceq 'lang') { $set[$k] = $value; continue }
        $r = Test-UiField $k $value
        if ($r.Error) { $errors[$k] = $r.Error }
        elseif ($null -eq $r.Value) { [void]$drop.Add($k) }
        else { $set[$k] = $r.Value }
    }
    # 去掉代理时账号密码跟着去掉，去掉账号时密码跟着去掉：不留没人用的凭据
    foreach ($pair in @(@('remoteProxy', 'remoteProxyUser'), @('remoteProxyUser', 'remoteProxyPassword'))) {
        if ($drop -ccontains $pair[0] -and -not $set.Contains($pair[1]) -and $drop -cnotcontains $pair[1]) { [void]$drop.Add($pair[1]) }
    }
    # 跨字段规则按改完后的配置查（键名不分大小写，与启动器读配置相同）
    $merged = @{}
    foreach ($p in $cfg.PSObject.Properties) { $merged[$p.Name] = $p.Value }
    foreach ($k in $drop) { $merged.Remove($k) }
    foreach ($k in $set.Keys) { $merged[$k] = $set[$k] }
    Test-UiCombination $merged ([string[]]@(@($set.Keys) + @($drop))) $errors
    if ($errors.Count) { throw (New-UiValidation $errors) }
    foreach ($k in $drop) { $cfg.PSObject.Properties.Remove($k) }
    foreach ($k in $set.Keys) { $cfg | Add-Member -NotePropertyName $k -NotePropertyValue $set[$k] -Force }
    Save-Config $dir.FullName $cfg
    return ConvertTo-UiProfile $dir $CommandLines
}

function Get-UiCheckUrl($Expected) {
    # 离线体检页的地址：file:///<安装目录>/check/index.html#e=<base64url(UTF-8 JSON)>。路径交给 [Uri] 转义
    # （空格、#、%、中文都会编码），片段只有 base64url 字符：整个网址不含空白和引号，能过 fp.ps1 的网址检查。
    $json = ConvertTo-Json -InputObject $Expected -Depth 8 -Compress
    $b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)).TrimEnd('=').Replace('+', '-').Replace('/', '_')
    return (New-Object Uri (Join-Path $Root 'check\index.html')).AbsoluteUri + '#e=' + $b64
}

function Start-UiProfile($Name, $Options) {
    # 只打开已有环境（命令行遇到不存在的名称会新建，这里不会）；检查、参数和提醒都走 fp.ps1 的同一个函数。
    # 选项只有 url（http / https 网址，字符串或数组）或 check: true（打开离线体检页），二者互斥；值为 null 等同于没给。
    # 有自己的代理时先启动转发程序，等它登录代理（最长几十秒）再打开浏览器：这期间不挡其他请求（New-UiDeferred）。
    $dir = Get-UiProfileDir $Name
    $urls = New-Object System.Collections.ArrayList
    $hasUrl = $false
    $check = $false
    if ($null -ne $Options) {
        if ($Options -isnot [System.Management.Automation.PSCustomObject]) { throw (New-FpError 'INVALID_URL' '打开选项无效') }
        foreach ($p in $Options.PSObject.Properties) {
            if ($null -eq $p.Value -and $p.Name -cin 'url', 'check') { continue }
            if ($p.Name -ceq 'check') {
                if ($p.Value -isnot [bool] -or -not $p.Value) { throw (New-FpError 'INVALID_URL' 'check 只能是 true（打开离线体检页）') }
                $check = $true
                continue
            }
            if ($p.Name -cne 'url') { throw (New-FpError 'INVALID_URL' "不支持的打开选项：$($p.Name)") }
            $hasUrl = $true
            foreach ($u in @($p.Value)) {
                # 只能是 http / https：UNC、file:、data: 等会让系统直接连别的主机，绕过代理。其余由 fp.ps1 按命令行规则再查
                $uri = $null
                if ($u -isnot [string] -or $u -notmatch '^https?://' -or -not [Uri]::TryCreate($u, [UriKind]::Absolute, [ref]$uri) -or
                    $uri.Scheme -notin 'http', 'https' -or -not $uri.Host) {
                    throw (New-FpError 'INVALID_URL' "网址无效（只能打开 http:// 或 https:// 网址）：$u")
                }
                [void]$urls.Add($u)
            }
        }
    }
    if ($check -and $hasUrl) { throw (New-FpError 'INVALID_URL' '网址和体检页不能同时打开') }
    $net = Get-NetworkProxySummary
    if ($check) {
        if (-not (Test-Path -LiteralPath (Join-Path $Root 'check\index.html') -PathType Leaf)) {
            throw (New-FpError 'NOT_FOUND' '缺少体检页 check\index.html，请重新运行安装程序；未启动浏览器。')
        }
        # 预期值按这次启动的配置和内核算（Get-FpLaunchPlan 只读：不写文件、不连端口、不启动）
        $plan = Get-FpLaunchPlan -Name $dir.Name -Net $net
        [void]$urls.Add((Get-UiCheckUrl $plan.Expected))
    }
    $cfg = $null
    try { $cfg = Read-Config $dir.FullName } catch {}   # 读不了时由启动器报错
    if ($cfg.remoteProxy) {
        # 配置不对、正在运行时不必去连代理：先查一遍（只读）
        $plan = Get-FpLaunchPlan -Name $dir.Name -Url ([string[]]$urls.ToArray()) -Net $net
        if (Test-UiRunning $dir.FullName @(Get-UiChromeCommandLines)) { throw (New-FpError 'RUNNING' "请先关闭环境「$($dir.Name)」的浏览器窗口，再重新启动以应用隐私设置。") }
        return New-UiDeferred 'launch' (Start-FpProfileRelay $plan $net) @{ Name = $dir.Name; Urls = [string[]]$urls.ToArray(); Net = $net }
    }
    return Open-UiProfile $dir.Name ([string[]]$urls.ToArray()) $net $null
}

function Open-UiProfile([string]$Name, [string[]]$Urls, $Net, $Relay) {
    $warnings = $null
    $null = Start-FingerprintProfile -Name $Name -Url $Urls -Net $Net -Relay $Relay -WarningVariable warnings -WarningAction SilentlyContinue
    return [ordered]@{ name = $Name; warnings = [string[]]@($warnings | ForEach-Object { $_.Message }) }
}

# ---------- 检测代理 ----------
$UiNetSeen = $null
function Start-UiProxyCheck($Target) {
    # checkProxy：经代理看一次出口（IP、国家、城市、时区）。$Target 可以给 name（用这个环境保存的代理），也可以给还没保存的
    # remoteProxy、remoteProxyUser、remoteProxyPassword 或 localProxy；给了 name 又没给密码时用保存的密码。
    # 查询只经代理出去：网站看到的是代理的出口，不是本机。
    if ($Target -isnot [System.Management.Automation.PSCustomObject]) { throw (New-UiValidation ([ordered]@{ remoteProxy = '参数无效' })) }
    $given = @{}
    $errors = [ordered]@{}
    foreach ($p in $Target.PSObject.Properties) {
        if ($p.Name -cnotin 'name', 'remoteProxy', 'remoteProxyUser', 'remoteProxyPassword', 'localProxy') { $errors[$p.Name] = '不支持的字段'; continue }
        if ($p.Name -cne 'name' -and $null -ne $p.Value -and -not ($p.Value -is [string] -and $p.Value -eq '')) {
            $r = Test-UiField $p.Name $p.Value
            if ($r.Error) { $errors[$p.Name] = $r.Error }
        }
        $given[$p.Name] = $p.Value
    }
    if ($errors.Count) { throw (New-UiValidation $errors) }
    $dir = $null
    $saved = $null
    if ($null -ne $given['name']) {
        $dir = Get-UiProfileDir $given['name']
        try { $saved = Read-Config $dir.FullName } catch { throw (New-FpError 'INVALID_CONFIG' "环境「$($dir.Name)」的配置无法读取：$(Get-UiConfigReadError $_.Exception)") }
    }
    $config = [ordered]@{ remoteProxy = $given['remoteProxy']; remoteProxyUser = $given['remoteProxyUser']; remoteProxyPassword = $given['remoteProxyPassword']; localProxy = $given['localProxy'] }
    if (-not $given['remoteProxy'] -and -not $given['localProxy']) {
        if ($null -eq $saved) { throw (New-UiValidation ([ordered]@{ remoteProxy = '请填写代理地址' })) }
        foreach ($k in @($config.Keys)) { $config[$k] = $saved.$k }
    } elseif ($null -ne $saved -and $given['remoteProxyUser'] -and -not $given.ContainsKey('remoteProxyPassword')) { $config['remoteProxyPassword'] = $saved.remoteProxyPassword }
    $config = [pscustomobject]$config
    $proxy = Get-FpProxyLogin $config
    $via = ''
    if ($proxy) {
        # 只要系统代理的地址：半分钟内的摘要接着用，一次检测很多个环境时不用每次都查路由表
        if (-not $UiNetSeen -or $UiNetSeen.Clock.ElapsedMilliseconds -gt 30000) { $script:UiNetSeen = @{ Net = Get-NetworkProxySummary; Clock = [Diagnostics.Stopwatch]::StartNew() } }
        $via = Get-FpFrontProxy $UiNetSeen.Net $proxy
    }
    elseif (Get-FpLocalProxyPort $config.localProxy) { $proxy = Get-FpRemoteProxy $config.localProxy }
    else { throw (New-FpError 'INVALID_CONFIG' "环境「$($dir.Name)」没有设代理") }
    $relay = Start-FpRelay $proxy $via '' $FpExitUrls
    $relay | Add-Member -NotePropertyMembers @{ Reply = $null } -Force
    # 检测的正是这个环境保存着的代理时，把结果记下来（exit.json）
    $key = Get-UiExitKey $config
    return New-UiDeferred 'check' $relay @{ Proxy = $proxy; Via = $via; Key = $key; Dir = $(if ($dir -and $key -and $key -ceq (Get-UiExitKey $saved)) { $dir.FullName } else { '' }) }
}

function ConvertTo-UiExitText($Value, [int]$Max = 100) {
    # 查询网站给的文字：只要字符串，去掉控制字符，限制长度
    if ($Value -isnot [string]) { return '' }
    $text = ($Value -replace '\p{Cc}', ' ').Trim()
    if ($text.Length -gt $Max) { $text = $text.Substring(0, $Max) }
    return $text
}

function Complete-UiProxyCheck($Relay, $Data) {
    # 把转发程序取回的两个网页换成出口信息。ipinfo.io 给位置和时区；Cloudflare 那一份是另一条连接看到的 IP：两边不同说明代理每次连接都换出口
    $reply = $Relay.Reply
    if (-not $reply['ok']) { throw (New-FpError 'PROXY_DOWN' (Get-FpRelayMessage $reply $Data.Proxy)) }
    $info = $null
    if ($reply['body0']) { try { $info = ConvertFrom-Json -InputObject $reply['body0'] } catch {} }
    $trace = @{}
    foreach ($line in "$($reply['body1'])".Split("`n")) { $k = $line.IndexOf('='); if ($k -gt 0) { $trace[$line.Substring(0, $k)] = $line.Substring($k + 1).Trim() } }
    $address = { param($text) $ip = $null; if ($text -is [string] -and [Net.IPAddress]::TryParse($text, [ref]$ip)) { $ip } }
    $first = & $address $info.ip
    $second = & $address $trace['ip']
    if (-not $first -and -not $second) { throw (New-FpError 'PROXY_DOWN' '代理能用，但查询出口 IP 的网站没有给出结果，请稍后再试') }
    $country = @($(if ($first) { $info.country }), $trace['loc'] | Where-Object { $_ -is [string] -and $_ -cmatch '^[A-Z]{2}\z' }) | Select-Object -First 1
    $zone = if ($first -and $info.timezone -is [string] -and $info.timezone -cmatch '^[A-Za-z0-9_+/-]{1,64}\z') { $info.timezone } else { '' }
    $exit = [ordered]@{
        ip = $(if ($first) { $first } else { $second }).ToString(); country = "$country"
        region = ConvertTo-UiExitText $info.region; city = ConvertTo-UiExitText $info.city; org = ConvertTo-UiExitText $info.org; timezone = $zone
        checkedAt = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    }
    $before = $null
    if ($Data.Dir -and (Test-Path -LiteralPath (Join-Path $Data.Dir 'fingerprint.json') -PathType Leaf)) {
        try {
            $before = Read-UiExit $Data.Dir (Read-Config $Data.Dir)
            $saved = [ordered]@{ proxy = Get-UiDigest $Data.Key }
            foreach ($k in $exit.Keys) { $saved[$k] = $exit[$k] }
            [IO.File]::WriteAllText((Join-Path $Data.Dir 'exit.json'), (ConvertTo-Json -InputObject $saved -Compress), (New-Object Text.UTF8Encoding $false))
        } catch {}
    }
    $exit['ms'] = [int]"0$($reply['ms'])"
    $exit['via'] = $(if ($reply['via']) { $Data.Via } else { '' })
    $exit['rotating'] = $(if ($first -and $second -and $first.AddressFamily -eq $second.AddressFamily) { $first.ToString() -cne $second.ToString() } else { $null })
    $exit['previous'] = $before
    return $exit
}

function Get-UiIdentity($Seed, $ExcludeName) {
    # New-Concurrency / New-TextParams；正在编辑的环境不算“在用”
    if (-not (Test-Seed $Seed)) { throw (New-UiValidation ([ordered]@{ seed = '种子必须是 1 – 9223372036854775807 的整数' })) }
    $except = if ($ExcludeName -is [string] -and (Test-ProfileName $ExcludeName)) { Join-Path $ProfilesDir $ExcludeName }
              else { Join-Path $ProfilesDir ([guid]::NewGuid().ToString('N')) }
    $text = New-TextParams ([long]"$Seed") $except
    return [ordered]@{ hardwareConcurrency = New-Concurrency ([long]"$Seed"); textContrast = $text.Contrast; textGamma = $text.Gamma }
}

function Get-UiNameList($Names) {
    # 批量接口的环境名：字符串数组（可以为空）；按目录名不分大小写去重，保持原来的顺序
    if ($Names -isnot [array] -or @($Names | Where-Object { $_ -isnot [string] }).Count -gt 0) {
        throw (New-FpError 'INVALID_CONFIG' '环境名必须是字符串数组')
    }
    $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
    $list = New-Object 'System.Collections.Generic.List[string]'
    foreach ($n in $Names) { if ($seen.Add($n)) { $list.Add($n) } }
    return , [string[]]$list.ToArray()
}

function ConvertTo-UiFailure([string]$Name, $Exception) {
    # 批量接口里一个环境的失败：{ name, code, message }
    $code = [string]$Exception.Data['FpCode']
    if (-not $code) { $code = 'INTERNAL' }
    return [ordered]@{ name = $Name; code = $code; message = $Exception.Message }
}

function Set-UiProfilesEngine($Names, $EngineId) {
    # pinProfiles：把环境固定到某个内核，null 或 '' 改回自动。每个环境走 updateProfile 的同一套检查
    # （运行中拒绝；语言包按新内核核对），一个失败不影响其他环境。
    $list = Get-UiNameList $Names
    if ($null -ne $EngineId -and -not ($EngineId -is [string] -and $EngineId -eq '')) {
        $r = Test-UiField 'engine' $EngineId
        if ($r.Error) { throw (New-UiValidation ([ordered]@{ engine = $r.Error })) }
    }
    $patch = [pscustomobject]@{ engine = $(if ($EngineId) { [string]$EngineId } else { $null }) }
    $cmd = @(Get-UiChromeCommandLines)
    $updated = New-Object System.Collections.ArrayList
    $failed = New-Object System.Collections.ArrayList
    foreach ($n in $list) {
        try { [void]$updated.Add((Update-UiProfile $n $patch $cmd)) }
        catch { [void]$failed.Add((ConvertTo-UiFailure $n $_.Exception)) }
    }
    return [ordered]@{ updated = $updated.ToArray(); failed = $failed.ToArray() }
}

function Get-UiJsonNumber($Value) {
    # JSON 数字（ConvertFrom-Json 给出的 [int] / [long] / [decimal] / [double]）转成 [double]；文字、布尔、数组等返回 $null
    if ($Value -is [int] -or $Value -is [long] -or $Value -is [decimal]) { return [double]$Value }
    if ($Value -is [double] -and -not [double]::IsNaN($Value) -and -not [double]::IsInfinity($Value)) { return $Value }
    return $null
}

function Rename-UiProfile($Name, $NewName) {
    # renameProfile：改名就是移动环境目录，浏览器数据和 state.json 跟着走，指纹不变。运行中拒绝；新名过名称规则，
    # 不能与 profiles 下其他环境、目录或文件重名（不分大小写，枚举比较）。只改大小写时 [IO.Directory]::Move 不能一步完成：
    # 经临时名两步移动，第二步失败时移回原名。
    $dir = Get-UiProfileDir $Name
    $cmd = @(Get-UiChromeCommandLines)
    if (Test-UiRunning $dir.FullName $cmd) {
        throw (New-FpError 'RUNNING' "环境「$($dir.Name)」正在运行，请先关闭它的浏览器窗口再改名。")
    }
    $problem = Get-UiNameError $NewName
    $caseOnly = (-not $problem) -and [string]::Equals($NewName, $dir.Name, [StringComparison]::OrdinalIgnoreCase)
    if (-not $problem -and -not $caseOnly -and (Test-UiNameTaken $NewName (Get-UiTakenNames $dir.Name))) { $problem = '已有同名环境' }
    if ($problem) { throw (New-UiValidation ([ordered]@{ name = $problem })) }
    $target = Join-Path $ProfilesDir $NewName
    if (-not [string]::Equals($NewName, $dir.Name, [StringComparison]::Ordinal)) {
        $stuck = $null
        try {
            if ($caseOnly) {
                do { $temp = Join-Path $ProfilesDir "$($dir.Name).rename-$([guid]::NewGuid().ToString('N').Substring(0, 8))" }
                while (Test-Path -LiteralPath $temp)
                [IO.Directory]::Move($dir.FullName, $temp)
                try { [IO.Directory]::Move($temp, $target) }
                catch {
                    try { [IO.Directory]::Move($temp, $dir.FullName) } catch { $stuck = [IO.Path]::GetFileName($temp) }
                    throw
                }
            } else {
                [IO.Directory]::Move($dir.FullName, $target)
            }
        } catch {
            $why = $_.Exception.Message
            if ($stuck) { throw (New-Object Exception "环境「$($dir.Name)」改名失败，目录暂时留在「$stuck」，请在资源管理器里改回原名：$why") }
            throw (New-Object Exception "环境「$($dir.Name)」改名失败（可能有程序正在使用这个目录）：$why")
        }
    }
    return ConvertTo-UiProfile ([IO.DirectoryInfo]$target) $cmd
}

# 移到回收站：测试包装可以先定义同名函数替换它（只在未定义时定义）。不提供彻底删除。
if (-not (Get-Command Move-FpToRecycleBin -ErrorAction SilentlyContinue)) {
    function Move-FpToRecycleBin([string]$Path) {
        # Shell 的“删除到回收站”（IFileOperation，FOF_ALLOWUNDO），与资源管理器里按 Delete 相同，可以从回收站还原。
        # 放不进回收站时（目录比这个盘的回收站容量大、这个盘设成删除时不移到回收站、盘上没有回收站），外壳会悄悄改成彻底删除：
        # 这里在它动手前取消整个操作并报错，什么都不删（见 FpRecycleBin）。网络盘、U 盘本来就没有回收站，直接拒绝。
        $drive = $null
        try { $drive = New-Object IO.DriveInfo ([IO.Path]::GetPathRoot($Path)) } catch {}
        if (-not $drive -or $drive.DriveType -ne [IO.DriveType]::Fixed) {
            throw "「$Path」不在本机固定磁盘上，没有回收站：为免被彻底删除，没有移动它，请在资源管理器里处理。"
        }
        if (-not (Test-Path -LiteralPath $Path -PathType Container)) { throw "找不到目录「$Path」" }
        if (-not ('FingerprintBrowser.FpRecycleBin' -as [type])) {
            Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Threading;

namespace FingerprintBrowser {
    // 移到回收站：IFileOperation 删除（FOF_ALLOWUNDO），不弹任何对话框。外壳放不进回收站时会改成彻底删除，这里在它动手前
    // 取消整个操作：PostDeleteItem 成功却没有回收站里的新项（没进回收站，接下来就要逐个彻底删除），或 PreDeleteItem 的标志里
    // 没有 TSF_DELETE_RECYCLE_IF_POSSIBLE（这一项要被彻底删除），都返回 E_ABORT。PostDeleteItem 报这一项失败时（文件被占用、
    // 没有权限）也返回 E_ABORT：不只靠 FOFX_EARLYFAILURE 停下，失败原因按 HRESULT 换成可读的文字。
    public static class FpRecycleBin {
        [ComImport, Guid("43826d1e-e718-42ee-bc55-a1e261c37bfe"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IShellItem {
            void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
            void GetParent(out IShellItem ppsi);
            void GetDisplayName(uint sigdnName, out IntPtr ppszName);
            void GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
            void Compare(IShellItem psi, uint hint, out int piOrder);
        }

        [ComImport, Guid("04b0f1a7-9490-44bc-96e1-4296a31252e2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IFileOperationProgressSink {
            [PreserveSig] int StartOperations();
            [PreserveSig] int FinishOperations(int hrResult);
            [PreserveSig] int PreRenameItem(uint dwFlags, IShellItem psiItem, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName);
            [PreserveSig] int PostRenameItem(uint dwFlags, IShellItem psiItem, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName, int hrRename, IShellItem psiNewlyCreated);
            [PreserveSig] int PreMoveItem(uint dwFlags, IShellItem psiItem, IShellItem psiDestinationFolder, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName);
            [PreserveSig] int PostMoveItem(uint dwFlags, IShellItem psiItem, IShellItem psiDestinationFolder, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName, int hrMove, IShellItem psiNewlyCreated);
            [PreserveSig] int PreCopyItem(uint dwFlags, IShellItem psiItem, IShellItem psiDestinationFolder, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName);
            [PreserveSig] int PostCopyItem(uint dwFlags, IShellItem psiItem, IShellItem psiDestinationFolder, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName, int hrCopy, IShellItem psiNewlyCreated);
            [PreserveSig] int PreDeleteItem(uint dwFlags, IShellItem psiItem);
            [PreserveSig] int PostDeleteItem(uint dwFlags, IShellItem psiItem, int hrDelete, IShellItem psiNewlyCreated);
            [PreserveSig] int PreNewItem(uint dwFlags, IShellItem psiDestinationFolder, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName);
            [PreserveSig] int PostNewItem(uint dwFlags, IShellItem psiDestinationFolder, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName, [MarshalAs(UnmanagedType.LPWStr)] string pszTemplateName, uint dwFileAttributes, int hrNew, IShellItem psiNewItem);
            [PreserveSig] int UpdateProgress(uint iWorkTotal, uint iWorkSoFar);
            [PreserveSig] int ResetTimer();
            [PreserveSig] int PauseTimer();
            [PreserveSig] int ResumeTimer();
        }

        [ComImport, Guid("947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        interface IFileOperation {
            uint Advise(IFileOperationProgressSink pfops);
            void Unadvise(uint dwCookie);
            void SetOperationFlags(uint dwOperationFlags);
            void SetProgressMessage([MarshalAs(UnmanagedType.LPWStr)] string pszMessage);
            void SetProgressDialog(IntPtr popd);
            void SetProperties(IntPtr pproparray);
            void SetOwnerWindow(IntPtr hwndOwner);
            void ApplyPropertiesToItem(IShellItem psiItem);
            void ApplyPropertiesToItems(IntPtr punkItems);
            void RenameItem(IShellItem psiItem, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName, IFileOperationProgressSink pfopsItem);
            void RenameItems(IntPtr pUnkItems, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName);
            void MoveItem(IShellItem psiItem, IShellItem psiDestinationFolder, [MarshalAs(UnmanagedType.LPWStr)] string pszNewName, IFileOperationProgressSink pfopsItem);
            void MoveItems(IntPtr punkItems, IShellItem psiDestinationFolder);
            void CopyItem(IShellItem psiItem, IShellItem psiDestinationFolder, [MarshalAs(UnmanagedType.LPWStr)] string pszCopyName, IFileOperationProgressSink pfopsItem);
            void CopyItems(IntPtr punkItems, IShellItem psiDestinationFolder);
            void DeleteItem(IShellItem psiItem, IFileOperationProgressSink pfopsItem);
            void DeleteItems(IntPtr punkItems);
            uint NewItem(IShellItem psiDestinationFolder, uint dwFileAttributes, [MarshalAs(UnmanagedType.LPWStr)] string pszName, [MarshalAs(UnmanagedType.LPWStr)] string pszTemplateName, IFileOperationProgressSink pfopsItem);
            void PerformOperations();
            [return: MarshalAs(UnmanagedType.Bool)] bool GetAnyOperationsAborted();
        }

        [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
        static extern void SHCreateItemFromParsingName(string pszPath, IntPtr pbc, [In] ref Guid riid, out IShellItem ppv);

        const int E_ABORT = unchecked((int)0x80004004);
        const uint TSF_DELETE_RECYCLE_IF_POSSIBLE = 0x80;
        // FOF_SILENT | FOF_NOCONFIRMATION | FOF_ALLOWUNDO | FOF_NOCONFIRMMKDIR | FOF_NOERRORUI | FOFX_EARLYFAILURE：
        // 不弹进度、确认和出错对话框，进回收站，出错就停
        const uint Flags = 0x0004 | 0x0010 | 0x0040 | 0x0200 | 0x0400 | 0x00100000;

        sealed class Sink : IFileOperationProgressSink {
            public bool Refused, Recycled;
            // 第一个失败项的 HRESULT（PostDeleteItem 报的；不含这里自己中止的 E_ABORT），没有为 0
            public int FailedHr;
            public int PreDeleteItem(uint dwFlags, IShellItem psiItem) {
                if ((dwFlags & TSF_DELETE_RECYCLE_IF_POSSIBLE) == 0) { Refused = true; return E_ABORT; }
                return 0;
            }
            public int PostDeleteItem(uint dwFlags, IShellItem psiItem, int hrDelete, IShellItem psiNewlyCreated) {
                // 这一项失败：记下原因并停止整个操作，后面的项不再处理
                if (hrDelete < 0) { if (FailedHr == 0 && hrDelete != E_ABORT) FailedHr = hrDelete; return E_ABORT; }
                // 成功却没有回收站里的新项：没进回收站（外壳接下来会改成彻底删除）
                if (psiNewlyCreated == null) { Refused = true; return E_ABORT; }
                Recycled = true;
                return 0;
            }
            public int StartOperations() { return 0; }
            public int FinishOperations(int hrResult) { return 0; }
            public int PreRenameItem(uint dwFlags, IShellItem psiItem, string pszNewName) { return 0; }
            public int PostRenameItem(uint dwFlags, IShellItem psiItem, string pszNewName, int hrRename, IShellItem psiNewlyCreated) { return 0; }
            public int PreMoveItem(uint dwFlags, IShellItem psiItem, IShellItem psiDestinationFolder, string pszNewName) { return 0; }
            public int PostMoveItem(uint dwFlags, IShellItem psiItem, IShellItem psiDestinationFolder, string pszNewName, int hrMove, IShellItem psiNewlyCreated) { return 0; }
            public int PreCopyItem(uint dwFlags, IShellItem psiItem, IShellItem psiDestinationFolder, string pszNewName) { return 0; }
            public int PostCopyItem(uint dwFlags, IShellItem psiItem, IShellItem psiDestinationFolder, string pszNewName, int hrCopy, IShellItem psiNewlyCreated) { return 0; }
            public int PreNewItem(uint dwFlags, IShellItem psiDestinationFolder, string pszNewName) { return 0; }
            public int PostNewItem(uint dwFlags, IShellItem psiDestinationFolder, string pszNewName, string pszTemplateName, uint dwFileAttributes, int hrNew, IShellItem psiNewItem) { return 0; }
            public int UpdateProgress(uint iWorkTotal, uint iWorkSoFar) { return 0; }
            public int ResetTimer() { return 0; }
            public int PauseTimer() { return 0; }
            public int ResumeTimer() { return 0; }
        }

        // 外壳报的失败换成可读的原因（Data["FpHResult"] 是原始 HRESULT）。外壳把整个目录一次移走，失败时什么都没动
        // （Move-FpToRecycleBin 再核对一次目录和配置都还在）。
        static InvalidOperationException Fail(int hr) {
            string why;
            switch (unchecked((uint)hr)) {
                // COPYENGINE_E_SHARING_VIOLATION_SRC / _DEST、ERROR_SHARING_VIOLATION、ERROR_LOCK_VIOLATION
                case 0x80270027: case 0x80270028: case 0x80070020: case 0x80070021:
                    why = "环境目录里有文件正被其他程序使用（浏览器可能还没完全退出），没有移动任何文件，请稍后再试"; break;
                // COPYENGINE_E_ACCESS_DENIED_SRC / _DEST、E_ACCESSDENIED
                case 0x80270021: case 0x80270022: case 0x80070005:
                    why = "没有权限移动这个目录，没有移动任何文件"; break;
                default:
                    why = "外壳没能把它移到回收站（0x" + hr.ToString("X8") + "），没有移动任何文件"; break;
            }
            var e = new InvalidOperationException(why);
            e.Data["FpHResult"] = hr;
            return e;
        }

        // 返回 "recycled"（进了回收站）、"refused"（外壳要彻底删除，已取消，什么都没删）或 "unknown"（没有报告结果）；
        // 其他失败抛异常。在单独的 STA 线程里做，与调用方的线程模型无关。
        public static string Recycle(string path) {
            string status = null;
            Exception error = null;
            var worker = new Thread(() => {
                object op = null;
                IShellItem item = null;
                var sink = new Sink();
                try {
                    op = Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("3ad05575-8857-4850-9277-11b85bdb8e09"), true));
                    var fo = (IFileOperation)op;
                    fo.SetOperationFlags(Flags);
                    uint cookie = fo.Advise(sink);
                    int hr = 0;
                    try {
                        Guid iid = typeof(IShellItem).GUID;
                        SHCreateItemFromParsingName(path, IntPtr.Zero, ref iid, out item);
                        fo.DeleteItem(item, null);
                        try { fo.PerformOperations(); } catch (COMException e) { hr = e.ErrorCode; }
                    } finally { fo.Unadvise(cookie); }
                    // 失败项的原因优先：它返回 E_ABORT 之后，PerformOperations 报的可能只是“已中止”
                    if (!sink.Refused && (sink.FailedHr < 0 || hr < 0)) throw Fail(sink.FailedHr < 0 ? sink.FailedHr : hr);
                    status = sink.Refused ? "refused" : sink.Recycled ? "recycled" : "unknown";
                } catch (COMException e) {
                    error = Fail(e.ErrorCode);
                } catch (Exception e) {
                    error = e;
                } finally {
                    if (item != null) Marshal.ReleaseComObject(item);
                    if (op != null) Marshal.ReleaseComObject(op);
                }
            });
            worker.SetApartmentState(ApartmentState.STA);
            worker.IsBackground = true;
            worker.Start();
            worker.Join();
            if (error != null) throw error is InvalidOperationException ? error : new InvalidOperationException(error.Message, error);
            return status;
        }
    }
}
'@
        }
        $hadConfig = Test-Path -LiteralPath (Join-Path $Path 'fingerprint.json') -PathType Leaf
        $status = $null
        try { $status = [FingerprintBrowser.FpRecycleBin]::Recycle($Path) }
        catch [System.Management.Automation.MethodInvocationException] {
            # 去掉 PowerShell 包的一层（“使用 1 个参数调用 Recycle 时发生异常”），只留外壳失败的原因。原因里说“没有移动任何文件”：
            # 先核对目录和配置都还在才这样说，否则请用户去回收站和环境目录里查看
            $inner = $_.Exception.InnerException
            if (-not $inner) { throw }
            $intact = (Test-Path -LiteralPath $Path -PathType Container) -and
                      (-not $hadConfig -or (Test-Path -LiteralPath (Join-Path $Path 'fingerprint.json') -PathType Leaf))
            if ($intact) { throw $inner.Message }
            $hr = $inner.Data['FpHResult']
            $code = if ($null -ne $hr) { '0x{0:X8}' -f [int]$hr } else { $inner.GetType().Name }
            throw "「$Path」没有完整移到回收站（$code），请到回收站和环境目录里查看。"
        }
        if ($status -ceq 'refused') {
            throw "「$Path」放不进回收站（比这个盘的回收站容量大，或这个盘设置为删除时不移到回收站）：为免被彻底删除，没有删除它，请在资源管理器里处理，或先调大回收站容量。"
        }
        if ($status -cne 'recycled') { throw "「$Path」没有确认移到了回收站，请到回收站和环境目录里查看。" }
    }
}

function Move-UiProfilesToRecycleBin($Names) {
    # recycleProfiles：整个环境目录（配置和浏览器数据）移到 Windows 回收站。每个名字过 Get-UiProfileDir，运行中拒绝；
    # 一个失败不影响其他环境。移完目录还在（例如出错的对话框里点了取消）也算失败。
    $list = Get-UiNameList $Names
    $cmd = @(Get-UiChromeCommandLines)
    $recycled = New-Object 'System.Collections.Generic.List[string]'
    $failed = New-Object System.Collections.ArrayList
    foreach ($n in $list) {
        try {
            $dir = Get-UiProfileDir $n
            if (Test-UiRunning $dir.FullName $cmd) { throw (New-FpError 'RUNNING' "环境「$($dir.Name)」正在运行，请先关闭它的浏览器窗口") }
            Move-FpToRecycleBin $dir.FullName
            if (Test-Path -LiteralPath $dir.FullName) { throw "环境「$($dir.Name)」没有移到回收站（目录还在）" }
            $recycled.Add($dir.Name)
        } catch { [void]$failed.Add((ConvertTo-UiFailure $n $_.Exception)) }
    }
    return [ordered]@{ recycled = [string[]]$recycled.ToArray(); failed = $failed.ToArray() }
}

function Test-UiMainProcess([string]$CommandLine, [string]$Data) {
    # 环境的浏览器主进程：拆开参数后正好有 --user-data-dir=<data>（不分大小写），没有 --type= 参数。按参数比较：
    # 名称里带“ --type=”的环境（在引号里的路径中）不会被当成子进程，“Shop”也不会匹配到“Shop 2”。
    $main = $false
    foreach ($a in [FingerprintBrowser.UiWindows]::SplitArgs($CommandLine)) {
        if ($a.StartsWith('--type=', [StringComparison]::Ordinal)) { return $false }
        if ([string]::Equals($a, "--user-data-dir=$Data", [StringComparison]::OrdinalIgnoreCase)) { $main = $true }
    }
    return $main
}

function Close-UiProfiles($Names, $Options) {
    # closeProfiles：像点窗口的 × 一样关闭。主进程 = 拆开参数后有 --user-data-dir=<data>、没有 --type= 参数的 chrome.exe
    # （Test-UiMainProcess）；先拿住它、再查一次它还是这个浏览器（进程号没被复用），才给它的可见顶层窗口发 WM_CLOSE（UiWindows），
    # 再轮询等环境不再运行。从不结束进程：网页弹出离开确认框时一直等到超时，
    # 列在 stillRunning；没有可关的窗口的不等。没在运行或不存在的列在 notRunning。opts.timeoutMs 默认 8000、上限 30000。
    $list = Get-UiNameList $Names
    $timeout = 8000.0
    if ($null -ne $Options) {
        if ($Options -isnot [System.Management.Automation.PSCustomObject]) { throw (New-FpError 'INVALID_CONFIG' '关闭选项无效') }
        foreach ($p in $Options.PSObject.Properties) {
            if ($p.Name -cne 'timeoutMs') { throw (New-FpError 'INVALID_CONFIG' "不支持的关闭选项：$($p.Name)") }
            if ($null -eq $p.Value) { continue }
            $ms = Get-UiJsonNumber $p.Value
            if ($null -eq $ms -or $ms -lt 0) { throw (New-FpError 'INVALID_CONFIG' 'timeoutMs 必须是 0 – 30000 的毫秒数') }
            $timeout = [math]::Min(30000.0, $ms)
        }
    }
    $procs = @(Get-UiChromeProcesses)
    $lines = @($procs | ForEach-Object { $_.CommandLine })
    $targets = New-Object System.Collections.ArrayList
    $notRunning = New-Object 'System.Collections.Generic.List[string]'
    $held = New-Object System.Collections.ArrayList
    try {
        foreach ($n in $list) {
            $dir = $null
            try { $dir = Get-UiProfileDir $n } catch { $notRunning.Add($n); continue }
            if (-not (Test-UiRunning $dir.FullName $lines)) { $notRunning.Add($dir.Name); continue }
            $target = [pscustomobject]@{ Name = $dir.Name; Dir = $dir.FullName; Posted = 0 }
            [void]$targets.Add($target)
            foreach ($p in $procs) {
                if (-not (Test-UiMainProcess $p.CommandLine (Join-Path $dir.FullName 'data'))) { continue }
                # 先拿住进程：句柄关掉前进程号不会分给别的程序；拿不到说明它已经退出
                $handle = [FingerprintBrowser.UiWindows]::Hold($p.ProcessId)
                if ($handle -ne [IntPtr]::Zero) { [void]$held.Add([pscustomobject]@{ Target = $target; Id = $p.ProcessId; Line = $p.CommandLine; Handle = $handle }) }
            }
        }
        if ($held.Count) {
            # 再查一次进程：这个进程号的命令行还是那个浏览器才发 WM_CLOSE（快照之后它可能已退出、进程号给了别的程序）
            $now = @{}
            foreach ($p in @(Get-UiChromeProcesses)) {
                if (-not $now.ContainsKey($p.ProcessId)) { $now[$p.ProcessId] = New-Object System.Collections.ArrayList }
                [void]$now[$p.ProcessId].Add($p.CommandLine)
            }
            foreach ($x in $held) {
                if ($now.ContainsKey($x.Id) -and $now[$x.Id] -ccontains $x.Line) { $x.Target.Posted += [FingerprintBrowser.UiWindows]::Close($x.Id) }
            }
        }
    } finally {
        foreach ($x in $held) { [FingerprintBrowser.UiWindows]::Release($x.Handle) }
    }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $waiting = @($targets | Where-Object { $_.Posted -gt 0 })
    while ($waiting.Count) {
        $lines = @(Get-UiChromeCommandLines)
        $waiting = @($waiting | Where-Object { Test-UiRunning $_.Dir $lines })
        if (-not $waiting.Count -or $clock.ElapsedMilliseconds -ge $timeout) { break }
        Start-Sleep -Milliseconds 200
    }
    $lines = @(Get-UiChromeCommandLines)
    $closed = New-Object 'System.Collections.Generic.List[string]'
    $still = New-Object 'System.Collections.Generic.List[string]'
    foreach ($t in $targets) { if (Test-UiRunning $t.Dir $lines) { $still.Add($t.Name) } else { $closed.Add($t.Name) } }
    return [ordered]@{ closed = [string[]]$closed.ToArray(); stillRunning = [string[]]$still.ToArray(); notRunning = [string[]]$notRunning.ToArray() }
}

function Update-UiProfiles($Names, $Patch) {
    # updateProfiles：批量改分组 / 备注（启动器不读这两个键，运行中的环境也能改）。补丁先整体校验，再逐个走 updateProfile；
    # 一个失败不影响其他环境。
    $list = Get-UiNameList $Names
    if ($Patch -isnot [System.Management.Automation.PSCustomObject] -or @($Patch.PSObject.Properties).Count -eq 0) {
        throw (New-UiValidation ([ordered]@{ group = '批量修改只能改分组和备注，请至少给出其中一项' }))
    }
    $errors = [ordered]@{}
    foreach ($p in $Patch.PSObject.Properties) {
        if ($UiMetaKeys -cnotcontains $p.Name) { $errors[$p.Name] = '批量修改只能改分组和备注'; continue }
        if ($null -eq $p.Value -or ($p.Value -is [string] -and $p.Value -eq '')) { continue }
        $r = Test-UiField $p.Name $p.Value
        if ($r.Error) { $errors[$p.Name] = $r.Error }
    }
    if ($errors.Count) { throw (New-UiValidation $errors) }
    $cmd = @(Get-UiChromeCommandLines)
    $updated = New-Object System.Collections.ArrayList
    $failed = New-Object System.Collections.ArrayList
    foreach ($n in $list) {
        try { [void]$updated.Add((Update-UiProfile $n $Patch $cmd)) }
        catch { [void]$failed.Add((ConvertTo-UiFailure $n $_.Exception)) }
    }
    return [ordered]@{ updated = $updated.ToArray(); failed = $failed.ToArray() }
}

function Get-UiSeeds {
    # 现有环境在用的种子 → 环境名（读不了或种子无效的配置跳过）
    $seeds = New-Object 'System.Collections.Generic.Dictionary[long,string]'
    foreach ($d in Get-UiProfileDirs) {
        $c = $null
        try { $c = Read-Config $d.FullName } catch { continue }
        if ($c -is [System.Management.Automation.PSCustomObject] -and (Test-Seed $c.seed) -and -not $seeds.ContainsKey([long]"$($c.seed)")) {
            $seeds[[long]"$($c.seed)"] = $d.Name
        }
    }
    return , $seeds
}

function New-UiSeed($Seeds, [string]$Name) {
    # 随机种子（与 randomSeed 相同的范围），不与 $Seeds 里的重复；记进 $Seeds
    do { $s = [long](Get-Random -Minimum 1 -Maximum 2147483647) } while ($Seeds.ContainsKey($s))
    $Seeds[$s] = $Name
    return $s
}

function New-UiProfiles($Template, $Options) {
    # createProfiles：按模板批量新建，名称为 <前缀><序号>，序号按数量的位数补零。先整体预检（名字合法、不与现有环境重名，
    # 模板字段合法），有任何问题一个都不建；全部通过才逐个创建：每个用不与现有环境重复的随机种子，CPU / 文字参数按种子生成
    # （New-UiConfig；文字参数避开其他环境、包括这次先建好的环境在用的值）。
    $errors = [ordered]@{}
    $given = @{}
    if ($null -ne $Template) {
        if ($Template -isnot [System.Management.Automation.PSCustomObject]) { throw (New-UiValidation ([ordered]@{ template = '模板无效' })) }
        foreach ($p in $Template.PSObject.Properties) {
            if ($UiTemplateKeys -ccontains $p.Name) { $given[$p.Name] = $p.Value } else { $errors[$p.Name] = '批量新建不能指定这个字段' }
        }
    }
    $count = $null
    $prefix = $null
    $start = 1
    if ($null -ne $Options) {
        if ($Options -isnot [System.Management.Automation.PSCustomObject]) { throw (New-UiValidation ([ordered]@{ count = '批量新建的选项无效' })) }
        foreach ($p in $Options.PSObject.Properties) {
            switch -CaseSensitive ($p.Name) {
                'count' { $count = $p.Value }
                'namePrefix' { $prefix = $p.Value }
                'startIndex' { if ($null -ne $p.Value) { $start = $p.Value } }
                default { $errors[$p.Name] = '不支持的选项' }
            }
        }
    }
    $n = Get-UiJsonNumber $count
    if ($null -eq $n -or $n -ne [math]::Floor($n) -or $n -lt 1 -or $n -gt 50) { $errors['count'] = '数量取 1 – 50 的整数' } else { $count = [int]$n }
    $n = Get-UiJsonNumber $start
    if ($null -eq $n -or $n -ne [math]::Floor($n) -or $n -lt 0 -or $n -gt 99999) { $errors['startIndex'] = '起始序号取 0 – 99999 的整数' } else { $start = [int]$n }
    if ($prefix -isnot [string]) { $errors['namePrefix'] = '请输入名称前缀' }
    # 预检用的占位种子：真正的种子每个环境单独生成
    $given['seed'] = '1'
    $values = Test-UiNewFields $given $errors
    $names = New-Object 'System.Collections.Generic.List[string]'
    if (-not ($errors.Contains('count') -or $errors.Contains('startIndex') -or $errors.Contains('namePrefix'))) {
        $width = ([string]$count).Length
        $taken = Get-UiTakenNames
        for ($i = 0; $i -lt $count; $i++) {
            $name = $prefix + ([string]($start + $i)).PadLeft($width, '0')
            $problem = Get-UiNameError $name
            if (-not $problem -and (Test-UiNameTaken $name $taken)) { $problem = '已有同名环境' }
            if ($problem) { $errors['namePrefix'] = "「$name」：$problem"; break }
            $names.Add($name)
        }
    }
    if ($errors.Count) { throw (New-UiValidation $errors) }
    $seeds = Get-UiSeeds
    # 已用的文字参数只读一次，每建好一个把它的组合加进去（Add-UiUsedText），不再每个环境都把 profiles 重读一遍
    $used = Get-UiUsedText
    $auto = [bool](Resolve-FpEngine $null).NaturalMode
    $cmd = @(Get-UiChromeCommandLines)
    $created = New-Object System.Collections.ArrayList
    $failed = New-Object System.Collections.ArrayList
    foreach ($name in $names) {
        $dir = Join-Path $ProfilesDir $name
        $made = $false
        try {
            if (Test-Path -LiteralPath $dir) { throw (New-FpError 'INVALID_CONFIG' "已有同名环境「$name」") }
            $v = [ordered]@{}
            foreach ($k in $values.Keys) { $v[$k] = $values[$k] }
            $v['seed'] = New-UiSeed $seeds $name
            $cfg = New-UiConfig $v $dir $used
            [void][IO.Directory]::CreateDirectory($dir)
            $made = $true
            Save-Config $dir $cfg
            Add-UiUsedText $used $cfg $name $auto
            [void]$created.Add((ConvertTo-UiProfile ([IO.DirectoryInfo]$dir) $cmd))
        } catch {
            # 没写成配置的空目录删掉，免得挡住以后的同名新建
            if ($made -and -not (Test-Path -LiteralPath (Join-Path $dir 'fingerprint.json'))) { try { [IO.Directory]::Delete($dir) } catch {} }
            [void]$failed.Add((ConvertTo-UiFailure $name $_.Exception))
        }
    }
    return [ordered]@{ created = $created.ToArray(); failed = $failed.ToArray() }
}

function Get-UiMember($Object, [string]$Name) {
    # JSON 对象里区分大小写的键（PowerShell 的属性访问不分大小写）；没有时为 $null
    foreach ($p in $Object.PSObject.Properties) { if ($p.Name -ceq $Name) { return , $p.Value } }
    return $null
}

function ConvertTo-UiExportConfig($Cfg) {
    # 导出的配置：只取白名单键（键名与启动器一样不分大小写，按规范名写出），保持原来的顺序；合法的种子写成 JSON 数字
    $o = [ordered]@{}
    foreach ($p in $Cfg.PSObject.Properties) {
        $key = $UiExportKeys | Where-Object { $_ -eq $p.Name } | Select-Object -First 1
        if (-not $key -or $o.Contains($key)) { continue }
        if ($key -ceq 'seed' -and (Test-Seed $p.Value)) { $o[$key] = [long]"$($p.Value)" } else { $o[$key] = $p.Value }
    }
    return $o
}

function Get-UiConfigProblems($Config) {
    # 导出 / 导入的一个配置（只含白名单键）里不合法的值：字段名 → 提示（[ordered]，没有问题时为空）。规则与新建环境相同
    # （Test-UiNewFields：种子、时区、语言必填，语言包按配置里的内核核对）；created 是不超过 64 个字符、不含控制字符的文字。
    $given = @{}
    $created = $null
    foreach ($p in $Config.GetEnumerator()) { if ($p.Key -ceq 'created') { $created = $p.Value } else { $given[$p.Key] = $p.Value } }
    $errors = [ordered]@{}
    $null = Test-UiNewFields $given $errors
    if ($null -ne $created -and -not ($created -is [string] -and $created.Length -le 64 -and $created -notmatch '\p{Cc}')) {
        $errors['created'] = '创建时间必须是不超过 64 个字符的文字，例如 2026-12-01 08:00:00'
    }
    return $errors
}

function Export-UiProfiles($Names) {
    # exportProfiles：{ fileName, content }，content 是导出文件的文本（界面负责下载）。每个环境一行，只含配置的白名单键；
    # 有一个环境不存在或配置读不了就整体失败。
    $list = Get-UiNameList $Names
    if ($list.Count -eq 0) { throw (New-FpError 'INVALID_CONFIG' '没有选择要导出的环境') }
    $items = New-Object 'System.Collections.Generic.List[string]'
    foreach ($n in $list) {
        $dir = Get-UiProfileDir $n
        $cfg = $null
        try { $cfg = Read-Config $dir.FullName }
        catch { throw (New-FpError 'INVALID_CONFIG' "环境「$($dir.Name)」的配置无法读取，没有导出：$(Get-UiConfigReadError $_.Exception)") }
        if ($cfg -isnot [System.Management.Automation.PSCustomObject]) {
            throw (New-FpError 'INVALID_CONFIG' "环境「$($dir.Name)」的 fingerprint.json 不是 JSON 对象，没有导出。")
        }
        $config = ConvertTo-UiExportConfig $cfg
        # 值按导入的同一套规则检查：手改或旧工具写进白名单键的凭据、对象、数组不会被带出去，导出的文件一定能导入
        $problems = Get-UiConfigProblems $config
        if ($problems.Count) {
            $text = @($problems.Keys | ForEach-Object { "$_：$($problems[$_])" }) -join '；'
            throw (New-FpError 'INVALID_CONFIG' "环境「$($dir.Name)」的配置里有无效的值，没有导出（请先在编辑页修正）：$text")
        }
        $items.Add((ConvertTo-Json -InputObject ([ordered]@{ name = $dir.Name; config = $config }) -Depth 20 -Compress))
    }
    $auto = Resolve-FpEngine $null
    $engine = ConvertTo-Json -InputObject ([ordered]@{ id = $auto.Id; version = (Get-FpEngineVersion $auto.Dir) }) -Compress
    $content = "{`n  `"format`": `"$UiExportFormat`",`n  `"version`": 1,`n  `"exportedAt`": $([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()),`n" +
               "  `"engine`": $engine,`n  `"profiles`": [`n    " + ($items -join ",`n    ") + "`n  ]`n}`n"
    return [ordered]@{ fileName = 'fp-profiles-' + (Get-Date).ToString('yyyyMMdd-HHmmss', $Invariant) + '.json'; content = $content }
}

function Get-UiFreeName([string]$Name, $Taken) {
    # 导入时重名改成「名称 (2)」「名称 (3)」…：不超过 64 个字符，不与 $Taken（不分大小写）和 profiles 下已有的重名
    for ($i = 2; $i -le 10000; $i++) {
        $tail = " ($i)"
        $base = $Name
        if ($base.Length + $tail.Length -gt 64) {
            $base = $base.Substring(0, 64 - $tail.Length)
            if ([char]::IsHighSurrogate($base[$base.Length - 1])) { $base = $base.Substring(0, $base.Length - 1) }
        }
        $candidate = $base + $tail
        if (-not $Taken.Contains($candidate) -and -not (Get-UiNameError $candidate) -and
            -not (Test-Path -LiteralPath (Join-Path $ProfilesDir $candidate))) { return $candidate }
    }
    throw "找不到可用的新名字：$Name"
}

function Import-UiProfiles($Text, $Options) {
    # importProfiles：导入 exportProfiles 的文件。先查格式、版本、条目数和全部字段，有任何错误一个都不建（fields 的键形如
    # profiles[2].timezone）；都通过后逐个创建。重名按 onConflict 跳过或改成「名称 (2)」。identity = keep 原样用文件里的
    # 种子和身份参数，种子与现有环境（包括这次先导入的）相同的失败：同一个种子就是同一个指纹；regenerate 换新种子，
    # CPU / 文字参数按新种子重新生成（与新建相同）。默认 regenerate：别人给的文件沿用种子，就和发文件的人、其他导入者
    # 共用同一个指纹；keep 只用于自己导出的备份。配置里的其他键（旧 proxy、未知键）不导入。
    $onConflict = 'skip'
    $identity = 'regenerate'
    if ($null -ne $Options) {
        if ($Options -isnot [System.Management.Automation.PSCustomObject]) { throw (New-UiValidation ([ordered]@{ onConflict = '导入选项无效' })) }
        $optErrors = [ordered]@{}
        foreach ($p in $Options.PSObject.Properties) {
            $value = $p.Value
            switch -CaseSensitive ($p.Name) {
                'onConflict' {
                    if ($value -is [string] -and $value -cin 'skip', 'rename') { $onConflict = $value }
                    elseif ($null -ne $value) { $optErrors['onConflict'] = '重名时只能跳过（skip）或改名（rename）' }
                }
                'identity' {
                    if ($value -is [string] -and $value -cin 'keep', 'regenerate') { $identity = $value }
                    elseif ($null -ne $value) { $optErrors['identity'] = '种子只能保留（keep）或重新生成（regenerate）' }
                }
                default { $optErrors[$p.Name] = '不支持的导入选项' }
            }
        }
        if ($optErrors.Count) { throw (New-UiValidation $optErrors) }
    }
    if ($Text -isnot [string]) { throw (New-FpError 'INVALID_CONFIG' '导入的内容必须是文本') }
    if ($Text.Length -gt $UiImportMaxChars) { throw (New-FpError 'INVALID_CONFIG' '文件太大：导入文件不能超过 60 KB') }
    $doc = $null
    try { $doc = ConvertFrom-Json -InputObject $Text.TrimStart([char]0xFEFF) } catch { throw (New-FpError 'INVALID_CONFIG' '不是有效的 JSON 文件') }
    if ($doc -isnot [System.Management.Automation.PSCustomObject] -or -not ((Get-UiMember $doc 'format') -is [string] -and (Get-UiMember $doc 'format') -ceq $UiExportFormat)) {
        throw (New-FpError 'INVALID_CONFIG' '不是指纹浏览器导出的配置文件（format 不对）')
    }
    $version = Get-UiMember $doc 'version'
    if ((Get-UiJsonNumber $version) -ne 1) {
        throw (New-FpError 'INVALID_CONFIG' "不支持这个版本的配置文件：$(ConvertTo-Json -InputObject $version -Compress)")
    }
    $items = Get-UiMember $doc 'profiles'
    if ($items -isnot [array] -or $items.Count -eq 0) { throw (New-FpError 'INVALID_CONFIG' '文件里没有环境') }
    if ($items.Count -gt $UiImportMaxProfiles) { throw (New-FpError 'INVALID_CONFIG' "一次最多导入 $UiImportMaxProfiles 个环境，文件里有 $($items.Count) 个") }

    # 先查全部条目的全部字段
    $errors = [ordered]@{}
    $entries = New-Object System.Collections.ArrayList
    for ($i = 0; $i -lt $items.Count; $i++) {
        $it = $items[$i]
        $at = "第 $($i + 1) 条"
        if ($it -isnot [System.Management.Automation.PSCustomObject]) { $errors["profiles[$i]"] = "$($at)不是对象"; continue }
        $name = Get-UiMember $it 'name'
        $who = $(if ($name -is [string]) { "（$name）" } else { '' })
        $problem = Get-UiNameError $name
        if ($problem) { $errors["profiles[$i].name"] = "$($at)：$problem" }
        $config = Get-UiMember $it 'config'
        if ($config -isnot [System.Management.Automation.PSCustomObject]) { $errors["profiles[$i].config"] = "$($at)$($who)：没有配置"; continue }
        $given = @{}
        $createdAt = $null
        foreach ($p in $config.PSObject.Properties) {
            if ($UiExportKeys -cnotcontains $p.Name) { continue }
            if ($p.Name -ceq 'created') { $createdAt = $p.Value } else { $given[$p.Name] = $p.Value }
        }
        # regenerate 不用文件里的种子：没有也行（有就照样检查）
        if ($identity -ceq 'regenerate' -and $null -eq $given['seed']) { $given['seed'] = '1' }
        $fieldErrors = [ordered]@{}
        $values = Test-UiNewFields $given $fieldErrors
        if ($null -ne $createdAt -and -not ($createdAt -is [string] -and $createdAt.Length -le 64 -and $createdAt -notmatch '\p{Cc}')) {
            $fieldErrors['created'] = '创建时间必须是不超过 64 个字符的文字，例如 2026-12-01 08:00:00'
        }
        foreach ($k in $fieldErrors.Keys) { $errors["profiles[$i].$k"] = "$($at)$($who)：$($fieldErrors[$k])" }
        [void]$entries.Add([pscustomobject]@{ Name = $name; Config = $config; Values = $values; Created = $createdAt })
    }
    if ($errors.Count) { throw (New-UiValidation $errors) }

    $seeds = Get-UiSeeds
    $taken = Get-UiTakenNames
    # regenerate：已用的文字参数只读一次，每导入一个把它的组合加进去（与 createProfiles 相同）
    $used = $null
    $auto = $false
    if ($identity -ceq 'regenerate') {
        $used = Get-UiUsedText
        $auto = [bool](Resolve-FpEngine $null).NaturalMode
    }
    $cmd = @(Get-UiChromeCommandLines)
    $created = New-Object System.Collections.ArrayList
    $skipped = New-Object 'System.Collections.Generic.List[string]'
    $failed = New-Object System.Collections.ArrayList
    foreach ($entry in $entries) {
        $name = $entry.Name
        $dir = $null
        $made = $false
        try {
            if ($taken.Contains($name) -or (Test-Path -LiteralPath (Join-Path $ProfilesDir $name))) {
                if ($onConflict -ceq 'skip') { $skipped.Add($name); continue }
                $name = Get-UiFreeName $name $taken
            }
            $dir = Join-Path $ProfilesDir $name
            $v = $entry.Values
            if ($identity -ceq 'keep') {
                $seed = [long]$v['seed']
                if ($seeds.ContainsKey($seed)) {
                    [void]$failed.Add([ordered]@{ name = $entry.Name; message = "种子与「$($seeds[$seed])」相同：同一个种子就是同一个指纹" })
                    continue
                }
                # 原样写回文件里的键（校验后的值，顺序不变）
                $cfg = [ordered]@{}
                foreach ($p in $entry.Config.PSObject.Properties) {
                    if ($p.Name -ceq 'created') { if ($null -ne $entry.Created) { $cfg['created'] = $entry.Created }; continue }
                    if ($UiExportKeys -ccontains $p.Name -and $v.Contains($p.Name) -and $null -ne $v[$p.Name]) { $cfg[$p.Name] = $v[$p.Name] }
                }
                $cfg = [pscustomobject]$cfg
                $seeds[$seed] = $name
            } else {
                $fields = [ordered]@{}
                foreach ($k in $v.Keys) { if ($k -cnotin 'seed', 'hardwareConcurrency', 'textContrast', 'textGamma') { $fields[$k] = $v[$k] } }
                $fields['seed'] = New-UiSeed $seeds $name
                $cfg = New-UiConfig $fields $dir $used
            }
            [void][IO.Directory]::CreateDirectory($dir)
            $made = $true
            Save-Config $dir $cfg
            if ($null -ne $used) { Add-UiUsedText $used $cfg $name $auto }
            [void]$taken.Add($name)
            [void]$created.Add((ConvertTo-UiProfile ([IO.DirectoryInfo]$dir) $cmd))
        } catch {
            if ($made -and -not (Test-Path -LiteralPath (Join-Path $dir 'fingerprint.json'))) { try { [IO.Directory]::Delete($dir) } catch {} }
            [void]$failed.Add([ordered]@{ name = $entry.Name; message = $_.Exception.Message })
        }
    }
    return [ordered]@{ created = $created.ToArray(); skipped = [string[]]$skipped.ToArray(); failed = $failed.ToArray() }
}

function Open-UiFolder([string]$Path) {
    Invoke-Item -LiteralPath $Path
    return [ordered]@{ path = $Path }
}

# ---------- 本机、内核与网络 ----------
function ConvertTo-UiNetwork($Net) {
    # 网络摘要（fp.ps1 Get-FpNetworkSummary）给界面的形状。coversHttps（系统代理管得到 HTTPS）、bypassAll（例外列表里有 *）、
    # tun.routed（TUN 接管了外网路由）：摘要里没有这个字段时为 null，界面按“摘要不完整”处理（与 Get-FpDirectRisk 相同）；
    # autoDetect（Windows「自动检测设置」）读不了时为 null，只用于显示；tun.routeError：查不清 TUN 是否接管外网路由的原因，没有为 ''
    $has = { param($n) $null -ne $Net.PSObject.Properties[$n] }
    return [ordered]@{
        checkedAt   = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
        systemProxy = [ordered]@{
            enabled = [bool]$Net.SystemProxy; server = [string]$Net.ProxyServer; socks = [bool]$Net.Socks; pac = [string]$Net.PacUrl
            coversHttps = $(if (& $has 'ProxyHttps') { [bool]$Net.ProxyHttps } else { $null })
            bypassAll   = $(if (& $has 'ProxyBypassAll') { [bool]$Net.ProxyBypassAll } else { $null })
            autoDetect  = $(if ($Net.AutoDetect -is [bool]) { $Net.AutoDetect } else { $null })
        }
        tun         = [ordered]@{ detected = (@($Net.TunAdapters).Count -gt 0); adapter = (@($Net.TunAdapters) -join ', ')
                                  routed = $(if (& $has 'TunRoute') { $Net.TunRoute -eq $true } else { $null }); routeError = [string]$Net.TunRouteError }
        ipv6        = [ordered]@{ bypassesTun = [bool]$Net.Ipv6Bypass; adapter = (@($Net.Ipv6Nics) -join ', ') }
    }
}

function Get-UiEngine {
    # 自动选出的内核（与启动器打开没有固定内核的环境时的选择相同）在列表里的那一项
    $auto = Resolve-FpEngine $null
    foreach ($e in $UiEngines) { if ($e.Id -ceq $auto.Id) { return $e } }
    return $null
}

function Get-UiGpus {
    # 本机显卡（Win32_VideoController，只读）：[{ name, pnpDeviceId }]；查询失败时为空数组
    $list = New-Object System.Collections.ArrayList
    try {
        foreach ($g in @(Get-CimInstance -ClassName Win32_VideoController)) {
            [void]$list.Add([ordered]@{ name = [string]$g.Name; pnpDeviceId = [string]$g.PNPDeviceID })
        }
    } catch { $list.Clear() }
    return , $list.ToArray()
}

function Get-UiOverview {
    $e = Get-UiEngine
    $engine = $null
    if ($e) {
        $engine = [ordered]@{ id = $e.Id; label = $e.Label; naturalMode = [bool]$e.Natural }
        $version = Get-FpEngineVersion (Join-Path $Root $e.Id)
        if ($version) { $engine['version'] = $version }
    }
    return [ordered]@{
        version     = $FpVersion
        installDir  = $Root
        profilesDir = $ProfilesDir
        machine     = [ordered]@{
            cpuThreads   = [Environment]::ProcessorCount
            memoryBucket = Get-RealDeviceMemory
            uiLanguage   = [Globalization.CultureInfo]::InstalledUICulture.Name
            gpus         = Get-UiGpus
        }
        engine      = $engine
        network     = ConvertTo-UiNetwork (Get-NetworkProxySummary)
    }
}

function Open-UiReleasePage {
    Start-Process -FilePath $UiReleasePage
    return [ordered]@{ url = $UiReleasePage }
}

function Start-UiEngineBuild {
    # buildEngine：用安装目录里的原版内核在本机构建最新内核（fp-engine.ps1，后台线程，不挡其他请求）。已经在构建时不重复开始；
    # 进度由界面轮询 listEngines 的 build。不能构建（没有原版内核、版本不对、已经装好）时抛 ENGINE_MISSING / INVALID_CONFIG。
    if ($UiBuild -and $UiBuild.State -eq 'running') { return Get-UiEngines }
    $why = Get-FpEngineBuildBlock $Root
    if ($why) {
        $code = if (Test-Path -LiteralPath (Join-Path $Root "$($FpEngineIds[0])\chrome.exe") -PathType Leaf) { 'INVALID_CONFIG' } else { 'ENGINE_MISSING' }
        throw (New-FpError $code $why)
    }
    $script:UiBuild = New-FpEngineBuild $Root
    $script:UiBuild.Start()
    return Get-UiEngines
}

function Get-UiEngines {
    # 每个内核：是否存在、版本、构建清单核对结果（ok / unverified / mismatch，不存在时为 null）、固定到它的环境数。
    # build：在本机构建最新内核的进度；buildBlock：不能在本机构建的原因（能构建，或最新内核已经装好时为 ''）
    # 构建状态先读：构建在后台线程里，读完目录它才完成的话，会出现“已完成”却没有内核的结果
    $build = $(if ($UiBuild) { [ordered]@{ state = $UiBuild.State; percent = [int]$UiBuild.Percent; message = [string]$UiBuild.Message } } else { $null })
    $pinned = @{}
    foreach ($d in Get-UiProfileDirs) {
        $cfg = $null
        try { $cfg = Read-Config $d.FullName } catch { continue }
        if ($cfg -is [System.Management.Automation.PSCustomObject] -and $cfg.engine -is [string] -and $FpEngineIds -ccontains $cfg.engine) {
            $pinned[$cfg.engine] = 1 + [int]$pinned[$cfg.engine]
        }
    }
    $list = foreach ($e in $UiEngines) {
        $dir = Join-Path $Root $e.Id
        $exists = Test-Path -LiteralPath (Join-Path $dir 'chrome.exe') -PathType Leaf
        [ordered]@{
            id = $e.Id; label = $e.Label; exists = $exists
            naturalMode = $e.Natural; features = [string[]]$e.Features
            version = $(if ($exists) { Get-FpEngineVersion $dir } else { $null })
            check = $(if ($exists) { Get-FpEngineCheck $e.Id } else { $null })
            pinned = [int]$pinned[$e.Id]
        }
    }
    $o = [ordered]@{ engines = [object[]]@($list) }
    $version = Get-FpEngineVersion (Resolve-FpEngine $null).Dir
    if ($version) { $o['version'] = $version }
    $o['build'] = $build
    $o['buildBlock'] = $(if ($list[0].exists -or ($build -and $build.state -eq 'running')) { '' } else { [string](Get-FpEngineBuildBlock $Root) })
    return $o
}

function Get-UiChoices {
    # 编辑页的候选：内核认识的时区（data\timezones.txt）、自动选出的内核的语言包、新建和修改允许的品牌
    return [ordered]@{
        timezones = [string[]]@(Get-FpTimezones)
        locales   = [string[]]@(Get-FpLocales (Resolve-FpEngine $null).Dir)
        brands    = [string[]]@('Chrome', 'Edge', '')
    }
}

function Test-UiLocalProxy($Url) {
    # 检测本机代理端口（只读）：有没有程序在监听（只连 127.0.0.1，fp.ps1 Test-FpLocalPort），以及监听它的进程
    # （Get-NetTCPConnection；查不到或失败时 owner 为 null）。
    $r = if ($Url -is [string] -and $Url -ne '') { Test-UiField 'localProxy' $Url } else { [pscustomobject]@{ Error = '请填写本机代理地址' } }
    if ($r.Error) { throw (New-UiValidation ([ordered]@{ localProxy = $r.Error })) }
    $port = Get-FpLocalProxyPort $Url
    $listening = [bool](Test-FpLocalPort $port)
    $owner = $null
    if ($listening) {
        try {
            $conns = @(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction Stop)
            # 优先能接受 127.0.0.1 连接的监听（127.0.0.1 或 0.0.0.0）
            $conn = @(@($conns | Where-Object { $_.LocalAddress -in '127.0.0.1', '0.0.0.0' }) + $conns)[0]
            if ($conn) {
                $procId = [int]$conn.OwningProcess
                $procName = ''
                try { $procName = [string](Get-Process -Id $procId -ErrorAction Stop).ProcessName } catch {}
                $owner = [ordered]@{ pid = $procId; name = $procName }
            }
        } catch { $owner = $null }
    }
    return [ordered]@{ listening = $listening; port = $port; owner = $owner }
}

# ---------- 界面设置（只存本机：ui-data\settings.json） ----------
function Test-UiSetting([string]$Key, $Value) {
    switch -CaseSensitive ($Key) {
        'theme' { if ($Value -is [string] -and $Value -cmatch '^(light|dark|system)\z') { return [pscustomobject]@{ Value = $Value; Error = '' } }
                  return [pscustomobject]@{ Value = $null; Error = '主题只能是 light、dark 或 system' } }
        { $_ -in 'navMini', 'showPane', 'confirmBatch' } {
            if ($Value -is [bool]) { return [pscustomobject]@{ Value = $Value; Error = '' } }
            return [pscustomobject]@{ Value = $null; Error = '只能是 true 或 false' }
        }
        'columns' {
            $items = @($Value)
            if ($Value -is [array] -and $items.Count -le $UiColumns.Count -and
                @($items | Where-Object { $_ -isnot [string] -or $UiColumns -cnotcontains $_ }).Count -eq 0 -and
                @($items | Select-Object -Unique).Count -eq $items.Count) {
                return [pscustomobject]@{ Value = [string[]]$items; Error = '' }
            }
            return [pscustomobject]@{ Value = $null; Error = '列表无效' }
        }
    }
    return [pscustomobject]@{ Value = $null; Error = '不支持的设置' }
}

function Get-UiSettings {
    $s = [ordered]@{}
    if (Test-Path -LiteralPath $UiSettingsFile -PathType Leaf) {
        $saved = $null
        try { $saved = Get-Content -LiteralPath $UiSettingsFile -Raw -Encoding UTF8 | ConvertFrom-Json } catch {}
        if ($saved -is [System.Management.Automation.PSCustomObject]) {
            foreach ($p in $saved.PSObject.Properties) {
                $r = Test-UiSetting $p.Name $p.Value
                if (-not $r.Error) { $s[$p.Name] = $r.Value }
            }
        }
    }
    return $s
}

function Save-UiSettings($Patch) {
    if ($Patch -isnot [System.Management.Automation.PSCustomObject]) { throw (New-UiValidation ([ordered]@{ settings = '参数无效' })) }
    $s = Get-UiSettings
    $errors = [ordered]@{}
    foreach ($p in $Patch.PSObject.Properties) {
        $r = Test-UiSetting $p.Name $p.Value
        if ($r.Error) { $errors[$p.Name] = $r.Error } else { $s[$p.Name] = $r.Value }
    }
    if ($errors.Count) { throw (New-UiValidation $errors) }
    [void][IO.Directory]::CreateDirectory($UiData)
    [IO.File]::WriteAllText($UiSettingsFile, (ConvertTo-Json -InputObject $s -Depth 4), (New-Object Text.UTF8Encoding $false))
    return $s
}

# ---------- 接口 ----------
$UiMethods = @{
    getOverview        = { Get-UiOverview }
    listProfiles       = { Get-UiProfiles }
    listRunning        = { Get-UiRunning }
    getChoices         = { Get-UiChoices }
    createProfile      = { param($fields) New-UiProfile $fields }
    updateProfile      = { param($name, $patch) Update-UiProfile $name $patch }
    launchProfile      = { param($name, $opts) Start-UiProfile $name $opts }
    checkLocalProxy    = { param($url) Test-UiLocalProxy $url }
    checkProxy         = { param($target) Start-UiProxyCheck $target }
    pinProfiles        = { param($names, $engineId) Set-UiProfilesEngine $names $engineId }
    renameProfile      = { param($name, $newName) Rename-UiProfile $name $newName }
    recycleProfiles    = { param($names) Move-UiProfilesToRecycleBin $names }
    closeProfiles      = { param($names, $opts) Close-UiProfiles $names $opts }
    updateProfiles     = { param($names, $patch) Update-UiProfiles $names $patch }
    createProfiles     = { param($template, $opts) New-UiProfiles $template $opts }
    exportProfiles     = { param($names) Export-UiProfiles $names }
    importProfiles     = { param($text, $opts) Import-UiProfiles $text $opts }
    openProfileFolder  = { param($name) Open-UiFolder (Get-UiProfileDir $name).FullName }
    openProfilesFolder = { Open-UiFolder $ProfilesDir }
    openInstallFolder  = { Open-UiFolder $Root }
    randomSeed         = { [string](Get-Random -Minimum 1 -Maximum 2147483647) }
    suggestIdentity    = { param($seed, $excludeName) Get-UiIdentity $seed $excludeName }
    runNetworkCheck    = { ConvertTo-UiNetwork (Get-NetworkProxySummary) }
    listEngines        = { Get-UiEngines }
    buildEngine        = { Start-UiEngineBuild }
    openReleasePage    = { Open-UiReleasePage }
    getSettings        = { Get-UiSettings }
    saveSettings       = { param($patch) Save-UiSettings $patch }
}
$UiMethodNames = [string[]]@($UiMethods.Keys)
$UiStatus = @{ INVALID_CONFIG = 400; INVALID_URL = 400; NOT_FOUND = 404; RUNNING = 409
              PROXY_DOWN = 409; NO_PROXY = 409; ENGINE_MISSING = 409; ENGINE_MISMATCH = 409 }

function Send-UiJson($Request, [int]$Status, $Value) {
    $json = ConvertTo-Json -InputObject $Value -Depth 12 -Compress
    $Request.Respond($Status, 'application/json; charset=utf-8', [Text.Encoding]::UTF8.GetBytes($json), [string[]]@('Cross-Origin-Resource-Policy: same-origin'))
}

function Send-UiError($Request, [int]$Status, [string]$Code, [string]$Message, $Fields) {
    $err = [ordered]@{ code = $Code; message = $Message }
    if ($Fields) { $err['fields'] = $Fields }
    Send-UiJson $Request $Status ([ordered]@{ error = $err })
}

function Send-UiException($Request, $Exception) {
    # 接口函数抛出的异常：带类别（FpCode）的按类别回报，其余为 INTERNAL
    $code = [string]$Exception.Data['FpCode']
    if (-not $code) { $code = 'INTERNAL' }
    $status = $UiStatus[$code]
    if (-not $status) { $status = 500 }
    Send-UiError $Request $status $code $Exception.Message $Exception.Data['FpFields']
}

# 要等转发程序登录代理的请求（打开环境、检测代理）：接口函数返回 New-UiDeferred 的结果时先不回复，主循环里等它有了结果再接着做、再回复。
# 服务只有一个处理线程，这样等的时候界面的其他请求照常
$UiPending = New-Object System.Collections.ArrayList
function New-UiDeferred([string]$Kind, $Relay, $Data) { return [pscustomobject]@{ UiDeferred = $Kind; Relay = $Relay; Data = $Data; Request = $null } }

function Complete-UiPending {
    foreach ($d in @($UiPending)) {
        $reply = Receive-FpRelay $d.Relay
        if ($null -eq $reply) { continue }
        $UiPending.Remove($d)
        $d.Relay.Reply = $reply
        try {
            if ($d.UiDeferred -ceq 'launch') { $result = Open-UiProfile $d.Data.Name $d.Data.Urls $d.Data.Net $d.Relay }
            else { $result = Complete-UiProxyCheck $d.Relay $d.Data }
            Send-UiJson $d.Request 200 $result
        } catch {
            Stop-FpRelay $d.Relay
            Send-UiException $d.Request $_.Exception
        }
    }
}

function Test-UiToken($Value) {
    # 定长比较，不因第一个不同的字符提前返回
    if ($Value -isnot [string] -or $Value.Length -ne $UiToken.Length) { return $false }
    $diff = 0
    for ($i = 0; $i -lt $Value.Length; $i++) { $diff = $diff -bor ([int]$Value[$i] -bxor [int]$UiToken[$i]) }
    return $diff -eq 0
}

function Invoke-UiApi($Request) {
    if ($Request.Method -cne 'POST') { Send-UiError $Request 405 'METHOD' '接口只接受 POST'; return }
    if ($Request.Header('Origin') -cne $UiOrigin) { Send-UiError $Request 403 'FORBIDDEN' '请求不是来自界面本身'; return }
    if (-not (Test-UiToken $Request.Header('X-FP-Token'))) { Send-UiError $Request 401 'UNAUTHORIZED' '令牌无效：请从启动器重新打开界面'; return }
    if ([string]$Request.Header('Content-Type') -notmatch '^application/json\s*(;\s*charset=utf-8\s*)?$') {
        Send-UiError $Request 415 'UNSUPPORTED' '只接受 application/json'; return
    }
    $method = $Request.Path.Substring(5)
    if ($UiMethodNames -cnotcontains $method) { Send-UiError $Request 404 'NOT_FOUND' "没有接口 $method"; return }
    try { $body = $Request.Text() | ConvertFrom-Json } catch { Send-UiError $Request 400 'BAD_REQUEST' '请求体不是有效的 JSON'; return }
    if ($body -isnot [System.Management.Automation.PSCustomObject] -or ($null -ne $body.args -and $body.args -isnot [array])) {
        Send-UiError $Request 400 'BAD_REQUEST' '请求体应为 { "args": [...] }'; return
    }
    # 显式的数组：if 表达式会把只有一个元素的数组展开成元素本身，再展开参数就会把字符串拆成单个字符
    $argList = [object[]]@()
    if ($null -ne $body.args) { $argList = [object[]]$body.args }
    try {
        $result = & $UiMethods[$method] @argList
        if ($result -is [System.Management.Automation.PSCustomObject] -and $result.PSObject.Properties['UiDeferred']) {
            $result.Request = $Request
            [void]$UiPending.Add($result)
        } else { Send-UiJson $Request 200 $result }
    } catch { Send-UiException $Request $_.Exception }
}

function Send-UiStatic($Request) {
    if ($Request.Method -cne 'GET' -and $Request.Method -cne 'HEAD') { Send-UiError $Request 405 'METHOD' '只能读取'; return }
    $rel = $null
    if (-not $UiStatic.TryGetValue($Request.Path, [ref]$rel)) { Send-UiError $Request 404 'NOT_FOUND' '没有这个文件'; return }
    $file = Join-Path $UiDir $rel
    $bytes = [IO.File]::ReadAllBytes($file)
    $ext = [IO.Path]::GetExtension($file)
    $headers = @('Cross-Origin-Resource-Policy: same-origin')
    if ($ext -eq '.html') {
        # 换上真实数据层；首帧前就用保存的主题；标记“在启动器窗口里”（隐藏网页自己画的窗口按钮）
        $html = [Text.Encoding]::UTF8.GetString($bytes)
        $theme = (Get-UiSettings)['theme']
        if (-not $theme) { $theme = 'light' }
        foreach ($pair in @(@('<script src="js/mock-api.js"></script>', '<script src="js/api.js"></script>'),
                            @('<html lang="zh-CN">', "<html lang=`"zh-CN`" data-host=`"app`" data-theme=`"$theme`">"))) {
            $at = $html.IndexOf($pair[0], [StringComparison]::Ordinal)
            if ($at -lt 0 -or $html.IndexOf($pair[0], $at + 1, [StringComparison]::Ordinal) -ge 0) { throw "ui\index.html 与启动器版本不符（$($pair[0])）" }
            $html = $html.Replace($pair[0], $pair[1])
        }
        $bytes = [Text.Encoding]::UTF8.GetBytes($html)
        $headers += "Content-Security-Policy: $UiCsp", 'X-Frame-Options: DENY', 'Referrer-Policy: no-referrer', 'Cross-Origin-Opener-Policy: same-origin'
    }
    $Request.Respond(200, $UiTypes[$ext], $bytes, [string[]]$headers)
}

function Invoke-UiRequest($Request) {
    try {
        if ($Request.Header('Host') -cne $UiHost) { Send-UiError $Request 403 'FORBIDDEN' '地址不对'; return }
        if ($Request.Path.StartsWith('/api/', [StringComparison]::Ordinal)) { Invoke-UiApi $Request }
        else { Send-UiStatic $Request }
    } catch {
        Send-UiError $Request 500 'INTERNAL' $_.Exception.Message
    }
}

# ---------- 界面窗口 ----------
function New-UiToken {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_')
}

function Enter-UiSingleton {
    # 每个安装目录同时只有一个界面：拿到互斥体就返回它（进程退出时释放）。拿不到说明界面已经开着：把它的窗口提到前面，
    # 返回 $null。上一个界面正在退出（窗口关了、服务最多两秒后结束；正在安装内核时要等装完）时等它放手。名字用目录的哈希：互斥体名字不能含反斜杠，长度也有限。
    $mutex = New-Object System.Threading.Mutex $false, ('Local\FingerprintBrowser.Ui.' + (Get-UiDigest $Root.TrimEnd('\').ToLowerInvariant()))
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while ($true) {
        $mine = $false
        try { $mine = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $mine = $true }
        if ($mine) { return $mutex }
        $script:UiPid = $null
        if (Test-UiWindow) {
            $hwnd = [FingerprintBrowser.UiWindows]::MainWindow($script:UiPid)
            if ($hwnd -ne [IntPtr]::Zero) {
                [void][FingerprintBrowser.UiWindows]::Activate($hwnd)
                $mutex.Dispose()
                return $null
            }
        }
        if ($clock.ElapsedMilliseconds -gt 60000) { throw '上一个管理窗口还没有完全退出（可能正在安装内核）。请过一会儿再打开。' }
        Start-Sleep -Milliseconds 250
    }
}

function Set-UiWindowIdentity {
    # 界面窗口在任务栏上用自己的名称、图标和分组；固定到任务栏后再点，运行的是启动程序。内核自己也会设这几项，所以定期核对
    $hwnd = [FingerprintBrowser.UiWindows]::MainWindow([int]$script:UiPid)
    if ($hwnd -eq [IntPtr]::Zero) { return $false }
    $exe = Join-Path $Root 'FingerprintBrowser.exe'
    $command = "`"$exe`""
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
        # 从源码安装（install.ps1）没有启动程序：与它建的快捷方式相同
        $exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $command = "`"$exe`" -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$(Join-Path $Root 'fp.ps1')`" -Ui"
    }
    return [FingerprintBrowser.UiWindows]::SetIdentity($hwnd, $UiAppId, $command, $UiTitle, "$exe,0")
}

function Start-UiWindow {
    # 当前内核、独立的 ui-data、--app 窗口。关掉伪装：这只是管理界面，旧内核按种子随机藏字体会让图标消失
    [void][IO.Directory]::CreateDirectory($UiData)
    $a = @(
        "--user-data-dir=`"$UiData`""
        "--app=$UiUrl"
        '--no-first-run'
        '--no-default-browser-check'
        '--disable-extensions'
        '--disable-background-networking'
        # 只连本机界面（回环地址不走代理）；其他网址交给一个不存在的代理，直接失败，不会绕过系统代理直连
        '--proxy-server=127.0.0.1:9'
        '--disable-spoofing=font,canvas,audio,clientrects,gpu'
        '--lang=zh-CN'
        '--window-size=1280,820'
    )
    $p = Start-Process -FilePath $Chrome -ArgumentList $a -WorkingDirectory (Split-Path $Chrome) -PassThru
    $script:UiPid = $p.Id
}

function Test-UiWindow {
    if ($script:UiPid -and (Get-Process -Id $script:UiPid -ErrorAction SilentlyContinue)) { return $true }
    # 刚启动的进程可能把窗口交给已在运行的同一 ui-data 浏览器后自己退出：改为等那个浏览器主进程
    $needle = [regex]::Escape("--user-data-dir=`"$UiData`"")
    $main = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" |
        Where-Object { [string]$_.CommandLine -match $needle -and [string]$_.CommandLine -notmatch '\s--type=' }) | Select-Object -First 1
    if ($main) { $script:UiPid = [int]$main.ProcessId; return $true }
    return $false
}

$UiMutex = $null
if (-not $NoBrowser) {
    $UiMutex = Enter-UiSingleton
    if (-not $UiMutex) { return }
}
$UiServer = New-Object FingerprintBrowser.UiServer
$UiHost = "127.0.0.1:$($UiServer.Port)"
$UiOrigin = "http://$UiHost"
$UiToken = New-UiToken
$UiUrl = "$UiOrigin/#token=$UiToken"
$UiPid = $null
try {
    if ($NoBrowser) {
        Write-Host "界面地址（含一次性令牌，只在本机、本次运行有效；Ctrl+C 结束）：$UiUrl"
        while ($true) {
            $req = $UiServer.Next($(if ($UiPending.Count) { 50 } else { 1000 }))
            if ($req) { Invoke-UiRequest $req }
            Complete-UiPending
        }
    }
    Start-UiWindow
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $named = $false
    while ($true) {
        $req = $UiServer.Next($(if ($UiPending.Count) { 50 } else { 500 }))
        if ($req) { Invoke-UiRequest $req }
        Complete-UiPending
        # 窗口一出现就换上自己的任务栏身份，之后每两秒核对一次
        if (-not $named) { $named = Set-UiWindowIdentity }
        if ($clock.ElapsedMilliseconds -ge 2000) {
            $clock.Restart()
            if (-not (Test-UiWindow)) { break }
            $named = Set-UiWindowIdentity
        }
    }
    # 点了安装内核就关窗口：等它装完再退出，不留半成品
    while ($UiBuild -and $UiBuild.State -eq 'running') { Start-Sleep -Milliseconds 200 }
} finally {
    foreach ($d in $UiPending) { Stop-FpRelay $d.Relay }
    $UiServer.Dispose()
    if ($UiMutex) { try { $UiMutex.ReleaseMutex() } catch {}; $UiMutex.Dispose() }
}
