"""An environment with its own proxy, end to end with the real kernel: the interface's service opens it (real windows, on a desktop of
their own that is never shown), the relay is the shipped FingerprintProxy.exe, the upstream proxies and the web sites are made up and run on 127.0.0.1. Checks that every page comes
through the proxy with its login, that names are resolved there, and that nothing goes out directly when the relay or the proxy
dies while the browser is open. Temporary profiles only; the kernel directory is used read-only through a junction.

The browser gets one extra rule that a real one does not have: it would find leak.test on this computer if it ever looked it up
itself. A server listens there and must never be asked.

Requires: pip install websocket-client cryptography

  python tests/test_proxy_kernel.py --kernel <directory of chromium-privacy-150>
"""
import _winapi
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cdp import CDP  # noqa: E402
from test_relay import LOGIN, Proxy, Server, build, take_head  # noqa: E402
from test_ui_proxy import PROBE, relays  # noqa: E402
from test_ui_server import FILES, SOURCE, Service, env_for, synthetic_net  # noqa: E402

USER, PASSWORD = LOGIN
BASE = dict(platform='windows', brand='Chrome', timezone='America/New_York', lang='en-US')
# The real programs are started; the browser with a port for this test to drive it
WRAPPER = r'''
$ErrorActionPreference = 'Stop'
function Get-NetworkProxySummary { return (Get-Content -LiteralPath $env:TEST_NET -Raw -Encoding UTF8 | ConvertFrom-Json) }
function Start-Process {
    param([string]$FilePath, [string[]]$ArgumentList, [string]$WorkingDirectory, [switch]$PassThru)
    if ([IO.Path]::GetFileName($FilePath) -eq 'chrome.exe') {
        [IO.File]::AppendAllText($env:TEST_LAUNCHES, (@{ Arguments = $ArgumentList } | ConvertTo-Json -Compress) + "`n", (New-Object Text.UTF8Encoding $false))
        $PSBoundParameters['ArgumentList'] = @('--remote-debugging-port=0', '--host-resolver-rules="MAP leak.test 127.0.0.1"', '--disable-component-update',
                                               '--disable-background-networking') + $ArgumentList
    }
    return Microsoft.PowerShell.Management\Start-Process @PSBoundParameters
}
& (Join-Path $env:TEST_ROOT 'fp.ps1') -Ui -NoBrowser
'''


def site(label):
    def serve(sock, _):
        while True:
            head = take_head(sock).decode('ascii', 'replace')
            host = re.search(r'^Host: (\S+)\r$', head, re.M | re.I).group(1)
            body = f'<!doctype html><title>{label} {host} {head.split(" ")[1]}</title>'.encode()
            sock.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nAccess-Control-Allow-Origin: *\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
    return serve


class Page:
    """The page of an environment's headless browser, over DevTools."""

    def __init__(self, data, after=0.0):
        deadline = time.monotonic() + 40
        self.cdp = None
        while time.monotonic() < deadline and self.cdp is None:
            try:
                active = data / 'DevToolsActivePort'
                if active.stat().st_mtime < after:
                    raise OSError
                port = int(active.read_text().splitlines()[0])
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f'http://127.0.0.1:{port}/json/list', timeout=5) as r:
                    tab = next(t for t in json.load(r) if t['type'] == 'page')
                self.cdp = CDP(tab['webSocketDebuggerUrl'])
            except (OSError, ValueError, IndexError, StopIteration):
                time.sleep(.2)
        assert self.cdp, 'the browser did not open'

    def title(self, want, timeout=20):
        deadline = time.monotonic() + timeout
        got = None
        while time.monotonic() < deadline:
            try:
                got = self.cdp.evaluate('document.title')
            except RuntimeError:
                pass
            if got == want:
                return got
            time.sleep(.1)
        raise AssertionError(('page', got, want))

    def go(self, url):
        """Opens url; returns Chromium's error, '' when the page loaded."""
        return self.cdp.call('Page.navigate', {'url': url}).get('errorText', '')

    def close(self):
        try:
            self.cdp.call('Browser.close')
        except Exception:  # the browser may be gone before it answers
            pass


def run(kind, scheme, kernel, program):
    with tempfile.TemporaryDirectory(prefix=f'fp-proxy-kernel 测试 {scheme}-', ignore_cleanup_errors=True) as directory:
        root = Path(directory).resolve()
        for item in ('fp.ps1', 'fp-ui.ps1', 'fp-engine.ps1'):
            (root / item).write_bytes((SOURCE / item).read_bytes())
        for folder in ('ui', 'data', 'check'):
            _winapi.CreateJunction(str(SOURCE / folder), str(root / folder))
        _winapi.CreateJunction(str(kernel), str(root / 'chromium-privacy-150'))
        (root / 'FingerprintProxy.exe').write_bytes(program.read_bytes())
        (root / 'wrapper.ps1').write_text(WRAPPER, encoding='utf-8-sig')
        (root / FILES['TEST_NET']).write_text(json.dumps(synthetic_net()), encoding='utf-8')
        web, leak = Server(site('proxied')), Server(site('DIRECT'))
        sites = {PROBE: web.port, 'site.test:80': web.port, f'leak.test:{leak.port}': web.port, 'other.test:8080': web.port}
        up = Proxy(kind, sites, login=LOGIN)
        svc = Service(root, env_for(root), [sys.executable, str(Path(__file__).with_name('hidden_desktop.py')), f'fp-proxy-kernel-{scheme}-{os.getpid()}'])
        page = None
        try:
            data = root / 'profiles' / '环境 一' / 'data'
            svc.ok('createProfile', dict(BASE, name='环境 一', seed='4242', remoteProxy=f'{scheme}://127.0.0.1:{up.port}', remoteProxyUser=USER, remoteProxyPassword=PASSWORD))
            started = time.monotonic()
            result = svc.ok('launchProfile', '环境 一', {'url': 'http://site.test/start'})
            opened = time.monotonic() - started
            assert result['warnings'] == [], result
            page = Page(data)
            page.title('proxied site.test /start')
            assert ('site.test:80', LOGIN) in [s[:2] for s in up.seen], up.seen  # by name: the proxy resolved it
            assert svc.ok('listRunning') == ['环境 一']
            # Everything a page does: other sites and ports, fetch, WebSocket
            assert page.go(f'http://leak.test:{leak.port}/a') == ''
            page.title(f'proxied leak.test:{leak.port} /a')
            got = page.cdp.evaluate("fetch('http://other.test:8080/api').then(r => r.text())")
            assert 'proxied other.test:8080 /api' in got, got
            page.cdp.evaluate(f"new Promise(r => {{ const w = new WebSocket('ws://leak.test:{leak.port}/socket'); w.onerror = w.onclose = () => r(1); }})")
            assert sum(s[0] == f'leak.test:{leak.port}' for s in up.seen) >= 1 and leak.count == 0, (up.seen, leak.count)
            # The proxy goes away while the browser is open: pages fail, nothing goes out directly; when it is back, so are the pages
            before = web.count
            port = up.port
            up.stop()
            for url in (f'http://leak.test:{leak.port}/b', 'http://site.test/b'):
                error = page.go(url)
                assert error == 'net::ERR_SOCKS_CONNECTION_FAILED', (url, error)
            assert page.cdp.evaluate(f"fetch('http://leak.test:{leak.port}/c').then(() => 'ok', () => 'failed')") == 'failed'
            assert web.count == before and leak.count == 0
            up2 = Proxy.__new__(Proxy)
            up2.kind, up2.sites, up2.login, up2.mode, up2.seen = kind, sites, LOGIN, 'ok', []
            import socket
            import threading
            threading.Thread.__init__(up2, daemon=True)
            up2.sock = socket.create_server(('127.0.0.1', port), backlog=100)
            up2.port, up2.handler, up2.tls, up2.count, up2.live = port, up2.serve, None, 0, set()
            up2.start()
            assert page.go('http://site.test/back') == ''
            page.title('proxied site.test /back')
            # The relay dies: the same
            mine = relays(root)
            assert len(mine) == 1 and PASSWORD not in mine[0] and USER not in mine[0], mine
            r = subprocess.run(['powershell.exe', '-NoProfile', '-Command', "Get-Process FingerprintProxy | Where-Object { $_.Path -eq $env:FP_RELAY } | Stop-Process -Force"],
                               env=os.environ | {'FP_RELAY': str(root / 'FingerprintProxy.exe')}, capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
            assert r.returncode == 0 and not relays(root), r.stderr
            before, seen = web.count, len(up2.seen)
            for url in (f'http://leak.test:{leak.port}/d', 'http://site.test/d'):
                error = page.go(url)
                assert error == 'net::ERR_PROXY_CONNECTION_FAILED', (url, error)
            assert page.cdp.evaluate(f"fetch('http://leak.test:{leak.port}/e').then(() => 'ok', () => 'failed')") == 'failed'
            assert (web.count, len(up2.seen), leak.count) == (before, seen, 0)
            # Closed and opened again: works
            assert svc.ok('closeProfiles', ['环境 一']) == {'closed': ['环境 一'], 'stillRunning': [], 'notRunning': []}
            when = time.time()
            svc.ok('launchProfile', '环境 一')
            page = Page(data, when - 1)
            assert page.go('http://site.test/again') == ''
            page.title('proxied site.test /again')
            # The browser restarts itself (what "Relaunch" does after changing its language): same relay, pages still work
            assert page.go('chrome://settings/') == ''
            time.sleep(1)
            when = time.time()
            page.cdp.send('Runtime.evaluate', {'expression': "chrome.send('relaunch')"})
            page = Page(data, when)
            assert page.go('http://site.test/restarted') == ''
            page.title('proxied site.test /restarted')
            assert len(relays(root)) == 1 and svc.ok('listRunning') == ['环境 一']
            assert svc.ok('closeProfiles', ['环境 一'])['closed'] == ['环境 一']
            page = None
            deadline = time.monotonic() + 30
            while relays(root) and time.monotonic() < deadline:
                time.sleep(.5)
            assert not relays(root), 'the relay outlived its browser'
            assert leak.count == 0
        finally:
            svc.stop()  # and with it everything it started (hidden_desktop.py)
            time.sleep(1)
            for folder in ('ui', 'data', 'check', 'chromium-privacy-150'):
                if (root / folder).is_junction():
                    os.rmdir(root / folder)  # the junction only, never what it points to
        return f'{scheme.upper()}: opened in {opened:.1f} s; pages, other ports, fetch and WebSocket all came through the proxy, also after the browser restarted itself'


def control(kernel):
    """Without a proxy the same rule does lead to the server on this computer: the test would see a direct connection."""
    leak = Server(site('DIRECT'))
    with tempfile.TemporaryDirectory(prefix='fp-proxy-control-', ignore_cleanup_errors=True) as d:
        browser = subprocess.Popen([str(kernel / 'chrome.exe'), '--headless=new', '--no-proxy-server', '--host-resolver-rules=MAP leak.test 127.0.0.1', f'--user-data-dir={d}',
                                    '--no-first-run', '--remote-debugging-port=0', f'http://leak.test:{leak.port}/control'], creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            page = Page(Path(d))
            page.title(f'DIRECT leak.test:{leak.port} /control')
            page.close()
            assert leak.count > 0
        finally:
            try:
                browser.wait(15)
            except subprocess.TimeoutExpired:
                browser.kill()
    return 'control: a browser without the proxy does reach the server that must never be asked'


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--kernel', required=True, type=Path)
    kernel = parser.parse_args().kernel.resolve()
    assert (kernel / 'chrome.exe').is_file(), kernel

    def listing():
        return {p.relative_to(kernel).as_posix(): p.stat().st_size for p in kernel.rglob('*') if p.is_file()}
    before = listing()
    with tempfile.TemporaryDirectory(prefix='fp-proxy-kernel-') as d:
        program = build(Path(d), 'ship')
        with ThreadPoolExecutor(3) as pool:
            jobs = [pool.submit(run, kind, scheme, kernel, program) for kind, scheme in (('socks5', 'socks5'), ('http', 'http'))] + [pool.submit(control, kernel)]
        failed = 0
        for job in jobs:
            error = job.exception()
            failed += error is not None
            print(f'PASS: {job.result()}' if error is None else 'FAIL: ' + ''.join(traceback.format_exception(error)), flush=True)
        assert not failed
    assert {k: v for k, v in listing().items() if k != 'debug.log'} == {k: v for k, v in before.items() if k != 'debug.log'}, 'the kernel directory changed'
    print('PASS: with the proxy or the relay gone while the browser is open, every request fails and not one goes out directly; pages work again as soon as the proxy is back')


if __name__ == '__main__':
    main()
