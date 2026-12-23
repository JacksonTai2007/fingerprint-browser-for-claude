// 代理转发程序 FingerprintProxy.exe：让一个环境直接使用带账号密码的代理（HTTP / HTTPS / SOCKS5）。
//
// Chromium 的 --proxy-server 不能带账号密码，也不会登录 SOCKS5。所以由它在 127.0.0.1 的随机端口上接浏览器的连接（SOCKS5，不登录），
// 替浏览器登录上游代理、请代理连到网站，再把数据原样转过去。域名交给代理解析。每个环境一个进程，由 fp.ps1 启动：
//   FingerprintProxy.exe serve <通道> "<环境的 data 目录>"   先登录一次代理，成功才开始监听；这个环境的浏览器退出后自己退出
//   FingerprintProxy.exe check <通道>                        经代理取几个网址（查出口 IP 用），取完就退出
// 通道是启动器建的一块命名共享内存加一个事件：设置（含账号密码）从那里读，读完就清掉，结果写回同一个地方。
// 命令行里没有账号密码，也不写日志。
//
// 失效即断网：登录不上、上游断开或这个程序退出时，浏览器的连接只会失败，不会改走别的路。
// 只给自己的环境用：连接是哪个进程发起的从系统的 TCP 表里查，它的 --user-data-dir 不是这个环境的一律断开。
// 由 packaging\build-launcher.ps1 用 .NET Framework 自带的 csc.exe 编译（C# 5 语法）。
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.MemoryMappedFiles;
using System.Net;
using System.Net.Security;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Security.Authentication;
using System.Security.Cryptography.X509Certificates;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace FingerprintBrowser {
    // 出错的种类和细节；给人看的说明由启动器写（fp.ps1 Get-FpRelayMessage）
    sealed class RelayException : Exception {
        public readonly string Code, Detail;
        public RelayException(string code, string detail) : base(code + " " + detail) { Code = code; Detail = detail ?? ""; }
        // 登录没有问题，只是代理没能（或不肯）连到那个网站
        public bool TargetOnly { get { return Code == "TARGET" || Code == "DENIED"; } }
        // 像是选错了代理类型：连上了，但对方的回应不是这种代理的
        public bool MaybeWrongType { get { return Code == "PROTOCOL" || Code == "CLOSED" || Code == "SILENT"; } }
        // 两条路都不通时报哪个：上游代理明确拒绝了登录的最有用，其次是连上了但说不通的（开着 TUN 时，连不通的地址也会先“连上”再断开），
        // 再次是连不上的，经系统代理连不上的最没用
        public int Rank {
            get {
                switch (Code) {
                    case "AUTH": case "AUTH_REQUIRED": case "NO_LOGIN": case "PAYMENT": return 3;
                    case "DNS": case "CONNECT": case "TIMEOUT": return 1;
                    case "VIA": return 0;
                    default: return 2;
                }
            }
        }
    }

    // 与启动器之间的通道。内容是若干行 键=Base64(UTF-8)，前面 4 个字节是长度
    sealed class Channel : IDisposable {
        readonly MemoryMappedFile map;
        readonly EventWaitHandle done;
        public Channel(string name) {
            map = MemoryMappedFile.OpenExisting(name);
            done = EventWaitHandle.OpenExisting(name + ".done");
        }
        public List<KeyValuePair<string, string>> Read() {
            var list = new List<KeyValuePair<string, string>>();
            using (var s = map.CreateViewStream()) {
                var reader = new BinaryReader(s);
                byte[] data = reader.ReadBytes(reader.ReadInt32());
                // 账号密码不留在共享内存里
                s.Position = 0;
                s.Write(new byte[data.Length + 4], 0, data.Length + 4);
                foreach (string line in Encoding.ASCII.GetString(data).Split('\n')) {
                    int k = line.IndexOf('=');
                    if (k > 0) list.Add(new KeyValuePair<string, string>(line.Substring(0, k), Encoding.UTF8.GetString(Convert.FromBase64String(line.Substring(k + 1)))));
                }
                Array.Clear(data, 0, data.Length);
            }
            return list;
        }
        public void Reply(params string[] pairs) {
            var sb = new StringBuilder();
            for (int i = 0; i + 1 < pairs.Length; i += 2) sb.Append(pairs[i]).Append('=').Append(Convert.ToBase64String(Encoding.UTF8.GetBytes(pairs[i + 1] ?? ""))).Append('\n');
            byte[] data = Encoding.ASCII.GetBytes(sb.ToString());
            using (var s = map.CreateViewStream()) {
                var writer = new BinaryWriter(s);
                writer.Write(data.Length);
                writer.Write(data);
                writer.Flush();
            }
            done.Set();
        }
        public void Dispose() { map.Dispose(); done.Dispose(); }
    }

    sealed class Endpoint {
        public string Scheme, Host;
        public int Port;
        // http://host:port、https://host:port、socks5://host:port；IPv6 写在方括号里。格式已由启动器检查过
        public static Endpoint Parse(string text) {
            int a = text.IndexOf("://", StringComparison.Ordinal), b = text.LastIndexOf(':');
            return new Endpoint { Scheme = text.Substring(0, a), Host = text.Substring(a + 3, b - a - 3).Trim('[', ']'), Port = int.Parse(text.Substring(b + 1), CultureInfo.InvariantCulture) };
        }
    }

    // 一条到代理（之后到网站）的连接：读写用的流（HTTPS 代理是 TLS），和代理的回应后面多读到的、属于网站的数据
    sealed class Tunnel : IDisposable {
        public Socket Socket;
        public Stream Stream;
        public byte[] Early = new byte[0];
        // 走到哪一步了：超时的时候据此说明是哪一步没有回应
        public string Stage = "DNS";
        bool closed;
        // 换成下一个地址的套接字；已经不要这条连接了就当场关掉，返回 false
        public bool Use(Socket socket) {
            lock (this) {
                Socket = socket;
                if (closed) socket.Close();
                return !closed;
            }
        }
        public void Dispose() { lock (this) { closed = true; if (Socket != null) Socket.Close(); } }
        // 浏览器这边说完了：告诉对方（TLS 没有半关闭，等对方自己结束）
        public void EndWrite() { if (!(Stream is SslStream)) Socket.Shutdown(SocketShutdown.Send); }
    }

    // 上游代理：连接、登录、请它连到目标
    sealed class Upstream {
        const int MaxHead = 16384;
        // 每个主机上次解析到的地址：域名解析一时失败时先用它，不因为这个断网
        static readonly ConcurrentDictionary<string, IPAddress[]> known = new ConcurrentDictionary<string, IPAddress[]>();
        // 每个主机上次连通的地址：下一条连接先试它，不用每条都从头等一遍连不上的（例如网络的 IPv6 不通）
        static readonly ConcurrentDictionary<string, IPAddress> good = new ConcurrentDictionary<string, IPAddress>();
        readonly Endpoint server;
        readonly string user, password;
        public Upstream(Endpoint server, string user, string password) { this.server = server; this.user = user; this.password = password; }

        // via 不为空时先请它（系统代理，HTTP）连到上游代理
        public async Task<Tunnel> Open(string host, int port, Endpoint via, int limitMs) {
            var t = new Tunnel();
            try {
                await Limit(Run(t, host, port, via), limitMs, t.Dispose);
                return t;
            } catch (RelayException e) {
                t.Dispose();
                if (e.Code != "LIMIT") throw;
                throw new RelayException(t.Stage == "DNS" ? "DNS" : t.Stage == "DIAL" ? "TIMEOUT" : t.Stage == "VIA" ? "VIA" : "SILENT", "");
            } catch (SocketException e) { t.Dispose(); throw Broken(t, e.SocketErrorCode.ToString()); }
            catch (IOException) { t.Dispose(); throw Broken(t, ""); }
            catch (ObjectDisposedException) { t.Dispose(); throw Broken(t, ""); }
            catch { t.Dispose(); throw; }
        }
        static RelayException Broken(Tunnel t, string detail) { return new RelayException(t.Stage == "VIA" ? "VIA" : "CLOSED", detail); }

        async Task<bool> Run(Tunnel t, string host, int port, Endpoint via) {
            if (via != null) {
                try { await Dial(t, via.Host, via.Port); }
                catch (RelayException e) { throw new RelayException("VIA", e.Code); }
                t.Stage = "VIA";
                try { await HttpConnect(t, server.Host, server.Port, null); }
                catch (RelayException e) { throw new RelayException("VIA", e.Detail.Length > 0 ? e.Detail : e.Code); }
            } else await Dial(t, server.Host, server.Port);
            t.Stage = "TALK";
            if (server.Scheme == "https") t.Stream = await Tls(t.Stream, server.Host);
            if (server.Scheme == "socks5") await Socks5(t, host, port);
            else await HttpConnect(t, host, port, user == null ? null : Convert.ToBase64String(Encoding.UTF8.GetBytes(user + ":" + password)));
            return true;
        }

        static async Task Dial(Tunnel t, string host, int port) {
            t.Stage = "DNS";
            IPAddress literal;
            IPAddress[] list;
            if (IPAddress.TryParse(host, out literal)) list = new[] { literal };
            else {
                try { list = await Dns.GetHostAddressesAsync(host); } catch (SocketException) { list = new IPAddress[0]; }
                if (list.Length > 0) known[host] = list;
                else if (!known.TryGetValue(host, out list)) throw new RelayException("DNS", "");
                IPAddress first;
                int at = good.TryGetValue(host, out first) ? Array.IndexOf(list, first) : -1;
                if (at > 0) { list = (IPAddress[])list.Clone(); list[at] = list[0]; list[0] = first; }
            }
            t.Stage = "DIAL";
            RelayException last = null;
            for (int i = 0; i < list.Length && i < 6; i++) {
                var socket = new Socket(list[i].AddressFamily, SocketType.Stream, ProtocolType.Tcp);
                if (!t.Use(socket)) break;
                try {
                    socket.NoDelay = true;
                    // 有几个地址时逐个试，一个没有回应不会耗光全部时间
                    await Limit(Connect(socket, new IPEndPoint(list[i], port)), list.Length > 1 ? 5000 : 15000, socket.Close);
                    // 对方悄悄断掉（换了网络、NAT 超时）时也能发现
                    var alive = new byte[12];
                    BitConverter.GetBytes(1).CopyTo(alive, 0);
                    BitConverter.GetBytes(60000).CopyTo(alive, 4);
                    BitConverter.GetBytes(10000).CopyTo(alive, 8);
                    socket.IOControl(IOControlCode.KeepAliveValues, alive, null);
                    t.Stream = new NetworkStream(socket, false);
                    good[host] = list[i];
                    return;
                } catch (RelayException) { last = new RelayException("TIMEOUT", ""); }
                catch (SocketException e) { last = new RelayException(e.SocketErrorCode == SocketError.TimedOut ? "TIMEOUT" : "CONNECT", e.SocketErrorCode.ToString()); }
                catch (ObjectDisposedException) { last = new RelayException("TIMEOUT", ""); }
                socket.Close();
            }
            throw last ?? new RelayException("TIMEOUT", "");
        }
        static async Task<bool> Connect(Socket socket, IPEndPoint to) {
            await Task.Factory.FromAsync(socket.BeginConnect(to, null, null), socket.EndConnect);
            return true;
        }

        // 到时间就中断（abort 关掉连接，等着的读写随即失败），报 LIMIT
        public static async Task<T> Limit<T>(Task<T> work, int ms, Action abort) {
            using (var timer = new CancellationTokenSource()) {
                if (await Task.WhenAny(work, Task.Delay(ms, timer.Token)) != work) {
                    abort();
                    throw new RelayException("LIMIT", "");
                }
                timer.Cancel();
            }
            return await work;
        }

        // 证书按系统的规则核对；不查吊销：那会绕过代理另外联网
        public static async Task<Stream> Tls(Stream inner, string host) {
            var tls = new SslStream(inner, false, Trust);
            try { await tls.AuthenticateAsClientAsync(host, new X509CertificateCollection(), SslProtocols.None, false); }
            catch (AuthenticationException) { throw new RelayException("TLS", ""); }
            catch (IOException) { throw new RelayException("PROTOCOL", ""); }
            return tls;
        }
#if RELAY_TEST
        // 只在测试编译里有：接受环境变量给出的那一张自签证书
        static bool Trust(object sender, X509Certificate cert, X509Chain chain, SslPolicyErrors errors) {
            return errors == SslPolicyErrors.None || cert.GetCertHashString() == Environment.GetEnvironmentVariable("FP_RELAY_TEST_CERT");
        }
#else
        static readonly RemoteCertificateValidationCallback Trust = null;
#endif

        static async Task HttpConnect(Tunnel t, string host, int port, string login) {
            string target = (host.IndexOf(':') >= 0 ? "[" + host + "]" : host) + ":" + port.ToString(CultureInfo.InvariantCulture);
            byte[] head = Encoding.ASCII.GetBytes("CONNECT " + target + " HTTP/1.1\r\nHost: " + target + "\r\n" +
                (login == null ? "" : "Proxy-Authorization: Basic " + login + "\r\n") + "Proxy-Connection: Keep-Alive\r\n\r\n");
            await t.Stream.WriteAsync(head, 0, head.Length);
            var buf = new byte[MaxHead];
            int len = 0, end = -1;
            while (end < 0) {
                if (len == buf.Length) throw new RelayException("PROTOCOL", "");
                int n = await t.Stream.ReadAsync(buf, len, buf.Length - len);
                if (n <= 0) throw new RelayException(len == 0 ? "CLOSED" : "PROTOCOL", "");
                len += n;
                for (int i = 0; i < len && i < 5; i++) if (buf[i] != "HTTP/"[i]) throw new RelayException("PROTOCOL", "");
                end = HeadEnd(buf, len);
            }
            string line = Encoding.ASCII.GetString(buf, 0, end).Split('\r', '\n')[0];
            string[] part = line.Split(new[] { ' ' }, 3);
            int status;
            if (part.Length < 2 || !int.TryParse(part[1], NumberStyles.None, CultureInfo.InvariantCulture, out status)) throw new RelayException("PROTOCOL", "");
            if (status >= 200 && status < 300) {
                t.Early = new byte[len - end - 4];
                Buffer.BlockCopy(buf, end + 4, t.Early, 0, t.Early.Length);
                return;
            }
            string detail = "HTTP " + status;
            if (status == 407 || status == 401) throw new RelayException(login == null ? "AUTH_REQUIRED" : "AUTH", detail);
            if (status == 402) throw new RelayException("PAYMENT", detail);
            if (status == 403 || status == 451) throw new RelayException("DENIED", detail);
            // 不是连不到网站，是不认这个请求：普通网站、要用 HTTPS 连的端口，或账号的写法不合它的规矩。不算登录成功
            if (status < 500 && status != 408 && status != 429 || status == 501) throw new RelayException("PROTOCOL", detail);
            throw new RelayException("TARGET", detail);
        }
        internal static int HeadEnd(byte[] b, int len) {
            for (int i = 3; i < len; i++) if (b[i - 3] == 13 && b[i - 2] == 10 && b[i - 1] == 13 && b[i] == 10) return i - 3;
            return -1;
        }

        async Task Socks5(Tunnel t, string host, int port) {
            Stream s = t.Stream;
            // 填了账号密码就只提出用它登录：两种都提出的话，有的代理会选不登录，账号里带的地区、会话就不起作用
            byte method = (byte)(user == null ? 0 : 2);
            await s.WriteAsync(new byte[] { 5, 1, method }, 0, 3);
            byte[] r = await ReadExact(s, 2, "CLOSED");
            if (r[0] != 5) throw new RelayException("PROTOCOL", "");
            if (r[1] != method && r[1] != 0) throw new RelayException(user == null ? "AUTH_REQUIRED" : "NO_LOGIN", "");
            if (r[1] == 2) {
                byte[] u = Encoding.UTF8.GetBytes(user), p = Encoding.UTF8.GetBytes(password);
                var login = new byte[3 + u.Length + p.Length];
                login[0] = 1;
                login[1] = (byte)u.Length;
                u.CopyTo(login, 2);
                login[2 + u.Length] = (byte)p.Length;
                p.CopyTo(login, 3 + u.Length);
                await s.WriteAsync(login, 0, login.Length);
                // 有的代理登录失败时直接断开
                r = await ReadExact(s, 2, "AUTH");
                if (r[1] != 0) throw new RelayException("AUTH", "");
            }
            var request = new List<byte> { 5, 1, 0 };
            IPAddress ip;
            if (IPAddress.TryParse(host, out ip)) {
                request.Add((byte)(ip.AddressFamily == AddressFamily.InterNetworkV6 ? 4 : 1));
                request.AddRange(ip.GetAddressBytes());
            } else {
                byte[] name = Encoding.ASCII.GetBytes(host);
                request.Add(3);
                request.Add((byte)name.Length);
                request.AddRange(name);
            }
            request.Add((byte)(port >> 8));
            request.Add((byte)port);
            await s.WriteAsync(request.ToArray(), 0, request.Count);
            r = await ReadExact(s, 4, "TARGET");
            if (r[0] != 5) throw new RelayException("PROTOCOL", "");
            if (r[1] != 0) throw new RelayException(r[1] == 2 ? "DENIED" : "TARGET", "SOCKS5 " + r[1]);
            int rest = r[3] == 1 ? 4 : r[3] == 4 ? 16 : r[3] == 3 ? (await ReadExact(s, 1, "PROTOCOL"))[0] : -1;
            if (rest < 0) throw new RelayException("PROTOCOL", "");
            await ReadExact(s, rest + 2, "PROTOCOL");
        }
        internal static async Task<byte[]> ReadExact(Stream s, int count, string ended) {
            var b = new byte[count];
            for (int have = 0; have < count; ) {
                int n;
                try { n = await s.ReadAsync(b, have, count - have); } catch (IOException) { n = 0; }
                if (n <= 0) throw new RelayException(ended, "");
                have += n;
            }
            return b;
        }
    }

    // 进程的命令行，和一条本机连接是哪个进程发起的
    static class Processes {
        [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, int id);
        [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr handle);
        [DllImport("kernel32.dll")] public static extern uint WaitForSingleObject(IntPtr handle, uint ms);
        [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr memory);
        [DllImport("ntdll.dll")] static extern int NtQueryInformationProcess(IntPtr process, int kind, IntPtr data, int size, out int needed);
        [DllImport("shell32.dll", SetLastError = true)] static extern IntPtr CommandLineToArgvW([MarshalAs(UnmanagedType.LPWStr)] string line, out int count);
        [DllImport("iphlpapi.dll")] static extern int GetExtendedTcpTable(IntPtr table, ref int size, bool order, int family, int kind, int reserved);

        // 拿住进程（SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION）：句柄关掉前，进程号不会分给别的程序
        public static IntPtr Hold(int id) { return id > 0 ? OpenProcess(0x00100000 | 0x1000, false, id) : IntPtr.Zero; }

        public static string[] Arguments(IntPtr process) {
            const int CommandLineInformation = 60;   // Windows 8.1 起
            IntPtr data = IntPtr.Zero;
            try {
                int size = 4096, needed = 0, status = -1;
                for (int i = 0; i < 4 && status != 0; i++) {
                    data = Marshal.AllocHGlobal(size);
                    status = NtQueryInformationProcess(process, CommandLineInformation, data, size, out needed);
                    if (status == 0) break;
                    Marshal.FreeHGlobal(data);
                    data = IntPtr.Zero;
                    if (needed <= size) return new string[0];
                    size = needed;
                }
                if (status != 0) return new string[0];
                string line = Marshal.PtrToStringUni(Marshal.ReadIntPtr(data, IntPtr.Size), (ushort)Marshal.ReadInt16(data) / 2);
                if (string.IsNullOrEmpty(line)) return new string[0];
                int count;
                IntPtr list = CommandLineToArgvW(line, out count);
                if (list == IntPtr.Zero) return new string[0];
                try {
                    var args = new string[count];
                    for (int i = 0; i < count; i++) args[i] = Marshal.PtrToStringUni(Marshal.ReadIntPtr(list, i * IntPtr.Size));
                    return args;
                } finally { LocalFree(list); }
            } finally { if (data != IntPtr.Zero) Marshal.FreeHGlobal(data); }
        }

        // 127.0.0.1:clientPort → 127.0.0.1:serverPort 这条连接的发起进程；查不到为 0
        public static int OwnerOf(int clientPort, int serverPort) {
            const int AF_INET = 2, OwnerPidConnections = 4;
            int size = 0;
            GetExtendedTcpTable(IntPtr.Zero, ref size, false, AF_INET, OwnerPidConnections, 0);
            for (int attempt = 0; attempt < 4; attempt++) {
                size += 4096;   // 两次调用之间可能多出几条连接
                IntPtr table = Marshal.AllocHGlobal(size);
                try {
                    if (GetExtendedTcpTable(table, ref size, false, AF_INET, OwnerPidConnections, 0) != 0) continue;
                    int rows = Marshal.ReadInt32(table);
                    for (int i = 0; i < rows; i++) {
                        int at = 4 + i * 24;   // state, localAddr, localPort, remoteAddr, remotePort, pid
                        if (Port(Marshal.ReadInt32(table, at + 8)) == clientPort && Port(Marshal.ReadInt32(table, at + 16)) == serverPort) return Marshal.ReadInt32(table, at + 20);
                    }
                    return 0;
                } finally { Marshal.FreeHGlobal(table); }
            }
            return 0;
        }
        static int Port(int raw) { return ((raw & 0xFF) << 8) | ((raw >> 8) & 0xFF); }
    }

    // 给一个环境的浏览器用的本机 SOCKS5 端口
    sealed class Relay {
        const int HandshakeMs = 10000, OpenMs = 30000, LingerMs = 30000;
        readonly Upstream upstream;
        readonly Endpoint via;
        readonly string data;
        readonly TcpListener listener;
        // 确认过是这个环境的浏览器的进程：一直拿着句柄，进程号就不会变成别的程序
        readonly ConcurrentDictionary<int, IntPtr> trusted = new ConcurrentDictionary<int, IntPtr>();
        readonly ConcurrentBag<byte[]> buffers = new ConcurrentBag<byte[]>();
        public int Port { get; private set; }

        public Relay(Upstream upstream, Endpoint via, string data) {
            this.upstream = upstream;
            this.via = via;
            this.data = data;
            listener = new TcpListener(IPAddress.Loopback, 0);
            listener.ExclusiveAddressUse = true;
            listener.Start(512);
            Port = ((IPEndPoint)listener.LocalEndpoint).Port;
        }
        public async void Run() {
            while (true) {
                Socket client = null;
                try { client = await listener.AcceptSocketAsync(); } catch (SocketException) { }
                if (client != null) Serve(client); else await Task.Delay(100);
            }
        }

        bool FromMyBrowser(Socket client) {
            int id = Processes.OwnerOf(((IPEndPoint)client.RemoteEndPoint).Port, Port);
            if (id == 0) return false;
            if (trusted.ContainsKey(id)) return true;
            IntPtr process = Processes.Hold(id);
            if (process == IntPtr.Zero) return false;
            bool mine = false;
            foreach (string a in Processes.Arguments(process)) if (string.Equals(a, "--user-data-dir=" + data, StringComparison.OrdinalIgnoreCase)) mine = true;
            if (!mine || !trusted.TryAdd(id, process)) Processes.CloseHandle(process);
            return mine;
        }

        async void Serve(Socket client) {
            Tunnel tunnel = null;
            try {
                client.NoDelay = true;
                if (!FromMyBrowser(client)) return;
                var stream = new NetworkStream(client, false);
                var target = await Upstream.Limit(ReadRequest(stream), HandshakeMs, client.Close);
                byte reply = 7;   // 只支持 CONNECT
                if (target != null) {
                    try { tunnel = await upstream.Open(target.Host, target.Port, via, OpenMs); reply = 0; }
                    catch (RelayException e) { reply = (byte)(e.TargetOnly ? 4 : 1); }
                }
                await stream.WriteAsync(new byte[] { 5, reply, 0, 1, 0, 0, 0, 0, 0, 0 }, 0, 10);
                if (tunnel == null) return;
                if (tunnel.Early.Length > 0) await stream.WriteAsync(tunnel.Early, 0, tunnel.Early.Length);
                await Pump(client, stream, tunnel);
            } catch {
                // 一条连接出错（多半是有一头断开了）只影响它自己
            } finally {
                client.Close();
                if (tunnel != null) tunnel.Dispose();
            }
        }

        // SOCKS5 的问候和请求；不是 CONNECT 时返回 null
        static async Task<Endpoint> ReadRequest(Stream s) {
            byte[] b = await Upstream.ReadExact(s, 2, "CLOSED");
            if (b[0] != 5) throw new RelayException("PROTOCOL", "");
            b = await Upstream.ReadExact(s, b[1], "CLOSED");
            bool open = Array.IndexOf(b, (byte)0) >= 0;
            await s.WriteAsync(new byte[] { 5, (byte)(open ? 0 : 255) }, 0, 2);
            if (!open) throw new RelayException("PROTOCOL", "");
            b = await Upstream.ReadExact(s, 4, "CLOSED");
            byte command = b[1], kind = b[3];
            string host;
            if (kind == 1 || kind == 4) host = new IPAddress(await Upstream.ReadExact(s, kind == 1 ? 4 : 16, "CLOSED")).ToString();
            else if (kind == 3) host = Encoding.ASCII.GetString(await Upstream.ReadExact(s, (await Upstream.ReadExact(s, 1, "CLOSED"))[0], "CLOSED"));
            else throw new RelayException("PROTOCOL", "");
            b = await Upstream.ReadExact(s, 2, "CLOSED");
            // 主机名会写进发给上游的请求头：只放行域名和 IP 里会有的字符
            foreach (char c in host) if (!(c > ' ' && c < '\x7f') || c == '/' || c == '@') throw new RelayException("PROTOCOL", "");
            return command == 1 && host.Length > 0 ? new Endpoint { Host = host, Port = (b[0] << 8) | b[1] } : null;
        }

        sealed class Progress { public long Bytes; }
        async Task Pump(Socket client, Stream browser, Tunnel tunnel) {
            var moved = new Progress();
            Task up = Copy(browser, tunnel.Stream, tunnel.EndWrite, moved);
            Task down = Copy(tunnel.Stream, browser, () => client.Shutdown(SocketShutdown.Send), moved);
            Task first = await Task.WhenAny(up, down);
            if (first.IsFaulted) return;
            // 一头说完了：另一头有数据就接着转，一段时间没有动静才收掉。两头都没说完时不设时限（长连接可以一直空着）
            Task other = first == up ? down : up;
            while (true) {
                long before = Interlocked.Read(ref moved.Bytes);
                if (await Task.WhenAny(other, Task.Delay(LingerMs)) == other || Interlocked.Read(ref moved.Bytes) == before) return;
            }
        }
        async Task Copy(Stream from, Stream to, Action done, Progress moved) {
            byte[] buf;
            if (!buffers.TryTake(out buf)) buf = new byte[32768];
            try {
                int n;
                while ((n = await from.ReadAsync(buf, 0, buf.Length)) > 0) {
                    await to.WriteAsync(buf, 0, n);
                    Interlocked.Add(ref moved.Bytes, n);
                }
                done();
            } finally { buffers.Add(buf); }
        }

        // 跟着浏览器：主进程（命令行里是这个端口，没有 --type=）退出后自己也退出。浏览器自己重启（改了语言、实验项等）时
        // 新的主进程沿用同一个端口，接着服务
        public void FollowBrowser(int startMs, int restartMs) {
            string mine = "--proxy-server=socks5://127.0.0.1:" + Port.ToString(CultureInfo.InvariantCulture);
            for (int limit = startMs; ; limit = restartMs) {
                IntPtr browser = FindMain(mine, limit);
                if (browser == IntPtr.Zero) return;
                Processes.WaitForSingleObject(browser, 0xFFFFFFFF);
                Processes.CloseHandle(browser);
            }
        }
        static IntPtr FindMain(string mine, int limitMs) {
            var clock = Stopwatch.StartNew();
            while (true) {
                foreach (Process p in Process.GetProcessesByName("chrome")) {
                    int id = p.Id;
                    p.Dispose();
                    IntPtr process = Processes.Hold(id);
                    if (process == IntPtr.Zero) continue;
                    bool match = false, child = false;
                    foreach (string a in Processes.Arguments(process)) {
                        if (a == mine) match = true;
                        if (a.StartsWith("--type=", StringComparison.Ordinal)) child = true;
                    }
                    // 命令行在进程退出后也读得到：已经退出的不算
                    if (match && !child && Processes.WaitForSingleObject(process, 0) != 0) return process;
                    Processes.CloseHandle(process);
                }
                if (clock.ElapsedMilliseconds >= limitMs) return IntPtr.Zero;
                Thread.Sleep(200);
            }
        }
    }

    static class Program {
        // 时限：登录并连到 probe、第一条路多久没有结果就同时试第二条、猜类型、取一个网址；等浏览器出现（启动、自己重启）
        const int ProbeMs = 20000, SecondMs = 5000, GuessMs = 8000, FetchMs = 15000, StartMs = 60000, RestartMs = 10000;

        static int Main(string[] args) {
            if (args.Length < 2 || !(args[0] == "check" && args.Length == 2 || args[0] == "serve" && args.Length == 3)) return 2;
            try {
                using (var channel = new Channel(args[1])) {
                    try { return args[0] == "serve" ? Serve(channel, args[2]) : Check(channel).Result; }
                    catch (Exception e) {
                        var a = e as AggregateException;
                        e = a == null ? e : a.GetBaseException();
                        var r = e as RelayException;
                        channel.Reply("error", r == null ? "INTERNAL" : r.Code, "detail", r == null ? e.GetType().Name : r.Detail);
                        return 1;
                    }
                }
            } catch { return 2; }
        }

        sealed class Settings {
            public Endpoint Server, Via, Probe;
            public string User, Password = "";
            public readonly List<Uri> Urls = new List<Uri>();
            public Upstream Upstream { get { return new Upstream(Server, User, Password); } }
            public Settings(Channel channel) {
                foreach (var p in channel.Read()) {
                    switch (p.Key) {
                        case "server": Server = Endpoint.Parse(p.Value); break;
                        case "via": Via = Endpoint.Parse(p.Value); break;
                        case "probe": Probe = Endpoint.Parse("tcp://" + p.Value); break;
                        case "user": User = p.Value; break;
                        case "password": Password = p.Value; break;
                        case "url": Urls.Add(new Uri(p.Value)); break;
                    }
                }
            }
        }

        // 到上游代理的一条路。Refused 是登录成功、但代理没能连到 probe 的原因；Error 是走不通的原因
        sealed class Route { public Endpoint Via; public Tunnel Tunnel; public RelayException Refused, Error; }
        static async Task<Route> TryRoute(Settings s, Endpoint via) {
            try { return new Route { Via = via, Tunnel = await s.Upstream.Open(s.Probe.Host, s.Probe.Port, via, ProbeMs) }; }
            catch (RelayException e) { return e.TargetOnly ? new Route { Via = via, Refused = e } : new Route { Via = via, Error = e }; }
        }
        // 先经系统代理（有的话）去连上游代理，不通、或 5 秒还没有结果时再试直接连；网站看到的都是上游代理的出口
        static async Task<Route> FindRoute(Settings s) {
            var tries = new List<Task<Route>>();
            if (s.Via != null) {
                tries.Add(TryRoute(s, s.Via));
                if (await Task.WhenAny(tries[0], Task.Delay(SecondMs)) == tries[0] && tries[0].Result.Error == null) return tries[0].Result;
            }
            tries.Add(TryRoute(s, null));
            RelayException worst = null;
            while (tries.Count > 0) {
                Task<Route> done = await Task.WhenAny(tries);
                tries.Remove(done);
                Route r = done.Result;
                if (r.Error == null) {
                    foreach (var late in tries) DropLate(late);
                    return r;
                }
                if (worst == null || r.Error.Rank >= worst.Rank) worst = r.Error;
            }
            if (worst.MaybeWrongType) {
                string type = await GuessType(s);
                if (type != null) throw new RelayException("TYPE", type);
            }
            throw worst;
        }
        static async void DropLate(Task<Route> late) { Route r = await late; if (r.Tunnel != null) r.Tunnel.Dispose(); }

        // 端口能用别的类型登录时返回那个类型：代理商常常只说“地址:端口:账号:密码”，不说是哪种
        static async Task<string> GuessType(Settings s) {
            var tries = new List<Task<string>>();
            foreach (string scheme in new[] { "http", "socks5", "https" }) {
                if (scheme == s.Server.Scheme) continue;
                tries.Add(TryType(s, scheme, null));
                if (s.Via != null) tries.Add(TryType(s, scheme, s.Via));
            }
            foreach (string found in await Task.WhenAll(tries)) if (found != null) return found;
            return null;
        }
        static async Task<string> TryType(Settings s, string scheme, Endpoint via) {
            // 不带账号密码：选的是 HTTPS 时，不能因为猜类型把它们用明文发出去。要登录的代理会答“要登录”，这就认得出类型了
            var other = new Upstream(new Endpoint { Scheme = scheme, Host = s.Server.Host, Port = s.Server.Port }, null, null);
            try { (await other.Open(s.Probe.Host, s.Probe.Port, via, GuessMs)).Dispose(); return scheme; }
            catch (RelayException e) { return e.TargetOnly || e.Code.StartsWith("AUTH", StringComparison.Ordinal) || e.Code == "NO_LOGIN" || e.Code == "PAYMENT" ? scheme : null; }
        }

        static int Serve(Channel channel, string data) {
            var s = new Settings(channel);
            Route route = FindRoute(s).Result;
            if (route.Tunnel != null) route.Tunnel.Dispose();
            var relay = new Relay(s.Upstream, route.Via, data);
            relay.Run();
            channel.Reply("ok", "1", "port", relay.Port.ToString(CultureInfo.InvariantCulture), "via", route.Via == null ? "" : "1",
                "warn", route.Refused == null ? "" : route.Refused.Code, "detail", route.Refused == null ? "" : route.Refused.Detail);
            relay.FollowBrowser(StartMs, RestartMs);
            return 0;
        }

        // 经代理取每个网址，每个用单独的连接：两处看到的 IP 不同，说明代理每次连接都换出口
        static async Task<int> Check(Channel channel) {
            var s = new Settings(channel);
            var clock = Stopwatch.StartNew();
            Route route = await FindRoute(s);
            long ms = clock.ElapsedMilliseconds;
            var jobs = new List<Task<string>>();
            foreach (Uri url in s.Urls) {
                Tunnel ready = null;
                if (route.Tunnel != null && url.Host == s.Probe.Host) { ready = route.Tunnel; route.Tunnel = null; }
                jobs.Add(Fetch(s.Upstream, route.Via, url, ready));
            }
            var reply = new List<string> { "ok", "1", "ms", ms.ToString(CultureInfo.InvariantCulture), "via", route.Via == null ? "" : "1" };
            RelayException error = route.Refused;
            bool any = false;
            for (int i = 0; i < jobs.Count; i++) {
                try { string body = await jobs[i]; any = true; reply.Add("body" + i); reply.Add(body); }
                catch (RelayException e) { if (error == null || e.Code == "MITM") error = e; }
            }
            if (route.Tunnel != null) route.Tunnel.Dispose();
            if (!any) throw error ?? new RelayException("TARGET", "");
            channel.Reply(reply.ToArray());
            return 0;
        }

        static async Task<string> Fetch(Upstream upstream, Endpoint via, Uri url, Tunnel t) {
            if (t == null) t = await upstream.Open(url.Host, url.Port, via, FetchMs);
            using (t) {
                try { return await Upstream.Limit(Get(t, url), FetchMs, t.Dispose); }
                catch (RelayException e) { throw e.Code == "LIMIT" ? new RelayException("TARGET", "") : e; }
                catch (IOException) { throw new RelayException("TARGET", ""); }
                catch (ObjectDisposedException) { throw new RelayException("TARGET", ""); }
            }
        }
        static async Task<string> Get(Tunnel t, Uri url) {
            Stream s;
            // 证书对不上：代理在拦截 HTTPS
            try { s = await Upstream.Tls(t.Stream, url.Host); }
            catch (RelayException e) { throw new RelayException(e.Code == "TLS" ? "MITM" : "TARGET", ""); }
            byte[] ask = Encoding.ASCII.GetBytes("GET " + url.PathAndQuery + " HTTP/1.0\r\nHost: " + url.Host + "\r\nUser-Agent: Mozilla/5.0\r\nAccept: */*\r\nConnection: close\r\n\r\n");
            await s.WriteAsync(ask, 0, ask.Length);
            var buf = new byte[16384];
            int len = 0, n;
            while (len < buf.Length && (n = await s.ReadAsync(buf, len, buf.Length - len)) > 0) len += n;
            int end = Upstream.HeadEnd(buf, len);
            string[] first = Encoding.ASCII.GetString(buf, 0, Math.Min(len, 64)).Split(' ');
            if (end < 0 || first.Length < 2 || first[1] != "200") throw new RelayException("TARGET", first.Length < 2 ? "" : "HTTP " + first[1]);
            return Encoding.UTF8.GetString(buf, end + 4, len - end - 4);
        }
    }
}
