"""Integration tests for the graphical interface's local service (fp.ps1 -Ui -NoBrowser, fp-ui.ps1).

Runs Windows PowerShell 5.1 on a temporary install directory (its name has a space, #, % and Chinese characters) with
synthetic profiles and fake engine directories (placeholder chrome.exe / chrome.dll, <version>.manifest, locales\\*.pak,
fp-engine.json; never executed). Start-Process, Invoke-Item, the Win32_Process / Win32_VideoController queries,
Test-FpLocalPort, Move-FpToRecycleBin and the network summary are replaced by a wrapper, so no browser or Explorer window
is opened, nothing goes to the system recycle bin, no port outside the test is touched and no real profile is used.
closeProfiles is checked against small stand-in processes with Chrome_WidgetWin_* windows (one closes on WM_CLOSE, one
ignores it like a page asking before it unloads). Checks the transport rules (127.0.0.1 only, Host / Origin / token /
Content-Type, no CORS, static allowlist), every API function against the launcher's documented rules (launch switches
are compared with the Python replica in test_launcher.py), imports an export into a second fresh install directory,
checks that ui/js/mock-api.js, ui/js/api.js and $UiMethods list the same functions and that one call sequence gives the
same payload shapes, error codes and field names on the mock (run in node when available) and on the service, and
finally drives the real UI in headless Chrome when available (including: the switch preview of util.js launchArgs equals
the switches the launcher really passes). Separate temporary installs check directory names that do not survive a Win32
round trip (made through \\\\?\\ paths), a case-sensitive profiles directory (fsutil setCaseSensitiveInfo on that temporary
directory only) and how often a batch reads the other profiles; the real recycle bin function is called only on
directories the shell cannot move or put into the recycle bin.
"""
import base64
import contextlib
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_launcher import (PS, SOURCE, CONTRAST, GAMMA, EXPECTED_KEYS, LOCALES, VERSION, derived_cpu, derived_text,  # noqa: E402
                           effective_text, expected_for, launch_args, make_engine, memory_bucket, new_cpu, new_text,
                           profile_natural, used_text, valid_seed)
from test_launcher import net as launcher_net  # noqa: E402

# Summary fields of the network rule (fp.ps1 Get-FpNetworkSummary) that test_launcher.net() may not fill in.
NET_FIELDS = ('ProxyHttps', 'ProxyBypassAll', 'AutoDetect', 'TunRouteError')


def synthetic_net(system=False, pac=False, tuns=(), tun_route=None, ipv6=(), **fields):
    """test_launcher.net() plus the fields Get-FpNetworkSummary adds: ProxyHttps (one proxy for every protocol, or an
    https= / socks= entry), ProxyBypassAll, AutoDetect (only shown) and TunRouteError. Keyword arguments named like
    summary fields (ProxyServer, ProxyBypassAll, TunRouteError…) override them."""
    n = launcher_net(system=system, pac=pac, tuns=tuns, tun_route=tun_route, ipv6=ipv6)
    n.update(fields)
    server = n['ProxyServer'] if n['SystemProxy'] else ''
    keys = {e.split('=', 1)[0].strip().lower() for e in server.split(';') if '=' in e}
    defaults = {'ProxyHttps': bool(n['SystemProxy']) and ('=' not in server or bool(keys & {'https', 'socks'})),
                'ProxyBypassAll': False, 'AutoDetect': None, 'TunRouteError': '',
                'Socks': 'socks' in keys, 'SocksHttps': 'socks' in keys and 'https' not in keys}
    return n | {k: v for k, v in defaults.items() if k not in fields}


def strict_json(content):
    """JSON as the interface's res.json() reads it: bare NaN / Infinity make the whole response unreadable."""
    def refuse(constant):
        raise ValueError(f'{constant} is not JSON')
    return json.loads(content, parse_constant=refuse)

WRAPPER = r'''
$ErrorActionPreference = 'Stop'
function Get-CimInstance {
    param([string]$ClassName, [string]$Filter)
    if ($ClassName -eq 'Win32_VideoController' -and -not $Filter) {
        # 本机显卡：测试写进 TEST_GPUS 的合成列表；文件不在时模拟查询失败
        if (-not (Test-Path -LiteralPath $env:TEST_GPUS)) { throw 'GPU_QUERY_FAILED' }
        $gpus = Get-Content -LiteralPath $env:TEST_GPUS -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($g in $gpus) { [pscustomobject]@{ Name = $g.Name; PNPDeviceID = $g.PNPDeviceID; AdapterCompatibility = 'fixture' } }
        return
    }
    if ($ClassName -ne 'Win32_Process' -or $Filter -ne "Name='chrome.exe'") { throw 'Unexpected query' }
    if (Test-Path -LiteralPath $env:TEST_PROCS) {
        foreach ($line in [IO.File]::ReadAllLines($env:TEST_PROCS)) {
            if (-not $line) { continue }
            # 「进程号|命令行」是替身进程：与真实的 Win32_Process 一样，进程退出后就不再列出
            if ($line -match '^(\d+)\|(.*)$') {
                $id, $command = [int]$Matches[1], $Matches[2]
                if (Get-Process -Id $id -ErrorAction SilentlyContinue) { [pscustomobject]@{ CommandLine = $command; ProcessId = $id } }
                continue
            }
            [pscustomobject]@{ CommandLine = $line; ProcessId = 4 }
        }
    }
    # TEST_PROCS_NEXT 在时：这一次照旧回答，之后的查询换成它的内容（快照之后进程退出、进程号给了别的程序）
    if ($env:TEST_PROCS_NEXT -and (Test-Path -LiteralPath $env:TEST_PROCS_NEXT)) { Move-Item -LiteralPath $env:TEST_PROCS_NEXT -Destination $env:TEST_PROCS -Force }
}
# 回收站：记下收到的路径，把目录移进测试自己的回收站目录（不碰系统回收站）。名字列在 TEST_RECYCLE_FAIL 里的模拟出错，
# 列在 TEST_RECYCLE_KEEP 里的模拟没有删掉（例如出错的对话框里点了取消）。fp-ui.ps1 只在未定义时定义自己的
function Move-FpToRecycleBin([string]$Path) {
    [IO.File]::AppendAllText($env:TEST_RECYCLED, $Path + "`n", (New-Object Text.UTF8Encoding $false))
    $leaf = [IO.Path]::GetFileName($Path)
    if ((Test-Path -LiteralPath $env:TEST_RECYCLE_FAIL) -and [IO.File]::ReadAllLines($env:TEST_RECYCLE_FAIL) -ccontains $leaf) { throw 'RECYCLE_FAILED' }
    if ((Test-Path -LiteralPath $env:TEST_RECYCLE_KEEP) -and [IO.File]::ReadAllLines($env:TEST_RECYCLE_KEEP) -ccontains $leaf) { return }
    [IO.Directory]::Move($Path, [IO.Path]::Combine($env:TEST_BIN, $leaf + '.' + [guid]::NewGuid().ToString('N')))
}
# 本机代理端口：只认测试写进 TEST_PORTS 的端口，并记下查过哪些端口，不真的去连（fp.ps1 只在未定义时定义自己的）
function Test-FpLocalPort([int]$Port) {
    [IO.File]::AppendAllText($env:TEST_PORT_LOG, "$Port`n", (New-Object Text.UTF8Encoding $false))
    if (-not (Test-Path -LiteralPath $env:TEST_PORTS)) { return $false }
    return ([IO.File]::ReadAllLines($env:TEST_PORTS) -contains [string]$Port)
}
# 网络状态：测试写了 TEST_NET 时用合成的状态，否则读本机实际状态（只读）
function Get-NetworkProxySummary {
    if (Test-Path -LiteralPath $env:TEST_NET) { return (Get-Content -LiteralPath $env:TEST_NET -Raw -Encoding UTF8 | ConvertFrom-Json) }
    return Get-FpNetworkSummary
}
function Start-Process {
    param([string]$FilePath, [string[]]$ArgumentList, [string]$WorkingDirectory, [switch]$PassThru)
    $entry = @{ FilePath = $FilePath; Arguments = $ArgumentList } | ConvertTo-Json -Compress -Depth 4
    [IO.File]::AppendAllText($env:TEST_LAUNCHES, $entry + "`n", (New-Object Text.UTF8Encoding $false))
    # 代理转发程序是真的（test_ui_proxy.py 才会用到）；浏览器从不启动
    if ([IO.Path]::GetFileName($FilePath) -eq 'FingerprintProxy.exe') { return Microsoft.PowerShell.Management\Start-Process @PSBoundParameters }
}
function Invoke-Item {
    param([string]$LiteralPath)
    [IO.File]::AppendAllText($env:TEST_OPENED, $LiteralPath + "`n", (New-Object Text.UTF8Encoding $false))
}
function Stop-Process { throw 'PROCESS_STOP_REFUSED' }
function Set-ItemProperty { throw 'SYSTEM_CHANGE_REFUSED' }
function Set-TimeZone { throw 'TIMEZONE_CHANGE_REFUSED' }
& (Join-Path $env:TEST_ROOT 'fp.ps1') -Ui -NoBrowser
'''

# The window path: Start-Process returns a short-lived stand-in process; the service must exit once it is gone.
WINDOW_WRAPPER = r'''
$ErrorActionPreference = 'Stop'
function Get-CimInstance { param([string]$ClassName, [string]$Filter) }
function Start-Process {
    param([string]$FilePath, [string[]]$ArgumentList, [string]$WorkingDirectory, [switch]$PassThru)
    $entry = @{ FilePath = $FilePath; Arguments = $ArgumentList; PassThru = [bool]$PassThru } | ConvertTo-Json -Compress -Depth 4
    [IO.File]::AppendAllText($env:TEST_LAUNCHES, $entry + "`n", (New-Object Text.UTF8Encoding $false))
    $si = New-Object Diagnostics.ProcessStartInfo 'ping.exe', '-n 4 127.0.0.1'
    $si.UseShellExecute = $false
    $si.CreateNoWindow = $true
    return [Diagnostics.Process]::Start($si)
}
& (Join-Path $env:TEST_ROOT 'fp.ps1') -Ui
'''

PROFILES = {
    'Account A': dict(seed=10101, platform='windows', brand='Chrome', proxy='http://legacy.invalid:9000',
                      timezone='America/New_York', lang='en-US'),
    'Noise': dict(seed=30303, platform='windows', brand='Chrome', timezone='Europe/London', lang='en-GB', canvas='noise'),
    'Mac': dict(seed=40404, platform='macos', brand='Chrome', timezone='America/Chicago', lang='en-US'),
    'Big Seed': dict(seed=9007199254740993, platform='windows', brand='Chrome', timezone='UTC', lang='en-US'),
    'Bad Seed': dict(seed='shop-b', platform='windows', brand='Chrome', timezone='UTC', lang='en-US'),
    'Stored': dict(seed=50505, platform='windows', brand='Chrome', timezone='Asia/Tokyo', lang='ja-JP',
                   hardwareConcurrency=12, textContrast=0.55, textGamma=1.5, created='2026-11-02 09:14:22'),
    'Shop[1]': dict(seed=60606, platform='windows', brand='Chrome', timezone='UTC', lang='en-US'),
    # Every new field (gpu / fullVersion / localProxy / requireProxy / engine / group / note): returned exactly as stored.
    'Full': dict(seed=70001, platform='windows', brand='Chrome', timezone='Asia/Kolkata', lang='hi-IN', gpu='seed',
                 fullVersion='engine', localProxy='socks5://127.0.0.1:7891', requireProxy=True,
                 engine='chromium-canvas-fixed-150', group='美国店铺', note='第一行\n第二行', created='2026-12-01 08:00:00'),
}

# Fake engines: the auto engine (privacy, verified build manifest), a Canvas build without a version or ja / fil packs
# (unverified), the original build with another version and a manifest that does not match (mismatch); the
# Canvas + font build is not installed.
OLD_VERSION = '149.0.7827.53'
APP_VERSION = re.search(r"^\$FpVersion = '(\d+\.\d+\.\d+)'\r?$", (SOURCE / 'fp.ps1').read_text('utf-8-sig'), re.M).group(1)
RELEASE_PAGE = 'https://github.com/JacksonTai2007/fingerprint-browser-for-claude/releases'
NO_JA = [name for name in LOCALES if name not in ('ja', 'fil')]
GPUS = [{'Name': 'NVIDIA GeForce RTX 4060 Laptop GPU', 'PNPDeviceID': 'PCI\\VEN_10DE&DEV_28E0&SUBSYS_0B751028&REV_A1\\4&2A1B3C4D&0&0008'},
        {'Name': 'Intel(R) UHD Graphics', 'PNPDeviceID': 'PCI\\VEN_8086&DEV_A788&SUBSYS_0B751028&REV_04\\3&11583659&0&10'}]


# The recipe tools/repair_canvas.py builds into each engine directory (fp.ps1 Get-FpEngineCheck checks it).
RECIPES = {'chromium-privacy-150': 'privacy', 'chromium-canvas-font-fixed-150': 'canvas-font', 'chromium-canvas-fixed-150': 'canvas'}


def write_manifest(root, engine, size=None, engine_id=None):
    """fp-engine.json as tools/repair_canvas.py writes it; size / engine_id override the real values to make a mismatch."""
    directory = root / engine
    real = (directory / 'chrome.dll').stat().st_size
    (directory / 'fp-engine.json').write_text(json.dumps({
        'schema': 1, 'id': engine_id or engine, 'recipe': RECIPES.get(engine, 'fixture'), 'sourceVersion': VERSION,
        'chromeDllSize': real if size is None else size, 'builtAt': '2026-12-18T00:00:00+00:00'}), encoding='utf-8')


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def ui_language():
    """[Globalization.CultureInfo]::InstalledUICulture.Name, asked from a separate PowerShell."""
    result = subprocess.run([PS, '-NoProfile', '-Command', '[Globalization.CultureInfo]::InstalledUICulture.Name'],
                            capture_output=True, timeout=120, creationflags=subprocess.CREATE_NO_WINDOW)
    return result.stdout.decode('oem').strip()


def check_url(root, expected_json_b64):
    """file:///<install dir>/check/index.html#e=…: the path percent-encoded like .NET [Uri] (space, #, %, UTF-8)."""
    return 'file:///' + quote((root / 'check/index.html').as_posix(), safe='/:') + '#e=' + expected_json_b64


def decode_expected(url):
    page, _, fragment = url.partition('#')
    assert re.fullmatch(r'e=[A-Za-z0-9_-]+', fragment), fragment
    b64 = fragment[2:]
    return page, json.loads(base64.urlsafe_b64decode(b64 + '=' * (-len(b64) % 4)).decode('utf-8'))


# The wrapper's files, relative to the install directory (environment variable → file).
FILES = {'TEST_PROCS': 'procs.txt', 'TEST_LAUNCHES': 'launches.jsonl', 'TEST_OPENED': 'opened.txt', 'TEST_GPUS': 'gpus.json',
         'TEST_PORTS': 'ports.txt', 'TEST_PORT_LOG': 'port-log.txt', 'TEST_NET': 'net.json', 'TEST_RECYCLED': 'recycled.txt',
         'TEST_RECYCLE_FAIL': 'recycle-fail.txt', 'TEST_RECYCLE_KEEP': 'recycle-keep.txt', 'TEST_BIN': 'recycle-bin',
         'TEST_PROCS_NEXT': 'procs-next.txt'}
# Keys an export may contain (contract section 5), in no particular order.
EXPORT_KEYS = ['seed', 'platform', 'brand', 'timezone', 'lang', 'canvas', 'hardwareConcurrency', 'textContrast', 'textGamma',
               'deviceMemory', 'gpu', 'fullVersion', 'engine', 'localProxy', 'requireProxy', 'remoteProxy', 'group', 'note', 'created']
BASE = dict(platform='windows', brand='Chrome', timezone='UTC', lang='en-US')
NEW_NAME = re.compile(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d')
# Profile names checked code point by code point (fp-ui.ps1 Get-UiNameError, ui/js/rules.js name): refused names with a
# part of the reason, and names that are fine. Default_Ignorable code points (also outside the BMP), format characters,
# spaces other than U+0020, private use / unassigned code points, and names not in NFC are refused.
INVISIBLE, SPACES, UNKNOWN, NOT_NFC = '不可见字符', '特殊空格', '字符表里没有', '名称含未规范化的组合字符'
BAD_NAMES = [('Shop\u034f', INVISIBLE), ('Shop\ufe0f', INVISIBLE), ('Shop\u3164', INVISIBLE), ('\u115fShop', INVISIBLE),
             ('Shop\uffa0', INVISIBLE), ('Shop\u180b', INVISIBLE), ('Shop\u00ad', INVISIBLE), ('Shop\u061c', INVISIBLE),
             ('Shop\U000e0041', INVISIBLE), ('Shop\U000e0001', INVISIBLE), ('Shop\U0001d173', INVISIBLE),
             ('Shop\U0001bca0', INVISIBLE), ('Shop\U000e0100', INVISIBLE), ('Shop\u2065', INVISIBLE), ('Shop\u200dA', INVISIBLE),
             ('Shop\u00a0A', SPACES), ('Shop\u3000A', SPACES), ('Shop\u2007A', SPACES), ('Shop\u202fA', SPACES),
             ('Shop\ue000', UNKNOWN), ('Shop\u0378', UNKNOWN), ('Shop\U000f0000', UNKNOWN),
             ('Cafe\u0301', NOT_NFC), ('\u1100\u1161Shop', NOT_NFC), ('\u212bngstrom', NOT_NFC)]
# Newer than the Unicode tables of .NET Framework: unassigned for the service (an accepted difference from the interface)
SERVICE_ONLY_BAD_NAMES = [('\U0001f970 Shop', UNKNOWN)]
GOOD_NAMES = ['Café 店铺', '\U00020000 古', 'Ünïcödé-[1]', '\U0001f600 Shop', '★ A · B', 'Ångström']

# A stand-in browser process for closeProfiles: top-level windows of class Chrome_WidgetWin_1 (visible, off screen, no
# taskbar button, never activated), Chrome_WidgetWin_0 (hidden) and FP_Other (visible). Every WM_CLOSE is logged with the
# window's class. --mode close quits when Chrome_WidgetWin_1 gets WM_CLOSE; --mode ignore ignores it (a page that asks
# before it unloads). --follow PID quits when that process exits (a renderer with its browser). Quits by itself after --life.
STAND_IN = r'''
import argparse
import ctypes
import os
import threading
import time
from ctypes import wintypes

p = argparse.ArgumentParser()
p.add_argument('--mode', choices=('close', 'ignore'), required=True)
p.add_argument('--log', required=True)
p.add_argument('--ready', required=True)
p.add_argument('--follow', type=int, default=0)
p.add_argument('--life', type=float, default=120)
a = p.parse_args()

user32 = ctypes.WinDLL('user32', use_last_error=True)
kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int), ('cbWndExtra', ctypes.c_int),
                ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HICON), ('hCursor', wintypes.HANDLE),
                ('hbrBackground', wintypes.HBRUSH), ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR)]


user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.RegisterClassW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.PostQuitMessage.argtypes = [ctypes.c_int]
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

WM_CLOSE, WM_DESTROY = 0x0010, 0x0002
WS_POPUP, WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE, SW_SHOWNOACTIVATE = 0x80000000, 0x00000080, 0x08000000, 4
TARGET = 'Chrome_WidgetWin_1'


def class_of(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


@WNDPROC
def proc(hwnd, msg, wparam, lparam):
    if msg == WM_CLOSE:
        name = class_of(hwnd)
        with open(a.log, 'a', encoding='utf-8') as f:
            f.write(name + '\n')
        if a.mode == 'close' and name == TARGET:
            user32.DestroyWindow(hwnd)
        return 0
    if msg == WM_DESTROY and class_of(hwnd) == TARGET:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


instance = kernel32.GetModuleHandleW(None)
classes = []
for name, visible in ((TARGET, True), ('Chrome_WidgetWin_0', False), ('FP_Other', True)):
    wc = WNDCLASSW(lpfnWndProc=proc, hInstance=instance, lpszClassName=name)
    classes.append(wc)
    assert user32.RegisterClassW(ctypes.byref(wc)), ctypes.get_last_error()
    hwnd = user32.CreateWindowExW(WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, name, 'fp stand-in', WS_POPUP, -32000, -32000, 8, 8,
                                  None, None, instance, None)
    assert hwnd, ctypes.get_last_error()
    if visible:
        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)


def guard():
    if a.follow:
        handle = kernel32.OpenProcess(0x00100000, False, a.follow)  # SYNCHRONIZE
        kernel32.WaitForSingleObject(handle, int(a.life * 1000))
    else:
        time.sleep(a.life)
    os._exit(0)


threading.Thread(target=guard, daemon=True).start()
with open(a.ready, 'w', encoding='utf-8') as f:
    f.write(str(os.getpid()))
msg = wintypes.MSG()
while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
    user32.TranslateMessage(ctypes.byref(msg))
    user32.DispatchMessageW(ctypes.byref(msg))
os._exit(0)
'''


def make_install(root):
    """A test install directory: fake engines, the launcher and the UI, data\\, check\\, the extension, the wrapper and its files."""
    make_engine(root, 'chromium-privacy-150')
    write_manifest(root, 'chromium-privacy-150')
    make_engine(root, 'chromium-canvas-fixed-150', locales=NO_JA, version=None)
    make_engine(root, 'chromium', version=OLD_VERSION)
    write_manifest(root, 'chromium', size=1)
    for item in ('fp.ps1', 'fp-ui.ps1', 'fp-engine.ps1'):
        shutil.copy2(SOURCE / item, root / item)
    for folder in ('ui', 'data', 'check'):
        shutil.copytree(SOURCE / folder, root / folder)
    (root / 'wrapper.ps1').write_text(WRAPPER, encoding='utf-8-sig')
    (root / FILES['TEST_GPUS']).write_text(json.dumps(GPUS), encoding='utf-8')
    (root / FILES['TEST_BIN']).mkdir()


def env_for(root):
    return os.environ | {'TEST_ROOT': str(root)} | {key: str(root / name) for key, name in FILES.items()}


class Fixture:
    """Paths and small helpers of one test install directory."""

    def __init__(self, root):
        self.root = root
        self.profiles = root / 'profiles'
        self.chrome = root / 'chromium-privacy-150/chrome.exe'

    def file(self, key):
        return self.root / FILES[key]

    def lines(self, key):
        return lines(self.file(key))

    def config(self, name):
        return json.loads((self.profiles / name / 'fingerprint.json').read_text('utf-8-sig'))

    def raw(self, name):
        return (self.profiles / name / 'fingerprint.json').read_bytes()

    def write(self, name, cfg):
        d = self.profiles / name
        d.mkdir(parents=True, exist_ok=True)
        (d / 'fingerprint.json').write_text(json.dumps(cfg, indent=3, ensure_ascii=False), encoding='utf-8')

    def names(self):
        return sorted(p.name for p in self.profiles.iterdir())

    def processes(self, *entries):
        """chrome.exe command lines the wrapper reports; 'pid|command line' entries only while that process is alive."""
        self.file('TEST_PROCS').write_text('\n'.join(entries), encoding='utf-8')

    def running(self, *names):
        self.processes(*(f'"{self.chrome}" --user-data-dir="{self.profiles / n / "data"}"' for n in names))


def exported(cfg):
    """A config as exportProfiles writes it: whitelisted keys only, under their canonical names (the launcher reads keys
    case-insensitively), in the stored order; a valid seed stored as text becomes a number."""
    canonical = {k.lower(): k for k in EXPORT_KEYS}
    out = {}
    for k, v in cfg.items():
        key = canonical.get(k.lower())
        if key and key not in out:
            out[key] = int(v) if key == 'seed' and isinstance(v, str) and re.fullmatch(r'[1-9]\d{0,18}', v) and int(v) < 2 ** 63 else v
    return out


def new_config(fields, seed):
    """fp-ui.ps1 New-UiConfig (createProfile's defaults) for validated fields: the keys in order and their values; the
    generated text parameters and the creation time are None (checked separately)."""
    platform = fields.get('platform', 'windows')
    cfg = {'seed': seed, 'platform': platform, 'brand': fields.get('brand', 'Chrome'), 'timezone': fields['timezone'], 'lang': fields['lang']}
    if platform != 'macos':
        cfg['hardwareConcurrency'] = new_cpu(seed)
    cfg['textContrast'] = cfg['textGamma'] = None
    if 'deviceMemory' in fields:
        cfg['deviceMemory'] = fields['deviceMemory']
    if fields.get('canvas') == 'noise':
        cfg['canvas'] = 'noise'
    if 'gpu' in fields:
        cfg['gpu'] = fields['gpu']
    elif platform in ('', 'windows'):
        cfg['gpu'] = 'real'
    cfg['fullVersion'] = fields.get('fullVersion', 'engine')
    for k in ('engine', 'localProxy'):
        if fields.get(k):
            cfg[k] = fields[k]
    if fields.get('requireProxy') is True:
        cfg['requireProxy'] = True
    for k in ('group', 'note'):
        if k in fields:
            cfg[k] = fields[k]
    cfg['created'] = None
    return cfg


def check_new_config(got, fields, seed):
    want = new_config(fields, seed)
    assert list(got) == list(want), (list(got), list(want))
    assert {k: v for k, v in got.items() if want[k] is not None} == {k: v for k, v in want.items() if v is not None}, (got, want)
    assert NEW_NAME.fullmatch(got['created']), got


def check_new_identities(root, names):
    """Profiles created in this order (createProfiles, importProfiles regenerate): seeds unique among all profiles, CPU
    from the seed (New-Concurrency), text parameters picked like New-TextParams: skipping every pair the other profiles
    use, including the ones created just before."""
    configs = {}
    for d in (root / 'profiles').iterdir():
        try:
            configs[d.name] = json.loads((d / 'fingerprint.json').read_text('utf-8-sig'))
        except (OSError, ValueError):
            pass
    used, seeds = set(), set()
    for name, cfg in configs.items():
        if name not in names and isinstance(cfg, dict) and valid_seed(cfg):
            seeds.add(cfg['seed'])
            text = effective_text(cfg, profile_natural(cfg, True))
            if text:
                used.add(text)
    for name in names:
        cfg = configs[name]
        assert valid_seed(cfg) and cfg['seed'] <= 2147483646 and cfg['seed'] not in seeds, (name, cfg)
        seeds.add(cfg['seed'])
        if cfg['platform'] != 'macos':
            assert cfg['hardwareConcurrency'] == new_cpu(cfg['seed']), (name, cfg)
        assert (cfg['textContrast'], cfg['textGamma']) == new_text(cfg['seed'], used), (name, cfg, len(used))
        text = effective_text(cfg, profile_natural(cfg, True))
        if text:
            used.add(text)


class Service:
    def __init__(self, root, env, run_by=()):
        self.root = root
        self.proc = subprocess.Popen([*run_by, PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(root / 'wrapper.ps1')],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                                     creationflags=subprocess.CREATE_NO_WINDOW)
        self.lines = []
        found = threading.Event()

        def pump():
            for raw in self.proc.stdout:
                line = raw.decode('oem', errors='replace').rstrip()
                self.lines.append(line)
                if re.search(r'http://127\.0\.0\.1:\d+/#token=', line):
                    found.set()
        threading.Thread(target=pump, daemon=True).start()
        assert found.wait(90), 'service did not start:\n' + '\n'.join(self.lines)
        m = re.search(r'http://127\.0\.0\.1:(\d+)/#token=([A-Za-z0-9_-]+)', '\n'.join(self.lines))
        self.port, self.token = int(m.group(1)), m.group(2)
        self.origin = f'http://127.0.0.1:{self.port}'
        self.url = f'{self.origin}/#token={self.token}'

    def raw(self, method, path, body=None, headers=None, host=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=120)
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader('Host', host if host is not None else f'127.0.0.1:{self.port}')
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        data = None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        if data is not None:
            conn.putheader('Content-Length', str(len(data)))
        conn.endheaders(data)
        r = conn.getresponse()
        content = r.read()
        conn.close()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, content

    def api(self, method, *args, token=None, origin=None, ctype='application/json', body=None):
        headers = {'Content-Type': ctype, 'Origin': self.origin if origin is None else origin,
                   'X-FP-Token': self.token if token is None else token}
        status, hdrs, content = self.raw('POST', f'/api/{method}', {'args': list(args)} if body is None else body, headers)
        return status, (strict_json(content) if content else None), hdrs

    def ok(self, method, *args):
        status, data, _ = self.api(method, *args)
        assert status == 200, (method, args, status, data)
        return data

    def error(self, status, method, *args):
        got, data, hdrs = self.api(method, *args)
        assert got == status, (method, args, got, data)
        assert 'access-control-allow-origin' not in hdrs
        return data['error']

    def stop(self):
        self.proc.kill()
        self.proc.wait(timeout=30)


def lines(path):
    return [line for line in path.read_text('utf-8').splitlines() if line] if path.exists() else []


def service():
    language = ui_language()
    assert re.fullmatch(r'[a-z]{2,3}(-[A-Za-z0-9]+)*', language), language
    # 安装目录名带空格、#、% 和中文：体检页网址必须按 [Uri] 转义，参数里的路径照样加引号
    with tempfile.TemporaryDirectory(prefix='fp-ui test #%测试-') as directory:
        root = Path(directory).resolve()
        make_install(root)
        original = {}
        for name, cfg in PROFILES.items():
            d = root / 'profiles' / name
            d.mkdir(parents=True)
            (d / 'fingerprint.json').write_text(json.dumps(cfg, indent=3, ensure_ascii=False), encoding='utf-8')
            original[name] = (d / 'fingerprint.json').read_bytes()
        (root / 'profiles/Broken').mkdir()
        (root / 'profiles/Broken/fingerprint.json').write_text('{"seed": 1,}', encoding='utf-8')
        (root / 'profiles/Not A Profile').mkdir()
        fx = Fixture(root)
        procs, launches, opened = fx.file('TEST_PROCS'), fx.file('TEST_LAUNCHES'), fx.file('TEST_OPENED')
        gpus_file, ports_file, port_log, net_file = fx.file('TEST_GPUS'), fx.file('TEST_PORTS'), fx.file('TEST_PORT_LOG'), fx.file('TEST_NET')
        env = env_for(root)
        chrome = fx.chrome

        def running(*names):
            procs.write_text('\n'.join(f'"{chrome}" --user-data-dir="{root / "profiles" / n / "data"}"' for n in names), encoding='utf-8')

        def config(name):
            return json.loads((root / 'profiles' / name / 'fingerprint.json').read_text('utf-8-sig'))

        def write_profile(name, cfg):
            d = root / 'profiles' / name
            d.mkdir(parents=True, exist_ok=True)
            (d / 'fingerprint.json').write_text(json.dumps(cfg, indent=3, ensure_ascii=False), encoding='utf-8')
            return (d / 'fingerprint.json').read_bytes()

        def last_launch():
            return [json.loads(line) for line in lines(launches)][-1]

        def set_ports(*ports):
            ports_file.write_text(''.join(f'{p}\n' for p in ports), encoding='utf-8')

        def set_net(value):
            if value is None:
                net_file.unlink(missing_ok=True)
            else:
                net_file.write_text(json.dumps(value), encoding='utf-8')

        def listed(name):
            return {p['name']: p for p in svc.ok('listProfiles')}[name]

        def refused(status, code, name, *args, before=None):
            """A refused launch: right error, no browser, no Preferences, no state.json, config unchanged."""
            count = len(lines(launches))
            stored = (root / 'profiles' / name / 'fingerprint.json').read_bytes()
            err = svc.error(status, 'launchProfile', name, *args)
            assert err['code'] == code, (name, args, err)
            assert len(lines(launches)) == count, f'a refused launch of {name} started a browser'
            assert (root / 'profiles' / name / 'fingerprint.json').read_bytes() == stored, f'a refused launch rewrote {name}'
            if before is None:
                assert not (root / 'profiles' / name / 'data').exists(), f'a refused launch of {name} wrote Preferences'
                assert not (root / 'profiles' / name / 'state.json').exists(), f'a refused launch of {name} wrote state.json'
            return err

        svc = Service(root, env)
        try:
            # ---------- transport ----------
            assert len(base64.urlsafe_b64decode(svc.token + '=')) == 32, svc.token
            lan = [a for a in socket.gethostbyname_ex(socket.gethostname())[2] if not a.startswith('127.')]
            for address in lan[:2]:
                with socket.socket() as s:
                    s.settimeout(2)
                    assert s.connect_ex((address, svc.port)) != 0, f'service reachable on {address}'
            status, hdrs, body = svc.raw('GET', '/')
            html = body.decode('utf-8')
            assert status == 200 and hdrs['content-type'].startswith('text/html'), (status, hdrs)
            assert "default-src 'none'" in hdrs['content-security-policy'] and "frame-ancestors 'none'" in hdrs['content-security-policy']
            assert hdrs['cache-control'] == 'no-store' and hdrs['x-content-type-options'] == 'nosniff' and hdrs['x-frame-options'] == 'DENY'
            assert '<script src="js/api.js"></script>' in html and 'mock-api.js"></script>' not in html, html
            assert '<html lang="zh-CN" data-host="app" data-theme="light">' in html
            status, hdrs, body = svc.raw('GET', '/js/app.js')
            assert status == 200 and hdrs['content-type'].startswith('text/javascript') and hdrs['cross-origin-resource-policy'] == 'same-origin'
            assert body == (SOURCE / 'ui/js/app.js').read_bytes()
            for path, kind in (('img/logo.svg', 'image/svg+xml'), ('img/icon.png', 'image/png')):
                status, hdrs, body = svc.raw('GET', '/' + path)
                assert (status, hdrs['content-type'], body) == (200, kind, (SOURCE / 'ui' / path).read_bytes()), path
            for path in ('/js/mock-api.js', '/fp.ps1', '/fp-ui.ps1', '/../fp.ps1', '/%2e%2e/fp.ps1', '/js/../../fp.ps1', '/JS/APP.JS',
                         '/ui-data/settings.json', '/profiles/Account%20A/fingerprint.json', '/css/', '/js/app.js/', '/index.html.bak',
                         '/check/index.html', '/data/timezones.txt'):
                assert svc.raw('GET', path)[0] == 404, path
            for host in ('evil.example', 'localhost:%d' % svc.port, '127.0.0.1', '127.0.0.1:1', '[::1]:%d' % svc.port, ''):
                assert svc.raw('GET', '/', host=host)[0] == 403, host
            assert svc.raw('POST', '/', b'{}', {'Content-Type': 'application/json'})[0] == 405
            print('PASS: binds 127.0.0.1 only; static allowlist with CSP / no-store / nosniff / CORP; Host must match exactly')

            good = {'Content-Type': 'application/json', 'Origin': svc.origin, 'X-FP-Token': svc.token}
            body = {'args': []}
            assert svc.api('listProfiles', token='')[0] == 401
            assert svc.api('listProfiles', token=svc.token[:-1] + ('A' if svc.token[-1] != 'A' else 'B'))[0] == 401
            assert svc.api('listProfiles', token=svc.token + 'x')[0] == 401
            for origin in ('', 'null', 'http://evil.example', f'http://localhost:{svc.port}', f'https://127.0.0.1:{svc.port}'):
                assert svc.api('listProfiles', origin=origin)[0] == 403, origin
            no_origin = {k: v for k, v in good.items() if k != 'Origin'}
            assert svc.raw('POST', '/api/listProfiles', body, no_origin)[0] == 403
            for ctype in ('text/plain', 'application/x-www-form-urlencoded', 'multipart/form-data; boundary=x', 'application/json-patch+json'):
                assert svc.api('listProfiles', ctype=ctype)[0] == 415, ctype
            for method in ('GET', 'OPTIONS', 'PUT'):
                status, hdrs, _ = svc.raw(method, '/api/listProfiles', None, {**good, 'Access-Control-Request-Method': 'POST'})
                assert status == 405 and not any(k.startswith('access-control-') for k in hdrs), (method, status, hdrs)
            assert svc.api('listprofiles')[0] == 404 and svc.api('eval')[0] == 404 and svc.api('constructor')[0] == 404
            assert svc.api('getchoices')[0] == 404 and svc.api('PinProfiles')[0] == 404
            assert svc.raw('POST', '/api/listProfiles', b'{"args":', good)[0] == 400
            assert svc.raw('POST', '/api/listProfiles', b'\xff\xfe{}', good)[0] == 400
            with socket.create_connection(('127.0.0.1', svc.port), timeout=30) as slow:
                started = time.time()
                slow.sendall(b'GET / HTTP/1.1\r\n')
                closed = False
                while time.time() - started < 25:
                    time.sleep(1)
                    try:
                        slow.sendall(b'X')
                    except OSError:
                        closed = True
                        break
                assert closed and time.time() - started < 16, f'a trickling request held the connection {time.time() - started:.0f}s'
            assert svc.raw('GET', '/')[0] == 200
            assert svc.raw('POST', '/api/listProfiles', b'{"args": "x"}', good)[0] == 400
            # Over 128 KB (an import file of up to 60 KB, escaped into JSON): the service answers 413 without reading the body;
            # the client may see the reset first.
            for size in (131073, 1024 * 1024 + 1):
                try:
                    assert svc.raw('POST', '/api/listProfiles', b' ' * size, good)[0] == 413, size
                except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                    pass
            print('PASS: API needs the exact token, origin and application/json; no CORS headers or preflight approval; bad bodies refused')

            # ---------- reading ----------
            running('Account A')
            profiles = {p['name']: p for p in svc.ok('listProfiles')}
            assert set(profiles) == set(PROFILES) | {'Broken'}, sorted(profiles)
            for name, cfg in PROFILES.items():
                p = profiles[name]
                for k, v in cfg.items():
                    if k == 'proxy':
                        # 旧 proxy（常带账号密码）不交给界面：界面用不到，它原样留在文件里
                        assert 'proxy' not in p, p
                        continue
                    assert p[k] == (str(v) if k == 'seed' and isinstance(v, int) else v), (name, k, p[k], v)
                assert p['running'] == (name == 'Account A') and p['lastLaunched'] is None and p['lastEngine'] is None, p
                d = p['derived']
                if valid_seed(cfg):
                    assert (d['textContrast'], d['textGamma']) == derived_text(cfg['seed']), (name, d)
                    assert d['hardwareConcurrency'] == derived_cpu(cfg['seed']), (name, d)
                else:
                    assert d == {'hardwareConcurrency': None, 'textContrast': None, 'textGamma': None}, d
                assert 'configError' not in p
            assert profiles['Big Seed']['seed'] == '9007199254740993'
            assert profiles['Broken']['configError'] and 'seed' not in profiles['Broken'], profiles['Broken']
            assert profiles['Broken']['lastLaunched'] is None and profiles['Broken']['lastEngine'] is None
            assert svc.ok('listRunning') == ['Account A']
            running()
            assert svc.ok('listRunning') == []
            # state.json → lastLaunched / lastEngine; unreadable or malformed state counts as none
            (root / 'profiles/Mac/state.json').write_text(json.dumps(
                {'lastLaunched': 1765000000000, 'engine': 'chromium', 'engineVersion': OLD_VERSION}), encoding='utf-8')
            bad_states = {'Stored': '{"lastLaunched": "yesterday", "engine": "chromium"}', 'Noise': '\ufeffnot json',
                          'Big Seed': '{"lastLaunched": 1765000000000, "engine": ""}', 'Shop[1]': '[1765000000000]',
                          'Full': '{"lastLaunched": 1765000000000, "engine": "chromium", "engineVersion": 5}'}
            for name, content in bad_states.items():
                (root / 'profiles' / name / 'state.json').write_text(content, encoding='utf-8')
            profiles = {p['name']: p for p in svc.ok('listProfiles')}
            assert (profiles['Mac']['lastLaunched'], profiles['Mac']['lastEngine']) == (1765000000000, 'chromium'), profiles['Mac']
            for name in bad_states:
                assert profiles[name]['lastLaunched'] is None and profiles[name]['lastEngine'] is None, profiles[name]
                (root / 'profiles' / name / 'state.json').unlink()
            overview = svc.ok('getOverview')
            assert list(overview) == ['version', 'installDir', 'profilesDir', 'machine', 'engine', 'network'], list(overview)
            assert overview['version'] == APP_VERSION
            assert overview['installDir'] == str(root) and overview['profilesDir'] == str(root / 'profiles')
            assert overview['machine'] == {'cpuThreads': os.cpu_count(), 'memoryBucket': memory_bucket(), 'uiLanguage': language,
                                           'gpus': [{'name': g['Name'], 'pnpDeviceId': g['PNPDeviceID']} for g in GPUS]}, overview['machine']
            assert overview['engine'] == {'id': 'chromium-privacy-150', 'label': '150 隐私内核', 'naturalMode': True, 'version': VERSION}, overview['engine']
            net = overview['network']
            assert set(net) == {'checkedAt', 'systemProxy', 'tun', 'ipv6'} and abs(net['checkedAt'] / 1000 - time.time()) < 120
            assert set(net['systemProxy']) == {'enabled', 'server', 'socks', 'pac', 'coversHttps', 'bypassAll', 'autoDetect'}, net
            assert set(net['tun']) == {'detected', 'adapter', 'routed', 'routeError'} and isinstance(net['tun']['routeError'], str), net
            assert all(net['systemProxy'][k] in (True, False, None) for k in ('coversHttps', 'bypassAll', 'autoDetect')), net
            assert set(svc.ok('runNetworkCheck')) == set(net)
            # One adapter stays a list; a failed or empty query gives []
            gpus_file.write_text(json.dumps(GPUS[1:]), encoding='utf-8')
            assert svc.ok('getOverview')['machine']['gpus'] == [{'name': 'Intel(R) UHD Graphics', 'pnpDeviceId': GPUS[1]['PNPDeviceID']}]
            gpus_file.write_text('[]', encoding='utf-8')
            assert svc.ok('getOverview')['machine']['gpus'] == []
            gpus_file.unlink()
            assert svc.ok('getOverview')['machine']['gpus'] == []
            gpus_file.write_text(json.dumps(GPUS), encoding='utf-8')
            # Synthetic network state reaches the overview unchanged
            set_net(synthetic_net(system=True, tuns=['Wintun']))
            n = svc.ok('runNetworkCheck')
            assert n['systemProxy'] == {'enabled': True, 'server': '127.0.0.1:7890', 'socks': False, 'pac': '', 'coversHttps': True,
                                        'bypassAll': False, 'autoDetect': None}, n
            assert n['tun'] == {'detected': True, 'adapter': 'Wintun', 'routed': True, 'routeError': ''}, n
            set_net(synthetic_net(tuns=['Tailscale'], tun_route=False))
            assert svc.ok('runNetworkCheck')['tun'] == {'detected': True, 'adapter': 'Tailscale', 'routed': False, 'routeError': ''}
            # Per-protocol proxy without https=, a * bypass, automatic detection on, a route that could not be checked
            set_net(synthetic_net(system=True, pac=True, tuns=['Clash'], tun_route=False, ProxyServer='http=127.0.0.1:7890',
                                  ProxyBypassAll=True, AutoDetect=True, TunRouteError='Find-NetRoute 不可用'))
            n = svc.ok('runNetworkCheck')
            assert n['systemProxy'] == {'enabled': True, 'server': 'http=127.0.0.1:7890', 'socks': False, 'pac': 'http://127.0.0.1/proxy.pac',
                                        'coversHttps': False, 'bypassAll': True, 'autoDetect': True}, n
            assert n['tun'] == {'detected': True, 'adapter': 'Clash', 'routed': False, 'routeError': 'Find-NetRoute 不可用'}, n
            set_net(synthetic_net(system=True, AutoDetect=False))
            assert svc.ok('runNetworkCheck')['systemProxy']['autoDetect'] is False
            # A summary without the new fields (an older launcher): unknown, not "covered"
            set_net({k: v for k, v in synthetic_net(system=True).items() if k not in NET_FIELDS})
            n = svc.ok('runNetworkCheck')
            assert (n['systemProxy']['coversHttps'], n['systemProxy']['bypassAll'], n['systemProxy']['autoDetect'], n['tun']['routeError']) == (None, None, None, ''), n
            # Without TunRoute as well: whether the TUN carries the route is unknown (null), not "not routed"
            set_net({k: v for k, v in synthetic_net(tuns=['Wintun']).items() if k != 'TunRoute'})
            assert svc.ok('runNetworkCheck')['tun'] == {'detected': True, 'adapter': 'Wintun', 'routed': None, 'routeError': ''}
            set_net(None)
            listing = svc.ok('listEngines')
            assert listing['version'] == VERSION and listing['build'] is None and listing['buildBlock'] == '', listing
            # The newest engine is installed: nothing to build (a real build is checked on its own install directory below)
            err = svc.error(400, 'buildEngine')
            assert err['code'] == 'INVALID_CONFIG' and '已经装好' in err['message'], err
            # The release page opens in the default browser: exactly this address, no arguments, nothing from the interface
            count = len(lines(launches))
            assert svc.ok('openReleasePage', 'https://example.invalid/') == {'url': RELEASE_PAGE}
            assert len(lines(launches)) == count + 1 and last_launch() == {'FilePath': RELEASE_PAGE, 'Arguments': None}, last_launch()
            launches.unlink()  # later checks count browser launches from nothing
            engines = listing['engines']
            assert [(e['id'], e['exists'], e['naturalMode'], e['version'], e['check'], e['pinned']) for e in engines] == [
                ('chromium-privacy-150', True, True, VERSION, 'ok', 0),
                ('chromium-canvas-font-fixed-150', False, False, None, None, 0),
                ('chromium-canvas-fixed-150', True, False, None, 'unverified', 1),
                ('chromium', True, False, OLD_VERSION, 'mismatch', 0)], engines
            assert engines[3]['features'] == [] and len(engines[0]['features']) == 5
            zones = [z.strip() for z in (SOURCE / 'data/timezones.txt').read_text('utf-8').splitlines() if z.strip()]
            choices = svc.ok('getChoices')
            assert choices == {'timezones': zones, 'locales': sorted(LOCALES), 'brands': ['Chrome', 'Edge', '']}, {k: v[:5] for k, v in choices.items()}
            assert 'GMT' not in zones and {'UTC', 'Asia/Kolkata', 'America/New_York'} <= set(zones)
            seeds = [svc.ok('randomSeed') for _ in range(3)]
            assert all(isinstance(s, str) and s.isdigit() and 1 <= int(s) <= 2147483646 for s in seeds), seeds

            def used(exclude):
                # 其他环境实际用的文字参数（各按自己的内核判断自然模式，与 fp.ps1 Get-OtherTextParams 相同）
                return used_text(root, True, exclude)
            for seed, exclude in ((777, None), (10101, 'Account A'), (424242, 'Stored')):
                s = svc.ok('suggestIdentity', str(seed), exclude) if exclude else svc.ok('suggestIdentity', str(seed))
                assert s['hardwareConcurrency'] == new_cpu(seed), (seed, s)
                assert (s['textContrast'], s['textGamma']) == new_text(seed, used(exclude)), (seed, exclude, s)
            for bad in ('0', '01', ' 5', '5 ', '+5', '1e5', 'abc', '9223372036854775808', '', None, 5.5, [5], {'a': 1}, True):
                assert svc.error(400, 'suggestIdentity', bad)['fields'].keys() == {'seed'}, bad
            print('PASS: listProfiles returns the launcher fields as stored (new ones too, never the legacy proxy) + exact derived values + lastLaunched / lastEngine from state.json; '
                  'overview (UI language, GPUs), engines (version / check / pinned), choices, network (HTTPS coverage, * bypass, '
                  'automatic detection, route errors; null when the summary lacks them), seeds, suggestions')

            # ---------- creating ----------
            before = sorted(p.name for p in (root / 'profiles').iterdir())
            bad_fields = (
                (dict(name=''), 'name'), (dict(name='a/b'), 'name'), (dict(name='a\\b'), 'name'), (dict(name='..'), 'name'),
                (dict(name='con'), 'name'), (dict(name='COM1.txt'), 'name'), (dict(name='Shop.'), 'name'), (dict(name=' A'), 'name'),
                (dict(name='x' * 65), 'name'), (dict(name='account a'), 'name'), (dict(name='Not A Profile'), 'name'),
                (dict(name=5), 'name'), (dict(name='Shop\u0085A'), 'name'), (dict(name='a\u200bb'), 'name'), (dict(name='Shop\u202eA'), 'name'),
                (dict(name='a\u2028b'), 'name'), (dict(name='\ufeffShop'), 'name'), (dict(seed='0'), 'seed'), (dict(seed='12345 '), 'seed'), (dict(seed=[5]), 'seed'),
                (dict(timezone='UTC --no-sandbox'), 'timezone'), (dict(timezone=['UTC']), 'timezone'), (dict(lang='en US'), 'lang'),
                (dict(brand='Chrome --remote-debugging-port=9222'), 'brand'), (dict(brand='C' * 33), 'brand'), (dict(platform='android'), 'platform'),
                (dict(platform=True), 'platform'), (dict(platform='W\u0130NDOWS'), 'platform'), (dict(hardwareConcurrency=8.5), 'hardwareConcurrency'), (dict(hardwareConcurrency=True), 'hardwareConcurrency'),
                (dict(textContrast=1.5), 'textContrast'), (dict(textGamma='abc'), 'textGamma'), (dict(deviceMemory=64), 'deviceMemory'),
                (dict(canvas=1), 'canvas'), (dict(proxy='http://x.invalid'), 'proxy'), (dict(created='x'), 'created'),
                # brand whitelist (case-sensitive), kernel time zone list and language packs
                (dict(brand='Opera'), 'brand'), (dict(brand='chrome'), 'brand'), (dict(brand='EDGE'), 'brand'), (dict(brand=None, platform=5), 'platform'),
                (dict(timezone='america/new_york'), 'timezone'), (dict(timezone='Mars/Base'), 'timezone'), (dict(timezone='GMT'), 'timezone'),
                (dict(lang='en_US'), 'lang'), (dict(lang='xx-YY'), 'lang'), (dict(lang='e'), 'lang'), (dict(lang='en-US-x'), 'lang'), (dict(lang=''), 'lang'),
                # new fields
                (dict(gpu='REAL'), 'gpu'), (dict(gpu=True), 'gpu'), (dict(gpu=''), 'gpu'), (dict(fullVersion='Engine'), 'fullVersion'), (dict(fullVersion=1), 'fullVersion'),
                (dict(localProxy='http://localhost:7890'), 'localProxy'), (dict(localProxy='socks5://127.0.0.1:0'), 'localProxy'),
                (dict(localProxy='socks5://127.0.0.1:65536'), 'localProxy'), (dict(localProxy='https://127.0.0.1:7890'), 'localProxy'),
                (dict(localProxy='socks5://127.0.0.1:7890/'), 'localProxy'), (dict(localProxy='socks4://127.0.0.1:1080'), 'localProxy'),
                (dict(localProxy='http://127.0.0.1:07890'), 'localProxy'), (dict(localProxy='HTTP://127.0.0.1:7890'), 'localProxy'),
                (dict(localProxy=7890), 'localProxy'), (dict(localProxy='socks5://127.0.0.1:1080 --no-sandbox'), 'localProxy'),
                (dict(requireProxy='true'), 'requireProxy'), (dict(requireProxy=1), 'requireProxy'),
                (dict(engine='Chromium'), 'engine'), (dict(engine='..\\chromium'), 'engine'), (dict(engine=['chromium']), 'engine'),
                (dict(group='   '), 'group'), (dict(group='x' * 33), 'group'), (dict(group='a\tb'), 'group'), (dict(group=5), 'group'),
                (dict(note='x' * 501), 'note'), (dict(note='a\tb'), 'note'), (dict(note='a\rb'), 'note'), (dict(note=['x']), 'note'),
                (dict(platform='macos', gpu='real'), 'gpu'), (dict(platform='Linux', gpu='real'), 'gpu'),
                # the language pack is looked up in the engine the profile will use
                (dict(engine='chromium-canvas-fixed-150', lang='ja-JP'), 'lang'))
            base = dict(name='New One', seed='13579', platform='windows', brand='Chrome', timezone='UTC', lang='en-US')
            for change, field in bad_fields:
                err = svc.error(400, 'createProfile', {**base, **change})
                assert err['code'] == 'INVALID_CONFIG' and field in err['fields'], (change, err)
            # Names are checked code point by code point (characters outside the BMP too): invisible characters (format, Unicode
            # Default_Ignorable: zero width, combining grapheme joiner, variation selectors, Hangul fillers, tags), spaces other
            # than U+0020, private use / unassigned code points, and names not in NFC are refused, with the reason. .NET
            # Framework's Unicode tables are older than the browser's: newer characters count as unassigned on the service only
            for name, why in BAD_NAMES + SERVICE_ONLY_BAD_NAMES:
                err = svc.error(400, 'createProfile', {**base, 'name': name})
                assert set(err['fields']) == {'name'} and why in err['fields']['name'], (ascii(name), err)
            assert sorted(p.name for p in (root / 'profiles').iterdir()) == before, 'a refused name left something behind'
            # Ordinary letters, CJK (also outside the BMP), symbols, emoji .NET knows, NFC accents and ASCII spaces are fine
            for i, name in enumerate(GOOD_NAMES):
                assert svc.ok('createProfile', {**base, 'name': name, 'seed': str(14000 + i)})['name'] == name, ascii(name)
            assert {p['name'] for p in svc.ok('listProfiles')} >= set(GOOD_NAMES)
            for name in GOOD_NAMES:
                shutil.rmtree(root / 'profiles' / name)
            # Numbers: "NaN" / "Infinity" pass [double]::TryParse but are in no range; nothing is written
            for field in ('textContrast', 'textGamma', 'deviceMemory', 'hardwareConcurrency'):
                for bad in ('NaN', ' NaN ', 'Infinity', '-Infinity'):
                    assert set(svc.error(400, 'createProfile', {**base, field: bad})['fields']) == {field}, (field, bad)
            assert sorted(p.name for p in (root / 'profiles').iterdir()) == before, 'a refused number left something behind'
            hint = svc.error(400, 'createProfile', {**base, 'timezone': 'america/new_york'})['fields']['timezone']
            assert '内核不认识' in hint and '正确写法：America/New_York' in hint, hint
            assert '没有对应语言包' in svc.error(400, 'createProfile', {**base, 'lang': 'xx-YY'})['fields']['lang']
            # A bad engine does not hide a bad language (checked against the auto engine then)
            assert {'engine', 'lang'} <= set(svc.error(400, 'createProfile', {**base, 'engine': 'Chromium', 'lang': 'xx-YY'})['fields'])
            missing = svc.error(400, 'createProfile', {'name': 'New One'})['fields']
            assert {'seed', 'timezone', 'lang'} <= set(missing), missing
            assert svc.error(400, 'createProfile', 'New One')['code'] == 'INVALID_CONFIG'
            assert sorted(p.name for p in (root / 'profiles').iterdir()) == before, 'a refused create left something behind'

            expected_text = new_text(13579, used('New One'))
            created = svc.ok('createProfile', base)
            cfg = config('New One')
            assert list(cfg) == ['seed', 'platform', 'brand', 'timezone', 'lang', 'hardwareConcurrency', 'textContrast', 'textGamma',
                                 'gpu', 'fullVersion', 'created'], cfg
            assert cfg['seed'] == 13579 and cfg['hardwareConcurrency'] == new_cpu(13579), cfg
            assert (cfg['textContrast'], cfg['textGamma']) == expected_text and re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d', cfg['created'])
            assert cfg['gpu'] == 'real' and cfg['fullVersion'] == 'engine', cfg
            assert created['name'] == 'New One' and created['seed'] == '13579' and created['running'] is False and created['gpu'] == 'real'
            assert created['lastLaunched'] is None and created['lastEngine'] is None
            mac = svc.ok('createProfile', dict(name='Mac New', seed='2468', platform='MacOS', brand='', timezone='Asia/Tokyo', lang='ja-JP',
                                               canvas='NOISE', deviceMemory='8', hardwareConcurrency=16, textContrast=0.5, textGamma=1.25))
            cfg = config('Mac New')
            assert cfg['platform'] == 'macos' and cfg['brand'] == '' and 'hardwareConcurrency' not in cfg, cfg
            assert cfg['canvas'] == 'noise' and cfg['deviceMemory'] == 8 and (cfg['textContrast'], cfg['textGamma']) == (0.5, 1.25), cfg
            assert 'gpu' not in cfg and cfg['fullVersion'] == 'engine', cfg
            assert mac['platform'] == 'macos'
            svc.ok('createProfile', dict(name='方括号[2]', seed='97531', timezone='UTC', lang='zh-CN'))
            assert config('方括号[2]')['platform'] == 'windows' and config('方括号[2]')['brand'] == 'Chrome' and config('方括号[2]')['gpu'] == 'real'
            # Every new field at once; group trimmed, note \r\n → \n
            full = svc.ok('createProfile', dict(name='Full New', seed='24680', platform='', brand='Edge', timezone='Asia/Calcutta', lang='pt-AO',
                                                gpu='seed', fullVersion='seed', localProxy='http://127.0.0.1:7890', requireProxy=True,
                                                engine='chromium', group='  店铺 A  ', note='第一行\r\n第二行\n' + 'x' * 10))
            cfg = config('Full New')
            assert list(cfg) == ['seed', 'platform', 'brand', 'timezone', 'lang', 'hardwareConcurrency', 'textContrast', 'textGamma',
                                 'gpu', 'fullVersion', 'engine', 'localProxy', 'requireProxy', 'group', 'note', 'created'], cfg
            assert (cfg['platform'], cfg['brand'], cfg['gpu'], cfg['fullVersion'], cfg['engine']) == ('', 'Edge', 'seed', 'seed', 'chromium'), cfg
            assert cfg['localProxy'] == 'http://127.0.0.1:7890' and cfg['requireProxy'] is True, cfg
            assert cfg['group'] == '店铺 A' and cfg['note'] == '第一行\n第二行\n' + 'x' * 10, cfg
            assert full['group'] == '店铺 A' and full['engine'] == 'chromium' and full['requireProxy'] is True
            # '' / false / null mean "not set" for the optional fields; Linux gets no gpu; local platform gets the real GPU
            svc.ok('createProfile', dict(name='Blank New', seed='11223', platform='linux', timezone='Etc/UTC', lang='en', localProxy='', engine='',
                                         group='', note='', requireProxy=False, gpu=None, fullVersion=None, canvas=''))
            assert list(config('Blank New')) == ['seed', 'platform', 'brand', 'timezone', 'lang', 'hardwareConcurrency', 'textContrast',
                                                 'textGamma', 'fullVersion', 'created'], config('Blank New')
            svc.ok('createProfile', dict(name='Local New', seed='11224', platform='', timezone='UTC', lang='en-US'))
            assert config('Local New')['gpu'] == 'real'
            # A note of 501 characters that is 500 after \r\n → \n is fine
            svc.ok('createProfile', dict(name='Long Note', seed='11225', timezone='UTC', lang='en-US', note='n' * 499 + '\r\n'))
            assert config('Long Note')['note'] == 'n' * 499 + '\n'
            # Pinned engine: its own language packs; a pinned engine that is not installed can only be format-checked
            svc.ok('createProfile', dict(name='Pinned Fixed', seed='11226', timezone='UTC', lang='en-GB', engine='chromium-canvas-fixed-150'))
            svc.ok('createProfile', dict(name='Pinned Missing', seed='11227', timezone='UTC', lang='ja-JP', engine='chromium-canvas-font-fixed-150'))
            assert config('Pinned Missing')['engine'] == 'chromium-canvas-font-fixed-150'
            err = svc.error(400, 'createProfile', dict(name='Pinned Missing 2', seed='11228', timezone='UTC', lang='ja_JP',
                                                       engine='chromium-canvas-font-fixed-150'))
            assert set(err['fields']) == {'lang'} and not (root / 'profiles/Pinned Missing 2').exists(), err
            print('PASS: createProfile stores exactly the launcher fields (generated CPU / text, gpu real + fullVersion engine by default, '
                  'macOS / Linux rules, new fields normalised); every bad field (brand whitelist, kernel time zones and language packs) is refused without leaving files')

            # ---------- updating ----------
            stored = (root / 'profiles/Account A/fingerprint.json').read_bytes()
            for patch, field in ((dict(brand='Chrome --no-sandbox'), 'brand'), (dict(platform='windows\n'), 'platform'),
                                 (dict(timezone=None), 'timezone'), (dict(seed=None), 'seed'), (dict(seed='5\u0000'), 'seed'),
                                 (dict(name='Renamed'), 'name'), (dict(proxy=None), 'proxy'), (dict(lang=['en-US', '--x']), 'lang'),
                                 (dict(brand='Opera'), 'brand'), (dict(timezone='Mars/Base'), 'timezone'), (dict(lang='xx-YY'), 'lang'),
                                 (dict(gpu='Real'), 'gpu'), (dict(engine='chromium-privacy-150 '), 'engine'), (dict(group='x' * 33), 'group'),
                                 (dict(note='\u0007'), 'note'), (dict(localProxy='socks5://127.0.0.1'), 'localProxy'), (dict(requireProxy='no'), 'requireProxy'),
                                 (dict(lastLaunched=None), 'lastLaunched'), (dict(running=False), 'running')):
                err = svc.error(400, 'updateProfile', 'Account A', patch)
                assert field in err['fields'], (patch, err)
            assert (root / 'profiles/Account A/fingerprint.json').read_bytes() == stored, 'a refused update rewrote the file'
            assert svc.error(404, 'updateProfile', 'Nobody', {'lang': 'en-US'})['code'] == 'NOT_FOUND'
            assert svc.error(404, 'updateProfile', '..', {'lang': 'en-US'})['code'] == 'NOT_FOUND'
            assert svc.error(404, 'updateProfile', 'Not A Profile', {'lang': 'en-US'})['code'] == 'NOT_FOUND'
            running('Account A')
            assert svc.error(409, 'updateProfile', 'Account A', {'lang': 'de-DE'})['code'] == 'RUNNING'
            running()
            updated = svc.ok('updateProfile', 'Account A', dict(lang='de-DE', timezone='Europe/Berlin', canvas='noise', deviceMemory=4,
                                                                 name='Account A', textContrast='', platform='LINUX'))
            cfg = config('Account A')
            assert cfg['lang'] == 'de-DE' and cfg['timezone'] == 'Europe/Berlin' and cfg['canvas'] == 'noise' and cfg['deviceMemory'] == 4
            assert cfg['platform'] == 'linux' and cfg['proxy'] == 'http://legacy.invalid:9000' and 'textContrast' not in cfg, cfg
            assert updated['lang'] == 'de-DE' and 'proxy' not in updated, updated
            svc.ok('updateProfile', 'Account A', dict(canvas=None, deviceMemory=None, platform='windows', seed='424242',
                                                      hardwareConcurrency=new_cpu(424242), textContrast=0.71, textGamma=1.45))
            cfg = config('Account A')
            assert 'canvas' not in cfg and 'deviceMemory' not in cfg and cfg['seed'] == 424242 and cfg['textGamma'] == 1.45, cfg
            svc.ok('updateProfile', 'Shop[1]', dict(lang='fr-FR'))
            assert config('Shop[1]')['lang'] == 'fr-FR'
            assert svc.error(400, 'updateProfile', 'Broken', {'lang': 'en-US'})['code'] == 'INVALID_CONFIG'
            assert svc.error(400, 'updateProfile', 'Broken', {'group': 'x'})['code'] == 'INVALID_CONFIG'

            # Group / note only: allowed while running (the launcher never reads them); anything else is still refused
            svc.ok('createProfile', dict(name='Meta', seed='12121', timezone='UTC', lang='en-US'))
            meta = config('Meta')
            running('Meta')
            got = svc.ok('updateProfile', 'Meta', dict(group=' 运营 ', note='a\r\nb', name='Meta'))
            assert config('Meta') == {**meta, 'group': '运营', 'note': 'a\nb'}, config('Meta')
            assert got['running'] is True and got['group'] == '运营' and got['note'] == 'a\nb', got
            for patch in (dict(group='x', lang='de-DE'), dict(engine='chromium'), dict(note='x', seed='5'), {}, dict(name='Other', group='x'),
                          dict(gpu=None), dict(group='x', proxy=None)):
                assert svc.error(409, 'updateProfile', 'Meta', patch)['code'] == 'RUNNING', patch
            assert svc.error(400, 'updateProfile', 'Meta', dict(note='a\tb'))['fields'].keys() == {'note'}
            assert config('Meta') == {**meta, 'group': '运营', 'note': 'a\nb'}, config('Meta')
            svc.ok('updateProfile', 'Meta', dict(group=None, note=''))
            assert config('Meta') == meta, config('Meta')
            running()
            # '' deletes the optional new fields; requireProxy keeps an explicit false
            svc.ok('updateProfile', 'Meta', dict(localProxy='socks5://127.0.0.1:1080', engine='chromium-privacy-150', requireProxy=True, group='g'))
            cfg = config('Meta')
            assert (cfg['localProxy'], cfg['engine'], cfg['requireProxy'], cfg['group']) == ('socks5://127.0.0.1:1080', 'chromium-privacy-150', True, 'g')
            svc.ok('updateProfile', 'Meta', dict(localProxy='', engine='', requireProxy=None, group=''))
            assert not {'localProxy', 'engine', 'requireProxy', 'group'} & set(config('Meta')), config('Meta')
            svc.ok('updateProfile', 'Meta', dict(requireProxy=False))
            assert config('Meta')['requireProxy'] is False
            hint = svc.error(400, 'updateProfile', 'Meta', dict(timezone='asia/tokyo'))['fields']['timezone']
            assert '正确写法：Asia/Tokyo' in hint, hint
            svc.ok('updateProfile', 'Meta', dict(brand='Edge'))
            svc.ok('updateProfile', 'Meta', dict(brand=''))
            assert config('Meta')['brand'] == ''
            # gpu real cannot go with macOS / Linux, whichever side changes
            assert svc.error(400, 'updateProfile', 'Meta', dict(platform='macos'))['fields'].keys() == {'gpu'}
            svc.ok('updateProfile', 'Meta', dict(platform='macos', gpu=None))
            cfg = config('Meta')
            assert cfg['platform'] == 'macos' and 'gpu' not in cfg, cfg
            assert svc.error(400, 'updateProfile', 'Meta', dict(gpu='real'))['fields'].keys() == {'gpu'}
            svc.ok('updateProfile', 'Meta', dict(gpu='seed'))
            svc.ok('updateProfile', 'Meta', dict(platform='windows', gpu='real'))
            # The language must have a pack in the engine the profile will use, also when only the engine changes
            svc.ok('updateProfile', 'Meta', dict(lang='ja-JP'))
            err = svc.error(400, 'updateProfile', 'Meta', dict(engine='chromium-canvas-fixed-150'))
            assert set(err['fields']) == {'engine'} and 'ja-JP' in err['message'] and 'chromium-canvas-fixed-150' in err['message'], err
            assert set(svc.error(400, 'updateProfile', 'Meta', dict(engine='chromium-canvas-fixed-150', lang='ja'))['fields']) == {'lang'}
            assert set(svc.error(400, 'updateProfile', 'Meta', dict(engine='Chromium', lang='xx-YY'))['fields']) == {'engine', 'lang'}
            svc.ok('updateProfile', 'Meta', dict(engine='chromium-canvas-fixed-150', lang='en-GB'))
            assert set(svc.error(400, 'updateProfile', 'Meta', dict(lang='fil'))['fields']) == {'lang'}
            svc.ok('updateProfile', 'Meta', dict(engine='chromium-canvas-font-fixed-150', lang='fil'))  # not installed: format only
            svc.ok('updateProfile', 'Meta', dict(engine=None, lang='fil'))  # the auto engine has fil
            cfg = config('Meta')
            assert 'engine' not in cfg and cfg['lang'] == 'fil', cfg
            # Keys the launcher reads case-insensitively count with their real value; an old brand stays when not touched
            write_profile('Odd Pin', {'seed': 13131, 'platform': 'windows', 'brand': 'Opera', 'timezone': 'UTC', 'lang': 'en-US',
                                      'Engine': 'chromium-canvas-fixed-150', 'GPU': 'real'})
            assert set(svc.error(400, 'updateProfile', 'Odd Pin', dict(lang='ja-JP'))['fields']) == {'lang'}
            assert set(svc.error(400, 'updateProfile', 'Odd Pin', dict(platform='linux'))['fields']) == {'gpu'}
            svc.ok('updateProfile', 'Odd Pin', dict(group='旧品牌'))
            assert config('Odd Pin')['brand'] == 'Opera' and config('Odd Pin')['group'] == '旧品牌'
            shutil.rmtree(root / 'profiles/Odd Pin')
            print('PASS: updateProfile changes only the given keys (null / \'\' delete, unknown keys kept), group / note even while running, '
                  'refuses bad values (gpu vs platform, language packs of the engine in use), renames, running and unknown environments')

            # ---------- launching ----------
            assert not launches.exists()
            result = svc.ok('launchProfile', 'Account A')
            assert result['name'] == 'Account A' and isinstance(result['warnings'], list), result
            launch = last_launch()
            args = launch['Arguments']
            assert launch['FilePath'] == str(chrome)
            assert '--fingerprint=424242' in args and f'--user-data-dir="{root / "profiles/Account A/data"}"' in args, args
            assert '--disable-spoofing=canvas,audio,clientrects' in args and '--text-contrast=0.71' in args and '--text-gamma=1.45' in args, args
            assert not any(a.startswith('--load-extension') for a in args) and '--' not in args
            # A profile without the new fields launches exactly as before (no gpu token, no brand version, no proxy)
            assert args == launch_args(root, 'Account A', config('Account A'), 'chromium-privacy-150'), args
            prefs = json.loads((root / 'profiles/Account A/data/Default/Preferences').read_text('utf-8'))
            assert prefs['webrtc']['ip_handling_policy'] == 'disable_non_proxied_udp'
            twin = svc.ok('createProfile', dict(name='Twin', seed='31337', timezone='UTC', lang='en-US', textContrast=0.71, textGamma=1.45))
            assert twin['textContrast'] == 0.71
            warned = svc.ok('launchProfile', 'Twin')['warnings']
            assert any('文字渲染参数相同' in w and 'Account A' in w for w in warned), warned
            with_url = svc.ok('launchProfile', 'Shop[1]', {'url': ['https://claude.ai/', 'https://example.invalid/x?a=b']})
            args = last_launch()['Arguments']
            assert args[-3:] == ['--', 'https://claude.ai/', 'https://example.invalid/x?a=b'] and with_url['name'] == 'Shop[1]', args
            count = len(lines(launches))
            for opts in ({'url': '--remote-debugging-port=9222'}, {'url': ['https://a.example/ --no-sandbox']}, {'url': ['']},
                         {'url': [5]}, {'url': 'https://a.example/"x'}, {'other': 1}, 'https://claude.ai/',
                         {'url': '\\\\attacker.example\\share\\a.html'}, {'url': 'file:///C:/Windows/win.ini'}, {'url': 'data:text/html,x'},
                         {'url': 'chrome://settings'}, {'url': 'javascript:alert(1)'}, {'url': 'http://'}, {'url': 'ftp://a.example/'},
                         {'url': ['https://ok.example/', '//attacker.example/x']},
                         # check: true only, and never together with url (even an empty list)
                         {'check': True, 'url': 'https://claude.ai/'}, {'check': True, 'url': []}, {'check': False}, {'check': 'true'},
                         {'check': 1}, {'check': [True]}, {'check': True, 'other': None}, ['check']):
                assert svc.error(400, 'launchProfile', 'Noise', opts)['code'] == 'INVALID_URL', opts
            assert svc.error(400, 'launchProfile', 'Bad Seed')['code'] == 'INVALID_CONFIG'
            assert svc.error(400, 'launchProfile', 'Bad Seed', {'check': True})['code'] == 'INVALID_CONFIG'
            assert svc.error(400, 'launchProfile', 'Broken')['code'] == 'INVALID_CONFIG'
            assert svc.error(404, 'launchProfile', 'Nobody')['code'] == 'NOT_FOUND' and not (root / 'profiles/Nobody').exists()
            running('Noise')
            assert svc.error(409, 'launchProfile', 'Noise')['code'] == 'RUNNING'
            assert svc.error(409, 'launchProfile', 'Noise', {'check': True})['code'] == 'RUNNING'
            running()
            assert len(lines(launches)) == count, 'a refused launch started a browser'
            assert not (root / 'profiles/Noise/data').exists(), 'a refused launch wrote Preferences'
            assert not (root / 'profiles/Noise/state.json').exists(), 'a refused launch wrote state.json'
            for name in PROFILES:
                if name not in ('Account A', 'Shop[1]'):
                    assert (root / 'profiles' / name / 'fingerprint.json').read_bytes() == original[name], f'{name} changed'
            print('PASS: launchProfile runs the launcher path (same switches, Preferences, twin warning, URLs after --); bad options, configs, running and unknown environments never start a browser')

            # ---------- launching: new fields, state.json, refusals with 409, the offline check page ----------
            svc.ok('createProfile', dict(name='Gpu Real', seed='86420', timezone='America/New_York', lang='en-US'))
            cfg = config('Gpu Real')
            started = time.time() * 1000
            svc.ok('launchProfile', 'Gpu Real')
            launch = last_launch()
            assert launch['FilePath'] == str(chrome) and launch['Arguments'] == launch_args(root, 'Gpu Real', cfg, 'chromium-privacy-150'), launch
            assert '--disable-spoofing=canvas,audio,clientrects,gpu' in launch['Arguments'], launch
            assert f'--fingerprint-brand-version={VERSION}' in launch['Arguments'], launch
            state = json.loads((root / 'profiles/Gpu Real/state.json').read_text('utf-8'))
            assert list(state) == ['lastLaunched', 'engine', 'engineVersion'] and state['engine'] == 'chromium-privacy-150' and state['engineVersion'] == VERSION, state
            assert started - 5000 <= state['lastLaunched'] <= time.time() * 1000 + 5000, state
            p = listed('Gpu Real')
            assert (p['lastLaunched'], p['lastEngine']) == (state['lastLaunched'], 'chromium-privacy-150'), p
            # The offline check page: file URL of <install>/check/index.html (escaped by [Uri]) + #e=base64url(UTF-8 JSON Expected)
            svc.ok('launchProfile', 'Gpu Real', {'check': True, 'url': None})
            args = last_launch()['Arguments']
            page, expected = decode_expected(args[-1])
            assert args == launch_args(root, 'Gpu Real', cfg, 'chromium-privacy-150', urls=(args[-1],)), args
            assert args[-1] == check_url(root, args[-1].split('#e=', 1)[1]) and page.startswith('file:///C:/') and ' ' not in args[-1], args[-1]
            assert '%20%23%25%E6%B5%8B%E8%AF%95-' in page, page
            assert list(expected) == EXPECTED_KEYS and expected == expected_for(cfg, 'chromium-privacy-150'), (expected, expected_for(cfg, 'chromium-privacy-150'))
            assert expected['gpu'] == 'real' and expected['webgl'] is None and expected['fullVersion'] == VERSION, expected
            b64 = args[-1].split('#e=', 1)[1]
            raw_expected = base64.urlsafe_b64decode(b64 + '=' * (-len(b64) % 4)).decode('utf-8')
            assert '86420' not in raw_expected and 'Gpu Real' not in raw_expected and '"seed"' not in raw_expected, raw_expected
            # Seed GPU profile, local platform, Edge, noise, fixed memory, local proxy: every Expected field from the same config
            port = free_port()
            write_profile('Seed Gpu', dict(seed=1300013, platform='', brand='Edge', timezone='Asia/Calcutta', lang='pt-AO', canvas='noise',
                                           deviceMemory=8, gpu='seed', fullVersion='engine', localProxy=f'socks5://127.0.0.1:{port}'))
            set_ports(port)
            warnings = svc.ok('launchProfile', 'Seed Gpu', {'check': True})['warnings']
            args = last_launch()['Arguments']
            page, expected = decode_expected(args[-1])
            assert args == launch_args(root, 'Seed Gpu', config('Seed Gpu'), 'chromium-privacy-150', urls=(args[-1],)), args
            assert expected == expected_for(config('Seed Gpu'), 'chromium-privacy-150'), expected
            assert expected['webgl'] and expected['webgl']['vendor'] and expected['fullVersion'] is None and expected['localProxy'] == f'socks5://127.0.0.1:{port}'
            assert expected['text'] is None and expected['canvas'] == 'noise' and expected['deviceMemory'] == 8, expected
            assert lines(port_log)[-1] == str(port)
            # A missing check page is reported, nothing starts
            (root / 'check/index.html').rename(root / 'check/index.html.away')
            refused(404, 'NOT_FOUND', 'Gpu Real', {'check': True}, before=True)
            (root / 'check/index.html.away').rename(root / 'check/index.html')
            assert svc.ok('launchProfile', 'Gpu Real', {'check': None})['name'] == 'Gpu Real' and '--' not in last_launch()['Arguments']

            # Local proxy port: checked first (PROXY_DOWN, fail closed), then --proxy-server as the last switch, no
            # system proxy / TUN warnings, and a warning when another running profile has the same exit
            set_net(synthetic_net())
            port = free_port()
            write_profile('Local Proxy', dict(seed=91919, platform='windows', brand='Chrome', timezone='UTC', lang='en-US',
                                              localProxy=f'socks5://127.0.0.1:{port}', gpu='real', fullVersion='engine'))
            set_ports()
            err = refused(409, 'PROXY_DOWN', 'Local Proxy')
            assert str(port) in err['message'] and lines(port_log)[-1] == str(port), err
            err = refused(409, 'PROXY_DOWN', 'Local Proxy', {'check': True})
            set_ports(port)
            procs.write_text(f'"{chrome}" --user-data-dir="{root / "profiles/Twin/data"}" --proxy-server=socks5://127.0.0.1:{port} --lang=en-US\n'
                             f'"{chrome}" --user-data-dir="{root / "profiles/Noise/data"}" --proxy-server=socks5://127.0.0.1:{port + 1}', encoding='utf-8')
            warnings = svc.ok('launchProfile', 'Local Proxy')['warnings']
            args = last_launch()['Arguments']
            assert args == launch_args(root, 'Local Proxy', config('Local Proxy'), 'chromium-privacy-150'), args
            assert args[-1] == f'--proxy-server=socks5://127.0.0.1:{port}', args
            assert any('与正在运行的「Twin」共用出口' in w for w in warnings) and not any('Noise' in w for w in warnings), warnings
            assert not any('可能直连' in w for w in warnings), warnings
            running()
            # The general warning names the reasons (fp.ps1 Get-FpDirectRisk): no proxy at all, a TUN that does not carry
            # the route to the internet; an IPv6 bypass keeps its own warning only
            pac = synthetic_net(pac=True)['PacUrl']
            r_tailscale = 'TUN 网卡 Tailscale 没有接管访问外网的路由（例如 Tailscale、ZeroTier 只接管组网流量）'
            assert '当前流量可能直连：没有检测到系统代理、PAC 或 TUN。' in svc.ok('launchProfile', 'Gpu Real')['warnings']
            set_net(synthetic_net(tuns=['Tailscale'], tun_route=False))
            assert f'当前流量可能直连：{r_tailscale}。' in svc.ok('launchProfile', 'Gpu Real')['warnings']
            set_net(synthetic_net(tuns=['Clash'], ipv6=['WLAN']))
            warnings = svc.ok('launchProfile', 'Gpu Real')['warnings']
            assert any('IPv6 默认路由走网卡 WLAN' in w for w in warnings) and not any('可能直连' in w for w in warnings), warnings

            # requireProxy: a system proxy counts only when it covers HTTPS, has no PAC and no * bypass; a TUN only when it
            # carries the route to the internet (checked) and IPv6 does not go around it. Anything else answers 409 NO_PROXY
            # with every reason (fp.ps1 Get-FpDirectRisk), and nothing starts
            write_profile('Need Proxy', dict(seed=92929, platform='windows', brand='Chrome', timezone='UTC', lang='en-US', requireProxy=True))
            r_ipv6 = 'IPv6 默认路由走网卡 WLAN，没有经过 TUN：支持 IPv6 的网站会看到真实 IPv6。请在代理软件开启 IPv6 接管，或在该网卡关闭 IPv6'
            r_pac = f'设置了 PAC 自动代理（{pac}）：Chromium 优先按 PAC 脚本决定，脚本可能对网站返回 DIRECT，手动代理只在取不到脚本时才用'
            incomplete = {k: v for k, v in synthetic_net(system=True).items() if k not in ('ProxyHttps', 'ProxyBypassAll')}
            for net_state, opts, reasons in (
                    (synthetic_net(), (), ['没有检测到系统代理、PAC 或 TUN']),
                    (synthetic_net(pac=True), (), [f'只有 PAC 自动代理（{pac}）：脚本可能对网站返回 DIRECT，代理软件没开、取不到脚本时 Chromium 也会直连']),
                    (synthetic_net(tuns=['Tailscale'], tun_route=False), ({'check': True},), [r_tailscale]),
                    (synthetic_net(tuns=['Clash'], ipv6=['WLAN']), (), [r_ipv6]),
                    (synthetic_net(system=True, pac=True), (), [r_pac]),
                    (synthetic_net(system=True, ProxyServer='http=127.0.0.1:7890'), (),
                     ['系统代理（http=127.0.0.1:7890）只有按协议的条目，没有 https= 或 socks=：HTTPS 网站会直连']),
                    (synthetic_net(system=True, ProxyServer='ftp=127.0.0.1:7890'), (),
                     ['系统代理（ftp=127.0.0.1:7890）只有按协议的条目，没有 https= 或 socks=：HTTPS 网站会直连']),
                    (synthetic_net(system=True, ProxyBypassAll=True), (), ['系统代理的例外列表里有 *：所有网站都不走代理']),
                    (synthetic_net(tuns=['Clash'], tun_route=False, TunRouteError='Find-NetRoute 不可用'), (),
                     ['无法确认 TUN 网卡 Clash 是否接管访问外网的路由（Find-NetRoute 不可用）']),
                    (synthetic_net(system=True, pac=True, tuns=['Tailscale'], tun_route=False), (), [r_pac, r_tailscale]),
                    (incomplete, (), ['网络摘要不完整，无法确认有没有代理'])):
                set_net(net_state)
                message = refused(409, 'NO_PROXY', 'Need Proxy', *opts)['message']
                assert message == '按设置不打开：' + '；'.join(reasons), (net_state, message)
            for net_state in (synthetic_net(tuns=['Clash']), synthetic_net(system=True, tuns=['Clash'], ipv6=['WLAN']),
                              synthetic_net(system=True, ProxyServer='http=127.0.0.1:7890;socks=127.0.0.1:7891'),
                              synthetic_net(system=True, ProxyServer='http=127.0.0.1:7890;https=127.0.0.1:7890'),
                              synthetic_net(system=True, pac=True, tuns=['Clash'])):
                set_net(net_state)
                svc.ok('launchProfile', 'Need Proxy')
            set_net(None)

            # Pinned engines: not installed → ENGINE_MISSING (no fallback); manifest mismatch → ENGINE_MISMATCH;
            # a pinned engine's own version goes into --fingerprint-brand-version; no version → refused
            refused(409, 'ENGINE_MISSING', 'Pinned Missing')
            write_profile('On Chromium', dict(seed=93939, platform='windows', brand='Chrome', timezone='UTC', lang='en-US',
                                              engine='chromium', fullVersion='engine', gpu='real'))
            refused(409, 'ENGINE_MISMATCH', 'On Chromium')
            write_manifest(root, 'chromium', engine_id='chromium-privacy-150')
            refused(409, 'ENGINE_MISMATCH', 'On Chromium')
            # Right id and size, but the original build has no recipe (tools\repair_canvas.py never builds it): still refused
            write_manifest(root, 'chromium')
            refused(409, 'ENGINE_MISMATCH', 'On Chromium')
            (root / 'chromium/fp-engine.json').unlink()
            warnings = svc.ok('launchProfile', 'On Chromium')['warnings']
            launch = last_launch()
            assert launch['FilePath'] == str(root / 'chromium/chrome.exe'), launch
            assert launch['Arguments'] == launch_args(root, 'On Chromium', config('On Chromium'), 'chromium', version=OLD_VERSION), launch
            assert f'--fingerprint-brand-version={OLD_VERSION}' in launch['Arguments'] and '--disable-spoofing=canvas,gpu' in launch['Arguments']
            assert any('固定使用原版内核' in w for w in warnings), warnings
            assert listed('On Chromium')['lastEngine'] == 'chromium'
            err = svc.error(400, 'launchProfile', 'Full')
            assert err['code'] == 'INVALID_CONFIG' and 'chromium-canvas-fixed-150' in err['message'] and '版本' in err['message'], err
            write_profile('Fixed Edge', dict(seed=94949, platform='windows', brand='Edge', timezone='UTC', lang='en-US',
                                             engine='chromium-canvas-fixed-150', fullVersion='engine'))
            svc.ok('launchProfile', 'Fixed Edge')
            launch = last_launch()
            assert launch['FilePath'] == str(root / 'chromium-canvas-fixed-150/chrome.exe')
            assert launch['Arguments'] == launch_args(root, 'Fixed Edge', config('Fixed Edge'), 'chromium-canvas-fixed-150', version=None), launch
            assert json.loads((root / 'profiles/Fixed Edge/state.json').read_text('utf-8'))['engineVersion'] is None
            # Last opened with another engine → warning; old brand → warning; hand-edited time zone / language off the kernel lists → refused
            assert any('上次用 chromium 打开，这次用 chromium-privacy-150' in w for w in svc.ok('launchProfile', 'Mac')['warnings'])
            write_profile('Legacy Brand', dict(seed=95959, platform='windows', brand='Opera', timezone='UTC', lang='en-US'))
            assert any('内核不识别品牌 Opera' in w for w in svc.ok('launchProfile', 'Legacy Brand')['warnings'])
            assert '--fingerprint-brand=Opera' in last_launch()['Arguments']
            write_profile('Bad Zone', dict(seed=96969, platform='windows', brand='Chrome', timezone='Mars/Base', lang='en-US'))
            assert '内核不认识' in refused(400, 'INVALID_CONFIG', 'Bad Zone')['message']
            write_profile('Bad Lang', dict(seed=97979, platform='windows', brand='Chrome', timezone='UTC', lang='xx-YY'))
            assert '语言包' in refused(400, 'INVALID_CONFIG', 'Bad Lang', {'check': True})['message']
            write_profile('Bad Gpu', dict(seed=98989, platform='linux', brand='Chrome', timezone='UTC', lang='en-US', gpu='real'))
            refused(400, 'INVALID_CONFIG', 'Bad Gpu')
            pins = {e['id']: e['pinned'] for e in svc.ok('listEngines')['engines']}
            assert pins == {'chromium-privacy-150': 0, 'chromium-canvas-font-fixed-150': 1, 'chromium-canvas-fixed-150': 3, 'chromium': 2}, pins
            print('PASS: launches with gpu / fullVersion / localProxy match the launcher replica; state.json gives lastLaunched / lastEngine; '
                  'PROXY_DOWN / NO_PROXY / ENGINE_MISSING / ENGINE_MISMATCH answer 409 without starting anything; '
                  'check: true opens file:///…/check/index.html#e=<Expected> (escaped path, exact Expected)')

            # ---------- configs that are not JSON objects, odd key case, nested legacy values ----------
            weird = {'Empty': b'', 'Blank': b'   \r\n', 'Null': b'null', 'Zero': b'0', 'False': b'false', 'List': b'[]', 'Text': b'"x"'}
            for name, content in weird.items():
                (root / 'profiles' / name).mkdir()
                (root / 'profiles' / name / 'fingerprint.json').write_bytes(content)
            (root / 'profiles/Odd Case').mkdir()
            (root / 'profiles/Odd Case/fingerprint.json').write_text(json.dumps(dict(
                seed=70707, platform='windows', brand='Chrome', Timezone='Asia/Tokyo', lang='en-US', Canvas='noise',
                Engine='chromium-privacy-150', Group='旧写法')), encoding='utf-8')
            nested = [{'a': {'b': {'c': [1, {'d': 2}]}}}]
            (root / 'profiles/Nested').mkdir()
            (root / 'profiles/Nested/fingerprint.json').write_text(json.dumps(dict(
                seed=80808, platform='windows', brand='Chrome', timezone='UTC', lang='en-US', legacy=nested)), encoding='utf-8')
            profiles = {p['name']: p for p in svc.ok('listProfiles')}
            for name in weird:
                p = profiles[name]
                assert p.get('configError') and 'seed' not in p and 'Length' not in p and 'value' not in p, (name, p)
            odd = profiles['Odd Case']
            assert odd['timezone'] == 'Asia/Tokyo' and odd['canvas'] == 'noise' and 'Timezone' not in odd and 'Canvas' not in odd, odd
            assert odd['engine'] == 'chromium-privacy-150' and odd['group'] == '旧写法' and 'Engine' not in odd and 'Group' not in odd, odd
            assert {e['id']: e['pinned'] for e in svc.ok('listEngines')['engines']}['chromium-privacy-150'] == 1
            count = len(lines(launches))
            for name, content in weird.items():
                assert svc.error(400, 'launchProfile', name)['code'] == 'INVALID_CONFIG', name
                assert svc.error(400, 'launchProfile', name, {'check': True})['code'] == 'INVALID_CONFIG', name
                assert svc.error(400, 'updateProfile', name, {'lang': 'en-US'})['code'] == 'INVALID_CONFIG', name
                assert (root / 'profiles' / name / 'fingerprint.json').read_bytes() == content, f'{name} was rewritten'
                assert not (root / 'profiles' / name / 'data').exists(), f'{name} got a browser profile'
            assert len(lines(launches)) == count, 'a config that is not an object was launched'
            svc.ok('updateProfile', 'Nested', {'lang': 'fr-FR'})
            assert config('Nested')['legacy'] == nested and config('Nested')['lang'] == 'fr-FR', config('Nested')
            svc.ok('launchProfile', 'Odd Case')
            args = last_launch()['Arguments']
            assert '--timezone=Asia/Tokyo' in args and not any(a.startswith('--text-contrast') for a in args), args
            for name in [*weird, 'Odd Case', 'Nested']:
                shutil.rmtree(root / 'profiles' / name)
            print('PASS: configs that are not JSON objects are flagged and never launched or rewritten; odd key case shows what the launcher uses; nested legacy values survive an update')

            # ---------- hand-edited non-finite numbers; unreadable configs never echo the file ----------
            # PS 5.1 reads bare NaN / Infinity and would write them back out: the list must stay strict JSON (Service.api
            # parses like res.json()), the values count as invalid (null), and the export refuses them
            (root / 'profiles/Hand NaN').mkdir()
            (root / 'profiles/Hand NaN/fingerprint.json').write_text(
                '{"seed": 77001, "platform": "windows", "brand": "Chrome", "timezone": "UTC", "lang": "en-US", "textContrast": NaN, '
                '"textGamma": Infinity, "deviceMemory": -Infinity, "hardwareConcurrency": 8, "note": [NaN, 1, {"x": Infinity}]}', encoding='utf-8')
            p = listed('Hand NaN')
            assert (p['textContrast'], p['textGamma'], p['deviceMemory'], p['hardwareConcurrency']) == (None, None, None, 8), p
            assert p['note'] == [None, 1, {'x': None}] and 'configError' not in p, p
            err = svc.error(400, 'exportProfiles', ['Hand NaN'])
            assert all(f in err['message'] for f in ('textContrast', 'textGamma', 'deviceMemory', 'note')), err
            got = svc.ok('updateProfile', 'Hand NaN', {'group': '手改'})
            assert got['group'] == '手改' and got['textContrast'] is None, got
            stored = (root / 'profiles/Hand NaN/fingerprint.json').read_text('utf-8')
            assert 'NaN' in stored and '"group"' in stored, 'the other hand-edited keys are kept as they are'
            for field, bad in (('textContrast', 'NaN'), ('textGamma', 'Infinity'), ('deviceMemory', ' NaN ')):
                assert set(svc.error(400, 'updateProfile', 'Shop[1]', {field: bad})['fields']) == {field}, (field, bad)
            assert 'textContrast' not in config('Shop[1]')
            shutil.rmtree(root / 'profiles/Hand NaN')
            # A config with a syntax error and a legacy proxy with credentials: PS 5.1 puts the whole file into its parse
            # error; no answer may carry it
            (root / 'profiles/Legacy Pw').mkdir()
            (root / 'profiles/Legacy Pw/fingerprint.json').write_text(
                '{"seed": 77101, "platform": "windows" "proxy": "http://alice:S3CRET-PW@203.0.113.7:8080", "timezone": "UTC", "lang": "en-US"}',
                encoding='utf-8')

            def no_secret(value):
                text = json.dumps(value, ensure_ascii=False)
                assert 'S3CRET-PW' not in text and 'alice' not in text, text
                return value
            assert no_secret(listed('Legacy Pw'))['configError'], listed('Legacy Pw')
            no_secret(svc.ok('listProfiles'))
            for method, args, status in (('updateProfile', ('Legacy Pw', {'group': 'x'}), 400), ('updateProfile', ('Legacy Pw', {'lang': 'de-DE'}), 400),
                                         ('exportProfiles', (['Legacy Pw'],), 400), ('launchProfile', ('Legacy Pw',), 400),
                                         ('launchProfile', ('Legacy Pw', {'check': True}), 400)):
                assert no_secret(svc.error(status, method, *args))['code'] == 'INVALID_CONFIG', (method, args)
            for method, args in (('pinProfiles', (['Legacy Pw'], 'chromium')), ('updateProfiles', (['Legacy Pw'], {'group': 'g'}))):
                res = no_secret(svc.ok(method, *args))
                assert [f['name'] for f in res['failed']] == ['Legacy Pw'] and res['failed'][0]['code'] == 'INVALID_CONFIG', res
            moved = no_secret(svc.ok('renameProfile', 'Legacy Pw', 'Legacy Pw 2'))
            assert moved['configError'] and 'seed' not in moved, moved
            shutil.rmtree(root / 'profiles/Legacy Pw 2')
            print('PASS: hand-written NaN / Infinity show as invalid (null) without breaking the list, are refused by the export '
                  'and by every number field; an unreadable config never echoes the file (no credentials in any answer)')

            # ---------- folders and settings ----------
            assert svc.ok('openProfileFolder', 'Shop[1]') == {'path': str(root / 'profiles/Shop[1]')}
            assert svc.ok('openProfilesFolder') == {'path': str(root / 'profiles')} and svc.ok('openInstallFolder') == {'path': str(root)}
            assert svc.error(404, 'openProfileFolder', '..')['code'] == 'NOT_FOUND'
            assert svc.error(404, 'openProfileFolder', 'C:\\Windows')['code'] == 'NOT_FOUND'
            assert lines(opened) == [str(root / 'profiles/Shop[1]'), str(root / 'profiles'), str(root)], lines(opened)
            assert svc.ok('getSettings') == {}
            saved = svc.ok('saveSettings', {'theme': 'dark', 'columns': ['platform', 'render'], 'showPane': False})
            assert saved == {'theme': 'dark', 'columns': ['platform', 'render'], 'showPane': False}, saved
            assert svc.ok('saveSettings', {'columns': ['hw']})['columns'] == ['hw'] and svc.ok('getSettings')['theme'] == 'dark'
            every = ['platform', 'region', 'hw', 'render', 'group', 'note', 'network', 'engine', 'created', 'last']
            assert svc.ok('saveSettings', {'columns': every})['columns'] == every
            assert svc.ok('saveSettings', {'columns': ['group', 'last']})['columns'] == ['group', 'last']
            for bad in ({'theme': 'blue'}, {'navMini': 'yes'}, {'columns': ['evil']}, {'columns': 'platform'}, {'columns': ['hw', 'hw']},
                        {'pageSize': 20}, {'__proto__': {'x': 1}}, {'columns': ['Group']}):
                assert svc.error(400, 'saveSettings', bad)['code'] == 'INVALID_CONFIG', bad
            assert json.loads((root / 'ui-data/settings.json').read_text('utf-8'))['theme'] == 'dark'
            assert '<html lang="zh-CN" data-host="app" data-theme="dark">' in svc.raw('GET', '/')[2].decode('utf-8')
            print('PASS: folders open only inside the install directory; settings are validated (all list columns), saved in ui-data and drive the first-frame theme')

            # ---------- checkLocalProxy ----------
            checked = len(lines(port_log))
            for bad in ('', None, 5, ['http://127.0.0.1:1'], 'socks5://127.0.0.1:0', 'http://localhost:7890', 'socks5://127.0.0.1:65536',
                        'https://127.0.0.1:1', 'socks5://127.0.0.1:1080 --x', 'socks5://[::1]:1080'):
                err = svc.error(400, 'checkLocalProxy', bad)
                assert err['code'] == 'INVALID_CONFIG' and set(err['fields']) == {'localProxy'}, (bad, err)
            assert set(svc.error(400, 'checkLocalProxy')['fields']) == {'localProxy'}
            assert len(lines(port_log)) == checked, 'an invalid address was probed'
            down, fake = free_port(), free_port()
            set_ports()
            assert svc.ok('checkLocalProxy', f'http://127.0.0.1:{down}') == {'listening': False, 'port': down, 'owner': None}
            set_ports(fake)
            assert svc.ok('checkLocalProxy', f'socks5://127.0.0.1:{fake}') == {'listening': True, 'port': fake, 'owner': None}
            with socket.socket() as listener:
                listener.bind(('127.0.0.1', 0))
                listener.listen(1)
                real = listener.getsockname()[1]
                set_ports(real)
                got = svc.ok('checkLocalProxy', f'http://127.0.0.1:{real}')
            assert got['listening'] is True and got['port'] == real and got['owner']['pid'] == os.getpid(), got
            assert got['owner']['name'].lower().startswith('python'), got
            assert lines(port_log)[checked:] == [str(down), str(fake), str(real)], lines(port_log)[checked:]
            set_ports()
            print('PASS: checkLocalProxy validates the address like localProxy, probes only that loopback port and names the listening process')

            # ---------- pinProfiles ----------
            before = {e['id']: e['pinned'] for e in svc.ok('listEngines')['engines']}
            res = svc.ok('pinProfiles', ['Account A', 'Shop[1]', 'account a'], 'chromium')
            assert [p['name'] for p in res['updated']] == ['Account A', 'Shop[1]'] and res['failed'] == [], res
            assert all(p['engine'] == 'chromium' for p in res['updated']), res
            assert config('Account A')['engine'] == 'chromium' and config('Shop[1]')['engine'] == 'chromium'
            assert config('Account A')['proxy'] == 'http://legacy.invalid:9000'
            after = {e['id']: e['pinned'] for e in svc.ok('listEngines')['engines']}
            assert after == {**before, 'chromium': before['chromium'] + 2}, (before, after)
            running('Shop[1]')
            stored = (root / 'profiles/Stored/fingerprint.json').read_bytes()
            res = svc.ok('pinProfiles', ['Shop[1]', 'Nobody', '..', 'Stored', 'Account A', 'Broken'], 'chromium-canvas-fixed-150')
            assert [p['name'] for p in res['updated']] == ['Account A'] and res['updated'][0]['engine'] == 'chromium-canvas-fixed-150', res
            failed = {f['name']: f for f in res['failed']}
            assert list(failed) == ['Shop[1]', 'Nobody', '..', 'Stored', 'Broken'], failed
            assert failed['Shop[1]']['code'] == 'RUNNING' and failed['Nobody']['code'] == 'NOT_FOUND' and failed['..']['code'] == 'NOT_FOUND', failed
            assert failed['Stored']['code'] == 'INVALID_CONFIG' and 'ja-JP' in failed['Stored']['message'], failed
            assert failed['Broken']['code'] == 'INVALID_CONFIG' and all(f['message'] for f in res['failed']), failed
            assert (root / 'profiles/Stored/fingerprint.json').read_bytes() == stored and config('Shop[1]')['engine'] == 'chromium'
            running()
            res = svc.ok('pinProfiles', ['Account A', 'Shop[1]'], None)
            assert res['failed'] == [] and 'engine' not in config('Account A') and 'engine' not in config('Shop[1]'), res
            assert all('engine' not in p for p in res['updated']), res
            svc.ok('pinProfiles', ['Account A'], 'chromium')
            svc.ok('pinProfiles', ['Account A'], '')
            assert 'engine' not in config('Account A')
            for bad in ('Chromium', 5, ['chromium'], 'chromium-privacy-150 --x', True):
                assert set(svc.error(400, 'pinProfiles', ['Account A'], bad)['fields']) == {'engine'}, bad
            for bad in ('Account A', [5], [None], [['Account A']], None, {'a': 1}):
                assert svc.error(400, 'pinProfiles', bad, 'chromium')['code'] == 'INVALID_CONFIG', bad
            assert svc.ok('pinProfiles', [], 'chromium') == {'updated': [], 'failed': []}
            assert 'engine' not in config('Account A')
            print('PASS: pinProfiles pins / unpins through the updateProfile checks, refuses running profiles and language packs the engine lacks, one by one')

            ui_check(svc, root, config)
        finally:
            svc.stop()
            if svc.proc.returncode not in (None, 0, 1, -9) and svc.lines:
                print('\n'.join(svc.lines[-20:]))


@contextlib.contextmanager
def fresh_install():
    """An install directory of its own with the fixture profiles: (root, environment, helpers)."""
    with tempfile.TemporaryDirectory(prefix='fp-ui test #%测试-') as directory:
        root = Path(directory).resolve()
        make_install(root)
        fx = Fixture(root)
        for name, cfg in PROFILES.items():
            fx.write(name, cfg)
        for name in ('Broken', 'Not A Profile'):
            (fx.profiles / name).mkdir()
        (fx.profiles / 'Broken/fingerprint.json').write_text('{"seed": 1,}', encoding='utf-8')
        yield root, env_for(root), fx


def on_fresh_install(*checks):
    """Runs checks that only need the service on an install directory of their own."""
    with fresh_install() as (root, env, fx):
        svc = Service(root, env)
        try:
            for check in checks:
                check(svc, fx)
        finally:
            svc.stop()


def windows():
    for check in (window_check, single_window_check):
        with fresh_install() as (root, env, fx):
            check(root, env, fx.file('TEST_LAUNCHES'))


def ops_check(svc, fx):
    """renameProfile, updateProfiles, createProfiles, exportProfiles, closeProfiles and recycleProfiles."""
    profiles = fx.profiles

    # ---------- renameProfile ----------
    fx.write('Ren', dict(seed=61001, **BASE, legacy={'x': [1, 2]}))
    (profiles / 'Ren/data/Default').mkdir(parents=True)
    (profiles / 'Ren/data/Default/Cookies').write_bytes(b'cookie jar')
    (profiles / 'Ren/state.json').write_text(json.dumps({'lastLaunched': 1765000000000, 'engine': 'chromium-privacy-150',
                                                        'engineVersion': VERSION}), encoding='utf-8')
    (profiles / 'stray.txt').write_text('not a profile', encoding='utf-8')
    stored, before = fx.raw('Ren'), fx.names()
    # Not exactly one existing profile directory (path escapes, aliases Windows maps to another name, non-profiles)
    for name in ('..', '.', 'C:\\Windows', '..\\Ren', 'Ren/..', 'Ren.', 'Ren ', 'Nobody', 'Not A Profile', 'stray.txt', '', None, 5, ['Ren']):
        assert svc.error(404, 'renameProfile', name, 'Moved')['code'] == 'NOT_FOUND', name
    for new in ('', ' ', '.', '..', 'a/b', 'a\\b', 'C:\\Ren', '..\\Moved', 'con', 'NUL.txt', 'x' * 65, ' Moved', 'Moved ', 'Moved.',
                'a:b', 'a*b', 'a\tb', 'Shop\u0085A', 'Ren\u200b', 'Ren\u202e2', 'Ren\u034f', 'Ren\ufe0f', 'Ren\u3164', 'Re\u00a0n',
                'Re\u3000n', 'Ren\U000e0041', 'Ren\U000e0001', 'Ren\U0001d173', 'Re\u0301n', 5, None, ['Moved']):
        err = svc.error(400, 'renameProfile', 'Ren', new)
        assert err['code'] == 'INVALID_CONFIG' and set(err['fields']) == {'name'}, (new, err)
    # Taken by another profile, directory or file, whatever the case
    for taken in ('Account A', 'account a', 'SHOP[1]', 'Not A Profile', 'STRAY.TXT'):
        assert svc.error(400, 'renameProfile', 'Ren', taken)['fields'] == {'name': '已有同名环境'}, taken
    assert fx.names() == before and fx.raw('Ren') == stored, 'a refused rename changed something'
    fx.running('Ren')
    assert svc.error(409, 'renameProfile', 'Ren', 'Moved')['code'] == 'RUNNING'
    assert svc.error(409, 'renameProfile', 'ren', 'REN')['code'] == 'RUNNING'
    # Running profiles whose names only start the same way do not count
    fx.running('Ren x', 'Re', 'Ren[1]')
    moved = svc.ok('renameProfile', 'Ren', 'Ren 2')
    assert moved['name'] == 'Ren 2' and moved['running'] is False and moved['seed'] == '61001' and 'legacy' not in moved, moved
    assert (moved['lastLaunched'], moved['lastEngine']) == (1765000000000, 'chromium-privacy-150'), moved
    assert not (profiles / 'Ren').exists() and fx.raw('Ren 2') == stored
    assert (profiles / 'Ren 2/data/Default/Cookies').read_bytes() == b'cookie jar'
    assert svc.error(404, 'renameProfile', 'Ren', 'Ren 3')['code'] == 'NOT_FOUND'
    # Only the case changes: two moves through a temporary name; the directory on disk really gets the new case
    moved = svc.ok('renameProfile', 'ren 2', 'REN 2')
    assert moved['name'] == 'REN 2' and 'REN 2' in fx.names() and 'Ren 2' not in fx.names(), fx.names()
    assert not any('.rename-' in n for n in fx.names()) and fx.raw('REN 2') == stored
    assert svc.ok('renameProfile', 'REN 2', 'REN 2')['name'] == 'REN 2' and 'REN 2' in fx.names()
    moved = svc.ok('renameProfile', 'REN 2', '改名[1] Ren')
    assert moved['name'] == '改名[1] Ren' and fx.config('改名[1] Ren')['seed'] == 61001
    assert (profiles / '改名[1] Ren/data/Default/Cookies').read_bytes() == b'cookie jar'
    # A file held open inside the directory: the move fails, nothing changes (the case-only path too)
    with open(profiles / '改名[1] Ren/data/Default/Cookies', 'rb'):
        for new in ('Locked', '改名[1] REN'):
            err = svc.error(500, 'renameProfile', '改名[1] Ren', new)
            assert '改名失败' in err['message'], err
    assert '改名[1] Ren' in fx.names() and not any(n.startswith(('Locked', '改名[1] Ren.rename-', '改名[1] REN')) for n in fx.names()), fx.names()
    fx.running()
    print('PASS: renameProfile moves the whole directory (data, state.json), case-only through a temporary name; refuses running, '
          'path-escape / alias / unknown names, bad or taken new names, and a locked directory, without changing anything')

    # ---------- updateProfiles ----------
    for i, name in enumerate(('Grp A', 'Grp B', 'Grp Run')):
        fx.write(name, dict(seed=62001 + i, **BASE, proxy='http://legacy.invalid:1', legacy=[1, {'a': 2}]))
    (profiles / 'Grp Bad').mkdir()
    (profiles / 'Grp Bad/fingerprint.json').write_text('{"seed": 1,', encoding='utf-8')
    original = {n: fx.config(n) for n in ('Grp A', 'Grp B', 'Grp Run')}
    fx.running('Grp Run')
    res = svc.ok('updateProfiles', ['Grp A', 'grp b', 'Grp Run', 'GRP A', 'Nobody', '..', 'Grp A.', 'C:\\Windows', 'Grp Bad'],
                 {'group': '  店铺 B ', 'note': '一\r\n二'})
    assert [p['name'] for p in res['updated']] == ['Grp A', 'Grp B', 'Grp Run'], res
    assert all(p['group'] == '店铺 B' and p['note'] == '一\n二' for p in res['updated']) and res['updated'][2]['running'] is True, res
    assert [(f['name'], f['code']) for f in res['failed']] == [('Nobody', 'NOT_FOUND'), ('..', 'NOT_FOUND'), ('Grp A.', 'NOT_FOUND'),
                                                               ('C:\\Windows', 'NOT_FOUND'), ('Grp Bad', 'INVALID_CONFIG')], res
    assert all(set(f) == {'name', 'code', 'message'} and f['message'] for f in res['failed']), res
    for name, cfg in original.items():
        assert fx.config(name) == {**cfg, 'group': '店铺 B', 'note': '一\n二'}, fx.config(name)
    res = svc.ok('updateProfiles', ['Grp A', 'Grp Run'], {'group': None, 'note': ''})
    assert res['failed'] == [] and fx.config('Grp A') == original['Grp A'] and fx.config('Grp Run') == original['Grp Run']
    stored = {n: fx.raw(n) for n in original}
    for patch, field in (({}, 'group'), ({'lang': 'en-US'}, 'lang'), ({'group': 'x', 'seed': '5'}, 'seed'), ({'group': 'x' * 33}, 'group'),
                         ({'note': 'a\tb'}, 'note'), ({'group': 5}, 'group'), ({'note': 'x' * 501}, 'note'), ({'name': 'Grp A'}, 'name'),
                         ({'Group': 'x'}, 'Group'), ({'group': ' '}, 'group'), ('group', 'group'), (['group'], 'group'), (None, 'group')):
        err = svc.error(400, 'updateProfiles', ['Grp A', 'Grp Run'], patch)
        assert err['code'] == 'INVALID_CONFIG' and field in err['fields'], (patch, err)
    for names in ('Grp A', [5], [None], [['Grp A']], None, {'a': 1}):
        assert svc.error(400, 'updateProfiles', names, {'group': 'x'})['code'] == 'INVALID_CONFIG', names
    assert svc.ok('updateProfiles', [], {'group': 'x'}) == {'updated': [], 'failed': []}
    assert {n: fx.raw(n) for n in original} == stored, 'a refused batch update rewrote a profile'
    fx.running()
    print('PASS: updateProfiles changes only group / note (running profiles too), one failure per unknown, path-escape, alias or '
          'unreadable profile; any other key or bad value refuses the whole batch')

    # ---------- createProfiles ----------
    fx.write('Batch 2', dict(seed=63001, **BASE))
    (profiles / 'Dir 1').mkdir()
    before = fx.names()
    tpl, opts = dict(timezone='Asia/Tokyo', lang='ja-JP'), dict(count=3, namePrefix='Batch ')
    bad = ((tpl, None, 'count'), (tpl, {}, 'count'), (tpl, {**opts, 'count': 0}, 'count'), (tpl, {**opts, 'count': 51}, 'count'),
           (tpl, {**opts, 'count': 2.5}, 'count'), (tpl, {**opts, 'count': '5'}, 'count'), (tpl, {**opts, 'count': True}, 'count'),
           (tpl, {**opts, 'count': None}, 'count'), (tpl, {**opts, 'startIndex': -1}, 'startIndex'),
           (tpl, {**opts, 'startIndex': 100000}, 'startIndex'), (tpl, {**opts, 'startIndex': 1.5}, 'startIndex'),
           (tpl, {**opts, 'startIndex': '1'}, 'startIndex'), (tpl, {**opts, 'startIndex': False}, 'startIndex'),
           (tpl, {'count': 3}, 'namePrefix'), (tpl, {**opts, 'namePrefix': 5}, 'namePrefix'), (tpl, {**opts, 'namePrefix': None}, 'namePrefix'),
           (tpl, {**opts, 'force': True}, 'force'), (tpl, 'x', 'count'), (tpl, [3], 'count'),
           ({**tpl, 'seed': '5'}, opts, 'seed'), ({**tpl, 'hardwareConcurrency': 8}, opts, 'hardwareConcurrency'),
           ({**tpl, 'textContrast': 0.5}, opts, 'textContrast'), ({**tpl, 'textGamma': 1.5}, opts, 'textGamma'),
           ({**tpl, 'name': 'x'}, opts, 'name'), ({**tpl, 'proxy': 'http://x.invalid'}, opts, 'proxy'), ({**tpl, 'created': 'x'}, opts, 'created'),
           (dict(lang='ja-JP', Timezone='UTC'), opts, 'Timezone'), (dict(lang='en-US'), opts, 'timezone'), (dict(timezone='UTC'), opts, 'lang'),
           ({**tpl, 'timezone': 'Mars/Base'}, opts, 'timezone'), ({**tpl, 'lang': 'xx-YY'}, opts, 'lang'),
           ({**tpl, 'engine': 'chromium-canvas-fixed-150'}, opts, 'lang'), ({**tpl, 'platform': 'macos', 'gpu': 'real'}, opts, 'gpu'),
           ({**tpl, 'brand': 'Opera'}, opts, 'brand'), ({**tpl, 'localProxy': 'socks5://localhost:1'}, opts, 'localProxy'),
           ({**tpl, 'group': 'x' * 33}, opts, 'group'), ({**tpl, 'requireProxy': 'yes'}, opts, 'requireProxy'),
           ({**tpl, 'engine': 'Chromium'}, opts, 'engine'), ('x', opts, 'template'), ([tpl], opts, 'template'),
           (tpl, {**opts, 'namePrefix': 'a/'}, 'namePrefix'), (tpl, {**opts, 'namePrefix': '..\\'}, 'namePrefix'),
           (tpl, {**opts, 'namePrefix': 'C:\\x'}, 'namePrefix'), (tpl, {**opts, 'namePrefix': ' x'}, 'namePrefix'),
           (tpl, {**opts, 'namePrefix': 'x' * 64}, 'namePrefix'), (tpl, {'count': 1, 'namePrefix': 'com'}, 'namePrefix'),
           # 'batch 2' is the existing 'Batch 2' (names do not differ by case); 'Dir 1' is a directory that is not a profile
           (tpl, {'count': 3, 'namePrefix': 'batch '}, 'namePrefix'), (tpl, {'count': 1, 'namePrefix': 'Dir '}, 'namePrefix'))
    for template, options, field in bad:
        err = svc.error(400, 'createProfiles', template, options)
        assert err['code'] == 'INVALID_CONFIG' and field in err['fields'], (template, options, err)
    err = svc.error(400, 'createProfiles', {'seed': '5', 'lang': 'xx'}, {'count': 0, 'startIndex': -1})['fields']
    assert {'seed', 'lang', 'timezone', 'count', 'startIndex'} <= set(err), err
    assert 'batch 2' in svc.error(400, 'createProfiles', tpl, {'count': 3, 'namePrefix': 'batch '})['fields']['namePrefix']
    assert fx.names() == before, 'a refused batch left something behind'

    # 12 profiles from index 9: two-digit numbers, unique random seeds, CPU / text from each seed, text unique even within the batch
    template = dict(timezone='Asia/Tokyo', lang='ja-JP', brand='Edge', group=' 批量 ', note='a\r\nb', deviceMemory='8', fullVersion='seed')
    res = svc.ok('createProfiles', template, {'count': 12, 'namePrefix': 'Batch ', 'startIndex': 9})
    names = [f'Batch {i:02d}' for i in range(9, 21)]
    assert [p['name'] for p in res['created']] == names and res['failed'] == [], res
    check_new_identities(fx.root, names)
    fields = dict(timezone='Asia/Tokyo', lang='ja-JP', brand='Edge', group='批量', note='a\nb', deviceMemory=8, fullVersion='seed')
    for p in res['created']:
        cfg = fx.config(p['name'])
        check_new_config(cfg, fields, cfg['seed'])
        assert p['seed'] == str(cfg['seed']) and p['running'] is False and p['lastLaunched'] is None, p
    # Default start 1, width from the count; macOS gets no CPU and no gpu
    res = svc.ok('createProfiles', dict(timezone='UTC', lang='en-US', platform='MacOS', canvas='NOISE'), {'count': 3, 'namePrefix': 'Mac Batch-'})
    names = ['Mac Batch-1', 'Mac Batch-2', 'Mac Batch-3']
    assert [p['name'] for p in res['created']] == names, res
    check_new_identities(fx.root, names)
    for name in names:
        check_new_config(fx.config(name), dict(timezone='UTC', lang='en-US', platform='macos', canvas='noise'), fx.config(name)['seed'])
    # Every template field; the number may outgrow the width; a pinned engine checks its own language packs
    template = dict(timezone='America/New_York', lang='en-GB', platform='', brand='', gpu='seed', engine='chromium-canvas-fixed-150',
                    localProxy='socks5://127.0.0.1:7891', requireProxy=True, group='g', note='n', canvas='', deviceMemory=None)
    res = svc.ok('createProfiles', template, {'count': 2, 'namePrefix': '大批量 ', 'startIndex': 99999})
    names = ['大批量 99999', '大批量 100000']
    assert [p['name'] for p in res['created']] == names, res
    check_new_identities(fx.root, names)
    for name in names:
        check_new_config(fx.config(name), dict(timezone='America/New_York', lang='en-GB', platform='', brand='', gpu='seed',
                                               engine='chromium-canvas-fixed-150', localProxy='socks5://127.0.0.1:7891', requireProxy=True,
                                               group='g', note='n'), fx.config(name)['seed'])
    res = svc.ok('createProfiles', dict(timezone='UTC', lang='en-US'), {'count': 10, 'namePrefix': 'P-', 'startIndex': 0})
    assert [p['name'] for p in res['created']] == [f'P-{i:02d}' for i in range(10)], res
    print('PASS: createProfiles pre-checks everything (count, start, prefix, names taken in any case, template fields) and creates '
          'nothing on any problem; then <prefix><zero-padded number> with unique seeds and CPU / text parameters from each seed, '
          'deduplicated within the batch')

    # ---------- exportProfiles ----------
    fx.write('Exp Odd', {'seed': 9223372036854775807, 'platform': 'windows', 'brand': 'Edge', 'Timezone': 'UTC', 'lang': 'en-US',
                         'Group': '旧写法', 'proxy': 'http://legacy.invalid:1', 'legacy': [1, {'a': 2}],
                         'note': 'a"b\\c<&>\'\n第二行', 'created': '2026-01-02 03:04:05'})
    fx.write('Exp Text Seed', dict(seed='72001', **BASE))
    names = ['Exp Odd', 'Account A', 'full', 'Grp A', 'Exp Text Seed']
    stored = {n: fx.raw(n) for n in ('Exp Odd', 'Account A', 'Full', 'Grp A', 'Exp Text Seed')}
    started = time.time()
    fx.running('Account A')
    res = svc.ok('exportProfiles', names)
    fx.running()
    assert set(res) == {'fileName', 'content'} and re.fullmatch(r'fp-profiles-\d{8}-\d{6}\.json', res['fileName']), res['fileName']
    doc = json.loads(res['content'])
    assert list(doc) == ['format', 'version', 'exportedAt', 'engine', 'profiles'], doc
    assert doc['format'] == 'fingerprint-browser.profiles' and doc['version'] == 1 and abs(doc['exportedAt'] / 1000 - started) < 120, doc
    assert doc['engine'] == {'id': 'chromium-privacy-150', 'version': VERSION}, doc['engine']
    assert [p['name'] for p in doc['profiles']] == ['Exp Odd', 'Account A', 'Full', 'Grp A', 'Exp Text Seed'], doc
    for item in doc['profiles']:
        assert list(item) == ['name', 'config'] and set(item['config']) <= set(EXPORT_KEYS), item
        cfg = exported(fx.config(item['name']))
        assert item['config'] == cfg and list(item['config']) == list(cfg), (item, cfg)
    odd = doc['profiles'][0]['config']
    assert odd['seed'] == 9223372036854775807 and '"seed":9223372036854775807' in res['content'], res['content']
    assert odd['timezone'] == 'UTC' and odd['group'] == '旧写法' and odd['note'] == 'a"b\\c<&>\'\n第二行', odd
    assert 'proxy' not in doc['profiles'][1]['config'] and doc['profiles'][4]['config']['seed'] == 72001, doc
    # One profile per line
    text = res['content'].splitlines()
    assert text[0] == '{' and text[-1] == '}' and len(text) == 8 + len(names), text
    # Values are checked like an import: credentials hand-written into a whitelisted key, objects or arrays, a brand the
    # launcher does not know, are never written out; the whole export fails and names the profile and the fields
    fx.write('Exp Bad', dict(seed=72002, **BASE, localProxy='http://carol:pw@203.0.113.5:3128',
                             note={'proxy': 'http://bob:hunter2@198.51.100.7:1080'}, created='2026-01-02 03:04:05'))
    fx.write('Exp Opera', dict(seed=72003, **{**BASE, 'brand': 'Opera'}))
    fx.write('Exp Bad Created', dict(seed=72004, **BASE, created=['x']))
    for names_arg, fields in ((['Exp Bad'], ('localProxy', 'note')), (['Account A', 'Exp Opera'], ('brand',)), (['Exp Bad Created'], ('created',))):
        err = svc.error(400, 'exportProfiles', names_arg)
        assert err['code'] == 'INVALID_CONFIG' and f'「{names_arg[-1]}」' in err['message'] and all(f in err['message'] for f in fields), err
        assert 'carol' not in err['message'] and 'hunter2' not in err['message'], err
    for n in ('Exp Bad', 'Exp Opera', 'Exp Bad Created'):
        shutil.rmtree(profiles / n)
    for names_arg, status in (([], 400), (['Nobody'], 404), (['..'], 404), (['Account A.'], 404), (['C:\\Windows'], 404),
                              (['Account A', 'Nobody'], 404), (['Grp Bad'], 400), (['Account A', 'Grp Bad'], 400), ('Account A', 400),
                              ([5], 400), (None, 400)):
        svc.error(status, 'exportProfiles', names_arg)
    assert {n: fx.raw(n) for n in stored} == stored, 'export changed a profile'
    print('PASS: exportProfiles writes format / version / exportedAt / engine and one line per profile with only the whitelisted '
          'keys under their canonical names (no legacy proxy, unknown keys or data; seeds as exact numbers); any bad name or value '
          '(credentials in localProxy, objects, unknown brand) fails the whole export without leaking the value')

    # ---------- closeProfiles ----------
    fx.write('Shop', dict(seed=64001, **BASE))
    fx.write('Shop 2', dict(seed=64002, **BASE))
    script = fx.root / 'stand_in.py'
    script.write_text(STAND_IN, encoding='utf-8')
    stand_ins = []

    def stand_in(tag, mode, follow=None):
        log, ready = fx.root / f'stand-in-{tag}.log', fx.root / f'stand-in-{tag}.ready'
        args = [sys.executable, str(script), '--mode', mode, '--log', str(log), '--ready', str(ready)]
        if follow:
            args += ['--follow', str(follow)]
        proc = subprocess.Popen(args, creationflags=subprocess.CREATE_NO_WINDOW)
        stand_ins.append(proc)
        for _ in range(300):
            if ready.exists() and ready.read_text('utf-8').strip():
                return proc, log
            assert proc.poll() is None, f'stand-in {tag} exited with {proc.returncode}'
            time.sleep(.1)
        raise AssertionError(f'stand-in {tag} did not start')

    try:
        a, a_log = stand_in('a', 'close')
        child, child_log = stand_in('child', 'ignore', follow=a.pid)
        b, b_log = stand_in('b', 'ignore')

        def data(name):
            return fx.profiles / name / 'data'
        fx.processes(f'{a.pid}|"{fx.chrome}" --user-data-dir="{data("Shop")}" --no-first-run --lang=en-US',
                     f'{child.pid}|"{fx.chrome}" --type=renderer --user-data-dir="{data("Shop")}" --lang=en-US',
                     f'{b.pid}|"{fx.chrome}" --user-data-dir="{data("Shop 2")}" --no-first-run',
                     f'"{fx.chrome}" --user-data-dir="{data("Shop[1]")}" --no-first-run')
        assert sorted(svc.ok('listRunning')) == ['Shop', 'Shop 2', 'Shop[1]'], svc.ok('listRunning')
        started = time.time()
        res = svc.ok('closeProfiles', ['Shop'], {'timeoutMs': 15000})
        took = time.time() - started
        assert res == {'closed': ['Shop'], 'stillRunning': [], 'notRunning': []} and took < 12, (res, took)
        a.wait(10)
        child.wait(10)
        # Only the visible Chrome_WidgetWin_ window of the main process: not the hidden one, not another class, not the
        # --type= child, not the profile whose name starts the same way
        assert lines(a_log) == ['Chrome_WidgetWin_1'], lines(a_log)
        assert lines(child_log) == [] and lines(b_log) == [] and b.poll() is None, (lines(child_log), lines(b_log))
        # A page that does not close: still running after the timeout, never killed; names that are not running or do not
        # exist are listed as not running; a running profile without a window to close is not waited for
        started = time.time()
        res = svc.ok('closeProfiles', ['Shop 2', 'shop[1]', 'SHOP', 'Nobody', '..', 'C:\\Windows', 'Shop 2.', 'Shop 2'], {'timeoutMs': 1500})
        took = time.time() - started
        assert res == {'closed': [], 'stillRunning': ['Shop 2', 'Shop[1]'],
                       'notRunning': ['Shop', 'Nobody', '..', 'C:\\Windows', 'Shop 2.']}, res
        assert 1.4 <= took < 10, took
        assert lines(b_log) == ['Chrome_WidgetWin_1'] and b.poll() is None, lines(b_log)
        # The default timeout is 8 seconds
        started = time.time()
        assert svc.ok('closeProfiles', ['Shop 2']) == {'closed': [], 'stillRunning': ['Shop 2'], 'notRunning': []}
        took = time.time() - started
        assert 7.5 <= took < 20, took
        assert lines(b_log) == ['Chrome_WidgetWin_1'] * 2 and b.poll() is None
        for options in ({'timeoutMs': -1}, {'timeoutMs': '100'}, {'timeoutMs': True}, {'timeoutMs': [5]}, {'force': True}, 'fast', [1]):
            assert svc.error(400, 'closeProfiles', ['Shop 2'], options)['code'] == 'INVALID_CONFIG', options
        for names_arg in ('Shop 2', [5], [None], None):
            assert svc.error(400, 'closeProfiles', names_arg)['code'] == 'INVALID_CONFIG', names_arg
        # A profile whose name contains " --type=": its main process carries that text inside the quoted --user-data-dir,
        # and still counts as the main process (arguments are split the way Windows does)
        fx.write('Work --type=x', dict(seed=64003, **BASE))
        w, w_log = stand_in('w', 'close')
        fx.processes(f'{w.pid}|"{fx.chrome}" --user-data-dir="{data("Work --type=x")}" --no-first-run',
                     f'{b.pid}|"{fx.chrome}" --user-data-dir="{data("Shop 2")}" --no-first-run')
        res = svc.ok('closeProfiles', ['Work --type=x'], {'timeoutMs': 15000})
        assert res == {'closed': ['Work --type=x'], 'stillRunning': [], 'notRunning': []}, res
        w.wait(10)
        assert lines(w_log) == ['Chrome_WidgetWin_1'], lines(w_log)
        # The browser exits after the first snapshot and its process id goes to another program (here: another
        # browser's command line): nothing is posted to it
        fx.write('Reuse', dict(seed=64004, **BASE))
        r, r_log = stand_in('r', 'close')
        fx.processes(f'{r.pid}|"{fx.chrome}" --user-data-dir="{data("Reuse")}" --no-first-run')
        fx.file('TEST_PROCS_NEXT').write_text(f'{r.pid}|"C:\\Other\\chrome.exe" --user-data-dir="C:\\Other\\data" --no-first-run', encoding='utf-8')
        res = svc.ok('closeProfiles', ['Reuse'], {'timeoutMs': 3000})
        assert not fx.file('TEST_PROCS_NEXT').exists(), 'the snapshot was not taken twice'
        assert res == {'closed': ['Reuse'], 'stillRunning': [], 'notRunning': []}, res
        assert lines(r_log) == [] and r.poll() is None, ('WM_CLOSE went to a process that was no longer the profile\'s browser', lines(r_log))
        assert lines(b_log) == ['Chrome_WidgetWin_1'] * 2 and b.poll() is None
        assert svc.ok('closeProfiles', [], {'timeoutMs': 10 ** 9}) == {'closed': [], 'stillRunning': [], 'notRunning': []}
        assert svc.ok('closeProfiles', ['Shop'], {'timeoutMs': None}) == {'closed': [], 'stillRunning': [], 'notRunning': ['Shop']}
        assert lines(b_log) == ['Chrome_WidgetWin_1'] * 2 and b.poll() is None, 'a refused close posted a message'
    finally:
        for proc in stand_ins:
            if proc.poll() is None:
                proc.kill()
                proc.wait(10)
        fx.processes()
    print('PASS: closeProfiles posts WM_CLOSE only to the visible Chrome_WidgetWin_ windows of the profile\'s main process '
          '(exact --user-data-dir, no --type= argument, also with " --type=" in the name; Shop / Shop 2 / Shop[1] kept apart), '
          'checks the process id again before posting, waits until it is gone, reports a page that does not close as still running '
          'after the timeout (default 8 s) and never kills anything')

    # ---------- recycleProfiles ----------
    for i, name in enumerate(('Bin A', 'Bin B', 'Bin Run', 'Bin Fail', 'Bin Keep')):
        fx.write(name, dict(seed=65001 + i, **BASE))
    (profiles / 'Bin A/data/Default').mkdir(parents=True)
    (profiles / 'Bin A/data/Default/Cookies').write_bytes(b'cookie jar')
    (profiles / 'Bin Bad').mkdir()
    (profiles / 'Bin Bad/fingerprint.json').write_text('not json', encoding='utf-8')
    fx.file('TEST_RECYCLE_FAIL').write_text('Bin Fail\n', encoding='utf-8')
    fx.file('TEST_RECYCLE_KEEP').write_text('Bin Keep\n', encoding='utf-8')
    fx.running('Bin Run', 'Shop 2')
    asked = ['Bin A', 'bin b', 'Bin A', 'Bin Run', 'Bin Bad', 'Bin Fail', 'Bin Keep', 'Shop', 'Shop 2', 'Nobody', '..', '.', 'C:\\Windows',
             'Account A.', 'Account A ', 'Not A Profile', 'stray.txt', '..\\Account A', 'profiles\\Account A', '']
    res = svc.ok('recycleProfiles', asked)
    assert res['recycled'] == ['Bin A', 'Bin B', 'Bin Bad', 'Shop'], res
    failed = [(f['name'], f['code']) for f in res['failed']]
    assert failed == [('Bin Run', 'RUNNING'), ('Bin Fail', 'INTERNAL'), ('Bin Keep', 'INTERNAL'), ('Shop 2', 'RUNNING')] + [
        (n, 'NOT_FOUND') for n in asked[9:]], failed
    messages = {f['name']: f['message'] for f in res['failed']}
    assert 'RECYCLE_FAILED' in messages['Bin Fail'] and '没有移到回收站' in messages['Bin Keep'], messages
    # The recycle bin function got exactly the profile directories, nothing else; nothing was deleted
    assert fx.lines('TEST_RECYCLED') == [str(profiles / n) for n in ('Bin A', 'Bin B', 'Bin Bad', 'Bin Fail', 'Bin Keep', 'Shop')], fx.lines('TEST_RECYCLED')
    binned = {p.name.rsplit('.', 1)[0]: p for p in fx.file('TEST_BIN').iterdir()}
    assert set(binned) == {'Bin A', 'Bin B', 'Bin Bad', 'Shop'}, binned
    assert (binned['Bin A'] / 'data/Default/Cookies').read_bytes() == b'cookie jar' and (binned['Shop'] / 'fingerprint.json').exists()
    for name in ('Bin Run', 'Bin Fail', 'Bin Keep', 'Shop 2', 'Account A', 'Not A Profile', 'stray.txt'):
        assert (profiles / name).exists(), name
    assert not {'Bin A', 'Bin B', 'Bin Bad', 'Shop'} & {p['name'] for p in svc.ok('listProfiles')}
    for names_arg in ('Bin Run', [5], [None], None, {'a': 1}):
        assert svc.error(400, 'recycleProfiles', names_arg)['code'] == 'INVALID_CONFIG', names_arg
    assert svc.ok('recycleProfiles', []) == {'recycled': [], 'failed': []}
    fx.running()
    fx.file('TEST_RECYCLE_FAIL').unlink()
    fx.file('TEST_RECYCLE_KEEP').unlink()
    assert svc.ok('recycleProfiles', ['Bin Run', 'Bin Fail', 'Bin Keep']) == {'recycled': ['Bin Run', 'Bin Fail', 'Bin Keep'], 'failed': []}
    assert len(fx.lines('TEST_RECYCLED')) == 9
    print('PASS: recycleProfiles hands exactly the profile directory to the (replaceable) recycle bin function, refuses running, '
          'path-escape, alias and unknown names one by one, and reports a directory that is still there as a failure')


def import_check(svc, fx):
    """exportProfiles → importProfiles in a second, fresh install directory."""
    names = ['Exp Odd', 'Account A', 'Full', 'Stored', 'Big Seed', 'Mac', 'Noise', 'Exp Text Seed']
    text = svc.ok('exportProfiles', names)['content']
    doc = json.loads(text)
    header = {k: doc[k] for k in ('format', 'version', 'exportedAt', 'engine')}

    def file_of(*entries, **changes):
        return json.dumps({**header, **changes, 'profiles': list(entries)}, ensure_ascii=False)

    with tempfile.TemporaryDirectory(prefix='fp-ui import #%测试-') as directory:
        root = Path(directory).resolve()
        make_install(root)
        fx2 = Fixture(root)
        svc2 = Service(root, env_for(root))
        try:
            assert svc2.ok('listProfiles') == [] and fx2.names() == []
            # ---- refused as a whole: nothing is created ----
            ok_entry = {'name': 'Fine', 'config': {'seed': 81001, **BASE}}
            for bad_text, why in ((5, '文本'), (None, '文本'), (['x'], '文本'), ('', 'format'), ('not json', 'JSON'), ('[]', 'format'),
                                  ('{"format": "x", "version": 1, "profiles": []}', 'format'),
                                  (file_of(ok_entry, format='Fingerprint-Browser.Profiles'), 'format'),
                                  (file_of(ok_entry, version=2), '版本'), (file_of(ok_entry, version='1'), '版本'),
                                  (file_of(ok_entry, version=None), '版本'), (file_of(), '没有环境'),
                                  (json.dumps({**header, 'profiles': {'name': 'x'}}), '没有环境'),
                                  (file_of(*[{'name': f'N{i}', 'config': {'seed': 82000 + i, **BASE}} for i in range(101)]), '最多'),
                                  (file_of(ok_entry) + ' ' * 61440, '太大')):
                err = svc2.error(400, 'importProfiles', bad_text, {'onConflict': 'skip', 'identity': 'keep'})
                assert err['code'] == 'INVALID_CONFIG' and why in err['message'], (str(bad_text)[:80], err)
            for options, field in (({'onConflict': 'overwrite'}, 'onConflict'), ({'onConflict': 'Skip'}, 'onConflict'),
                                   ({'identity': 'new'}, 'identity'), ({'identity': True}, 'identity'), ({'mode': 1}, 'mode'),
                                   ('skip', 'onConflict'), (['skip'], 'onConflict')):
                assert field in svc2.error(400, 'importProfiles', file_of(ok_entry), options)['fields'], options
            # Every field of every entry is checked first and all problems are reported together
            entries = [{'name': '..', 'config': {'seed': 83001, **BASE}},
                       {'name': 'Many', 'config': {'seed': '0', 'timezone': 'Mars/Base', 'lang': 'xx', 'platform': 'linux', 'gpu': 'real',
                                                   'brand': 'Opera', 'localProxy': 'socks5://localhost:1', 'group': 5, 'created': 5}},
                       'not an object', {'name': 'No Config'}, {'name': 'Pinned', 'config': {'seed': 83005, **BASE, 'lang': 'ja-JP',
                                                                                             'engine': 'chromium-canvas-fixed-150'}},
                       {'name': 'a\\b', 'config': {'seed': 83006, **BASE}}, {'name': 'C:\\x', 'config': {'seed': 83007, **BASE}},
                       {'name': 'No Seed', 'config': {'timezone': 'UTC', 'lang': 'en-US'}}, ok_entry]
            err = svc2.error(400, 'importProfiles', file_of(*entries), {'identity': 'keep'})
            assert set(err['fields']) == {'profiles[0].name', 'profiles[1].seed', 'profiles[1].timezone', 'profiles[1].lang', 'profiles[1].gpu',
                                          'profiles[1].brand', 'profiles[1].localProxy', 'profiles[1].group', 'profiles[1].created',
                                          'profiles[2]', 'profiles[3].config', 'profiles[4].lang', 'profiles[5].name',
                                          'profiles[6].name', 'profiles[7].seed'}, err['fields']
            assert err['fields']['profiles[1].timezone'].startswith('第 2 条（Many）：'), err['fields']
            gpu = svc2.error(400, 'importProfiles', file_of({'name': 'Linux Gpu', 'config': {'seed': 83008, **BASE, 'platform': 'linux', 'gpu': 'real'}}))
            assert set(gpu['fields']) == {'profiles[0].gpu'}, gpu
            # Names with control or invisible formatting characters (the launcher could never open them; look-alike names),
            # also outside the BMP (an import is checked by the service only), special spaces and names not in NFC
            looks = ('Shop\u0085A', 'Shop\u200b', '\u202eShop', 'Shop\u034f', 'Shop\ufe0f', 'Shop\u3164', 'Sh\u00a0op', 'Sh\u3000op',
                     'Shop\U000e0041', 'Shop\U000e0001', 'Shop\U0001d173', 'Cafe\u0301')
            odd = svc2.error(400, 'importProfiles', file_of(*[{'name': n, 'config': {'seed': 83010 + i, **BASE}} for i, n in enumerate(looks)]))
            assert set(odd['fields']) == {f'profiles[{i}].name' for i in range(len(looks))}, odd
            assert fx2.names() == [], 'a refused import created something'

            # ---- keep: a new install gets exactly the exported configs, key by key and in order ----
            res = svc2.ok('importProfiles', text, {'onConflict': 'skip', 'identity': 'keep'})
            assert [p['name'] for p in res['created']] == names and res['skipped'] == [] and res['failed'] == [], res
            for item in doc['profiles']:
                got = fx2.config(item['name'])
                assert got == item['config'] and list(got) == list(item['config']), (got, item)
                assert got == exported(fx.config(item['name'])), (got, fx.config(item['name']))
            assert fx2.config('Exp Odd')['seed'] == 9223372036854775807 and fx2.config('Exp Text Seed')['seed'] == 72001
            # Again: the names are taken (skip), or the seeds are (rename + keep)
            assert svc2.ok('importProfiles', text, {'onConflict': 'skip'}) == {'created': [], 'skipped': names, 'failed': []}
            res = svc2.ok('importProfiles', text, {'onConflict': 'rename', 'identity': 'keep'})
            assert res['created'] == [] and res['skipped'] == [] and [f['name'] for f in res['failed']] == names, res
            assert all(set(f) == {'name', 'message'} and f'种子与「{n}」相同' in f['message'] for n, f in zip(names, res['failed'])), res
            # rename + regenerate: 「名称 (2)」, new seeds, CPU / text parameters from them, the same settings
            res = svc2.ok('importProfiles', text, {'onConflict': 'rename', 'identity': 'regenerate'})
            renamed = [f'{n} (2)' for n in names]
            assert [p['name'] for p in res['created']] == renamed and res['failed'] == [], res
            check_new_identities(root, renamed)
            for name, item in zip(renamed, doc['profiles']):
                fields = {k: v for k, v in item['config'].items() if k not in ('seed', 'hardwareConcurrency', 'textContrast', 'textGamma', 'created')}
                if fields.get('canvas') != 'noise':
                    fields.pop('canvas', None)
                if fields.get('requireProxy') is not True:
                    fields.pop('requireProxy', None)
                got = fx2.config(name)
                check_new_config(got, fields, got['seed'])
                assert got['seed'] != item['config']['seed']
            assert len(fx2.names()) == 2 * len(names)

            # ---- keep writes the file's keys in the file's order, normalised like createProfile; other keys (also a
            # whitelisted name in another case) are dropped ----
            kept = {'lang': 'en-US', 'seed': 84001, 'timezone': 'UTC', 'platform': 'MacOS', 'group': ' g ', 'note': 'x\r\ny',
                    'canvas': 'NOISE', 'textContrast': '0.5', 'deviceMemory': '8', 'brand': '', 'engine': '', 'created': 'whenever',
                    'proxy': 'http://legacy.invalid:1', 'unknown': {'a': 1}, 'Gpu': 'real'}
            res = svc2.ok('importProfiles', file_of({'name': 'Kept', 'config': kept}), {'identity': 'keep'})
            assert [p['name'] for p in res['created']] == ['Kept'] and res['created'][0]['platform'] == 'macos', res
            assert list(fx2.config('Kept').items()) == [('lang', 'en-US'), ('seed', 84001), ('timezone', 'UTC'), ('platform', 'macos'),
                                                        ('group', 'g'), ('note', 'x\ny'), ('canvas', 'noise'), ('textContrast', 0.5),
                                                        ('deviceMemory', 8), ('brand', ''), ('created', 'whenever')], fx2.config('Kept')
            # A seed is required for keep, not for regenerate
            no_seed = {'timezone': 'UTC', 'lang': 'en-US', 'platform': 'Windows', 'group': '  g  ', 'note': 'a\r\nb', 'proxy': 'p'}
            assert set(svc2.error(400, 'importProfiles', file_of({'name': 'No Seed', 'config': no_seed}), {'identity': 'keep'})['fields']) == {'profiles[0].seed'}
            res = svc2.ok('importProfiles', file_of({'name': 'No Seed', 'config': no_seed}), {'identity': 'regenerate'})
            assert [p['name'] for p in res['created']] == ['No Seed'], res
            check_new_config(fx2.config('No Seed'), dict(timezone='UTC', lang='en-US', platform='windows', group='g', note='a\nb'),
                             fx2.config('No Seed')['seed'])
            check_new_identities(root, ['No Seed'])
            # Within one file: a repeated seed fails (keep), a repeated name is skipped or renamed
            twins = file_of({'name': 'Twin Seed A', 'config': {'seed': 85001, **BASE}}, {'name': 'Twin Seed B', 'config': {'seed': 85001, **BASE}},
                            {'name': 'twin seed a', 'config': {'seed': 85002, **BASE}})
            res = svc2.ok('importProfiles', twins, {'onConflict': 'skip', 'identity': 'keep'})
            assert [p['name'] for p in res['created']] == ['Twin Seed A'] and res['skipped'] == ['twin seed a'], res
            assert [f['name'] for f in res['failed']] == ['Twin Seed B'] and '种子与「Twin Seed A」相同' in res['failed'][0]['message'], res
            res = svc2.ok('importProfiles', twins, {'onConflict': 'rename', 'identity': 'regenerate'})
            assert [p['name'] for p in res['created']] == ['Twin Seed A (2)', 'Twin Seed B', 'twin seed a (3)'] and res['failed'] == [], res
            # A renamed long name stays within 64 characters
            long_name = 'L' * 64
            # Without options the seeds are regenerated (a file from someone else must not hand out its fingerprints)
            res = svc2.ok('importProfiles', file_of({'name': long_name, 'config': {'seed': 86001, **BASE, 'hardwareConcurrency': 6}}))
            assert [p['name'] for p in res['created']] == [long_name] and fx2.config(long_name)['seed'] != 86001, fx2.config(long_name)
            check_new_identities(root, [long_name])
            res = svc2.ok('importProfiles', file_of({'name': long_name, 'config': {'seed': 86001, **BASE}}), {'onConflict': 'rename', 'identity': 'regenerate'})
            assert [p['name'] for p in res['created']] == ['L' * 60 + ' (2)'], res
            # A file near the 60 KB limit: the request body is well over 64 KB once escaped, and goes through
            note = '"\\' * 85
            big = file_of(*[{'name': f'Big {i:03d}', 'config': {'seed': 87000 + i, **BASE, 'note': note}} for i in range(100)])
            body = json.dumps({'args': [big, {'identity': 'keep'}]}).encode()
            assert len(big) <= 61440 and len(body) > 65536, (len(big), len(body))
            count = len(fx2.names())
            try:
                res = svc2.ok('importProfiles', big, {'identity': 'keep'})
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError) as e:
                raise AssertionError(f'a {len(body)}-byte import request was cut off (request body limit too low?)') from e
            assert len(res['created']) == 100 and res['skipped'] == [] and res['failed'] == [] and len(fx2.names()) == count + 100, res['failed']
            assert fx2.config('Big 099') == {'seed': 87099, **BASE, 'note': note}
        finally:
            svc2.stop()
    print('PASS: importProfiles into a fresh install: bad files, options and fields are refused as a whole (every field error '
          'reported, nothing created); keep reproduces the exported configs key by key; skip / rename, seed conflicts, '
          'regenerate (new seed, CPU / text from it, also the default), a 60 KB file over a 64 KB request body')


RECYCLE_PROBE = r'''
$ErrorActionPreference = 'Stop'
$tokens = $null
$problems = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:FP_UI, [ref]$tokens, [ref]$problems)
$defs = @($ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Move-FpToRecycleBin' }, $true))
"DEFS=$($defs.Count)"
$node = $defs[0].Parent
while ($node -and $node -isnot [System.Management.Automation.Language.IfStatementAst]) { $node = $node.Parent }
"GUARD=$(if ($node) { $node.Clauses[0].Item1.Extent.Text })"
. ([scriptblock]::Create($defs[0].Extent.Text))
foreach ($case in @(@('UNC', '\\127.0.0.1\fp-no-such-share\profiles\x'), @('MISSING', $env:FP_MISSING), @('BIG', $env:FP_BIG),
                    @('LOCKED', $env:FP_LOCKED))) {
    if (-not $case[1]) { continue }
    try { Move-FpToRecycleBin $case[1]; "$($case[0])=moved" } catch { "$($case[0])=$($_.Exception.Message)" }
}
# 回收站里有没有来自测试目录的项（只读）
$from = @(foreach ($item in @((New-Object -ComObject Shell.Application).Namespace(10).Items())) {
    [string]$item.ExtendedProperty('System.Recycle.DeletedFrom')
})
"BINNED=$(@($from | Where-Object { $_ -and $_.StartsWith($env:FP_ROOT, [StringComparison]::OrdinalIgnoreCase) }).Count)"
'''

# Move-FpToRecycleBin with a stand-in for the shell (FingerprintBrowser.FpRecycleBin defined first, so the real one is
# never compiled or called): a shell failure says "nothing moved" only while the directory and its config are still there.
FAKE_RECYCLE_PROBE = r'''
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.IO;
namespace FingerprintBrowser {
    public static class FpRecycleBin {
        public static string Recycle(string path) {
            if (Environment.GetEnvironmentVariable("FP_FAKE_PARTIAL") == "1") File.Delete(Path.Combine(path, "fingerprint.json"));
            var e = new InvalidOperationException("FAKE-REASON");
            e.Data["FpHResult"] = unchecked((int)0x80270028);
            throw e;
        }
    }
}
'@
$tokens = $null
$problems = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile($env:FP_UI, [ref]$tokens, [ref]$problems)
$defs = @($ast.FindAll({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Move-FpToRecycleBin' }, $true))
. ([scriptblock]::Create($defs[0].Extent.Text))
foreach ($partial in '0', '1') {
    $env:FP_FAKE_PARTIAL = $partial
    try { Move-FpToRecycleBin $env:FP_FAKE; "FAKE$partial=moved" } catch { "FAKE$partial=$($_.Exception.Message)" }
}
'''


def lock_tree(directory):
    """Hold every file under `directory` open without sharing and every directory without FILE_SHARE_DELETE (like a
    running browser and more): nothing in it can be renamed, moved or deleted until the handles are closed."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    handles = []

    def release():
        for h in handles:
            k32.CloseHandle(h)
        handles.clear()
    try:
        for d, _, files in os.walk(directory):
            for path, share, flags in [*((os.path.join(d, f), 0, 0x80) for f in files), (d, 0x1 | 0x2, 0x02000000)]:
                h = k32.CreateFileW(path, 0x80000000, share, None, 3, flags, None)  # GENERIC_READ, OPEN_EXISTING
                assert h != wintypes.HANDLE(-1).value, (path, ctypes.WinError(ctypes.get_last_error()))
                handles.append(h)
    except BaseException:
        release()
        raise
    return release


def sparse_file(path, size):
    # A file of `size` bytes that uses no disk space: marked sparse (FSCTL_SET_SPARSE) before it is extended. Returns
    # False (and leaves nothing) when the volume has no sparse files; deletes it again if it is not sparse after all.
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    k32.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.POINTER(ctypes.c_longlong), wintypes.DWORD]
    k32.SetEndOfFile.argtypes = k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    k32.GetFileAttributesW.restype = wintypes.DWORD
    k32.GetCompressedFileSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    k32.GetCompressedFileSizeW.restype = wintypes.DWORD
    flags = wintypes.DWORD()
    if not k32.GetVolumeInformationW(os.path.splitdrive(str(path))[0] + '\\', None, 0, None, None, ctypes.byref(flags), None, 0) or not flags.value & 0x40:
        return False
    handle = k32.CreateFileW(str(path), 0xC0000000, 0, None, 1, 0x80, None)
    assert handle != wintypes.HANDLE(-1).value, ctypes.WinError(ctypes.get_last_error())
    try:
        got = wintypes.DWORD()
        assert k32.DeviceIoControl(handle, 0x000900C4, None, 0, None, 0, ctypes.byref(got), None), ctypes.WinError(ctypes.get_last_error())
        assert k32.GetFileAttributesW(str(path)) & 0x200, 'the file did not become sparse'
        assert k32.SetFilePointerEx(handle, size, None, 0) and k32.SetEndOfFile(handle), ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(handle)
    high = wintypes.DWORD()
    used = k32.GetCompressedFileSizeW(str(path), ctypes.byref(high)) | (high.value << 32)
    if path.stat().st_size != size or used > 1 << 20:
        path.unlink()
        raise AssertionError(f'the sparse file uses {used} bytes of disk space; deleted')
    return True


def recycle_bin_function_check():
    """The real Move-FpToRecycleBin (the service checks replace it): defined only when missing; refuses a path without a
    recycle bin (a network path) and a missing directory; and a profile directory the shell cannot put into the recycle bin
    is refused with every file left in place, instead of being deleted for good (the shell silently switches to a permanent
    delete then). The directory holds a sparse file larger than the whole volume, so no recycle bin can take it; it uses no
    disk space. A profile whose files are in use (held open by this test, after checking that the directory really cannot
    be renamed) fails as a whole with a readable reason. Nothing reaches the recycle bin."""
    import shutil as _shutil
    with tempfile.TemporaryDirectory(prefix='fp-recycle-probe-') as d:
        root = Path(d).resolve()
        probe, missing, big, locked = root / 'probe.ps1', root / 'no such profile', root / 'Big', root / 'Locked'
        probe.write_text(RECYCLE_PROBE, encoding='utf-8-sig')
        (big / 'data/Default').mkdir(parents=True)
        (big / 'fingerprint.json').write_text('{"seed": 1}', encoding='utf-8')
        (big / 'data/Default/Cookies').write_bytes(b'cookie jar')
        size = _shutil.disk_usage(root).total + (1 << 30)
        sparse = sparse_file(big / 'data/Default/huge.bin', size)
        (locked / 'data/Default').mkdir(parents=True)
        (locked / 'fingerprint.json').write_text('{"seed": 2}', encoding='utf-8')
        (locked / 'data/lockfile').write_bytes(b'')
        (locked / 'data/Default/Cookies').write_bytes(b'cookie jar')
        release = lock_tree(locked)
        try:
            # Only hand the shell a directory nobody can move: if a plain rename gets through, the case is not run
            try:
                os.rename(locked, root / 'Locked moved')
            except PermissionError:
                in_use = True
            else:
                os.rename(root / 'Locked moved', locked)
                in_use = False
            env = os.environ | {'FP_UI': str(SOURCE / 'fp-ui.ps1'), 'FP_MISSING': str(missing), 'FP_BIG': str(big) if sparse else '',
                                'FP_LOCKED': str(locked) if in_use else '', 'FP_ROOT': str(root)}
            result = subprocess.run([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(probe)], capture_output=True, timeout=300,
                                    env=env, creationflags=subprocess.CREATE_NO_WINDOW)
        finally:
            release()
        out = dict(line.split('=', 1) for line in result.stdout.decode('oem', errors='replace').splitlines() if '=' in line)
        assert result.returncode == 0, (result.stdout + result.stderr).decode('oem', errors='replace')
        assert out['DEFS'] == '1' and out['GUARD'] == '-not (Get-Command Move-FpToRecycleBin -ErrorAction SilentlyContinue)', out
        if sparse:
            # The profile that does not fit: still there, every file intact, and the call says so
            assert big.exists() and (big / 'fingerprint.json').read_text('utf-8') == '{"seed": 1}', ('the profile was deleted for good', out.get('BIG'))
            assert (big / 'data/Default/Cookies').read_bytes() == b'cookie jar' and (big / 'data/Default/huge.bin').stat().st_size == size
            assert '放不进回收站' in out['BIG'] and '没有删除' in out['BIG'], out
        else:
            print('SKIP: the temp volume has no sparse files; the too-big-for-the-recycle-bin case was not run')
        if in_use:
            # Files in use: the shell moves nothing; the reason is readable (no PowerShell wrapper, no bare HRESULT)
            assert out['LOCKED'] == '环境目录里有文件正被其他程序使用（浏览器可能还没完全退出），没有移动任何文件，请稍后再试', out
            assert (locked / 'fingerprint.json').read_text('utf-8') == '{"seed": 2}' and (locked / 'data/Default/Cookies').read_bytes() == b'cookie jar'
            assert sorted(p.name for p in root.iterdir()) == ['Big', 'Locked', 'probe.ps1'], 'something was moved'
        else:
            print('SKIP: the test could not lock a directory; the files-in-use case was not run')
        assert '没有回收站' in out['UNC'] and '找不到目录' in out['MISSING'], out
        assert not missing.exists() and out['BINNED'] == '0', out
        # The shell's failure says "nothing moved" only while the directory and its config are still there (a stand-in
        # for the shell: the real one is never called here)
        fake = root / 'Fake'
        fake.mkdir()
        (fake / 'fingerprint.json').write_text('{"seed": 3}', encoding='utf-8')
        (root / 'fake.ps1').write_text(FAKE_RECYCLE_PROBE, encoding='utf-8-sig')
        result = subprocess.run([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(root / 'fake.ps1')], capture_output=True,
                                timeout=300, env=os.environ | {'FP_UI': str(SOURCE / 'fp-ui.ps1'), 'FP_FAKE': str(fake)},
                                creationflags=subprocess.CREATE_NO_WINDOW)
        out = dict(line.split('=', 1) for line in result.stdout.decode('oem', errors='replace').splitlines() if '=' in line)
        assert result.returncode == 0, (result.stdout + result.stderr).decode('oem', errors='replace')
        assert out['FAKE0'] == 'FAKE-REASON', out
        assert out['FAKE1'] == f'「{fake}」没有完整移到回收站（0x80270028），请到回收站和环境目录里查看。', out
    print('PASS: the real Move-FpToRecycleBin is defined only when missing, refuses paths without a recycle bin and missing '
          'directories, and refuses (deleting nothing) a profile the shell would have deleted for good because it does not fit '
          'into the recycle bin, or whose files are in use (with a readable reason); it says nothing moved only when the '
          'directory is intact; nothing reached the recycle bin')


def long_path(path):
    """A \\\\?\\ path: names ending in a dot or a space reach the disk as they are (Win32 paths drop those)."""
    return '\\\\?\\' + str(path)


def write_raw_profile(profiles, name, cfg):
    os.mkdir(long_path(profiles / name))
    with open(long_path(profiles / name / 'fingerprint.json'), 'w', encoding='utf-8') as f:
        f.write(json.dumps(cfg))


def raw_seed(profiles, name):
    with open(long_path(profiles / name / 'fingerprint.json'), encoding='utf-8-sig') as f:
        return json.load(f)['seed']


def start_stand_in(root, tag, mode, procs):
    """One STAND_IN process (appended to `procs` at once, so the caller can always stop it); returns (process, log)."""
    script, log, ready = root / 'stand_in.py', root / f'stand-in-{tag}.log', root / f'stand-in-{tag}.ready'
    if not script.exists():
        script.write_text(STAND_IN, encoding='utf-8')
    proc = subprocess.Popen([sys.executable, str(script), '--mode', mode, '--log', str(log), '--ready', str(ready)],
                            creationflags=subprocess.CREATE_NO_WINDOW)
    procs.append(proc)
    for _ in range(300):
        if ready.exists() and ready.read_text('utf-8').strip():
            return proc, log
        assert proc.poll() is None, f'stand-in {tag} exited with {proc.returncode}'
        time.sleep(.1)
    raise AssertionError(f'stand-in {tag} did not start')


def alias_check():
    """Directory names that do not survive a Win32 round trip ("Shop." and "Work ", made through \\\\?\\ paths) resolve to
    their neighbours "Shop" / "Work" in every Win32 call: they are not listed, and recycling, renaming, closing and every
    other call refuse them instead of acting on the neighbour."""
    with tempfile.TemporaryDirectory(prefix='fp-ui alias #%测试-') as directory:
        root = Path(directory).resolve()
        make_install(root)
        fx = Fixture(root)
        seeds = {'Shop': 66001, 'Shop.': 66002, 'Work': 66003, 'Work ': 66004}
        svc = None
        try:
            svc = Service(root, env_for(root))
            # profiles removed while the interface is open: names are not found, a new profile makes it again
            fx.profiles.rmdir()
            assert svc.error(404, 'renameProfile', 'Shop', 'Moved')['code'] == 'NOT_FOUND'
            assert [f['code'] for f in svc.ok('recycleProfiles', ['Shop'])['failed']] == ['NOT_FOUND']
            assert svc.ok('createProfile', dict(name='First', seed='66000', **BASE))['name'] == 'First'
            shutil.rmtree(fx.profiles / 'First')
            for name, seed in seeds.items():
                write_raw_profile(fx.profiles, name, dict(seed=seed, **BASE))
            assert sorted(os.listdir(long_path(fx.profiles))) == sorted(seeds), os.listdir(long_path(fx.profiles))
            # Every row reads its own config: no second "Shop" showing Shop's seed
            assert {p['name']: p['seed'] for p in svc.ok('listProfiles')} == {'Shop': '66001', 'Work': '66003'}
            assert svc.ok('listRunning') == []
            for alias in ('Shop.', 'Work '):
                res = svc.ok('recycleProfiles', [alias])
                assert res['recycled'] == [] and [(f['name'], f['code']) for f in res['failed']] == [(alias, 'NOT_FOUND')], res
                for method, args in (('renameProfile', (alias, 'Renamed')), ('updateProfile', (alias, {'group': 'g'})),
                                     ('launchProfile', (alias,)), ('exportProfiles', ([alias],)), ('openProfileFolder', (alias,))):
                    assert svc.error(404, method, *args)['code'] == 'NOT_FOUND', (method, args)
                res = svc.ok('pinProfiles', [alias], 'chromium')
                assert res['updated'] == [] and [f['code'] for f in res['failed']] == ['NOT_FOUND'], res
                assert svc.ok('closeProfiles', [alias]) == {'closed': [], 'stillRunning': [], 'notRunning': [alias]}
            assert not fx.lines('TEST_RECYCLED') and not fx.lines('TEST_LAUNCHES') and not fx.lines('TEST_OPENED')
            assert {n: raw_seed(fx.profiles, n) for n in seeds} == seeds, 'a profile was changed through an alias'
            # The real directories still work, and leave the odd ones where they are
            assert svc.ok('recycleProfiles', ['Shop']) == {'recycled': ['Shop'], 'failed': []}
            assert fx.lines('TEST_RECYCLED') == [str(fx.profiles / 'Shop')]
            assert svc.ok('renameProfile', 'Work', 'Work 2')['seed'] == '66003'
            assert sorted(os.listdir(long_path(fx.profiles))) == ['Shop.', 'Work ', 'Work 2'], os.listdir(long_path(fx.profiles))
            assert (raw_seed(fx.profiles, 'Shop.'), raw_seed(fx.profiles, 'Work ')) == (66002, 66004)
            assert [p['name'] for p in svc.ok('listProfiles')] == ['Work 2']
        finally:
            if svc:
                svc.stop()
            for name in ('Shop.', 'Work '):
                shutil.rmtree(long_path(fx.profiles / name), ignore_errors=True)
    print('PASS: directories whose names end in a dot or a space are not listed, and recycling, renaming, closing, pinning, '
          'updating, exporting, launching and opening them are refused instead of acting on "Shop" / "Work"; a missing '
          'profiles directory means "not found" and is made again by the next new profile')


def case_check():
    """A profiles directory with per-directory case sensitivity (fsutil setCaseSensitiveInfo, on this test's own temporary
    directory only) holding "Shop" and "shop": neither name is resolved, because the running check and closing do not tell
    case apart and would act on both; names taken in another case are refused for new profiles, batches, renames and imports."""
    with tempfile.TemporaryDirectory(prefix='fp-ui case #%测试-') as directory:
        root = Path(directory).resolve()
        make_install(root)
        fx = Fixture(root)
        fx.profiles.mkdir()
        r = subprocess.run(['fsutil', 'file', 'setCaseSensitiveInfo', str(fx.profiles), 'enable'], capture_output=True, timeout=60,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        (fx.profiles / 'Probe').mkdir()
        sensitive = r.returncode == 0 and not (fx.profiles / 'probe').exists()
        (fx.profiles / 'Probe').rmdir()
        if not sensitive:
            print('SKIP: per-directory case sensitivity is not available; the Shop / shop case was not run')
            return
        fx.write('Shop', dict(seed=67001, **BASE))
        fx.write('shop', dict(seed=67002, **BASE))
        fx.write('Work', dict(seed=67003, **BASE))
        assert set(fx.names()) == {'Shop', 'shop', 'Work'}, fx.names()
        stored = {n: fx.raw(n) for n in ('Shop', 'shop')}
        svc, stand_ins = None, []
        try:
            svc = Service(root, env_for(root))
            assert {p['name']: p['seed'] for p in svc.ok('listProfiles')} == {'Shop': '67001', 'shop': '67002', 'Work': '67003'}
            for name in ('Shop', 'shop', 'SHOP'):
                res = svc.ok('recycleProfiles', [name])
                assert res['recycled'] == [] and res['failed'][0]['code'] == 'NOT_FOUND' and '名称有歧义' in res['failed'][0]['message'], res
                for method, args in (('renameProfile', (name, 'Other')), ('updateProfile', (name, {'group': 'g'})),
                                     ('launchProfile', (name,)), ('exportProfiles', ([name],)), ('openProfileFolder', (name,))):
                    assert '名称有歧义' in svc.error(404, method, *args)['message'], (method, args)
            # Both browsers are running (stand-ins of this test): closing either name posts nothing to any of them
            for tag, name in (('upper', 'Shop'), ('lower', 'shop')):
                proc, log = start_stand_in(root, tag, 'ignore', stand_ins)
                proc.profile, proc.log = name, log
            fx.processes(*(f'{p.pid}|"{fx.chrome}" --user-data-dir="{fx.profiles / p.profile / "data"}" --no-first-run' for p in stand_ins))
            for name in ('shop', 'Shop'):
                assert svc.ok('closeProfiles', [name], {'timeoutMs': 1000}) == {'closed': [], 'stillRunning': [], 'notRunning': [name]}
            assert all(lines(p.log) == [] and p.poll() is None for p in stand_ins), 'WM_CLOSE reached a browser of the other directory'
            fx.processes()
            assert not fx.lines('TEST_RECYCLED') and not fx.lines('TEST_LAUNCHES') and not fx.lines('TEST_OPENED')
            assert {n: fx.raw(n) for n in stored} == stored, 'a profile was changed through the other name'
            # Taken in another case: a new profile, a batch name, a rename target; an import skips or renames it
            assert svc.error(400, 'createProfile', dict(name='SHOP', seed='67010', **BASE))['fields'] == {'name': '已有同名环境'}
            assert svc.error(400, 'renameProfile', 'Work', 'sHoP')['fields'] == {'name': '已有同名环境'}
            fx.write('batch1', dict(seed=67004, **BASE))
            err = svc.error(400, 'createProfiles', dict(timezone='UTC', lang='en-US'), {'count': 1, 'namePrefix': 'BATCH'})
            assert '已有同名环境' in err['fields']['namePrefix'], err
            text = json.dumps({'format': 'fingerprint-browser.profiles', 'version': 1, 'exportedAt': 1, 'engine': {'id': None, 'version': None},
                               'profiles': [{'name': 'SHOP', 'config': dict(seed=67020, **BASE)}]})
            assert svc.ok('importProfiles', text, {'onConflict': 'skip'}) == {'created': [], 'skipped': ['SHOP'], 'failed': []}
            assert [p['name'] for p in svc.ok('importProfiles', text, {'onConflict': 'rename'})['created']] == ['SHOP (2)']
            # A name with exactly one directory in any case still resolves
            assert svc.ok('renameProfile', 'WORK', 'Work 2')['name'] == 'Work 2'
            assert set(fx.names()) == {'Shop', 'shop', 'Work 2', 'batch1', 'SHOP (2)'}, fx.names()
        finally:
            for proc in stand_ins:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(10)
            if svc:
                svc.stop()
    print('PASS: with case-sensitive profiles, "Shop" / "shop" are refused as ambiguous (recycling, renaming, closing: no '
          'WM_CLOSE to either browser), and names taken in another case are refused for new profiles, batches, renames and imports')


# Profiles that take the first FILLERS cells of the 61 x 21 text parameter grid (in New-TextParams order).
FILLERS = 400


def read_ops(proc):
    """Read operations a process has done so far (GetProcessIoCounters): every file read counts."""
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ('reads', 'writes', 'others', 'read_bytes', 'write_bytes', 'other_bytes')]
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.GetProcessIoCounters.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters)]
    c = Counters()
    assert k32.GetProcessIoCounters(int(proc._handle), ctypes.byref(c)), ctypes.WinError(ctypes.get_last_error())
    return c.reads


def batch_identity_check():
    """createProfiles and importProfiles (regenerate) read the other profiles once per batch, not once per new profile, and
    pick the same text parameters as reading them again before each one: with the first 400 pairs of the grid taken in one
    block, 20 new profiles get 20 different pairs, none of them taken. The service's own read operations are counted
    against one listEngines (which reads every config once)."""
    with tempfile.TemporaryDirectory(prefix='fp-ui batch #%测试-') as directory:
        root = Path(directory).resolve()
        make_install(root)
        fx = Fixture(root)
        taken = {(CONTRAST[k % len(CONTRAST)], GAMMA[k // len(CONTRAST)]) for k in range(FILLERS)}
        for k, (c, g) in enumerate(sorted(taken)):
            fx.write(f'Filler {k:03d}', {'seed': 990001 + k, 'textContrast': c, 'textGamma': g})
        svc = None
        try:
            svc = Service(root, env_for(root))
            before = read_ops(svc.proc)
            svc.ok('listEngines')
            once = read_ops(svc.proc) - before
            assert once >= FILLERS, once
            entries = [{'name': f'Imported {i:02d}', 'config': {'seed': 68000 + i, **BASE}} for i in range(1, 21)]
            text = json.dumps({'format': 'fingerprint-browser.profiles', 'version': 1, 'exportedAt': 1,
                               'engine': {'id': None, 'version': None}, 'profiles': entries})
            for method, args, names in (
                    ('createProfiles', (dict(timezone='UTC', lang='en-US'), {'count': 20, 'namePrefix': 'Batch '}), [f'Batch {i:02d}' for i in range(1, 21)]),
                    ('importProfiles', (text, {'identity': 'regenerate'}), [e['name'] for e in entries])):
                before = read_ops(svc.proc)
                res = svc.ok(method, *args)
                ops = read_ops(svc.proc) - before
                assert [p['name'] for p in res['created']] == names and res['failed'] == [], res
                check_new_identities(root, names)
                pairs = [(fx.config(n)['textContrast'], fx.config(n)['textGamma']) for n in names]
                assert len(set(pairs)) == len(pairs) and not set(pairs) & taken, (method, pairs)
                taken |= set(pairs)
                # Reading every profile again for each new one would be about 20 times `once`
                assert ops < 4 * once, (method, ops, once)
        finally:
            if svc:
                svc.stop()
    print(f'PASS: createProfiles / importProfiles (regenerate) read the {FILLERS} other profiles once per batch and still give '
          '20 new profiles 20 different free text parameter pairs, exactly as reading them again before each one would')


def window_check(root, env, launches):
    """fp.ps1 -Ui opens one --app window with the current engine and a separate ui-data, and exits when it closes."""
    (root / 'window.ps1').write_text(WINDOW_WRAPPER, encoding='utf-8-sig')
    launches.unlink(missing_ok=True)
    started = time.time()
    result = subprocess.run([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(root / 'window.ps1')],
                            capture_output=True, timeout=120, env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    elapsed = time.time() - started
    assert result.returncode == 0, (result.stdout + result.stderr).decode('oem', errors='replace')
    assert elapsed >= 3, f'the service exited before its window closed ({elapsed:.1f}s)'
    [entry] = [json.loads(line) for line in lines(launches)]
    args = entry['Arguments']
    assert entry['FilePath'] == str(root / 'chromium-privacy-150/chrome.exe') and entry['PassThru'], entry
    [app] = [a for a in args if a.startswith('--app=')]
    assert re.fullmatch(r'--app=http://127\.0\.0\.1:\d+/#token=[A-Za-z0-9_-]{43}', app), app
    assert f'--user-data-dir="{root / "ui-data"}"' in args and '--proxy-server=127.0.0.1:9' in args and '--no-proxy-server' not in args, args
    assert '--disable-spoofing=font,canvas,audio,clientrects,gpu' in args and '--disable-extensions' in args, args
    assert not any(a.startswith(('--remote-debugging', '--no-sandbox', '--disable-web-security', '--load-extension')) for a in args), args
    assert all(a.startswith('--user-data-dir="') or not re.search(r'[\s"]', a) for a in args), args
    print(f'PASS: fp.ps1 -Ui opens one --app window (current engine, ui-data, spoofing off, dead proxy for anything but loopback, '
          f'no debugging) and exits {elapsed:.0f}s later when it closes')


# fp.ps1 -Ui with a stand-in browser that has a real window (class Chrome_WidgetWin_1): the process query reports it with
# the --user-data-dir of this install directory, as Windows would.
SINGLE_WRAPPER = r'''
$ErrorActionPreference = 'Stop'
function Get-CimInstance {
    param([string]$ClassName, [string]$Filter)
    if (-not (Test-Path -LiteralPath $env:TEST_PROCS)) { return }
    foreach ($line in [IO.File]::ReadAllLines($env:TEST_PROCS)) {
        if ($line -notmatch '^(\d+)\|(.*)$') { continue }
        $id, $command = [int]$Matches[1], $Matches[2]
        if (Get-Process -Id $id -ErrorAction SilentlyContinue) { [pscustomobject]@{ ProcessId = $id; CommandLine = $command } }
    }
}
function Start-Process {
    param([string]$FilePath, [string[]]$ArgumentList, [string]$WorkingDirectory, [switch]$PassThru)
    [IO.File]::AppendAllText($env:TEST_LAUNCHES, (@{ FilePath = $FilePath } | ConvertTo-Json -Compress) + "`n", (New-Object Text.UTF8Encoding $false))
    $si = New-Object Diagnostics.ProcessStartInfo $env:TEST_PYTHON, "`"$env:TEST_ROOT\stand_in.py`" --mode close --log `"$env:TEST_ROOT\si.log`" --ready `"$env:TEST_ROOT\si.ready`" --life 60"
    $si.UseShellExecute = $false
    $si.CreateNoWindow = $true
    $p = [Diagnostics.Process]::Start($si)
    $data = $ArgumentList | Where-Object { $_ -like '--user-data-dir=*' }
    [IO.File]::WriteAllText($env:TEST_PROCS, "$($p.Id)|`"$FilePath`" $data")
    return $p
}
& (Join-Path $env:TEST_ROOT 'fp.ps1') -Ui
'''
IDENTITY = r'''
$ErrorActionPreference = 'Stop'
$text = [IO.File]::ReadAllText($env:TEST_SERVICE)
$from = $text.IndexOf('using System;')
Add-Type -ReferencedAssemblies System.Security -TypeDefinition $text.Substring($from, $text.IndexOf("'@", $from) - $from)
[FingerprintBrowser.UiWindows]::GetIdentity([FingerprintBrowser.UiWindows]::MainWindow([int]$env:TEST_PID))
'''


def single_window_check(root, env, launches):
    """One interface per install directory: while it is open another start only brings its window to the front; the window gets
    its own taskbar identity; once it is closed the next start opens a new one."""
    (root / 'single.ps1').write_text(SINGLE_WRAPPER, encoding='utf-8-sig')
    (root / 'identity.ps1').write_text(IDENTITY, encoding='utf-8-sig')
    (root / 'stand_in.py').write_text(STAND_IN, encoding='utf-8')
    launches.unlink(missing_ok=True)
    (root / FILES['TEST_PROCS']).unlink(missing_ok=True)
    env = env | {'TEST_PYTHON': sys.executable, 'TEST_SERVICE': str(SOURCE / 'fp-ui.ps1')}
    run = [PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File']
    quiet = dict(creationflags=subprocess.CREATE_NO_WINDOW)
    first = subprocess.Popen([*run, str(root / 'single.ps1')], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **quiet)
    try:
        ready = root / 'si.ready'
        for _ in range(300):
            if ready.exists() and ready.read_text() or first.poll() is not None:
                break
            time.sleep(.1)
        assert first.poll() is None, first.stdout.read().decode('oem', 'replace')
        pid = ready.read_text()
        for _ in range(60):
            r = subprocess.run([*run, str(root / 'identity.ps1')], env=env | {'TEST_PID': pid}, capture_output=True, timeout=60, **quiet)
            if r.stdout.strip():
                break
            time.sleep(.2)
        assert r.stdout.decode('oem').strip() == 'FingerprintBrowser.Manager', (r.stdout, r.stderr)
        started = time.time()
        second = subprocess.run([*run, str(root / 'single.ps1')], env=env, capture_output=True, timeout=60, **quiet)
        took = time.time() - started
        assert second.returncode == 0 and took < 15, (second.returncode, took, second.stdout.decode('oem', 'replace'))
        assert first.poll() is None and len(lines(launches)) == 1, 'the second start opened another window or ended the first service'
        subprocess.run(['taskkill', '/F', '/PID', pid], capture_output=True, **quiet)
        assert first.wait(timeout=30) == 0, first.stdout.read().decode('oem', 'replace')
        ready.unlink()
        third = subprocess.Popen([*run, str(root / 'single.ps1')], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **quiet)
        for _ in range(300):
            if ready.exists() and ready.read_text():
                break
            time.sleep(.1)
        assert len(lines(launches)) == 2, 'the interface did not open again after it was closed'
        subprocess.run(['taskkill', '/F', '/PID', ready.read_text()], capture_output=True, **quiet)
        assert third.wait(timeout=30) == 0
    finally:
        if first.poll() is None:
            first.kill()
    installer = (SOURCE / 'packaging/FingerprintBrowser.iss').read_text('utf-8-sig')
    assert installer.count('AppUserModelID: "FingerprintBrowser.Manager"') == 2, 'the shortcuts use another taskbar identity than the window'
    print(f'PASS: one interface per install directory: a second start activates the open window ({took:.1f}s, exit 0, nothing launched), the window '
          'carries the taskbar identity of the installed shortcuts, and a new window opens once the old one is closed')


def engine_build_check():
    """buildEngine on an install directory that only has a (synthetic) original engine: progress, the new default engine, launches with it,
    and a failed or impossible build."""
    from test_engine_build import synthetic
    with tempfile.TemporaryDirectory(prefix='fp-ui build-') as directory:
        root = Path(directory).resolve()
        patched = synthetic(root, size=60 << 20)
        patch = (root / 'data/engine_privacy_150.json').read_bytes()
        shutil.rmtree(root / 'data')
        make_engine(root, 'chromium-privacy-150')  # only its language packs, for the fake original engine
        for pak in (root / 'chromium-privacy-150/locales').iterdir():
            shutil.copy2(pak, root / 'chromium/locales' / pak.name)
        shutil.rmtree(root / 'chromium-privacy-150')
        for item in ('fp.ps1', 'fp-ui.ps1', 'fp-engine.ps1'):
            shutil.copy2(SOURCE / item, root / item)
        for folder in ('ui', 'data', 'check'):
            shutil.copytree(SOURCE / folder, root / folder)
        (root / 'data/engine_privacy_150.json').write_bytes(patch)
        (root / 'wrapper.ps1').write_text(WRAPPER, encoding='utf-8-sig')
        (root / FILES['TEST_BIN']).mkdir()
        fx = Fixture(root)
        fx.write('旧环境', dict(seed=4242, platform='windows', brand='Chrome', timezone='UTC', lang='en-US'))
        svc = Service(root, env_for(root))
        try:
            def engines():
                listing = svc.ok('listEngines')
                return listing, {e['id']: e for e in listing['engines']}['chromium-privacy-150']

            def finish(listing):
                states = []
                for _ in range(600):
                    states.append(listing['build'])
                    if listing['build']['state'] != 'running':
                        return states
                    time.sleep(.02)
                    listing = svc.ok('listEngines')
                raise AssertionError(states[-3:])
            listing, newest = engines()
            assert not newest['exists'] and listing['build'] is None and listing['buildBlock'] == '', listing
            assert svc.ok('getOverview')['engine']['id'] == 'chromium'
            begun = svc.ok('buildEngine')
            assert begun['build']['state'] in ('running', 'done') and begun['buildBlock'] == '', begun['build']
            if begun['build']['state'] == 'running':
                assert svc.ok('buildEngine')['build']['state'] in ('running', 'done'), 'a second click while building is not an error'
            states = finish(begun)
            assert states[-1] == {'state': 'done', 'percent': 100, 'message': ''}, states[-1]
            percents = [s['percent'] for s in states]
            assert percents == sorted(percents) and all(p < 100 for p in percents[:-1]), percents
            listing, newest = engines()
            assert newest['exists'] and newest['check'] == 'ok' and newest['version'] == VERSION, newest
            assert (root / 'chromium-privacy-150/chrome.dll').read_bytes() == patched
            assert svc.ok('getOverview')['engine']['id'] == 'chromium-privacy-150' and listing['engines'][0] == newest
            svc.ok('launchProfile', '旧环境')
            launch = json.loads(fx.lines('TEST_LAUNCHES')[-1])
            assert launch['FilePath'] == str(fx.chrome) and '--disable-spoofing=canvas,audio,clientrects' in launch['Arguments'], launch
            assert svc.error(400, 'buildEngine')['code'] == 'INVALID_CONFIG'
            # A build that fails leaves the reason and no directory; the launcher goes on with the engine it has
            shutil.rmtree(root / 'chromium-privacy-150')
            dll = root / 'chromium/chrome.dll'
            good = dll.read_bytes()
            dll.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
            last = finish(svc.ok('buildEngine'))[-1]
            assert last['state'] == 'failed' and 'SHA-256' in last['message'], last
            assert not [p.name for p in root.iterdir() if p.name.startswith('chromium-privacy-150')]
            assert svc.ok('getOverview')['engine']['id'] == 'chromium'
            dll.write_bytes(b'another version')
            err = svc.error(409, 'buildEngine')
            assert err['code'] == 'ENGINE_MISSING' and VERSION in err['message'] and svc.ok('listEngines')['buildBlock'] == err['message'], err
        finally:
            svc.stop()
    print(f'PASS: buildEngine makes the newest engine from the original one in the background ({len(states)} polls, rising progress), it becomes the '
          'default for unpinned profiles at once; repeated clicks, a failed build and an unsuitable original engine are handled')


# ---------- the mock data layer (ui/js/mock-api.js) against the service ----------
# The same call sequence runs on both sides; results are compared by shape (keys, nesting, value types; null matches
# anything), errors by code and field names. New names only, so the fixture's own profiles are not touched.
GONE = '形状不存在'
PARITY_STEPS = [
    ('overview', 'getOverview', []),
    ('running', 'listRunning', []),
    ('choices', 'getChoices', []),
    ('engines', 'listEngines', []),
    ('build-installed', 'buildEngine', []),
    ('release-page', 'openReleasePage', []),
    ('network', 'runNetworkCheck', []),
    ('seed', 'randomSeed', []),
    ('identity', 'suggestIdentity', ['123456']),
    ('identity-bad', 'suggestIdentity', ['abc']),
    ('create', 'createProfile', [{'name': '形状甲', 'seed': '123456', 'platform': 'windows', 'brand': 'Chrome',
                                  'timezone': 'UTC', 'lang': 'en-US'}]),
    ('create-bad', 'createProfile', [{'name': '形状乙', 'seed': '1', 'platform': 'macos', 'brand': 'Opera',
                                      'timezone': 'Mars/Phobos', 'lang': 'zz-ZZ', 'gpu': 'real'}]),
    ('list', 'listProfiles', []),
    ('update', 'updateProfile', ['形状甲', {'note': '备注\r\n第二行', 'group': ' 组 '}]),
    ('rename', 'renameProfile', ['形状甲', '形状丙']),
    ('rename-bad', 'renameProfile', ['形状丙', 'bad/name']),
    ('update-many', 'updateProfiles', [['形状丙', GONE], {'group': '组二'}]),
    ('update-many-bad', 'updateProfiles', [['形状丙'], {'lang': 'en-GB'}]),
    ('pin', 'pinProfiles', [['形状丙', GONE], 'chromium-canvas-fixed-150']),
    ('pin-bad', 'pinProfiles', [['形状丙'], 'Chromium']),
    ('unpin', 'pinProfiles', [['形状丙'], None]),
    ('proxy', 'checkLocalProxy', ['socks5://127.0.0.1:7891']),
    ('proxy-bad', 'checkLocalProxy', ['ftp://127.0.0.1:1']),
    # Its answer needs a proxy to log in to: compared in test_ui_proxy.py
    ('exit-none', 'checkProxy', [{}]),
    ('exit-bad', 'checkProxy', [{'remoteProxy': 'gate.example.com', 'remoteProxyUser': 'a:b', 'other': 1}]),
    ('exit-unset', 'checkProxy', [{'name': '形状丙'}]),
    ('exit-gone', 'checkProxy', [{'name': GONE}]),
    ('own-proxy', 'updateProfile', ['形状丙', {'remoteProxy': 'socks5://gate.example.com:1080', 'remoteProxyUser': 'u', 'remoteProxyPassword': 'p'}]),
    ('own-proxy-both', 'updateProfile', ['形状丙', {'localProxy': 'http://127.0.0.1:1'}]),
    ('own-proxy-login', 'updateProfile', ['形状丙', {'remoteProxyUser': None, 'remoteProxyPassword': 'p'}]),
    ('own-proxy-off', 'updateProfile', ['形状丙', {'remoteProxy': None}]),
    ('export', 'exportProfiles', [['形状丙']]),
    ('import-rename', 'importProfiles', ['@export', {'onConflict': 'rename', 'identity': 'regenerate'}]),
    ('import-skip', 'importProfiles', ['@export', {'onConflict': 'skip', 'identity': 'keep'}]),
    ('import-bad', 'importProfiles', [json.dumps({'format': 'fingerprint-browser.profiles', 'version': 1, 'exportedAt': 1,
                                                  'engine': {'id': None, 'version': None},
                                                  'profiles': [{'name': '形状坏', 'config': {'seed': 123, 'timezone': 'Mars/Phobos',
                                                                                             'lang': 'en-US'}}]}),
                                      {'onConflict': 'skip', 'identity': 'keep'}]),
    ('create-many', 'createProfiles', [{'timezone': 'UTC', 'lang': 'en-US', 'group': '批'}, {'count': 2, 'namePrefix': '形状批'}]),
    ('create-many-bad', 'createProfiles', [{'timezone': 'UTC', 'lang': 'en-US', 'seed': '1'}, {'count': 0, 'namePrefix': '形状批'}]),
    ('close', 'closeProfiles', [['形状丙']]),
    ('launch', 'launchProfile', ['形状丙']),
    ('launch-bad', 'launchProfile', ['形状丙', {'url': 'https://example.invalid/', 'check': True}]),
    ('launch-missing', 'launchProfile', [GONE]),
    ('folder', 'openProfileFolder', ['形状丙']),
    ('folders', 'openProfilesFolder', []),
    ('install', 'openInstallFolder', []),
    ('settings', 'getSettings', []),
    ('settings-save', 'saveSettings', [{}]),
    ('recycle', 'recycleProfiles', [['形状丙 (2)', '形状批1', '形状批2', GONE]]),
]

MOCK_RUNNER = r'''
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const [dir, stepsFile] = process.argv.slice(2);
const store = {};
global.window = global;
global.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } };
// the mock only waits to look like a network: keep the order, drop the delay
global.setTimeout = ((orig) => (fn, ms, ...rest) => orig(fn, 0, ...rest))(global.setTimeout);
for (const f of ['rules.js', 'mock-api.js', 'util.js']) vm.runInThisContext(fs.readFileSync(path.join(dir, f), 'utf8'), { filename: f });
const FP = global.FP;
FP.state = {};
const steps = JSON.parse(fs.readFileSync(stepsFile, 'utf8'));
(async () => {
  const out = {};
  for (const [label, method, args] of steps) {
    const real = args.map((a) => (a === '@export' ? out.export.value.content : a));
    try {
      out[label] = { value: await FP.api[method](...real) };
    } catch (e) {
      out[label] = { error: { code: e.code || null, fields: e.fields ? Object.keys(e.fields).sort() : null } };
    }
  }
  process.stdout.write(JSON.stringify(out));
})();
'''


def shape(value):
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(value[0])] if value else []
    if value is None:
        return None
    return 'bool' if isinstance(value, bool) else 'num' if isinstance(value, (int, float)) else 'str'


def shape_diff(a, b, at=''):
    if a is None or b is None:
        return []
    if isinstance(a, dict) and isinstance(b, dict):
        out = [f'{at}.{k}: only in the {"service" if k in a else "mock"}' for k in sorted(set(a) ^ set(b))]
        for k in sorted(set(a) & set(b)):
            out += shape_diff(a[k], b[k], f'{at}.{k}')
        return out
    if isinstance(a, list) and isinstance(b, list):
        return shape_diff(a[0], b[0], at + '[0]') if a and b else []
    return [] if a == b else [f'{at}: service {a} / mock {b}']


def api_parity_check(svc, fx):
    """mock-api.js, api.js and the service's $UiMethods list the same functions with the same parameters and payloads."""
    ps = (SOURCE / 'fp-ui.ps1').read_text('utf-8-sig')
    block = re.search(r'^\$UiMethods = @\{\r?\n(.*?)^\}', ps, re.S | re.M).group(1)
    service = {m.group(1): [p.strip().lstrip('$') for p in (m.group(2) or '').split(',') if p.strip()]
               for m in re.finditer(r'^\s*(\w+)\s*=\s*\{\s*(?:param\(([^)]*)\))?', block, re.M)}
    mock_src = (SOURCE / 'ui/js/mock-api.js').read_text('utf-8')
    mblock = re.search(r'FP\.api = \{\n(.*?)\n  \};', mock_src, re.S).group(1)
    mock = {m.group(1): [p.strip() for p in m.group(2).split(',') if p.strip()]
            for m in re.finditer(r'^    async (\w+)\(([^)]*)\)', mblock, re.M)}
    api = re.findall(r"^\s+(\w+): method\('(\w+)'\)", (SOURCE / 'ui/js/api.js').read_text('utf-8'), re.M)
    assert api and all(a == b for a, b in api), api
    assert set(service) == set(mock) == {a for a, _ in api} and len(service) == 28, (sorted(service), sorted(mock), api)
    assert service == mock, {k: (service[k], mock[k]) for k in service if service[k] != mock[k]}
    assert {m for _, m, _ in PARITY_STEPS} == set(service), 'every function is exercised'

    node = shutil.which('node')
    if not node:
        print('SKIP: mock-api.js payload parity (node not found); the function tables match')
        return
    fx.file('TEST_PORTS').write_text('7891\n', encoding='utf-8')
    fx.processes()
    got = {}
    for label, method, args in PARITY_STEPS:
        real = [got['export']['value']['content'] if a == '@export' else a for a in args]
        status, data, _ = svc.api(method, *real)
        if status == 200:
            got[label] = {'value': data}
        else:
            err = data['error']
            assert status == {'NOT_FOUND': 404}.get(err['code'], 400), (label, status, err)
            got[label] = {'error': {'code': err['code'], 'fields': sorted(err['fields']) if err.get('fields') else None}}
    svc.ok('recycleProfiles', ['形状丙'])
    with tempfile.TemporaryDirectory(prefix='fp-mock-') as d:
        steps, runner = Path(d) / 'steps.json', Path(d) / 'runner.js'
        steps.write_text(json.dumps(PARITY_STEPS, ensure_ascii=False), encoding='utf-8')
        runner.write_text(MOCK_RUNNER, encoding='utf-8')
        r = subprocess.run([node, str(runner), str(SOURCE / 'ui/js'), str(steps)], capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr.decode('utf-8', 'replace')
        mocked = json.loads(r.stdout.decode('utf-8'))
    for side in (got, mocked):
        side['list'] = {'value': next(p for p in side['list']['value'] if p['name'] == '形状甲')}
        side['export']['value'] = dict(side['export']['value'], content=json.loads(side['export']['value']['content']))
        # interface settings are free-form per side (earlier checks saved some here): only both must be objects
        for label in ('settings', 'settings-save'):
            assert isinstance(side[label].get('value'), dict), (label, side[label])
            side[label] = {'value': {}}
    problems = []
    for label, _, _ in PARITY_STEPS:
        a, b = got[label], mocked[label]
        if 'error' in a or 'error' in b:
            if a.get('error') != b.get('error'):
                problems.append(f'{label}: service {a.get("error") or "ok"} / mock {b.get("error") or "ok"}')
            continue
        problems += [f'{label}{d}' for d in shape_diff(shape(a['value']), shape(b['value']))]
    assert not problems, '\n'.join(problems)
    assert got['choices']['value']['brands'] == mocked['choices']['value']['brands'] == ['Chrome', 'Edge', '']
    print(f'PASS: mock-api.js, api.js and $UiMethods list the same 28 functions and parameters; {len(PARITY_STEPS)} calls give '
          'the same payload shapes, error codes and field names on the mock and the service')


NAME_RUNNER = r'''
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const [dir, namesFile] = process.argv.slice(2);
global.window = global;
vm.runInThisContext(fs.readFileSync(path.join(dir, 'rules.js'), 'utf8'), { filename: 'rules.js' });
const names = JSON.parse(fs.readFileSync(namesFile, 'utf8'));
process.stdout.write(JSON.stringify(names.map((n) => global.FP.rules.name(n))));
'''


def name_rule_parity_check(svc, fx):
    """ui/js/rules.js name() and the service (Get-UiNameError) accept and refuse the same names (run in node when available)."""
    node = shutil.which('node')
    if not node:
        print('SKIP: name rule parity (node not found)')
        return
    names = [n for n, _ in BAD_NAMES] + GOOD_NAMES + ['Plain Name', 'a/b', ' Shop', 'Shop.', 'con', 'x' * 65, '\u2028', 'Shop\u0085']
    with tempfile.TemporaryDirectory(prefix='fp-names-') as d:
        names_file, runner = Path(d) / 'names.json', Path(d) / 'runner.js'
        names_file.write_text(json.dumps(names), encoding='utf-8')
        runner.write_text(NAME_RUNNER, encoding='utf-8')
        r = subprocess.run([node, str(runner), str(SOURCE / 'ui/js'), str(names_file)], capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr.decode('utf-8', 'replace')
        interface = json.loads(r.stdout.decode('utf-8'))
    for name, ui in zip(names, interface):
        # seed '0' is always refused, so nothing is created; the name is refused when it shows up in fields
        service = svc.error(400, 'createProfile', {**BASE, 'name': name, 'seed': '0'})['fields'].get('name', '')
        assert service == ui, (ascii(name), service, ui)
    print(f'PASS: ui/js/rules.js and the service accept and refuse the same {len(names)} names with the same message (code points '
          'outside the BMP, Default_Ignorable, special spaces, NFC)')


# The functions under test, taken out of fp.ps1 / fp-ui.ps1 by the parser and defined on their own (the scripts' other
# code does not run): Get-FpDefinitions <file> <function names> <variable names> returns their text.
DEFINITIONS_PS = r'''
$ErrorActionPreference = 'Stop'
function Get-FpDefinitions([string]$File, [string[]]$Functions, [string[]]$Variables) {
    $tokens = $null
    $problems = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($File, [ref]$tokens, [ref]$problems)
    if ($problems.Count) { throw "$File does not parse" }
    $defs = @($ast.FindAll({ param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst] }, $true))
    $sets = @($ast.FindAll({ param($x) $x -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        $x.Left -is [System.Management.Automation.Language.VariableExpressionAst] }, $true))
    $text = @()
    foreach ($name in $Functions) {
        $found = @($defs | Where-Object { $_.Name -eq $name })
        if ($found.Count -ne 1) { throw "function $name is defined $($found.Count) times in $File" }
        $text += $found[0].Extent.Text
    }
    foreach ($name in $Variables) {
        $found = @($sets | Where-Object { $_.Left.VariablePath.UserPath -eq $name })
        if ($found.Count -ne 1) { throw "`$$name is assigned $($found.Count) times in $File" }
        $text += $found[0].Extent.Text
    }
    return $text -join "`n"
}
'''

NETWORK_PROBE = DEFINITIONS_PS + r'''
. ([scriptblock]::Create((Get-FpDefinitions $env:FP_LAUNCHER @('Get-FpDirectRisk', 'Get-FpRequireProxyBlock', 'Get-ConsistencyWarnings') @('FpRiskText'))))
. ([scriptblock]::Create((Get-FpDefinitions $env:FP_SERVICE @('ConvertTo-UiNetwork') @())))
$results = foreach ($n in (Get-Content -LiteralPath $env:FP_IN -Raw -Encoding UTF8 | ConvertFrom-Json)) {
    [pscustomobject]@{
        risk     = [string[]]@(Get-FpDirectRisk $n)
        block    = [string](Get-FpRequireProxyBlock $n)
        warnings = [string[]]@(Get-ConsistencyWarnings ([pscustomobject]@{}) $n)
        network  = (ConvertTo-UiNetwork $n)
    }
}
[IO.File]::WriteAllText($env:FP_OUT, (ConvertTo-Json -Depth 10 -InputObject @($results)), (New-Object Text.UTF8Encoding $false))
'''

NETWORK_RUNNER = r'''
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const [dir, inFile] = process.argv.slice(2);
const store = {};
global.window = global;
global.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } };
for (const f of ['rules.js', 'mock-api.js', 'util.js']) vm.runInThisContext(fs.readFileSync(path.join(dir, f), 'utf8'), { filename: f });
const FP = global.FP;
FP.state = {};
const nets = JSON.parse(fs.readFileSync(inFile, 'utf8'));
const keys = (o) => (o && typeof o === 'object' && !Array.isArray(o) ? Object.fromEntries(Object.keys(o).sort().map((k) => [k, keys(o[k])])) : null);
const presets = {};
for (const name of ['default', 'tailscale', 'pac', 'proxy-pac', 'http-only', 'route-error', 'none']) presets[name] = keys(FP.mock.useNetwork(name));
process.stdout.write(JSON.stringify({
  results: nets.map((n) => ({ risk: FP.directRisk(n), block: FP.requireProxyBlock(n),
    warnings: FP.networkWarnings(n).map((w) => ({ id: w.id, text: w.text })) })),
  presets,
}));
'''

# The reasons of the network rule (contract A), word for word; {} are filled in as in direct_risk()
RISK_TEXT = {
    'R1': '设置了 PAC 自动代理（{}）：Chromium 优先按 PAC 脚本决定，脚本可能对网站返回 DIRECT，手动代理只在取不到脚本时才用',
    'R2': '只有 PAC 自动代理（{}）：脚本可能对网站返回 DIRECT，代理软件没开、取不到脚本时 Chromium 也会直连',
    'R3': '系统代理（{}）只有按协议的条目，没有 https= 或 socks=：HTTPS 网站会直连',
    'R4': '系统代理的例外列表里有 *：所有网站都不走代理',
    'R5': 'TUN 网卡 {} 没有接管访问外网的路由（例如 Tailscale、ZeroTier 只接管组网流量）',
    'R5b': '无法确认 TUN 网卡 {} 是否接管访问外网的路由（{}）',
    'R6': 'IPv6 默认路由走网卡 {}，没有经过 TUN：支持 IPv6 的网站会看到真实 IPv6。请在代理软件开启 IPv6 接管，或在该网卡关闭 IPv6',
    'R7': '没有检测到系统代理、PAC 或 TUN',
    'R8': '网络摘要不完整，无法确认有没有代理',
}


def direct_risk(n):
    """Python replica of the network rule (fp.ps1 Get-FpDirectRisk, ui/js/util.js FP.directRisk): the reasons traffic may
    go out directly for a summary, [] when a system proxy or a TUN covers it."""
    if not all(k in n for k in ('ProxyHttps', 'ProxyBypassAll', 'TunRoute')):
        return [RISK_TEXT['R8']]
    pac = (n.get('PacUrl') or '').strip()
    tuns = [t for t in n.get('TunAdapters') or [] if t]
    error = n.get('TunRouteError') or ''
    proxy_ok = n['SystemProxy'] is True and n['ProxyHttps'] is True and not pac and n['ProxyBypassAll'] is not True
    tun_ok = bool(tuns) and n['TunRoute'] is True and n.get('Ipv6Bypass') is not True and not error
    if proxy_ok or tun_ok:
        return []
    out = []
    if n['SystemProxy'] is True:
        if pac:
            out.append(RISK_TEXT['R1'].format(pac))
        elif n['ProxyHttps'] is not True:
            out.append(RISK_TEXT['R3'].format(n['ProxyServer']))
        elif n['ProxyBypassAll'] is True:
            out.append(RISK_TEXT['R4'])
    if tuns:
        if error:
            out.append(RISK_TEXT['R5b'].format(', '.join(tuns), error))
        elif n['TunRoute'] is not True:
            out.append(RISK_TEXT['R5'].format(', '.join(tuns)))
        elif n.get('Ipv6Bypass') is True:
            out.append(RISK_TEXT['R6'].format(', '.join(n.get('Ipv6Nics') or [])))
    if n['SystemProxy'] is not True and pac:
        out.append(RISK_TEXT['R2'].format(pac))
    return out or [RISK_TEXT['R7']]


def network_summaries():
    """Network summaries shaped like Get-FpNetworkSummary's: system proxy (one proxy for everything, per protocol with or
    without https= / socks=, * bypass), PAC (with blanks around it), TUN (one or two, routed or not, route error, IPv6
    bypass, which is only checked with a TUN) and automatic detection; then summaries that lack a field."""
    import itertools
    servers = ['127.0.0.1:7890', 'http=127.0.0.1:7890', 'http=127.0.0.1:7890;socks=127.0.0.1:7891', 'http=h:1;https=h:1', ' HTTPS =h:1',
               'ftp=h:1', 'SOCKS=h:1']
    tun_cases = [([], False, '', [])] + list(itertools.product((['Clash'], ['Tailscale', 'Wintun']), (False, True),
                                                                ('', 'Find-NetRoute 不可用'), ([], ['WLAN', 'Ethernet'])))
    out = []
    for system, server, bypass, pac, auto in itertools.product((False, True), servers, (False, True),
                                                               ('', 'http://127.0.0.1/proxy.pac', '  http://x/p.pac  '), (None, True)):
        if not system and (server != servers[0] or bypass):
            continue
        n = synthetic_net(system=system, ProxyServer=server if system else '', ProxyBypassAll=system and bypass, Pac=bool(pac.strip()),
                          PacUrl=pac, AutoDetect=auto)
        for tuns, route, error, v6 in tun_cases:
            out.append(n | {'TunAdapters': list(tuns), 'TunRoute': route, 'TunRouteError': error, 'Ipv6Bypass': bool(v6),
                            'Ipv6Nics': list(v6), 'HasProxyOrTun': bool(system or pac.strip() or tuns)})
    for drop in (('ProxyHttps',), ('ProxyBypassAll',), ('TunRoute',), ('ProxyHttps', 'ProxyBypassAll', 'TunRoute'), ('TunRouteError',)):
        for n in (out[0], out[len(out) // 2], out[-1]):
            out.append({k: v for k, v in n.items() if k not in drop})
    return out


def network_rule_parity_check():
    """The network rule on both sides, word for word (contract A): for every synthetic summary, fp.ps1 Get-FpDirectRisk,
    Get-FpRequireProxyBlock and the direct-traffic warning of Get-ConsistencyWarnings equal the Python replica, and
    ui/js/util.js FP.directRisk / FP.requireProxyBlock / FP.networkWarnings on the shape fp-ui.ps1 ConvertTo-UiNetwork makes of
    it give the same texts (IPv6 and socks= warnings on the same summaries); the shape has the same keys as every network
    preset of mock-api.js."""
    node = shutil.which('node')
    if not node:
        print('SKIP: network rule parity (node not found)')
        return
    nets = network_summaries()
    with tempfile.TemporaryDirectory(prefix='fp-net-rule-') as d:
        d = Path(d)
        (d / 'in.json').write_text(json.dumps(nets, ensure_ascii=False), encoding='utf-8')
        (d / 'probe.ps1').write_text(NETWORK_PROBE, encoding='utf-8-sig')
        env = os.environ | {'FP_LAUNCHER': str(SOURCE / 'fp.ps1'), 'FP_SERVICE': str(SOURCE / 'fp-ui.ps1'), 'FP_IN': str(d / 'in.json'),
                            'FP_OUT': str(d / 'out.json')}
        r = subprocess.run([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(d / 'probe.ps1')], capture_output=True, env=env,
                           timeout=600, creationflags=subprocess.CREATE_NO_WINDOW)
        assert r.returncode == 0, (r.stdout + r.stderr).decode('oem', 'replace')
        launcher = json.loads((d / 'out.json').read_text('utf-8-sig'))
        (d / 'shapes.json').write_text(json.dumps([x['network'] for x in launcher], ensure_ascii=False), encoding='utf-8')
        (d / 'runner.js').write_text(NETWORK_RUNNER, encoding='utf-8')
        r = subprocess.run([node, str(d / 'runner.js'), str(SOURCE / 'ui/js'), str(d / 'shapes.json')], capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr.decode('utf-8', 'replace')
        interface = json.loads(r.stdout.decode('utf-8'))
    assert len(launcher) == len(interface['results']) == len(nets)

    def as_list(v):
        return [] if v is None else [v] if isinstance(v, str) else v

    def keys(o):
        return {k: keys(v) for k, v in sorted(o.items())} if isinstance(o, dict) else None
    shape = keys({k: v for k, v in launcher[0]['network'].items() if k != 'checkedAt'})
    seen = set()
    for n, ps, ui in zip(nets, launcher, interface['results']):
        expected = direct_risk(n)
        seen.update(k for k, t in RISK_TEXT.items() for e in expected if e.startswith(t.split('{}')[0]))
        warnings = as_list(ps['warnings'])
        direct = [r for r in expected if not r.startswith(RISK_TEXT['R6'].split('{}')[0])]
        assert as_list(ps['risk']) == ui['risk'] == expected, (n, ps['risk'], ui['risk'], expected)
        assert ps['block'] == ui['block'] == ('按设置不打开：' + '；'.join(expected) if expected else ''), (n, ps['block'], ui['block'])
        assert [w for w in warnings if w.startswith('当前流量可能直连')] == [w['text'] for w in ui['warnings'] if w['id'] == 'direct'] == \
            (['当前流量可能直连：' + '；'.join(direct) + '。'] if direct else []), (n, warnings, ui['warnings'])
        assert any(w.startswith('IPv6 默认路由走网卡') for w in warnings) == any(w['id'] == 'ipv6' for w in ui['warnings']), (n, warnings, ui)
        assert any(w.startswith('系统代理含 socks=') for w in warnings) == any(w['id'] == 'socks' for w in ui['warnings']), (n, warnings, ui)
        assert keys({k: v for k, v in ps['network'].items() if k != 'checkedAt'}) == shape, (n, ps['network'])
        for field, name in (('ProxyHttps', 'coversHttps'), ('ProxyBypassAll', 'bypassAll')):
            assert (ps['network']['systemProxy'][name] is None) == (field not in n), (n, ps['network'])
        assert (ps['network']['tun']['routed'] is None) == ('TunRoute' not in n), (n, ps['network'])
    assert seen == set(RISK_TEXT), sorted(seen)
    for name, preset in interface['presets'].items():
        assert {k: v for k, v in preset.items() if k != 'checkedAt'} == shape, (name, preset, shape)
    print(f'PASS: network rule (contract A) word for word on {len(nets)} summaries: fp.ps1 Get-FpDirectRisk / Get-FpRequireProxyBlock / '
          'the direct-traffic warning = the Python replica = util.js directRisk / requireProxyBlock / networkWarnings on the '
          'ConvertTo-UiNetwork shape (null where the summary lacks a field); the shape matches every mock-api.js network preset')


LANG_PROBE = DEFINITIONS_PS + r'''
. ([scriptblock]::Create((Get-FpDefinitions $env:FP_LAUNCHER @('Get-FpLocales', 'Test-FpLang') @())))
$values = Get-Content -LiteralPath $env:FP_VALUES -Raw -Encoding UTF8 | ConvertFrom-Json
$out = [ordered]@{}
foreach ($engine in $env:FP_ENGINES.Split('|')) { $out[$engine] = [string[]]@(foreach ($v in $values) { [string](Test-FpLang $v $engine) }) }
[IO.File]::WriteAllText($env:FP_OUT, (ConvertTo-Json -Depth 5 -InputObject $out), (New-Object Text.UTF8Encoding $false))
'''

LANG_RUNNER = r'''
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const [dir, inFile] = process.argv.slice(2);
global.window = global;
vm.runInThisContext(fs.readFileSync(path.join(dir, 'rules.js'), 'utf8'), { filename: 'rules.js' });
const { values, lists } = JSON.parse(fs.readFileSync(inFile, 'utf8'));
process.stdout.write(JSON.stringify(lists.map((l) => values.map((v) => global.FP.rules.lang(v, l)))));
'''

LANG_VALUES = ['en', 'pt', 'zh', 'de', 'fil', 'xx', 'no', 'tl', 'ja', 'sr', 'EN', 'De', 'eN', 'PT', 'ZH', 'en-US', 'en-us', 'EN-US', 'En-Us',
               'en-AU', 'en-GB', 'es-419', 'es-MX', 'es-ES', 'es', 'pt-BR', 'pt-AO', 'pt-br', 'pt-PT', 'pt-pt', 'zh-CN', 'zh-TW', 'zh-HK',
               'zh-cn', 'ZH-CN', 'zh-Hant', 'zh-hant', 'zh-Hans', 'zh-Hant-TW', 'zh-Hant-HK', 'sr-Latn', 'sr-latn', 'sr-Latn-RS', 'sr-RS',
               'de-CH', 'de-de', 'de-CH-1996', 'de-1996', 'en-POSIX', 'en-12', 'en-123', 'en-001', 'es-0419', 'en-USA', 'en-Latn-US',
               'ca-ES-valencia', 'de-DE-x1', 'en-US-POSIX', 'zz-ZZ', 'ja-JP', 'ko-KR', 'nb-NO', 'fr-CA', 'iw', 'fil-PH', 'haw-US',
               'yue-HK', 'abc', 'abcd', 'e', 'x-US', 'en_US', 'en US', '', 'en-', '-en', 'en--US', 'en-U', 'en-US-']


def lang_rule_parity_check():
    """The language rule on both sides (contract C): fp.ps1 Test-FpLang and ui/js/rules.js lang() accept and refuse the same
    values for several language pack lists (the 150 kernel's, plus same-name packs like sr-Latn, and short lists); the
    messages for script / three-part forms, letter case and a bare zh are the same apart from the launcher's「X」prefix."""
    node = shutil.which('node')
    if not node:
        print('SKIP: language rule parity (node not found)')
        return
    lists = [sorted(LOCALES), sorted({*LOCALES, 'sr-Latn', 'zh-Hant', 'es-ES', 'pt', 'en', 'de-CH-1996'}), ['en-US'], ['zh-CN', 'zh-TW'], ['de']]
    with tempfile.TemporaryDirectory(prefix='fp-lang-rule-') as d:
        d = Path(d)
        engines = []
        for i, packs in enumerate(lists):
            (d / f'engine{i}/locales').mkdir(parents=True)
            for p in packs:
                (d / f'engine{i}/locales/{p}.pak').write_bytes(b'')
            engines.append(str(d / f'engine{i}'))
        (d / 'values.json').write_text(json.dumps(LANG_VALUES), encoding='utf-8')
        (d / 'probe.ps1').write_text(LANG_PROBE, encoding='utf-8-sig')
        env = os.environ | {'FP_LAUNCHER': str(SOURCE / 'fp.ps1'), 'FP_VALUES': str(d / 'values.json'), 'FP_ENGINES': '|'.join(engines),
                            'FP_OUT': str(d / 'out.json')}
        r = subprocess.run([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(d / 'probe.ps1')], capture_output=True, env=env,
                           timeout=300, creationflags=subprocess.CREATE_NO_WINDOW)
        assert r.returncode == 0, (r.stdout + r.stderr).decode('oem', 'replace')
        launcher = json.loads((d / 'out.json').read_text('utf-8-sig'))
        (d / 'in.json').write_text(json.dumps({'values': LANG_VALUES, 'lists': lists}), encoding='utf-8')
        (d / 'runner.js').write_text(LANG_RUNNER, encoding='utf-8')
        r = subprocess.run([node, str(d / 'runner.js'), str(SOURCE / 'ui/js'), str(d / 'in.json')], capture_output=True, timeout=120)
        assert r.returncode == 0, r.stderr.decode('utf-8', 'replace')
        interface = json.loads(r.stdout.decode('utf-8'))
    accepted = shared = 0
    for i, engine in enumerate(engines):
        for value, ps, ui in zip(LANG_VALUES, launcher[engine], interface[i]):
            assert bool(ps) == bool(ui), (lists[i][:3], value, ps, ui)
            accepted += not ps
            if ps and not ps.endswith('内核没有对应语言包，Intl 会回落到本机区域'):
                assert ps == f'语言「{value}」{ui}', (value, ps, ui)
                shared += 1
    assert accepted and shared, (accepted, shared)
    print(f'PASS: language rule (contract C): fp.ps1 Test-FpLang and rules.js lang() agree on {len(LANG_VALUES)} values x '
          f'{len(lists)} language pack lists ({accepted} accepted), {shared} messages the same apart from the「X」prefix')


CHROME = r'C:\Program Files\Google\Chrome\Application\chrome.exe'
# The headless Chrome only reaches loopback: every other address goes to a dead proxy (loopback bypasses proxies), host
# names do not resolve, and background networking (updates, sync, pings) is off
CHROME_ISOLATE = ['--proxy-server=http://127.0.0.1:9', '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
                  '--disable-background-networking', '--disable-component-update', '--disable-sync', '--no-pings',
                  '--disable-domain-reliability', '--metrics-recording-only']


def ui_check(svc, root, config):
    """Drive the real interface in headless Chrome against the service (skipped when Chrome is not installed)."""
    if not Path(CHROME).exists():
        print('SKIP: headless UI check (Chrome not found)')
        return
    import websocket
    with tempfile.TemporaryDirectory(prefix='fp-ui-chrome-', ignore_cleanup_errors=True) as d:
        proc = subprocess.Popen([CHROME, '--headless=new', f'--user-data-dir={d}', '--no-first-run', '--no-default-browser-check',
                                 '--disable-extensions', *CHROME_ISOLATE, '--remote-debugging-address=127.0.0.1',
                                 '--remote-debugging-port=0', '--window-size=1440,900', 'about:blank'],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            active = Path(d) / 'DevToolsActivePort'
            for _ in range(300):
                if active.exists() and active.read_text().strip():
                    break
                time.sleep(.1)
            port = int(active.read_text().splitlines()[0])
            tabs = json.load(urllib_open(f'http://127.0.0.1:{port}/json/list'))
            ws = websocket.create_connection(next(t for t in tabs if t['type'] == 'page')['webSocketDebuggerUrl'], timeout=60, suppress_origin=True)
            seq = [0]

            def call(method, params=None):
                seq[0] += 1
                ws.send(json.dumps({'id': seq[0], 'method': method, 'params': params or {}}))
                while True:
                    m = json.loads(ws.recv())
                    if m.get('id') == seq[0]:
                        if 'error' in m:
                            raise RuntimeError(m['error'])
                        return m.get('result', {})

            def ev(js, wait=True):
                r = call('Runtime.evaluate', {'expression': js, 'awaitPromise': wait, 'returnByValue': True})
                if r.get('exceptionDetails'):
                    raise AssertionError(r['exceptionDetails'])
                return r.get('result', {}).get('value')

            def until(js, what, seconds=30):
                for _ in range(seconds * 10):
                    if ev(js):
                        return
                    time.sleep(.1)
                raise AssertionError(f'timed out: {what}')
            call('Runtime.enable')
            call('Page.enable')
            call('Page.addScriptToEvaluateOnNewDocument', {'source': "window.__errs=[];addEventListener('error',e=>__errs.push(String(e.message)));"
                                                                     "addEventListener('unhandledrejection',e=>__errs.push(String(e.reason)));"})
            call('Page.navigate', {'url': svc.url})
            until("!!(window.FP && FP.state && !FP.state.loading && document.querySelectorAll('#table-wrap tr[data-row]').length)", 'list rendered')
            assert ev('location.href') == f'{svc.origin}/', 'the token stayed in the address'
            names = set(ev("[...document.querySelectorAll('#table-wrap tr[data-row]')].map(t => t.dataset.row)"))
            assert {'Account A', 'Shop[1]', 'Broken', 'Twin', '方括号[2]'} <= names, names
            assert ev("document.querySelector('tr[data-row=\"Broken\"] .tag--warn')?.textContent.includes('配置损坏')")
            assert ev("getComputedStyle(document.querySelector('.caption')).display") == 'none'
            # Edit through the real form: change the language and save.
            ev("FP.app.openEditor({mode:'edit', name:'Stored'})", wait=False)
            until("!!document.querySelector('.edit [data-f=lang]')", 'editor open')
            ev("(() => { const s = document.querySelector('.edit [data-f=lang]'); s.value = 'ko-KR'; s.dispatchEvent(new Event('change', {bubbles: true})); })()")
            ev("document.querySelector('#edit-foot [data-ed=save]').click()", wait=False)
            until("FP.state.page === 'profiles' && FP.state.selected.has('Stored')", 'saved and back on the list')
            assert config('Stored')['lang'] == 'ko-KR' and config('Stored')['hardwareConcurrency'] == 12, config('Stored')
            # Create through the real form.
            ev("FP.app.openEditor({mode:'create'})", wait=False)
            until("!!document.querySelector('.edit [data-f=seed]')?.value", 'seed generated')
            ev("(() => { const n = document.querySelector('.edit [data-f=name]'); n.value = '界面新建'; n.dispatchEvent(new Event('input', {bubbles: true})); })()")
            until("!document.querySelector('#edit-foot [data-ed=save]').disabled", 'form valid')
            ev("document.querySelector('#edit-foot [data-ed=save]').click()", wait=False)
            until("FP.state.page === 'profiles' && FP.state.selected.has('界面新建')", 'created')
            cfg = config('界面新建')
            assert cfg['platform'] == 'windows' and cfg['timezone'] == 'America/New_York' and 'hardwareConcurrency' in cfg, cfg
            # The engine page marks the newest engine as the default and offers nothing to install when it is there; an engine that is
            # not installed is listed only because a profile is pinned to it. The settings page shows the version of the launcher.
            ev("document.querySelector('.nav [data-page=engine]').click()", wait=False)
            until("FP.state.page === 'engine' && !!document.querySelector('#engine-pin')", 'engine page')
            cards = ev("[...document.querySelector('.page .sgroup__cards').children].map((c) => [c.querySelector('.scard__title').innerText, "
                       "c.querySelector('.scard__side').innerText.replace(/[^\\u4e00-\\u9fff]/g, '')])")
            assert cards == [['150 隐私内核最新', '默认'], ['150 修复内核（Canvas + CJK 字体）', '未安装'], ['150 修复内核（Canvas）', '已就绪'],
                             ['原版内核（Canvas 伪装禁用）', '已就绪']], cards
            unpin = "FP.state.profiles.filter((p) => p.engine === 'chromium-canvas-font-fixed-150').length"
            assert ev(unpin) == 1 and not ev("FP.state.engines.engines[1].exists"), 'fixture: one profile pinned to an engine that is not installed'
            assert not ev("!!document.querySelector('[data-action=build-engine]')"), 'nothing to install'
            assert ev("!!document.querySelector('[data-action=use-latest]')"), 'profiles pinned to an older engine can follow the newest one again'
            ev("document.querySelector('.nav [data-page=settings]').click()", wait=False)
            until("FP.state.page === 'settings' && !!document.querySelector('#set-about')", 'settings page')
            assert f'指纹浏览器 {APP_VERSION}' in ev("document.querySelector('#set-about').innerText"), 'version in the about section'
            until("document.images.length === 2 && [...document.images].every((i) => i.complete && i.naturalWidth > 0)", 'logo images loaded')
            errs = ev('window.__errs')
            assert not errs, errs
            print('PASS: the real interface loads through the service, drops the token from the address, edits and creates environments; '
                  'the engine page marks the newest engine as the default and the settings page shows the version')

            # The switch preview (util.js launchArgs on this service's listProfiles / getOverview / listEngines) must be
            # exactly what the launcher passes: old profiles, and gpu / fullVersion / localProxy / engine / noise / macOS.
            previews = {
                '预览-真实显卡': dict(seed=81001, platform='windows', brand='Chrome', timezone='Europe/Berlin', lang='de-DE',
                                      hardwareConcurrency=8, textContrast=0.5, textGamma=1.4, gpu='real', fullVersion='engine',
                                      localProxy='http://127.0.0.1:7890'),
                '预览-按种子': dict(seed=81002, platform='windows', brand='Edge', timezone='Asia/Kolkata', lang='hi',
                                    deviceMemory=8, canvas='noise', gpu='seed', fullVersion='engine', localProxy='socks5://127.0.0.1:7891'),
                '预览-固定内核': dict(seed=81003, platform='', brand='', timezone='UTC', lang='en-GB', gpu='real',
                                      fullVersion='seed', engine='chromium-canvas-fixed-150', group='组', note='备注'),
                '预览-macOS': dict(seed=81004, platform='MacOS', brand='Chrome', timezone='America/Los_Angeles', lang='en-US',
                                   fullVersion='engine'),
                # Three decimals at a .xx5 boundary: the launcher rounds the decimal value half away from zero (.NET '0.##')
                '预览-舍入甲': dict(seed=81005, platform='windows', brand='Chrome', timezone='UTC', lang='en-US',
                                    textContrast=0.285, textGamma=1.005, deviceMemory=1.005),
                '预览-舍入乙': dict(seed=81006, platform='windows', brand='Chrome', timezone='UTC', lang='en-US',
                                    textContrast=0.135, textGamma=1.015, deviceMemory=2.675),
                '预览-舍入丙': dict(seed=81007, platform='windows', brand='Chrome', timezone='UTC', lang='en-US',
                                    textContrast=0.995, textGamma=2.195, deviceMemory=0.255),
            }
            for name, cfg in previews.items():
                (root / 'profiles' / name).mkdir()
                (root / 'profiles' / name / 'fingerprint.json').write_text(json.dumps(cfg, ensure_ascii=False), encoding='utf-8')
            (root / FILES['TEST_PORTS']).write_text('7890\n7891\n', encoding='utf-8')
            (root / FILES['TEST_PROCS']).write_text('', encoding='utf-8')
            names = [*previews, 'Account A', 'Noise', 'Mac', 'Big Seed', 'Stored', 'Shop[1]', '界面新建']
            shown = ev("(async (names) => { const [ov, eng, list] = await Promise.all([FP.api.getOverview(), FP.api.listEngines(), "
                       "FP.api.listProfiles()]); const out = {}; for (const n of names) out[n] = FP.launchArgs(list.find((p) => p.name === n), "
                       f"ov, eng); return out; }})({json.dumps(names, ensure_ascii=False)})")
            launches = root / FILES['TEST_LAUNCHES']
            for name in names:
                count = len(lines(launches))
                svc.ok('launchProfile', name)
                entries = [json.loads(line) for line in lines(launches)]
                assert len(entries) == count + 1, name
                assert entries[-1]['Arguments'] == shown[name], (name, entries[-1]['Arguments'], shown[name])
            assert any('--disable-spoofing=gpu' == a for a in shown['预览-固定内核']), shown['预览-固定内核']
            assert '--fingerprint-brand-version=150.0.7871.186' in shown['预览-真实显卡'], shown['预览-真实显卡']
            assert '--proxy-server=socks5://127.0.0.1:7891' in shown['预览-按种子'], shown['预览-按种子']
            assert {'--text-contrast=0.29', '--text-gamma=1.01', '--fingerprint-memory=1.01'} <= set(shown['预览-舍入甲']), shown['预览-舍入甲']
            print(f'PASS: the switch preview in the interface (util.js launchArgs) equals the launcher\'s real switches for {len(names)} '
                  'profiles (old ones, gpu real / seed, brand-version, local proxy, pinned engine, noise, macOS, values at a .xx5 rounding boundary)')
            call('Browser.close')
        finally:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.terminate()


def urllib_open(url):
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url)


# Every group has its own temporary install directory and does not depend on the others
CHECKS = {
    'service': service, 'windows': windows, 'operations': lambda: on_fresh_install(ops_check, import_check),
    'parity': lambda: on_fresh_install(api_parity_check, name_rule_parity_check), 'network rule': lambda: network_rule_parity_check(),
    'language rule': lambda: lang_rule_parity_check(), 'recycle bin': lambda: recycle_bin_function_check(), 'aliases': lambda: alias_check(),
    'letter case': lambda: case_check(), 'batches': lambda: batch_identity_check(), 'engine build': lambda: engine_build_check(),
}

if __name__ == '__main__':
    if len(sys.argv) == 2:  # python tests/test_ui_server.py operations
        CHECKS[sys.argv[1]]()
        sys.exit()
    jobs = {name: subprocess.Popen([sys.executable, '-X', 'utf8', __file__, name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   creationflags=subprocess.CREATE_NO_WINDOW) for name in CHECKS}
    with ThreadPoolExecutor(len(jobs)) as pool:
        output = dict(zip(jobs, pool.map(lambda job: job.communicate()[0].decode('utf-8', 'replace').rstrip(), jobs.values())))
    for text in output.values():
        print(text, flush=True)
    failed = [name for name, job in jobs.items() if job.returncode]
    assert not failed, f'failed: {failed}'
    print('All UI service checks passed. No real browser profile was used.')
