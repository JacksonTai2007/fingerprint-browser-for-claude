"""Tests for the proxy relay (packaging/launcher/Relay.cs, FingerprintProxy.exe). Everything runs on 127.0.0.1: made-up upstream
proxies (HTTP, SOCKS5, HTTP over TLS, with and without a login, and every way they can fail), made-up web sites, and a stand-in
for the browser: a small chrome.exe whose "network service" child makes the connections, like the real one. No real proxy, web
site or browser is used.

The relay is compiled twice: as shipped, and with RELAY_TEST, which additionally trusts the one certificate made by this test.

Requires: pip install cryptography
"""
import base64
import ctypes
import datetime
import hashlib
import json
import mmap
import os
import random
import re
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parents[1]
PS = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
CSC = Path(os.environ['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
QUIET = dict(creationflags=subprocess.CREATE_NO_WINDOW)
USER, PASSWORD = LOGIN = 'customer-甲-cc-us', 'p@ss:wörd/ 1'
WRONG = (USER, 'wrong')
PROBE = 'probe.test:443'

# Stands in for chrome.exe. The main process only stays around; "--type=utility" is the network service: it listens on a port
# (printed on stdout) and passes every connection on to the relay, so the test can speak SOCKS5 as if it were the browser.
FAKE_CHROME = r'''
using System; using System.Net; using System.Net.Sockets; using System.Threading;
static class FakeChrome {
    static string Value(string[] args, string name) { foreach (var a in args) if (a.StartsWith("--" + name + "=")) return a.Substring(name.Length + 3); return null; }
    static void Copy(Socket a, Socket b) {
        var buf = new byte[65536];
        try { int n; while ((n = a.Receive(buf)) > 0) b.Send(buf, n, SocketFlags.None); b.Shutdown(SocketShutdown.Send); } catch { try { a.Close(); } catch { } try { b.Close(); } catch { } }
    }
    static void Main(string[] args) {
        if (Value(args, "type") != null) {
            int relay = int.Parse(Value(args, "relay"));
            var l = new TcpListener(IPAddress.Loopback, 0); l.Start(500);
            Console.WriteLine(((IPEndPoint)l.LocalEndpoint).Port);
            new Thread(() => { while (true) { var c = l.AcceptSocket(); ThreadPool.QueueUserWorkItem(_ => {
                var up = new Socket(AddressFamily.InterNetwork, SocketType.Stream, ProtocolType.Tcp);
                try { up.Connect(IPAddress.Loopback, relay); } catch { c.Close(); return; }
                new Thread(() => Copy(c, up)) { IsBackground = true }.Start(); new Thread(() => Copy(up, c)) { IsBackground = true }.Start(); }); } }) { IsBackground = true }.Start();
        }
        while (Console.In.Read() >= 0) { }
    }
}'''


# ---------- made-up servers ----------
class Server(threading.Thread):
    """A TCP server on 127.0.0.1; each connection runs handle(sock) in a thread."""

    def __init__(self, handle, tls=None):
        super().__init__(daemon=True)
        self.sock = socket.create_server(('127.0.0.1', 0), backlog=500)
        self.port = self.sock.getsockname()[1]
        self.handler, self.tls, self.count = handle, tls, 0
        self.live = set()
        self.start()

    def run(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.count += 1
            threading.Thread(target=self.one, args=(conn, self.count), daemon=True).start()

    def one(self, conn, number):
        self.live.add(conn)
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if self.tls:
                conn = self.tls.wrap_socket(conn, server_side=True)
                self.live.add(conn)
            self.handler(conn, number)
        except (OSError, EOFError, ValueError):
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def stop(self):
        self.sock.close()
        for c in list(self.live):
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()


def take(sock, count):
    data = b''
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise EOFError
        data += part
    return data


def take_head(sock):
    data = b''
    while not data.endswith(b'\r\n\r\n'):
        data += take(sock, 1)
    return data


def splice(a, b):
    def copy(x, y):
        try:
            while data := x.recv(65536):
                y.sendall(data)
            y.shutdown(socket.SHUT_WR)
        except OSError:
            for s in (x, y):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
    t = threading.Thread(target=copy, args=(a, b), daemon=True)
    t.start()
    copy(b, a)
    t.join(60)
    b.close()


class Proxy(Server):
    """An upstream proxy. kind: 'http' or 'socks5'; login: (user, password) or None; sites: {'host:port': local port} it can reach.

    mode (or a list, one per connection, the last one repeating): 'ok', 'silent' (accepts, never answers), 'drop' (closes at once),
    an HTTP status / SOCKS5 reply code for the request, 'garbage', 'drop-login' (SOCKS5: closes instead of refusing the login).
    """

    def __init__(self, kind, sites, login=None, mode='ok', tls=None):
        self.kind, self.sites, self.login, self.mode, self.seen = kind, sites, login, mode, []
        super().__init__(self.serve, tls)

    def serve(self, sock, number):
        mode = self.mode if isinstance(self.mode, (str, int)) else self.mode[min(number, len(self.mode)) - 1]
        if mode == 'silent':
            time.sleep(120)
        if mode == 'drop':
            return
        if mode == 'garbage':
            sock.sendall(b'SSH-2.0-OpenSSH_9.6\r\n')
            time.sleep(1)
            return
        (self.http if self.kind == 'http' else self.socks5)(sock, mode)

    def join_site(self, sock, target):
        site = socket.create_connection(('127.0.0.1', self.sites[target]))
        site.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        splice(sock, site)

    def http(self, sock, mode):
        first = sock.recv(1, socket.MSG_PEEK) if not self.tls else b'C'
        if first != b'C':  # e.g. SOCKS5: a real HTTP server waits for a line, or answers 400
            time.sleep(120)
        head = take_head(sock).decode('ascii')
        target = head.split(' ')[1]
        auth = re.search(r'^Proxy-Authorization: Basic (\S+)\r$', head, re.M)
        given = tuple(base64.b64decode(auth.group(1)).decode('utf-8').split(':', 1)) if auth else None
        self.seen.append((target, given, head))
        status = 407 if self.login and given != self.login else mode if isinstance(mode, int) else 200 if target in self.sites else 502
        reason = {200: 'Connection established', 407: 'Proxy Authentication Required'}.get(status, 'Nope')
        extra = 'Proxy-Authenticate: Basic realm="x"\r\n' if status == 407 else ''
        answer = f'HTTP/1.1 {status} {reason}\r\n{extra}\r\n'.encode()
        if status != 200:
            sock.sendall(answer)
            return
        if target.startswith('greets.'):  # the site speaks first: its greeting arrives in the same packet as the proxy's answer
            site = socket.create_connection(('127.0.0.1', self.sites[target]))
            sock.sendall(answer + site.recv(100))
            splice(sock, site)
            return
        sock.sendall(answer)
        self.join_site(sock, target)

    def socks5(self, sock, mode):
        version, count = take(sock, 2)
        if version != 5:
            return
        methods = take(sock, count)
        want = 2 if self.login else 0
        if want not in methods:
            sock.sendall(b'\x05\xff')
            return
        sock.sendall(bytes([5, want]))
        given = None
        if want == 2:
            _, n = take(sock, 2)
            user = take(sock, n)
            password = take(sock, take(sock, 1)[0])
            given = (user.decode('utf-8'), password.decode('utf-8'))
            if given != self.login:
                self.seen.append((None, given, methods))
                if mode != 'drop-login':
                    sock.sendall(b'\x01\x01')
                return
            sock.sendall(b'\x01\x00')
        _, command, _, kind = take(sock, 4)
        if kind == 3:
            host = take(sock, take(sock, 1)[0]).decode('ascii')
        else:
            host = socket.inet_ntop(socket.AF_INET if kind == 1 else socket.AF_INET6, take(sock, 4 if kind == 1 else 16))
        port, = struct.unpack('>H', take(sock, 2))
        target = f'{host}:{port}'
        self.seen.append((target, given, (command, kind)))
        code = mode if isinstance(mode, int) else 0 if target in self.sites else 4
        # Some servers answer with a domain name as the bound address
        sock.sendall(bytes([5, code, 0]) + (b'\x03\x09proxy.test' [:11] if host.startswith('named.') else b'\x01\0\0\0\0') + b'\0\0')
        if code == 0:
            self.join_site(sock, target)


def echo_site(sock, _):
    while data := sock.recv(65536):
        sock.sendall(data)


def greeting_site(sock, _):
    sock.sendall(b'220 hello\r\n')
    echo_site(sock, _)


def download_site(sock, _):
    """Sends back as many (reproducible) bytes as asked for, then closes; the request ends when the client stops sending."""
    want = b''
    while data := sock.recv(100):
        want += data
    sock.sendall(random.Random(7).randbytes(int(want)))


def web_site(pages):
    def serve(sock, _):
        head = take_head(sock).decode('ascii')
        pages['heads'].append(head)
        host = re.search(r'^Host: (\S+)\r$', head, re.M).group(1)
        status, body = pages[host](len(pages['heads'])) if callable(pages[host]) else pages[host]
        sock.sendall(f'HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n\r\n'.encode() + body.encode('utf-8'))
    return serve


# ---------- the relay ----------
class Relay:
    """Runs FingerprintProxy.exe the way the launcher does: settings and answer go through a named shared memory and an event."""

    def __init__(self, exe, mode, settings, data=None, env=None):
        self.name = 'FingerprintProxy.Test.' + uuid.uuid4().hex
        self.map = mmap.mmap(-1, 65536, tagname=self.name)
        self.kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        self.kernel.CreateEventW.restype = ctypes.c_void_p
        self.event = self.kernel.CreateEventW(None, True, False, self.name + '.done')
        text = ''.join(f'{k}={base64.b64encode(v.encode("utf-8")).decode()}\n' for k, v in settings).encode('ascii')
        self.map[:4 + len(text)] = struct.pack('<i', len(text)) + text
        self.size = len(text)
        args = [str(exe), mode, self.name] + ([str(data)] if data else [])
        self.command = subprocess.list2cmdline(args)
        self.process = subprocess.Popen(args, env=os.environ | (env or {}), **QUIET)

    def reply(self, timeout=70):
        self.kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        assert self.kernel.WaitForSingleObject(self.event, int(timeout * 1000)) == 0, ('no answer', self.process.poll())
        size, = struct.unpack('<i', self.map[:4])
        text = self.map[4:4 + size].decode('ascii')
        return {line.split('=', 1)[0]: base64.b64decode(line.split('=', 1)[1]).decode('utf-8') for line in text.splitlines()}

    def close(self):
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(10)
        self.map.close()
        self.kernel.CloseHandle(ctypes.c_void_p(self.event))


class Browser:
    """The stand-in browser: a main process with the launcher's switches and a network service child."""

    def __init__(self, exe, data, port, main=True):
        self.processes = []
        if main:
            self.main = self.spawn([str(exe), f'--user-data-dir={data}', '--no-first-run', f'--proxy-server=socks5://127.0.0.1:{port}', 'about:blank'])
        self.service = self.spawn([str(exe), '--type=utility', '--utility-sub-type=network.mojom.NetworkService', f'--user-data-dir={data}', f'--relay={port}'])
        self.port = int(self.service.stdout.readline())

    def spawn(self, args):
        p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, **QUIET)
        self.processes.append(p)
        return p

    def open(self, host, port, kind=3, command=1, timeout=60):
        """Asks the relay for host:port over SOCKS5; returns (socket, reply code), or (None, None) when it just hangs up."""
        s = socket.create_connection(('127.0.0.1', self.port), timeout=timeout)
        try:
            s.sendall(b'\x05\x01\x00')
            if take(s, 2) != b'\x05\x00':
                return None, None
            address = bytes([len(host)]) + host.encode('ascii') if kind == 3 else socket.inet_pton(socket.AF_INET if kind == 1 else socket.AF_INET6, host)
            s.sendall(bytes([5, command, 0, kind]) + address + struct.pack('>H', port))
            answer = take(s, 10)
        except (EOFError, ConnectionError):
            s.close()
            return None, None
        assert answer[0] == 5 and answer[3] == 1, answer
        return s, answer[1]

    def close(self):
        for p in self.processes:
            p.stdin.close()
            p.wait(10)
            p.stdout.close()


def make_certificate(folder):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'relay test')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=2)).sign(key, hashes.SHA256()))
    pem = folder / 'cert.pem'
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
                    + cert.public_bytes(serialization.Encoding.PEM))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    return context, hashlib.sha1(cert.public_bytes(serialization.Encoding.DER)).hexdigest().upper()


def build(folder, what):
    """'ship' and 'test' are the relay (see above), 'chrome' the stand-in browser."""
    if what == 'chrome':
        source, exe = folder / 'FakeChrome.cs', folder / 'chrome.exe'
        source.write_text(FAKE_CHROME, encoding='utf-8')
        command = [str(CSC), '/nologo', '/platform:x64', f'/out:{exe}', str(source)]
    else:
        exe = folder / what / 'FingerprintProxy.exe'
        command = [str(PS), '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ROOT / 'packaging/build-launcher.ps1'), '-OutDir', str(exe.parent),
                   '-Only', 'FingerprintProxy', *(['-Define', 'RELAY_TEST'] if what == 'test' else [])]
    r = subprocess.run(command, capture_output=True, timeout=120, **QUIET)
    assert r.returncode == 0 and exe.is_file(), (r.stdout + r.stderr).decode('oem', 'replace')
    return exe


def dead_port():
    """A port nothing listens on."""
    with socket.create_server(('127.0.0.1', 0)) as s:
        return s.getsockname()[1]


def settings(server, login=None, via=None, urls=(), probe=PROBE):
    pairs = [('server', server), ('probe', probe)]
    if login:
        pairs += [('user', login[0]), ('password', login[1])]
    if via:
        pairs.append(('via', via))
    return pairs + [('url', u) for u in urls]


class Section:
    """What one group of tests uses: its own environment directory and web sites, and everything it started, closed at the end."""

    def __init__(self, shared, name):
        self.__dict__.update(shared)
        self.echo, greets, download = Server(echo_site), Server(greeting_site), Server(download_site)
        self.sites = {name: self.echo.port for name in (PROBE, 'echo.test:443', 'echo.test:80', 'named.test:443', '203.0.113.9:443',
                                                        '2001:db8::9:443', '[2001:db8::9]:443')}
        self.sites |= {'greets.test:25': greets.port, 'big.test:443': download.port}
        self.data = self.base / 'profiles' / f'环境 {name}' / 'data'
        self.started = []

    def serve(self, server, build='test', data=None, **kw):
        r = Relay(self.exes[build], 'serve', settings(server, **kw), data=data or self.data, env=self.env)
        self.started.append(r)
        return r

    def browse(self, relay, data=None, **kw):
        b = Browser(self.exes['chrome'], data or self.data, relay if isinstance(relay, int) else int(relay.reply()['port']), **kw)
        self.started.append(b)
        return b

    def close(self):
        for x in self.started:
            try:
                x.close()
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass


def traffic(t, kind, scheme, wrap):
    up = Proxy(kind, t.sites, login=LOGIN, tls=t.tls if wrap else None)
    relay = t.serve(f'{scheme}://127.0.0.1:{up.port}', login=LOGIN)
    answer = relay.reply()
    assert answer['ok'] == '1' and answer['warn'] == answer['via'] == '', answer
    assert [s[:2] for s in up.seen] == [(PROBE, LOGIN)], up.seen  # one login before the browser starts
    b = t.browse(relay)
    s, code = b.open('echo.test', 443)
    assert code == 0
    s.sendall(b'hello')
    assert take(s, 5) == b'hello'
    # The proxy resolves the name; addresses are sent as addresses. No header tells the proxy what program this is
    assert up.seen[-1][:2] == ('echo.test:443', LOGIN), up.seen[-1]
    if kind == 'http':
        assert re.fullmatch(r'CONNECT echo\.test:443 HTTP/1\.1\r\nHost: echo\.test:443\r\nProxy-Authorization: Basic \S+\r\nProxy-Connection: Keep-Alive\r\n\r\n',
                            up.seen[-1][2]), up.seen[-1]
    else:
        assert up.seen[-1][2] == (1, 3), up.seen[-1]
    for host, how in (('203.0.113.9', 1), ('2001:db8::9', 4), ('203.0.113.9', 3), ('2001:db8::9', 3)):
        ip, code = b.open(host, 443, kind=how)
        assert code == 0 and up.seen[-1][0] in (f'{host}:443', f'[{host}]:443'), (host, how, up.seen[-1])
        assert kind == 'http' or up.seen[-1][2] == (1, 1 if '.' in host else 4), up.seen[-1]
        ip.close()
    # A site that speaks first, also when its greeting comes with the proxy's answer
    g, code = b.open('greets.test', 25)
    assert code == 0 and take(g, 11) == b'220 hello\r\n'
    g.close()
    # The client may finish sending first (half close); a big answer still arrives in full
    if not wrap:
        d, code = b.open('big.test', 443)
        d.sendall(b'20000000')
        d.shutdown(socket.SHUT_WR)
        got = hashlib.sha256()
        size = 0
        while part := d.recv(1 << 20):
            got.update(part)
            size += len(part)
        assert size == 20000000 and got.digest() == hashlib.sha256(random.Random(7).randbytes(size)).digest(), size
    # Many connections at once, each with its own data
    def talk(i):
        c, code = b.open('echo.test', 443)
        payload = random.Random(i).randbytes(50000)
        c.sendall(payload)
        back = take(c, len(payload))
        c.close()
        return code == 0 and back == payload
    with ThreadPoolExecutor(60) as pool:
        assert all(pool.map(talk, range(180)))
    # The first connection is still open after all that
    s.sendall(b'still here')
    assert take(s, 10) == b'still here'
    s.close()
    # Refused or unreachable sites: the browser gets a SOCKS5 error, not a dead connection; other commands are refused
    n, code = b.open('missing.test', 443)
    assert code == 4, code
    n, code = b.open('echo.test', 443, command=3)
    assert code == 7, code
    if kind == 'socks5':
        n, code = b.open('named.test', 443)
        n.sendall(b'x')
        assert code == 0 and take(n, 1) == b'x'
    # ---------- fails closed ----------
    direct = t.echo.count
    up.stop()
    for _ in range(3):
        n, code = b.open('echo.test', 443)
        assert code == 1, code
    assert t.echo.count == direct
    b.close()
    return (f'{scheme.upper()} proxy with a login: names are resolved by the proxy, sites that speak first, half-closed and big transfers and 180 connections at '
            'once arrive intact; when the proxy is gone, connections fail and nothing goes out another way')


def own_browser(t):
    up = Proxy('http', t.sites)
    relay = t.serve(f'http://127.0.0.1:{up.port}')
    port = int(relay.reply()['port'])
    assert up.seen[0][1] is None and 'Proxy-Authorization' not in up.seen[0][2]  # no login given
    before = len(up.seen)
    other = t.browse(port, data=t.data.parent.parent / (t.data.parent.name + ' 二') / 'data', main=False)
    assert other.open('echo.test', 443) == (None, None)
    with socket.create_connection(('127.0.0.1', port), timeout=10) as mine:  # this Python process
        mine.sendall(b'\x05\x01\x00')
        try:
            assert mine.recv(10) == b''
        except ConnectionError:
            pass
    assert len(up.seen) == before
    b = t.browse(relay)
    assert b.open('echo.test', 443)[1] == 0
    with socket.socket() as probe:  # only on the loopback address
        own = [a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET) if not a[4][0].startswith('127.')]
        for address in own[:1]:
            probe.settimeout(2)
            assert probe.connect_ex((address, port)) != 0, address
    # Not SOCKS5 (a web page trying local ports), too many methods, names that would break the request
    for junk in (b'GET / HTTP/1.1\r\nHost: x\r\n\r\n', b'\x05\x01\x02', b'\x04\x01\x00\x50\x7f\0\0\1\0'):
        with socket.create_connection(('127.0.0.1', b.port), timeout=15) as s:
            s.sendall(junk)
            try:
                assert s.recv(10) in (b'', b'\x05\xff')
            except ConnectionError:
                pass
    assert b.open('evil.test:1 HTTP/1.1\r\nX: ', 443) == (None, None) and len(up.seen) == before + 1, up.seen[-1]

    # ---------- follows the browser ----------
    started = time.monotonic()
    b.close()
    again = t.browse(relay)  # restarted by itself (chrome://restart): same port
    assert again.open('echo.test', 443)[1] == 0
    time.sleep(11)
    assert relay.process.poll() is None and again.open('echo.test', 443)[1] == 0
    again.close()
    other.close()
    started = time.monotonic()
    assert relay.process.wait(30) == 0 and 8 < time.monotonic() - started < 20
    return ('only processes with this environment\'s --user-data-dir get through, only on 127.0.0.1; the relay stays while the browser restarts itself '
          'and exits about 10 seconds after the browser is gone')


class Listener(Server):
    """Writes down everything it is sent, and never is a proxy. mode: 'reset' (closes after the first bytes), 'junk' (answers something), 'silent'."""

    def __init__(self, mode):
        self.mode, self.heard = mode, []
        super().__init__(self.listen)

    def listen(self, sock, number):
        self.heard.append(b'')
        at = len(self.heard) - 1
        while data := sock.recv(65536):
            self.heard[at] += data
            if self.mode == 'reset':
                return
            if self.mode == 'junk':
                sock.sendall(b'not what you expect\r\n\r\n')


def secrets(t):
    up = Proxy('http', t.sites, login=LOGIN)
    relay = t.serve(f'http://127.0.0.1:{up.port}', login=LOGIN)
    relay.reply()
    assert PASSWORD not in relay.command and USER not in relay.command
    rest = relay.map[:relay.size + 4]
    assert base64.b64encode(PASSWORD.encode()) not in rest and base64.b64encode(USER.encode()) not in rest
    relay.close()
    # An HTTPS proxy that cannot be reached over TLS: which kind it is instead is found out without the login, which would go out readable
    hidden = [PASSWORD.encode(), USER.encode(), base64.b64encode(f'{USER}:{PASSWORD}'.encode())]

    def trial(mode, through):
        trap = Listener(mode)
        front = Proxy('http', {f'upstream.test:{trap.port}': trap.port}) if through else None
        r = Relay(t.exes['ship'], 'check', settings(f'https://upstream.test:{trap.port}' if through else f'https://127.0.0.1:{trap.port}', login=LOGIN,
                                                    via=f'http://127.0.0.1:{front.port}' if through else None), env=t.env)
        try:
            answer = r.reply()
        finally:
            r.close()
            trap.stop()
        heard = trap.heard + [s[2].encode() for s in (front.seen if front else [])]
        assert 'error' in answer and answer['error'] != 'TYPE', (mode, answer)
        assert not [h for h in heard if any(x in h for x in hidden)], (mode, through, heard)
        assert any(h.startswith(b'CONNECT ') for h in trap.heard) and any(h.startswith(b'\x05') for h in trap.heard), 'the other kinds were not tried'
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda case: trial(*case), [(mode, through) for mode in ('reset', 'junk', 'silent') for through in (False, True)]))
    return 'the login is on no command line and gone from the shared memory once it was read; it never goes out over a kind of connection that was not chosen'


def addresses(t):
    """A name with an address that does not answer (here ::1, nothing listens there): only the first connection pays for it."""
    up = Proxy('http', t.sites, login=LOGIN)
    relay = t.serve(f'http://localhost:{up.port}', login=LOGIN)
    assert relay.reply()['ok'] == '1'
    b = t.browse(relay)
    b.open('echo.test', 443)
    started = time.monotonic()
    for _ in range(5):
        s, code = b.open('echo.test', 443)
        assert code == 0
        s.close()
    took = time.monotonic() - started
    assert took < 1.5, f'5 connections took {took:.1f} s'
    b.close()
    return 'the address of the proxy that worked last is tried first'


class TlsOnly(Proxy):
    """An HTTPS proxy that answers plain HTTP with 400, as Go and nginx do."""

    def __init__(self, t):
        self.context = t.tls
        super().__init__('http', t.sites, login=LOGIN)

    def serve(self, sock, number):
        if sock.recv(1, socket.MSG_PEEK) != b'\x16':
            take_head(sock)
            sock.sendall(b'HTTP/1.0 400 Bad Request\r\n\r\nClient sent an HTTP request to an HTTPS server.\n')
            return
        self.http(self.context.wrap_socket(sock, server_side=True), 'ok')

    def http(self, sock, mode):
        head = take_head(sock).decode('ascii')
        self.seen.append(head)
        sock.sendall(b'HTTP/1.1 407 Proxy Authentication Required\r\n\r\n')


def failures(t):
    dead = dead_port()
    http = lambda **kw: Proxy('http', t.sites, **kw)
    socks = lambda **kw: Proxy('socks5', t.sites, **kw)
    cases = [
        # label, server, login, expected code, expected detail
        ('dns', f'http://{"x" * 64}.test:8000', None, 'DNS', ''),  # no resolver takes such a name (a TUN with fake addresses answers for any other)
        ('refused', f'http://127.0.0.1:{dead}', None, 'CONNECT', None),
        ('http 407', f'http://127.0.0.1:{http(login=LOGIN).port}', WRONG, 'AUTH', 'HTTP 407'),
        ('http 407 without a login', f'http://127.0.0.1:{http(login=LOGIN).port}', None, 'AUTH_REQUIRED', 'HTTP 407'),
        ('http 402', f'http://127.0.0.1:{http(mode=402).port}', LOGIN, 'PAYMENT', 'HTTP 402'),
        ('http 401', f'http://127.0.0.1:{http(mode=401).port}', LOGIN, 'AUTH', 'HTTP 401'),
        # not a proxy, or a login it cannot read: none of these is "logged in"
        *((f'http {status}', f'http://127.0.0.1:{http(mode=status).port}', LOGIN, 'PROTOCOL', f'HTTP {status}') for status in (302, 400, 404, 405, 501)),
        ('http drops', f'http://127.0.0.1:{http(mode="drop").port}', LOGIN, 'CLOSED', None),
        ('http garbage', f'http://127.0.0.1:{http(mode="garbage").port}', LOGIN, 'PROTOCOL', ''),
        ('http silent', f'http://127.0.0.1:{http(mode="silent").port}', LOGIN, 'SILENT', ''),
        ('socks wrong password', f'socks5://127.0.0.1:{socks(login=LOGIN).port}', WRONG, 'AUTH', ''),
        ('socks drops instead of refusing', f'socks5://127.0.0.1:{socks(login=LOGIN, mode="drop-login").port}', WRONG, 'AUTH', ''),
        ('socks wants a login', f'socks5://127.0.0.1:{socks(login=LOGIN).port}', None, 'AUTH_REQUIRED', ''),
        ('socks without logins', f'socks5://127.0.0.1:{socks().port}', LOGIN, 'NO_LOGIN', ''),
        ('socks drops', f'socks5://127.0.0.1:{socks(mode="drop").port}', LOGIN, 'CLOSED', None),
        # The wrong kind of proxy was picked: says which one it is
        ('socks5 picked, is http', f'socks5://127.0.0.1:{http(login=LOGIN).port}', LOGIN, 'TYPE', 'http'),
        ('http picked, is socks5', f'http://127.0.0.1:{socks(login=LOGIN).port}', LOGIN, 'TYPE', 'socks5'),
        ('http picked, is socks5 with another password', f'http://127.0.0.1:{socks(login=LOGIN).port}', WRONG, 'TYPE', 'socks5'),
        ('https picked, is http', f'https://127.0.0.1:{http(login=LOGIN).port}', LOGIN, 'TYPE', 'http'),
        ('http picked, is https', f'http://127.0.0.1:{http(login=LOGIN, tls=t.tls).port}', LOGIN, 'TYPE', 'https'),
        ('http picked, is https and says 400', f'http://127.0.0.1:{TlsOnly(t).port}', LOGIN, 'TYPE', 'https'),
    ]

    def refused(case):
        label, server, who, code, detail = case
        started = time.monotonic()
        r = Relay(t.exes['test'], 'serve', settings(server, login=who), data=t.data, env=t.env)
        try:
            a = r.reply()
            assert a.get('error') == code and (detail is None or a['detail'] == detail) and 'port' not in a, (label, a)
            assert r.process.wait(10) == 1, label
            return label, round(time.monotonic() - started, 1)
        finally:
            r.close()
    with ThreadPoolExecutor(len(cases)) as pool:
        times = dict(pool.map(refused, cases))
    assert max(times.values()) < 45, times
    # A certificate Windows does not trust is refused by the shipped program
    up = http(login=LOGIN, tls=t.tls)
    r = t.serve(f'https://127.0.0.1:{up.port}', login=LOGIN, build='ship')
    assert r.reply()['error'] == 'TLS' and not up.seen, (r.reply(), up.seen)
    # Logged in, but the proxy would not or could not reach the test site: the environment may open, with a warning
    for server, code, detail in ((f'http://127.0.0.1:{http(login=LOGIN, mode=503).port}', 'TARGET', 'HTTP 503'),
                                 (f'http://127.0.0.1:{http(login=LOGIN, mode=403).port}', 'DENIED', 'HTTP 403'),
                                 (f'socks5://127.0.0.1:{socks(login=LOGIN, mode=2).port}', 'DENIED', 'SOCKS5 2'),
                                 (f'socks5://127.0.0.1:{socks(login=LOGIN, mode=5).port}', 'TARGET', 'SOCKS5 5')):
        r = t.serve(server, login=LOGIN)
        a = r.reply()
        assert a['ok'] == '1' and int(a['port']) and (a['warn'], a['detail']) == (code, detail), a
    return (f'{len(cases) + 5} ways a proxy can fail are told apart (wrong login, login missing, unpaid, unreachable, silent, untrusted certificate, '
          'wrong type with the right one named), and none of them opens a port')


def routes(t):
    dead = dead_port()
    up = Proxy('http', t.sites, login=LOGIN)
    front = Proxy('http', {'upstream.test:8000': up.port})
    relay = t.serve('http://upstream.test:8000', login=LOGIN, via=f'http://127.0.0.1:{front.port}')
    a = relay.reply()
    assert a['ok'] == a['via'] == '1', a
    assert front.seen[0][:2] == ('upstream.test:8000', None) and up.seen[0][:2] == (PROBE, LOGIN), (front.seen, up.seen)
    b = t.browse(relay)
    s, code = b.open('echo.test', 443)
    s.sendall(b'chain')
    assert code == 0 and take(s, 5) == b'chain' and front.seen[-1][0] == 'upstream.test:8000' and up.seen[-1][0] == 'echo.test:443'
    front.stop()  # the way in is fixed while the environment is open: no silent change to another one
    assert b.open('echo.test', 443)[1] == 1
    b.close()
    socks_up = Proxy('socks5', t.sites, login=LOGIN)
    tls_up = Proxy('http', t.sites, login=LOGIN, tls=t.tls)
    front = Proxy('http', {'s.test:1': socks_up.port, 't.test:2': tls_up.port})
    for server in ('socks5://s.test:1', 'https://t.test:2'):
        assert t.serve(server, login=LOGIN, via=f'http://127.0.0.1:{front.port}').reply()['via'] == '1', server
    # The system proxy cannot reach it, is not running, or the proxy only lets this computer's own address in: straight to it
    for label, via, mode in (('502', Proxy('http', {}).port, 'ok'), ('dead', dead, 'ok'), ('allow-list', None, [407, 'ok'])):
        up = Proxy('http', t.sites, login=LOGIN, mode=mode)
        via = via or Proxy('http', {f'127.0.0.1:{up.port}': up.port}).port
        a = t.serve(f'http://127.0.0.1:{up.port}', login=LOGIN, via=f'http://127.0.0.1:{via}').reply()
        assert a.get('ok') == '1' and a['via'] == '', (label, a)
    # Neither way works: the more telling reason
    up = Proxy('http', t.sites, login=LOGIN)
    front = Proxy('http', {'auth.test:8000': up.port})
    a = t.serve('http://auth.test:8000', login=WRONG, via=f'http://127.0.0.1:{front.port}').reply()
    assert a['error'] == 'AUTH', a
    a = t.serve(f'http://127.0.0.1:{dead}', via=f'http://127.0.0.1:{dead}').reply()
    assert a['error'] == 'CONNECT', a
    return 'goes through the system proxy when that works and straight to the proxy otherwise; the way is chosen once, before the browser starts'


def exits(t):
    pages = {'heads': [], 'geo.test': (200, '{"ip": "198.51.100.7", "city": "São Paulo"}'), 'trace.test': (200, 'ip=198.51.100.7\nloc=BR\n'),
             'busy.test': (429, 'slow down')}
    web = Server(web_site(pages), tls=t.tls)
    reach = {f'{h}:443': web.port for h in ('geo.test', 'trace.test', 'busy.test')}
    urls = ['https://geo.test/json', 'https://trace.test/cdn-cgi/trace']

    def check(server, build='test', urls=urls, probe='trace.test:443', **kw):
        r = Relay(t.exes[build], 'check', settings(server, urls=urls, probe=probe, **kw), env=t.env)
        try:
            a = r.reply()
            assert r.process.wait(10) == (1 if 'error' in a else 0)
            return a
        finally:
            r.close()
    up = Proxy('http', reach, login=LOGIN)
    a = check(f'http://127.0.0.1:{up.port}', login=LOGIN)
    assert json.loads(a['body0'])['city'] == 'São Paulo' and a['body1'] == 'ip=198.51.100.7\nloc=BR\n' and int(a['ms']) >= 0 and a['via'] == '', a
    assert sorted(s[0] for s in up.seen) == ['geo.test:443', 'trace.test:443'], up.seen  # two connections: a proxy that rotates shows two addresses
    assert all(re.fullmatch(r'GET /\S+ HTTP/1\.0\r\nHost: \S+\r\nUser-Agent: Mozilla/5\.0\r\nAccept: \*/\*\r\nConnection: close\r\n\r\n', h) for h in pages['heads'])
    a = check(f'socks5://127.0.0.1:{Proxy("socks5", reach, login=LOGIN).port}', login=LOGIN, urls=['https://busy.test/json', urls[1]])
    assert 'body0' not in a and a['body1'].startswith('ip='), a
    a = check(f'http://127.0.0.1:{Proxy("http", reach).port}', urls=['https://busy.test/json'], probe=PROBE)
    assert a['error'] == 'TARGET' and a['detail'] == 'HTTP 502', a
    assert check(f'http://127.0.0.1:{up.port}', login=WRONG)['error'] == 'AUTH'
    # The shipped program does not trust this site's certificate: a proxy that breaks into HTTPS is named as such
    assert check(f'http://127.0.0.1:{Proxy("http", reach).port}', build='ship')['error'] == 'MITM'
    return 'the check fetches both pages over separate connections, survives one of them failing, and reports a proxy that intercepts HTTPS'


def misuse(t):
    for args in ([], ['serve'], ['serve', 'x'], ['other', 'x', 'y'], ['check', 'FingerprintProxy.Nope']):
        assert subprocess.run([str(t.exes['ship']), *args], timeout=20, **QUIET).returncode == 2, args
    return 'started without a channel, it only exits'


def main():
    with tempfile.TemporaryDirectory(prefix='fp-relay 测试-', ignore_cleanup_errors=True) as directory:
        base = Path(directory).resolve()
        with ThreadPoolExecutor(3) as pool:
            jobs = [pool.submit(build, base, what) for what in ('test', 'ship', 'chrome')]
            exes = {what: job.result() for what, job in zip(('test', 'ship', 'chrome'), jobs)}
        tls, thumb = make_certificate(base)
        shared = dict(base=base, exes=exes, tls=tls, env={'FP_RELAY_TEST_CERT': thumb})
        # The groups do not depend on each other: all at once
        groups = [('http', traffic, ('http', 'http', False)), ('socks5', traffic, ('socks5', 'socks5', False)), ('https', traffic, ('http', 'https', True)),
                  ('own', own_browser, ()), ('failures', failures, ()), ('routes', routes, ()), ('exits', exits, ()), ('misuse', misuse, ()),
                  ('secrets', secrets, ()), ('addresses', addresses, ())]

        def run(group):
            name, fn, args = group
            section = Section(shared, name)
            try:
                return fn(section, *args)
            finally:
                section.close()
        with ThreadPoolExecutor(len(groups)) as pool:
            results = [(g[0], pool.submit(run, g)) for g in groups]
            failed = 0
            for name, job in results:
                error = job.exception()
                print(f'PASS: {job.result()}' if error is None else f'FAIL ({name}): ' + ''.join(traceback.format_exception(error)))
                failed += error is not None
        assert not failed, f'{failed} of {len(groups)} groups failed'
    print('All relay checks passed. No real proxy, web site or browser was used.')


if __name__ == '__main__':
    main()
