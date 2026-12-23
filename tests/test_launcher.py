"""Windows PowerShell 5.1 integration tests using synthetic profiles and a mocked launch.

假内核目录只放占位的 chrome.exe / chrome.dll、150.0.7871.186.manifest 和 locales\\*.pak，从不执行；
Start-Process、Get-CimInstance、Read-Host 等由包装脚本替换。大批校验用例通过“探针”在 fp.ps1 的作用域里
直接调用 Start-FingerprintProfile / Get-FpLaunchPlan（fp.ps1 -Ui 会点源测试目录里的 fp-ui.ps1，这里换成探针）。
"""
import contextlib
import ctypes
from datetime import datetime
import functools
import hashlib
import io
import json
import re
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]
PS = str(Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe')

WRAPPER = r'''
$ErrorActionPreference = 'Stop'
$global:answers = Get-Content -LiteralPath $env:TEST_ANSWERS -Raw -Encoding UTF8 | ConvertFrom-Json
$global:answerIndex = 0
function Read-Host {
    param([string]$Prompt)
    if ($Prompt -match '按回车关闭') { return '' }
    if ($global:answerIndex -ge $global:answers.Count) { throw "UNEXPECTED_PROMPT: $Prompt" }
    $answer = [string]$global:answers[$global:answerIndex]
    $global:answerIndex++
    # 模拟用户停在菜单时网络变了（例如关掉了代理）：回答之后换成 TEST_NET_AFTER
    if ($env:TEST_NET_AFTER) { $global:testNet = $env:TEST_NET_AFTER | ConvertFrom-Json }
    return $answer
}
function Get-CimInstance {
    param([string]$ClassName, [string]$Filter)
    if ($ClassName -ne 'Win32_Process' -or $Filter -ne "Name='chrome.exe'") { throw 'Unexpected query' }
    if ($env:TEST_RUNNING -eq '1') {
        [pscustomobject]@{
            ExecutablePath = Join-Path $env:TEST_ROOT 'chromium\chrome.exe'
            CommandLine = '--user-data-dir="' + (Join-Path $env:TEST_ROOT 'profiles\Account A\data') + '"'
        }
    }
    if ($env:TEST_PROCS -and (Test-Path -LiteralPath $env:TEST_PROCS)) {
        foreach ($line in [IO.File]::ReadAllLines($env:TEST_PROCS)) { if ($line) { [pscustomobject]@{ CommandLine = $line } } }
    }
}
function Start-Process {
    param([string]$FilePath, [string[]]$ArgumentList, [string]$WorkingDirectory)
    if (Test-Path -LiteralPath $env:TEST_RESULT) { throw 'Duplicate launch' }
    [IO.File]::WriteAllText($env:TEST_RESULT, (@{
        Arguments = $ArgumentList; FilePath = $FilePath; WorkingDirectory = $WorkingDirectory; AnswersUsed = $global:answerIndex
    } | ConvertTo-Json -Depth 8))
}
function Invoke-Item { throw 'UI_ACTION_REFUSED' }
function Stop-Process { throw 'PROCESS_STOP_REFUSED' }
function Set-ItemProperty { throw 'SYSTEM_CHANGE_REFUSED' }
function Set-TimeZone { throw 'TIMEZONE_CHANGE_REFUSED' }
# 注入合成的网络状态 / 端口检测结果：fp.ps1 只在这两个函数未定义时才定义自己的
if ($env:TEST_NET) { $global:testNet = $env:TEST_NET | ConvertFrom-Json; function Get-NetworkProxySummary { $global:testNet } }
if ($env:TEST_PORT_OPEN) { function Test-FpLocalPort([int]$Port) { $env:TEST_PORT_OPEN -eq '1' } }
$global:LASTEXITCODE = 0
$launch = @{}
if ($env:TEST_NAME) { $launch.Name = $env:TEST_NAME }
if ($env:TEST_SEED) { $launch.Seed = [long]$env:TEST_SEED }
if ($env:TEST_PARAMS) {
    foreach ($p in ($env:TEST_PARAMS | ConvertFrom-Json).PSObject.Properties) { $launch[$p.Name] = $p.Value }
}
& (Join-Path $env:TEST_ROOT 'fp.ps1') @launch
exit $LASTEXITCODE
'''

# 测试探针：fp.ps1 -Ui -NoBrowser 点源它（代替 fp-ui.ps1），于是能在 fp.ps1 的作用域里成批调用它的函数。
PROBE = r'''
try { Remove-TypeData -TypeName System.Array -ErrorAction Stop } catch {}
$script:TestLaunches = New-Object System.Collections.ArrayList
function Start-Process {
    param([string]$FilePath, [string[]]$ArgumentList, [string]$WorkingDirectory)
    [void]$script:TestLaunches.Add([ordered]@{ FilePath = $FilePath; Arguments = [string[]]$ArgumentList; WorkingDirectory = $WorkingDirectory })
}
# 代理转发程序换成假的：记下交给它的东西；回答取自用例的 relay，第一次问时还没有回答
$script:TestRelays = New-Object System.Collections.ArrayList
function Start-FpRelay($Proxy, [string]$Via, [string]$Data, [string[]]$Urls) {
    [void]$script:TestRelays.Add([ordered]@{ Url = $Proxy.Url; User = $Proxy.User; Secret = $Proxy.Secret; Via = $Via; Data = $Data; Urls = $Urls })
    return [pscustomobject]@{ Asked = 0 }
}
function Receive-FpRelay($Relay, [int]$WaitMs = 0) {
    $Relay.Asked++
    if ($Relay.Asked -eq 1) { return $null }
    $reply = @{}
    foreach ($p in $case.relay.PSObject.Properties) { $reply[$p.Name] = [string]$p.Value }
    return $reply
}
function Read-TestFile([string]$Path) { if (Test-Path -LiteralPath $Path -PathType Leaf) { return [IO.File]::ReadAllText($Path) }; return $null }
$utf8 = New-Object Text.UTF8Encoding $false
$results = New-Object System.Collections.ArrayList
$cases = Get-Content -LiteralPath $env:TEST_CASES -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($case in $cases) {
    $r = [ordered]@{ id = $case.id; ok = $false; code = $null; message = $null; value = $null; warnings = [string[]]@(); launch = $null }
    $dir = $null
    if ($case.name) {
        $dir = Join-Path $ProfilesDir $case.name
        if ($null -ne $case.config) {
            [void][IO.Directory]::CreateDirectory($dir)
            [IO.File]::WriteAllText((Join-Path $dir 'fingerprint.json'), [string]$case.config, $utf8)
        }
        if ($case.fresh) {
            foreach ($item in 'data', 'state.json') {
                $path = Join-Path $dir $item
                if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
            }
        }
        if ($null -ne $case.state) { [IO.File]::WriteAllText((Join-Path $dir 'state.json'), [string]$case.state, $utf8) }
    }
    [IO.File]::WriteAllLines($env:TEST_PROCS, [string[]]@($case.procs | Where-Object { $_ }), $utf8)
    $params = @{}
    if ($case.params) { foreach ($p in $case.params.PSObject.Properties) { $params[$p.Name] = $p.Value } }
    if ($case.name) { $params['Name'] = [string]$case.name }
    if ($null -ne $case.net) { $params['Net'] = $case.net }
    $count = $script:TestLaunches.Count
    $relays = $script:TestRelays.Count
    try {
        switch ($case.op) {
            'launch' {
                $w = $null
                $r.value = Start-FingerprintProfile @params -WarningVariable w -WarningAction SilentlyContinue
                $r.warnings = [string[]]@($w | ForEach-Object { $_.Message })
            }
            'plan' {
                $plan = Get-FpLaunchPlan @params
                $r.value = [ordered]@{ Args = $plan.Args; Expected = $plan.Expected; Engine = $plan.Engine.Id; IsNew = $plan.IsNew
                                       Save = $plan.Save; Warnings = $plan.Warnings; Dir = $plan.Dir; Data = $plan.Data }
            }
            'eval' { $r.value = & ([scriptblock]::Create([string]$case.code)) }
        }
        $r.ok = $true
    } catch {
        $r.code = [string]$_.Exception.Data['FpCode']
        $r.message = $_.Exception.Message
    }
    $r.launches = $script:TestLaunches.Count - $count
    if ($r.launches) { $r.launch = $script:TestLaunches[$script:TestLaunches.Count - 1] }
    $r.relays = [object[]]@($script:TestRelays | Select-Object -Skip $relays)
    if ($dir) {
        $r.dir = Test-Path -LiteralPath $dir
        $r.config = Read-TestFile (Join-Path $dir 'fingerprint.json')
        $r.prefs = Test-Path -LiteralPath (Join-Path $dir 'data\Default\Preferences')
        $r.state = Read-TestFile (Join-Path $dir 'state.json')
    }
    [void]$results.Add($r)
}
[IO.File]::WriteAllText($env:TEST_OUT, (ConvertTo-Json -InputObject $results.ToArray() -Depth 12), $utf8)
'''


def powershell(file, *args, env=None):
    return subprocess.run(
        [PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(file), *args],
        capture_output=True, timeout=300, env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


CONTRAST = [round(0.40 + 0.01 * i, 2) for i in range(61)]
GAMMA = [round(1.20 + 0.05 * i, 2) for i in range(21)]
CONCURRENCY_VALUES = [4, 6, 8, 12, 16, 20, 24, 32]
CONCURRENCY_WEIGHTS = [12, 5, 30, 18, 22, 5, 4, 4]
CPU = os.cpu_count()


# ---- Python replicas of the launcher's documented derivations (fp.ps1) ----
def seed_hash(seed, salt):
    return int.from_bytes(hashlib.sha256(f'{seed}|{salt}'.encode()).digest()[:4], 'little')


def derived_text(seed):
    return CONTRAST[seed_hash(seed, 'textContrast') % len(CONTRAST)], GAMMA[seed_hash(seed, 'textGamma') % len(GAMMA)]


def cpu_choices():
    return [v for v in CONCURRENCY_VALUES if v <= CPU] or [CPU]


def derived_cpu(seed):
    choices, upstream = cpu_choices(), ((seed % 13) + 4) * 2
    if upstream in choices:
        return upstream
    best = choices[0]
    for c in choices:
        if abs(c - upstream) < abs(best - upstream):
            best = c
    return best


def new_cpu(seed):
    pairs = [(v, w) for v, w in zip(CONCURRENCY_VALUES, CONCURRENCY_WEIGHTS) if v <= CPU]
    pick = seed_hash(seed, 'hardwareConcurrency') % sum(w for _, w in pairs)
    for v, w in pairs:
        pick -= w
        if pick < 0:
            return v


def effective_text(cfg, natural):
    if cfg.get('canvas') == 'noise':
        return None
    if isinstance(cfg.get('textContrast'), (int, float)) and isinstance(cfg.get('textGamma'), (int, float)):
        return cfg['textContrast'], cfg['textGamma']
    return derived_text(cfg['seed']) if natural else None


def valid_seed(cfg):
    return isinstance(cfg.get('seed'), int) and cfg['seed'] > 0


# 内核 id → (自然模式, 基础 --disable-spoofing)；自动选择顺序与 fp.ps1 相同
ENGINES = {'chromium-privacy-150': (True, ''), 'chromium-canvas-font-fixed-150': (False, ''),
           'chromium-canvas-fixed-150': (False, ''), 'chromium': (False, 'canvas')}
AUTO_ORDER = ['chromium-privacy-150', 'chromium-canvas-font-fixed-150', 'chromium-canvas-fixed-150']
VERSION = '150.0.7871.186'
LOCALES = ('ar bg bn ca cs da de el en-GB en-US es-419 es et fi fil fr gu he hi hr hu id it ja kn ko lt lv ml mr ms nb nl '
           'pl pt-BR pt-PT ro ru sk sl sr sv ta te th tr uk vi zh-CN zh-TW').split()
GPU = json.loads((SOURCE / 'data/gpu_profiles_150.json').read_text('utf-8'))
EXPECTED_KEYS = ['v', 'engine', 'platform', 'brand', 'fullVersion', 'lang', 'acceptLanguage', 'timezone',
                 'hardwareConcurrency', 'deviceMemory', 'canvas', 'text', 'gpu', 'webgl', 'localProxy']


def profile_natural(cfg, natural):
    """环境实际用的内核是否自然模式：engine 字段固定的内核，否则自动选出的内核。"""
    pinned = cfg.get('engine')
    return ENGINES[pinned][0] if isinstance(pinned, str) and pinned in ENGINES else natural


def used_text(root, natural, exclude):
    used = set()
    for d in (root / 'profiles').iterdir():
        if d.name == exclude or not (d / 'fingerprint.json').is_file():
            continue
        try:
            cfg = json.loads((d / 'fingerprint.json').read_text('utf-8-sig'))
        except ValueError:
            continue
        if isinstance(cfg, dict) and valid_seed(cfg) and effective_text(cfg, profile_natural(cfg, natural)):
            used.add(effective_text(cfg, profile_natural(cfg, natural)))
    return used


def new_text(seed, used):
    total = len(CONTRAST) * len(GAMMA)
    start = seed_hash(seed, 'textParams') % total
    for i in range(total):
        k = (start + i) % total
        pair = (CONTRAST[k % len(CONTRAST)], GAMMA[k // len(CONTRAST)])
        if pair not in used:
            return pair
    return derived_text(seed)


def memory_bucket():
    class Status(ctypes.Structure):
        _fields_ = [('dwLength', ctypes.c_uint32), ('dwMemoryLoad', ctypes.c_uint32)] + [
            (n, ctypes.c_uint64) for n in ('total', 'avail', 'tpf', 'apf', 'tv', 'av', 'aev')]
    status = Status(dwLength=ctypes.sizeof(Status))
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    mb = status.total // (1024 * 1024)
    lower = 1
    while lower * 2 <= mb:
        lower *= 2
    return min(32.0, max(0.25, (lower if mb - lower <= lower * 2 - mb else lower * 2) / 1024))


def find_twin_seeds():
    seen = {}
    for seed in range(1, 100000):
        key = derived_text(seed)
        if key in seen:
            return seen[key], seed
        seen[key] = seed
    raise AssertionError('no colliding seeds found')


TWIN = find_twin_seeds()


def flag(args, name):
    values = [a.split('=', 1)[1] for a in args if a.startswith(f'--{name}=')]
    assert len(values) <= 1, (name, values)
    return values[0] if values else None


def check_identity(args, cfg, natural):
    """Exact identity flags for one launch, from the replicas above."""
    contrast, gamma = flag(args, 'text-contrast'), flag(args, 'text-gamma')
    hardware, memory = flag(args, 'fingerprint-hardware-concurrency'), flag(args, 'fingerprint-memory')
    expected_text = effective_text(cfg, natural)
    if expected_text is None:
        assert contrast is None and gamma is None, args
    else:
        assert (float(contrast), float(gamma)) == expected_text, (contrast, gamma, expected_text, cfg)
    if str(cfg.get('platform') or '').lower() == 'macos':  # fp.ps1 compares with -eq (case-insensitive)
        assert hardware is None, 'macos keeps the kernel Apple CPU table'
    elif 'hardwareConcurrency' in cfg:
        assert int(hardware) == cfg['hardwareConcurrency'], (hardware, cfg)
    elif natural:
        assert int(hardware) == derived_cpu(cfg['seed']), (hardware, cfg)
    else:
        assert hardware is None, args
    if natural:
        assert float(memory) == memory_bucket(), (memory, memory_bucket())
    else:
        assert memory is None, args
    return contrast, gamma, hardware, memory


def fmt(value):
    """fp.ps1 Format-Number：最多两位小数。"""
    return f'{value:.2f}'.rstrip('0').rstrip('.')


def identity_values(cfg, engine):
    """(CPU, 文字参数, 内存)：与 fp.ps1 相同的取值规则。"""
    natural = ENGINES[engine][0]
    platform = str(cfg.get('platform') or '').lower()
    hardware = None
    if platform != 'macos':
        stored = cfg.get('hardwareConcurrency')
        if isinstance(stored, (int, float)) and not isinstance(stored, bool) and 1 <= stored <= 1024:
            hardware = int(stored)
        elif natural:
            hardware = derived_cpu(cfg['seed'])
    stored = cfg.get('deviceMemory')
    if isinstance(stored, (int, float)) and not isinstance(stored, bool) and 0.25 <= stored <= 32:
        memory = stored
    else:
        memory = memory_bucket() if natural else None
    return hardware, effective_text(cfg, natural), memory


def launch_args(root, name, cfg, engine, urls=(), version=VERSION):
    """fp.ps1 对这个配置、这个内核应给出的完整启动参数；没有新字段时就是以前的参数，逐字节相同。"""
    natural, base = ENGINES[engine]
    args = [f'--fingerprint={cfg["seed"]}', f'--user-data-dir="{root / "profiles" / name / "data"}"', '--no-first-run',
            '--no-default-browser-check', '--profile-directory=Default', '--disable-quic']
    spoofing = 'canvas,audio,clientrects' if natural and str(cfg.get('canvas', '')).lower() != 'noise' else base
    if cfg.get('gpu') == 'real':
        spoofing = f'{spoofing},gpu' if spoofing else 'gpu'
    if spoofing:
        args.append(f'--disable-spoofing={spoofing}')
    hardware, text, memory = identity_values(cfg, engine)
    if hardware:
        args.append(f'--fingerprint-hardware-concurrency={hardware}')
    if text:
        args += [f'--text-contrast={fmt(text[0])}', f'--text-gamma={fmt(text[1])}']
    if memory:
        args.append(f'--fingerprint-memory={fmt(memory)}')
    platform = str(cfg.get('platform') or '').lower()
    if platform:
        args.append(f'--fingerprint-platform={platform}')
    if cfg.get('brand'):
        args.append(f'--fingerprint-brand={cfg["brand"]}')
    if cfg.get('fullVersion') == 'engine' and cfg.get('brand') == 'Chrome':
        args.append(f'--fingerprint-brand-version={version}')
    args.append(f'--timezone={cfg["timezone"]}')
    lang = cfg['lang']
    primary = lang.split('-')[0]
    args += [f'--lang={lang}', f'--accept-lang={lang},{primary}' if primary.lower() != lang.lower() else f'--accept-lang={lang}']
    if cfg.get('localProxy'):
        args.append(f'--proxy-server={cfg["localProxy"]}')
    if cfg.get('remoteProxy'):  # 浏览器连本机的转发程序（用例里它总是回答端口 54321）
        args.append('--proxy-server=socks5://127.0.0.1:54321')
    if urls:
        args += ['--', *urls]
    return args


def expected_for(cfg, engine, version=VERSION):
    """Get-FpLaunchPlan 的 Expected（给自检页，契约第 4 节）。"""
    natural = ENGINES[engine][0]
    hardware, text, memory = identity_values(cfg, engine)
    platform = str(cfg.get('platform') or '').lower()
    gpu = 'real' if cfg.get('gpu') == 'real' else 'seed'
    webgl = None
    if gpu == 'seed' and platform in ('', 'windows', 'macos'):
        table = GPU['macos' if platform == 'macos' else 'windows']
        entry = table[cfg['seed'] % len(table)]
        webgl = {'vendor': entry['vendor'], 'renderer': entry['renderer']}
    lang = cfg['lang']
    primary = lang.split('-')[0]
    return {'v': 1, 'engine': {'id': engine, 'version': version, 'naturalMode': natural}, 'platform': platform,
            'brand': cfg.get('brand') or '',
            'fullVersion': version if cfg.get('fullVersion') == 'engine' and cfg.get('brand') == 'Chrome' else None,
            'lang': lang, 'acceptLanguage': [lang, primary] if primary.lower() != lang.lower() else [lang],
            'timezone': cfg['timezone'], 'hardwareConcurrency': hardware,
            'deviceMemory': float(fmt(memory)) if memory else None,
            'canvas': 'noise' if str(cfg.get('canvas', '')).lower() == 'noise' else 'natural',
            'text': {'contrast': float(fmt(text[0])), 'gamma': float(fmt(text[1]))} if text else None,
            'gpu': gpu, 'webgl': webgl, 'localProxy': cfg.get('localProxy') or ''}


def make_engine(root, engine, locales=LOCALES, version=VERSION):
    """假内核目录：占位的 chrome.exe / chrome.dll（从不执行）、<版本>.manifest 和 locales\\*.pak。"""
    directory = root / engine
    (directory / 'locales').mkdir(parents=True, exist_ok=True)
    (directory / 'chrome.exe').write_bytes(b'engine fixture, never executed')
    (directory / 'chrome.dll').write_bytes(b'dll fixture ' * 64)
    if version:
        (directory / f'{version}.manifest').write_bytes(b'<assembly/>')
    for name in locales:
        (directory / 'locales' / f'{name}.pak').write_bytes(b'')
    return directory


PAC_URL = 'http://127.0.0.1/proxy.pac'
# Get-FpDirectRisk 的原因（跨层约定 A：fp.ps1、ui/js/util.js 逐字相同），{} 是占位
RISK = {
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
# Get-FpTunRoute 依次查询的公网地址（约定 A）
ROUTE_PROBES = ['104.16.0.1', '151.101.0.1', '52.84.0.1', '172.217.0.1']
NET_KEYS = ['SystemProxy', 'ProxyServer', 'ProxyHttps', 'ProxyBypassAll', 'Pac', 'PacUrl', 'AutoDetect', 'TunAdapters', 'TunRoute',
            'TunRouteError', 'HasProxyOrTun', 'Ipv6Bypass', 'Ipv6Nics', 'Socks', 'SocksHttps']


def blocked(*reasons):
    """requireProxy 的拒绝文字（Get-FpRequireProxyBlock）。"""
    return '按设置不打开：' + '；'.join(reasons)


def covers_https(server):
    """fp.ps1 Test-FpProxyHttps：不含 '=' 是一个代理管所有协议；按协议写时要有键为 https 或 socks 的条目（去空白、不分大小写）。"""
    if '=' not in server:
        return True
    return any(e.index('=') > 0 and e.split('=', 1)[0].strip().lower() in ('https', 'socks') for e in server.split(';') if '=' in e)


# Test-FpProxyHttps / Test-FpProxyBypassAll 的用例：(值, 期望)
HTTPS_CASES = [('127.0.0.1:7890', True), ('http://127.0.0.1:7890', True), ('http=127.0.0.1:7890', False),
               ('ftp=127.0.0.1:7890', False), ('http=127.0.0.1:7890;https=127.0.0.1:7890', True),
               ('http=127.0.0.1:7890;socks=127.0.0.1:7891', True), (' HTTPS = 127.0.0.1:7890', True), ('Socks=127.0.0.1:1', True),
               ('http=127.0.0.1:7890;socks5=127.0.0.1:7891', False), ('https2=127.0.0.1:1', False), ('=127.0.0.1:1', False),
               ('http=a;=https', False)]
BYPASS_CASES = [('', False), ('<local>', False), ('*', True), ('<local>; * ;10.*', True), ('*.local;127.*', False), ('**', False),
                ('<-loopback>;*', True), ('*;', True)]


def ps_list(pairs):
    """(值, 期望) 列表里的值写成 PowerShell 数组字面量（单引号字符串）。"""
    return '@(' + ', '.join("'" + value.replace("'", "''") + "'" for value, _ in pairs) + ')'


def net(system=False, pac=False, tuns=(), tun_route=None, ipv6=(), server='127.0.0.1:7890', override='', route_error='',
        auto_detect=None):
    """Get-NetworkProxySummary 形状的合成网络状态。server / override：系统代理的 ProxyServer / ProxyOverride；
    tun_route：TUN 是否接管了访问外网的路由（默认有 TUN、查路由没出错就接管）；route_error：查路由出错的原因；
    ipv6：IPv6 默认路由绕过 TUN 的网卡。"""
    server = server if system else ''
    socks = system and re.search(r'(^|;)\s*socks=', server, re.I) is not None
    return {'SystemProxy': system, 'ProxyServer': server, 'ProxyHttps': system and covers_https(server),
            'ProxyBypassAll': system and '*' in [x.strip() for x in override.split(';')],
            'Pac': pac, 'PacUrl': PAC_URL if pac else '', 'AutoDetect': auto_detect, 'TunAdapters': list(tuns),
            'TunRoute': (bool(tuns) and not route_error) if tun_route is None else tun_route, 'TunRouteError': route_error,
            'HasProxyOrTun': bool(system or pac or tuns), 'Ipv6Bypass': bool(ipv6), 'Ipv6Nics': list(ipv6), 'Socks': socks,
            'SocksHttps': socks and re.search(r'(^|;)\s*https=', server, re.I) is None}


def install_wrapper(root):
    (root / 'wrapper.ps1').write_text(WRAPPER, encoding='utf-8-sig')
    (root / 'answers.json').write_text('[]', encoding='utf-8')


def probe(root, cases):
    """在 fp.ps1 的作用域里成批运行用例，返回 { id: 结果 }。"""
    (root / 'fp-ui.ps1').write_text(PROBE, encoding='utf-8-sig')
    cases_file, out = root / 'cases.json', root / 'probe-out.json'
    cases_file.write_text(json.dumps(cases, ensure_ascii=False), encoding='utf-8')
    if out.exists():
        out.unlink()
    env = os.environ | {'TEST_ROOT': str(root), 'TEST_CASES': str(cases_file), 'TEST_OUT': str(out),
                        'TEST_PROCS': str(root / 'procs.txt'), 'TEST_ANSWERS': str(root / 'answers.json'),
                        'TEST_RESULT': str(root / 'result.json'), 'TEST_NAME': '', 'TEST_SEED': '', 'TEST_RUNNING': '0',
                        'TEST_PARAMS': json.dumps({'Ui': True, 'NoBrowser': True})}
    result = powershell(root / 'wrapper.ps1', env=env)
    text = (result.stdout + result.stderr).decode('oem', errors='replace')
    assert result.returncode == 0 and out.exists(), text
    results = json.loads(out.read_text('utf-8-sig'))
    assert [r['id'] for r in results] == [c['id'] for c in cases], text
    return {r['id']: r for r in results}


def case(cid, op='launch', name='N', config=None, params=None, net=None, procs=None, state=None, fresh=True, code=None, relay=None):
    c = {'id': cid, 'op': op, 'fresh': fresh, 'name': name}
    if config is not None:
        c['config'] = config if isinstance(config, str) else json.dumps(config, ensure_ascii=False)
    for key, value in (('params', params), ('net', net), ('procs', procs), ('state', state), ('code', code), ('relay', relay)):
        if value is not None:
            c[key] = value
    return c


def cli(root, name, params=None, *, extra_env=None):
    """命令行路径：fp.ps1 -Name … 经包装脚本运行，返回 (退出码, 输出, 启动记录或 None)。"""
    result_file = root / 'result.json'
    if result_file.exists():
        result_file.unlink()
    env = os.environ | {'TEST_ROOT': str(root), 'TEST_RESULT': str(result_file), 'TEST_ANSWERS': str(root / 'answers.json'),
                        'TEST_NAME': name, 'TEST_RUNNING': '0', 'TEST_SEED': '', 'TEST_PROCS': '',
                        'TEST_PARAMS': json.dumps(params) if params else ''} | (extra_env or {})
    result = powershell(root / 'wrapper.ps1', env=env)
    output = (result.stdout + result.stderr).decode('oem', errors='replace')
    launch = json.loads(result_file.read_text('utf-8-sig')) if result_file.exists() else None
    return result.returncode, output, launch


def launches(part):
    """真实路径（wrapper.ps1 → fp.ps1）一次次启动。part：flows（菜单、内核选择、身份参数、[E]、-Seed）、config 1 / config 2（配置里的坏值）、
    command（命令行传进来的值）、install（install.ps1）。各段各用自己的目录，互不依赖。"""
    with tempfile.TemporaryDirectory(prefix='fp-source-test-') as directory:
        root = Path(directory).resolve()
        make_engine(root, 'chromium')
        shutil.copy2(SOURCE / 'fp.ps1', root / 'fp.ps1')
        shutil.copytree(SOURCE / 'data', root / 'data')
        wrapper = root / 'wrapper.ps1'
        wrapper.write_text(WRAPPER, encoding='utf-8-sig')
        configurations = {
            'Account A': dict(seed=10101, platform='windows', brand='Chrome',
                              proxy='http://legacy.invalid:9000', timezone='America/New_York', lang='en-US'),
            'Account B': dict(seed=20202, platform='windows', brand='Chrome',
                              timezone='Asia/Tokyo', lang='ja-JP'),
            'Account E': dict(seed=30303, platform='windows', brand='Chrome',
                              timezone='Europe/London', lang='en-GB', canvas='noise'),
            'Account F': dict(seed=40404, platform='macos', brand='Chrome',
                              timezone='America/Chicago', lang='en-US'),
            'Account G': dict(seed=50505, platform='windows', brand='Chrome', timezone='UTC', lang='en-US',
                              canvas='noise', textContrast=0.55, textGamma=1.5),
            'Account H': dict(seed=60606, platform='macos', brand='Chrome', timezone='UTC', lang='en-US',
                              hardwareConcurrency=20),
            'Bad Seed': dict(seed='shop-b', platform='windows', brand='Chrome', timezone='UTC', lang='en-US'),
            'Twin 1': dict(seed=TWIN[0], platform='windows', brand='Chrome', timezone='UTC', lang='en-US'),
            'Twin 2': dict(seed=TWIN[1], platform='windows', brand='Chrome', timezone='UTC', lang='en-US'),
        }
        original = {}
        for name, config in configurations.items():
            profile = root / 'profiles' / name
            default = profile / 'data/Default'
            default.mkdir(parents=True)
            cfg = profile / 'fingerprint.json'
            cfg.write_text(json.dumps(config, indent=3), encoding='utf-8')
            original[cfg] = cfg.read_bytes()
            (default / 'Cookies').write_bytes(b'cookie fixture; never parsed')
            (default / 'Preferences').write_text(json.dumps({
                'test_sentinel': {'unchanged': True},
                'profile': {'content_settings': {'exceptions': {'geolocation': {'https://example.invalid,*': {'setting': 1}}}}},
            }), encoding='utf-8')

        outputs = []

        def privacy():
            return (root / 'chromium-privacy-150/chrome.exe').exists()

        def auto_engine():
            return next((e for e in AUTO_ORDER if (root / e / 'chrome.exe').exists()), 'chromium')

        def config(name):
            return json.loads((root / 'profiles' / name / 'fingerprint.json').read_text('utf-8-sig'))

        def run(answers, selected, *, name='', running=False, success=True, seed='', params=None):
            result_file = root / 'result.json'
            if result_file.exists():
                result_file.unlink()
            answers_file = root / 'answers.json'
            answers_file.write_text(json.dumps(answers), encoding='utf-8')
            env = os.environ | {'TEST_ROOT': str(root), 'TEST_RESULT': str(result_file),
                                'TEST_ANSWERS': str(answers_file), 'TEST_NAME': name,
                                'TEST_RUNNING': '1' if running else '0', 'TEST_SEED': str(seed),
                                'TEST_PARAMS': json.dumps(params) if params else ''}
            started = time.time()
            result = powershell(wrapper, env=env)
            # Windows PowerShell 5.1 writes redirected output in the OEM code page.
            outputs.append((result.stdout + result.stderr).decode('oem', errors='replace'))
            if not success:
                assert result.returncode != 0 and not result_file.exists(), result.stdout
                return
            assert result.returncode == 0, outputs[-1]
            assert result_file.exists(), outputs[-1]
            launch = json.loads(result_file.read_text('utf-8-sig'))
            args = launch['Arguments']
            cfg = config(selected)
            engine = auto_engine()
            assert launch['FilePath'] == str(root / engine / 'chrome.exe'), (launch['FilePath'], engine)
            assert launch['AnswersUsed'] == len(answers)
            urls = (params or {}).get('Url') or []
            # 已有环境（没有新字段）的启动参数与以前逐字节相同；新环境多出 gpu / brand-version
            expected = launch_args(root, selected, cfg, engine, urls)
            assert args == expected, (args, expected)
            assert f'--fingerprint={cfg["seed"]}' in args
            assert f'--timezone={cfg["timezone"]}' in args
            assert f'--lang={cfg["lang"]}' in args
            assert f'--user-data-dir="{root / "profiles" / selected / "data"}"' in args
            assert not any(a.startswith(('--load-extension', '--proxy-', '--no-proxy-', '--host-resolver-',
                                         '--host-rules', '--test-type', '--disable-infobars')) for a in args)
            assert '--disable-quic' in args
            # No value may smuggle in a switch: only the quoted profile path may hold spaces, and URLs follow '--'.
            assert not any(a.startswith(('--remote-debugging', '--no-sandbox', '--disable-web-security'))
                           for a in args), args
            assert all(a.startswith('--user-data-dir="') or
                       not re.search(r'[\s"\x00-\x1f\x7f]', a) for a in args), args
            assert args[len(args) - len(urls) - 1:] == ['--', *urls] if urls else '--' not in args, args
            spoofing = [a for a in args if a.startswith('--disable-spoofing')]
            gpu = ',gpu' if cfg.get('gpu') == 'real' else ''
            if privacy():
                natural_flag = f'--disable-spoofing=canvas,audio,clientrects{gpu}'
                assert spoofing == ([natural_flag] if cfg.get('canvas') != 'noise' else
                                    ['--disable-spoofing=gpu'] if gpu else []), args
            elif engine != 'chromium':
                assert spoofing == (['--disable-spoofing=gpu'] if gpu else []), ('a repaired engine keeps every kind of spoofing', args)
            else:
                assert spoofing == [f'--disable-spoofing=canvas{gpu}'], ('the original engine disables only Canvas', args)
            identity = check_identity(args, cfg, privacy())
            prefs = json.loads((root / 'profiles' / selected / 'data/Default/Preferences').read_text('utf-8'))
            assert prefs['profile']['default_content_setting_values']['geolocation'] == 2
            assert prefs['profile']['content_settings']['exceptions']['geolocation'] == {}
            assert prefs['profile']['default_content_setting_values']['local_fonts'] == 2
            assert prefs['profile']['content_settings']['exceptions']['local_fonts'] == {}
            for setting in ('local_network_access', 'local_network', 'loopback_network'):
                assert prefs['profile']['default_content_setting_values'][setting] == 2, setting
                assert prefs['profile']['content_settings']['exceptions'][setting] == {}, setting
            assert prefs['webrtc']['ip_handling_policy'] == 'disable_non_proxied_udp'
            assert prefs['net']['network_prediction_options'] == 2
            # 每次成功启动后写 state.json（UTF-8 无 BOM）
            raw_state = (root / 'profiles' / selected / 'state.json').read_bytes()
            state = json.loads(raw_state.decode('utf-8'))
            assert not raw_state.startswith(b'\xef\xbb\xbf') and list(state) == ['lastLaunched', 'engine', 'engineVersion']
            assert state['engine'] == engine and state['engineVersion'] == VERSION, state
            assert isinstance(state['lastLaunched'], int) and started - 5 <= state['lastLaunched'] / 1000 <= time.time() + 5
            for file, before in original.items():
                assert file.read_bytes() == before, 'Existing configuration changed'
                default = file.parent / 'data/Default'
                assert (default / 'Cookies').read_bytes() == b'cookie fixture; never parsed'
                assert json.loads((default / 'Preferences').read_text('utf-8'))['test_sentinel']['unchanged']
            return args, identity

        def check_new(name, seed=None):
            """A new environment stores exactly the launcher's choices for its seed."""
            cfg = config(name)
            assert 'proxy' not in cfg
            assert (cfg['textContrast'], cfg['textGamma']) == new_text(cfg['seed'], used_text(root, privacy(), name)), cfg
            assert cfg['hardwareConcurrency'] == new_cpu(cfg['seed']), cfg
            assert list(cfg) == ['seed', 'platform', 'brand', 'timezone', 'lang', 'hardwareConcurrency', 'textContrast',
                                 'textGamma', 'gpu', 'fullVersion', 'created'], cfg
            assert cfg['gpu'] == 'real' and cfg['fullVersion'] == 'engine', cfg
            return cfg

        if part == 'flows':
            run(['1'], 'Account A')
            run(['2'], 'Account B')
            used_before_c = used_text(root, False, 'Account C')
            run(['N', 'Account C', '', ''], 'Account C')
            cfg_c = config('Account C')
            assert (cfg_c['textContrast'], cfg_c['textGamma']) == new_text(cfg_c['seed'], used_before_c)
            assert cfg_c['hardwareConcurrency'] == new_cpu(cfg_c['seed'])
            assert cfg_c['gpu'] == 'real' and cfg_c['fullVersion'] == 'engine', cfg_c
            run(['N', 'Account D', '2', 'zh-CN'], 'Account D')
            cfg_d = check_new('Account D')
            assert cfg_d['timezone'] == 'America/Los_Angeles' and cfg_d['lang'] == 'zh-CN', cfg_d
            for name in ('Account E', 'Account F', 'Account G', 'Account H'):
                run([], name, name=name)
            run([], 'Bad Seed', name='Bad Seed', success=False)
            assert 'seed' in outputs[-1] and 'shop-b' in outputs[-1], outputs[-1]
            bad_original = original.pop(root / 'profiles/Bad Seed/fingerprint.json')
            run([], 'Bad Seed', name='Bad Seed', seed=13579)
            assert config('Bad Seed')['seed'] == 13579, 'the -Seed repair path for a non-numeric seed failed'
            (root / 'profiles/Bad Seed/fingerprint.json').write_bytes(bad_original)
            original[root / 'profiles/Bad Seed/fingerprint.json'] = bad_original
            print('PASS: existing/new menu flow, timezone presets, user-chosen lang, exact new-environment fields (gpu real, '
                  'fullVersion engine), noise/macos rules, clear error for a non-numeric seed, state.json after every launch')
            make_engine(root, 'chromium-canvas-fixed-150')
            run(['1'], 'Account A')
            run(['2'], 'Account B')
            make_engine(root, 'chromium-canvas-font-fixed-150')
            run(['1'], 'Account A')
            run(['2'], 'Account B')
            print('PASS: existing environments select repaired engine with Canvas + CJK font filter enabled')
            make_engine(root, 'chromium-privacy-150')
            first_a = run(['1'], 'Account A')
            assert run([], 'Account A', name='Account A') == first_a, 'natural-mode identity is not stable'
            for name in ('Account B', 'Account C', 'Account E', 'Account F', 'Account G', 'Account H'):
                run([], name, name=name)
            run([], 'Twin 1', name='Twin 1')
            assert '文字渲染参数相同' in outputs[-1] and 'Twin 2' in outputs[-1], outputs[-1]
            run([], 'Account A', name='Account A')
            assert '文字渲染参数相同' not in outputs[-1], outputs[-1]
            # A new environment whose first candidate is taken skips to the next free pair.
            used = used_text(root, True, 'Dedup')
            total = len(CONTRAST) * len(GAMMA)
            dedup_seed = next(s for s in range(1, 200000) if (
                CONTRAST[(seed_hash(s, 'textParams') % total) % len(CONTRAST)],
                GAMMA[(seed_hash(s, 'textParams') % total) // len(CONTRAST)]) in used)
            run([], 'Dedup', name='Dedup', seed=dedup_seed)
            check_new('Dedup')
            # A profile name ending in '.' is the same directory; it is not its own twin.
            run([], 'Shop.', name='Shop.')
            run([], 'Shop.', name='Shop.')
            assert '文字渲染参数相同' not in outputs[-1], outputs[-1]
            print('PASS: privacy engine natural mode (exact derived text/CPU/memory, stable, noise and macos rules, twin warning, dedup, no self-twin)')
            before = (root / 'profiles/Account A/data/Default/Preferences').read_bytes()
            run([], 'Account A', name='Account A', running=True, success=False)
            assert (root / 'profiles/Account A/data/Default/Preferences').read_bytes() == before
            print('PASS: a running profile refuses to launch without changing its live preferences')

            # Test interactive [E] edit flow on Account C (without touching Account A/B)
            edit_answers = root / 'edit_answers.json'
            edit_answers.write_text(json.dumps(['E', '3', '3', 'zh-CN', '']), encoding='utf-8')
            edit_result = root / 'edit_result.json'
            edit_env = os.environ | {'TEST_ROOT': str(root), 'TEST_RESULT': str(edit_result),
                                     'TEST_ANSWERS': str(edit_answers), 'TEST_NAME': '', 'TEST_RUNNING': '0'}
            res_edit = powershell(wrapper, env=edit_env)
            assert res_edit.returncode == 0 and not edit_result.exists(), (res_edit.stdout, res_edit.stderr)
            cfg_c = config('Account C')
            assert cfg_c['timezone'] == 'Asia/Tokyo' and cfg_c['lang'] == 'zh-CN', cfg_c
            # [E] 与启动用同一套内核名单：内核不认识的时区 / 语言不保存
            before_c = (root / 'profiles/Account C/fingerprint.json').read_bytes()
            for answers, message in ((['E', '3', 'America/NewYork', '', ''], '时区「America/NewYork」内核不认识'),
                                     (['E', '3', 'asia/tokyo2', '', ''], '内核不认识'),
                                     (['E', '3', '', 'zz-ZZ', ''], '语言「zz-ZZ」内核没有对应语言包')):
                edit_answers.write_text(json.dumps(answers), encoding='utf-8')
                res_bad = powershell(wrapper, env=edit_env)
                text = (res_bad.stdout + res_bad.stderr).decode('oem', errors='replace')
                assert res_bad.returncode != 0 and message in text and not edit_result.exists(), text
                assert (root / 'profiles/Account C/fingerprint.json').read_bytes() == before_c, answers
            print('PASS: interactive [E] edit updates timezone and language cleanly without launching; unknown kernel timezones / languages are refused there too')

            # [E] with a new random seed regenerates the stored CPU / text parameters of Account D exactly.
            before_d = config('Account D')
            used = used_text(root, True, 'Account D')
            edit_answers.write_text(json.dumps(['E', '4', '', '', 'R']), encoding='utf-8')
            res_seed = powershell(wrapper, env=edit_env)
            assert res_seed.returncode == 0 and not edit_result.exists(), (res_seed.stdout, res_seed.stderr)
            after_d = config('Account D')
            assert after_d['seed'] != before_d['seed'] and after_d['timezone'] == before_d['timezone']
            assert (after_d['textContrast'], after_d['textGamma']) == new_text(after_d['seed'], used), after_d
            assert after_d['hardwareConcurrency'] == new_cpu(after_d['seed']), after_d
            print('PASS: [E] seed reset regenerates stored identity fields exactly, avoiding every other environment')

            # -Seed on an existing new-style environment regenerates the stored fields too.
            used = used_text(root, True, 'Account C')
            args_seed, _ = run([], 'Account C', name='Account C', seed=987654321)
            after_c = config('Account C')
            assert after_c['seed'] == 987654321 and after_c['lang'] == cfg_c['lang']
            assert (after_c['textContrast'], after_c['textGamma']) == new_text(987654321, used), after_c
            assert after_c['hardwareConcurrency'] == new_cpu(987654321)
            # -Seed on a macos environment drops the stored Windows CPU value instead of redrawing it.
            run([], 'Shop.', name='Shop.', seed=4242)
            mac = root / 'profiles/Mac Seed'
            mac.mkdir()
            (mac / 'fingerprint.json').write_text(json.dumps(dict(
                seed=777, platform='macos', brand='Chrome', timezone='UTC', lang='en-US', hardwareConcurrency=24,
                textContrast=0.5, textGamma=1.4)), encoding='utf-8')
            run([], 'Mac Seed', name='Mac Seed', seed=778)
            assert 'hardwareConcurrency' not in config('Mac Seed')
            # A corrupt configuration elsewhere neither blocks nor leaves half-created environments.
            broken = root / 'profiles/Broken'
            broken.mkdir()
            (broken / 'fingerprint.json').write_text('{"seed": 1,}', encoding='utf-8')
            run([], 'Fresh', name='Fresh')
            check_new('Fresh')
            shutil.rmtree(broken)
            shutil.rmtree(root / 'profiles/Fresh')
            shutil.rmtree(mac)
            # An empty (or null / [] / 0) fingerprint.json is not a new environment: refuse instead of writing a new identity
            # over it and starting the old cookies with it.
            empty = root / 'profiles/Empty'
            empty.mkdir()
            for content in (b'', b'null', b'[]', b'0'):
                (empty / 'fingerprint.json').write_bytes(content)
                run([], 'Empty', name='Empty', success=False)
                assert 'JSON 对象' in outputs[-1], outputs[-1]
                assert (empty / 'fingerprint.json').read_bytes() == content, 'a config that is not an object was overwritten'
                assert not (empty / 'data').exists()
            shutil.rmtree(empty)
            print('PASS: -Seed regenerates stored identity fields exactly (macos drops its CPU value); corrupt or non-numeric configs elsewhere do not block launches; an empty or non-object config is refused, not overwritten')
            return
        make_engine(root, 'chromium-privacy-150')
        if part == 'install':
            # The actual installer, testing both -NoShortcut and Unicode shortcut path (without touching real Desktop).
            # data\ (time zones, GPU profiles), check\ (offline check page) and ui\ must come from install.ps1 itself:
            # remove the copies the earlier steps used, so the first run has to install them.
            installed = ['fp.ps1', 'fp-ui.ps1', 'fp-engine.ps1',
                         'data/timezones.txt', 'data/gpu_profiles_150.json', 'data/engine_privacy_150.json',
                         'check/index.html', 'check/check.js', 'check/check.css',
                         'ui/index.html', 'ui/img/logo.svg', 'ui/img/icon.png', 'ui/css/tokens.css', 'ui/css/app.css', 'ui/js/theme-boot.js',
                         'ui/js/icons.js', 'ui/js/rules.js', 'ui/js/api.js', 'ui/js/util.js', 'ui/js/proxy.js', 'ui/js/app.js', 'ui/js/editor.js',
                         'ui/js/pages.js', 'ui/js/main.js', 'LICENSE.txt', 'THIRD-PARTY-NOTICES.txt']
            listed = [line.strip() for line in (SOURCE / 'packaging/app-files.txt').read_text('utf-8').splitlines()
                      if line.strip() and not line.startswith('#')]
            assert listed == installed, sorted(set(listed) ^ set(installed))
            for folder in ('data', 'check', 'ui'):
                shutil.rmtree(root / folder, ignore_errors=True)
            # The extension of 1.0 (blocked some claude.ai requests) is retired: an upgrade removes it, but not other files next to it
            retired = root / 'extensions/claude-privacy'
            (retired / '_metadata/generated_indexed_rulesets').mkdir(parents=True)
            for rel in ('manifest.json', 'rules.json', '_metadata/generated_indexed_rulesets/_ruleset1'):
                (retired / rel).write_text('{}', encoding='utf-8')
            (root / 'extensions/mine').mkdir()
            (root / 'extensions/mine/keep.txt').write_text('keep', encoding='utf-8')
            profile_files = {p: p.read_bytes() for p in (root / 'profiles').rglob('*') if p.is_file()}
            engine = (root / 'chromium/chrome.exe').read_bytes()
            tmp_lnk = root / '指纹浏览器.lnk'
            for idx in range(2):
                extra_args = ['-ShortcutPath', str(tmp_lnk)] if idx == 0 else ['-NoShortcut']
                result = powershell(SOURCE / 'install.ps1', '-InstallDir', str(root), *extra_args)
                assert result.returncode == 0, (result.stdout, result.stderr)
                for file, data in profile_files.items():
                    assert file.read_bytes() == data, f'Installer changed {file.name}'
                assert (root / 'chromium/chrome.exe').read_bytes() == engine
                for file in installed:
                    assert (root / file).is_file() and (root / file).read_bytes() == (SOURCE / file).read_bytes(), file
                assert not (root / 'ui/js/mock-api.js').exists(), 'the preview-only mock data layer was installed'
                # The proxy relay is compiled on this computer; one that is in use is moved aside, and removed by the next install
                relay = root / 'FingerprintProxy.exe'
                assert subprocess.run([str(relay)], timeout=30, creationflags=subprocess.CREATE_NO_WINDOW).returncode == 2, 'the relay was not built'
                if idx == 0:
                    held = subprocess.Popen([str(relay)], creationflags=subprocess.CREATE_NO_WINDOW | 0x4)  # CREATE_SUSPENDED: exists, does nothing
                    first = relay.read_bytes()
                else:
                    aside = list(root.glob('FingerprintProxy.old-*.exe'))
                    assert held.poll() is None and len(aside) == 1 and aside[0].read_bytes() == first, aside
                    held.kill()
                    held.wait(10)
                assert not retired.exists() and (root / 'extensions/mine/keep.txt').is_file(), 'the retired extension, and only it, is removed'
                # Everything the interface loads is installed (mock-api.js is replaced by api.js when the service sends the page)
                refs = [r for r in re.findall(r'(?:src|href)="([^"]+)"', (root / 'ui/index.html').read_text('utf-8')) if r != 'js/mock-api.js']
                assert len(refs) == 13 and all((root / 'ui' / ref).is_file() for ref in refs), refs
                # The check page only loads files next to it and ../ui/css/tokens.css, all of which are installed.
                page = (root / 'check/index.html').read_text('utf-8')
                refs = [r for r in re.findall(r'(?:src|href)="([^"]+)"', page) if not r.startswith('data:')]
                assert len(refs) == 3 and all((root / 'check' / ref).resolve().is_file() for ref in refs), refs
            assert tmp_lnk.is_file() and tmp_lnk.stat().st_size > 0, 'Unicode shortcut was not created'
            result = powershell(SOURCE / 'install.ps1', '-InstallDir', str(root), '-NoShortcut')
            assert result.returncode == 0 and not list(root.glob('FingerprintProxy.old-*.exe')) and relay.is_file(), (result.stdout, result.stderr)
            # The new one cannot be put in place (disk full, a virus scanner; here: a folder is in the way): the old one stays
            relay.write_bytes(relay.read_bytes() + b'old')
            before = relay.read_bytes()
            (root / 'FingerprintProxy.exe.new').mkdir()
            result = powershell(SOURCE / 'install.ps1', '-InstallDir', str(root), '-NoShortcut')
            assert result.returncode == 0 and relay.read_bytes() == before and '还是原来的' in result.stdout.decode('oem', errors='replace'), (result.stdout, result.stderr)
            assert [p.name for p in root.glob('FingerprintProxy*')] == ['FingerprintProxy.exe'], list(root.glob('FingerprintProxy*'))
            relay.unlink()
            (root / 'FingerprintProxy.exe.new').mkdir()
            result = powershell(SOURCE / 'install.ps1', '-InstallDir', str(root), '-NoShortcut')
            assert result.returncode == 0 and not relay.exists() and '没有装上代理转发程序' in result.stdout.decode('oem', errors='replace'), (result.stdout, result.stderr)
            print('PASS: install, reinstall (also with the proxy relay in use), and Unicode shortcut creation preserve all profile files and browser binary; '
                  'data\\, check\\ and ui\\ files are installed (check page references resolve)')
            return

        # Launch arguments: Start-Process joins them on spaces without quoting, so brand / platform / -Url must not
        # be able to add switches, whether they come from the command line or from an edited fingerprint.json.
        inject = root / 'profiles/Inject'
        inject.mkdir()
        good = dict(seed=31337, platform='windows', brand='Chrome', timezone='UTC', lang='en-US',
                    hardwareConcurrency=8, textContrast=0.66, textGamma=1.6)

        def inject_config(**changes):
            (inject / 'fingerprint.json').write_text(json.dumps({**good, **changes}), encoding='utf-8')
            return (inject / 'fingerprint.json').read_bytes()
        if part.startswith('config'):
            zone = '时区或语言无效'
            refused = ((dict(brand='Chrome --remote-debugging-port=9222'), 'brand 无效'),
                                 (dict(brand='Chrome"'), 'brand 无效'), (dict(brand='Chrome\n'), 'brand 无效'),
                                 (dict(brand='C' * 33), 'brand 无效'), (dict(brand=['Chrome', '--no-sandbox']), 'brand 无效'),
                                 (dict(brand=True), 'brand 无效'), (dict(platform='windows --no-sandbox'), 'platform 无效'),
                                 (dict(platform='android'), 'platform 无效'), (dict(platform='windows\n'), 'platform 无效'),
                                 (dict(platform=['windows']), 'platform 无效'),
                                 (dict(lang=['en-US', '--disable-extensions']), zone), (dict(lang=5), zone),
                                 (dict(timezone=['UTC', '--no-sandbox']), zone), (dict(timezone='UTC\n'), zone),
                                 (dict(seed='12345 '), 'seed 不是正整数'), (dict(seed='5\u0000'), 'seed 不是正整数'),
                                 (dict(seed='+5'), 'seed 不是正整数'), (dict(seed=[5]), 'seed 不是正整数'))
            for bad, message in refused[part == 'config 2'::2]:
                # Also with a command-line override of another field, which saves the config on a successful launch.
                for params in (None, dict(Lang='en-US') if 'lang' not in bad else dict(Brand='Edge')):
                    before = inject_config(**bad)
                    run([], 'Inject', name='Inject', params=params, success=False)
                    assert message in outputs[-1], (bad, params, outputs[-1])
                    assert (inject / 'fingerprint.json').read_bytes() == before, ('a refused launch rewrote the config', bad)
                    assert not (inject / 'data/Default/Preferences').exists(), ('a refused launch wrote Preferences', bad)
            print(f'PASS: bad brand / platform / timezone / lang / seed values in fingerprint.json cannot add switches; they refuse the launch without rewriting the config ({part})')
            return
        stored = inject_config()
        # 命令行 -Brand 只接受 none、Chrome、Edge（区分大小写）
        for params in (dict(Brand='Chrome --remote-debugging-port=9222'), dict(Brand='Chrome"x'), dict(Brand='C' * 33),
                       dict(Brand='Opera'), dict(Brand='chrome'), dict(Brand='EDGE'), dict(Brand='Vivaldi')):
            run([], 'Inject', name='Inject', params=params, success=False)
            assert 'Brand' in outputs[-1], (params, outputs[-1])
        for urls in (['--remote-debugging-port=9222'], ['/remote-debugging-port=9222'], ['https://a.example/ --no-sandbox'],
                     ['https://a.example/"x'], [''], ['https://ok.example/', '-x']):
            run([], 'Inject', name='Inject', params=dict(Url=urls), success=False)
            assert '网址无效' in outputs[-1], (urls, outputs[-1])
        assert (inject / 'fingerprint.json').read_bytes() == stored, 'a refused launch rewrote fingerprint.json'
        args, _ = run([], 'Inject', name='Inject', params=dict(Url=['https://claude.ai/', 'https://example.invalid/x?a=b']))
        assert '--fingerprint-brand=Chrome' in args and '--fingerprint-platform=windows' in args, args
        # Platform names are case-insensitive on the command line and in the file; the kernel gets lower case.
        inject_config(platform='MacOS')
        args, _ = run([], 'Inject', name='Inject')
        assert '--fingerprint-platform=macos' in args, args
        args, _ = run([], 'Inject', name='Inject', params=dict(Platform='Linux', Brand='Edge'))
        assert '--fingerprint-platform=linux' in args and '--fingerprint-brand=Edge' in args, args
        assert config('Inject')['platform'] == 'linux' and config('Inject')['brand'] == 'Edge'
        args, _ = run([], 'Inject', name='Inject', params=dict(Brand='none'))
        assert not any(a.startswith('--fingerprint-brand') for a in args), args
        print('PASS: brand / platform / -Url from the command line cannot add switches; -Brand only takes none / Chrome / Edge; platform names are case-insensitive')


# ---------- 新字段（契约第 3、4 节） ----------
BASE = dict(seed=31337, platform='windows', brand='Chrome', timezone='America/New_York', lang='en-US',
            hardwareConcurrency=8, textContrast=0.66, textGamma=1.6)
# 界面 util.js 默认列表（CITY 表）里的时区：必须全部在内核名单里。直接从 util.js 读，界面改了列表这里跟着变
UI_ZONES = re.findall(r"'([A-Za-z_/+-]+)': '[^']*'",
                      re.search(r'const CITY = \{(.*?)\};', (SOURCE / 'ui/js/util.js').read_text('utf-8'), re.S).group(1))
assert len(UI_ZONES) == 25 and UI_ZONES[0] == 'America/New_York' and UI_ZONES[-1] == 'UTC', UI_ZONES


def cfg_of(**changes):
    cfg = dict(BASE)
    cfg.update(changes)
    return cfg


def free_port():
    """一个当前没有监听的本机端口。"""
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def data_files_check():
    raw = (SOURCE / 'data/timezones.txt').read_bytes()
    assert not raw.startswith(b'\xef\xbb\xbf') and b'\r' not in raw and raw.endswith(b'\n')
    zones = raw.decode('utf-8').split('\n')[:-1]
    assert zones == sorted(set(zones)) and len(zones) >= 418, len(zones)
    assert all(re.fullmatch(r'[A-Za-z0-9_+/-]+', z) for z in zones)
    for z in UI_ZONES + ['Etc/UTC', 'Asia/Calcutta', 'US/Eastern', 'Etc/GMT+5', 'Etc/GMT-8', 'Europe/Kiev', 'Europe/Kyiv']:
        assert z in zones, z
    for z in ('GMT', 'Etc/GMT', 'GMT0', 'Etc/GMT0', 'Greenwich', 'america/new_york', 'Mars/Phobos', 'America/NewYork'):
        assert z not in zones, z
    gpu_raw = (SOURCE / 'data/gpu_profiles_150.json').read_bytes()
    assert not gpu_raw.startswith(b'\xef\xbb\xbf') and b'\r' not in gpu_raw
    assert list(GPU) == ['windows', 'macos', 'note'] and len(GPU['windows']) == 13 and len(GPU['macos']) == 6
    for table in (GPU['windows'], GPU['macos']):
        for i, entry in enumerate(table):
            assert list(entry) == ['index', 'vendor', 'renderer', 'maxVertexUniformVectors', 'maxSamples'] and entry['index'] == i
    assert GPU['windows'][0]['renderer'] == 'ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x000046A6) Direct3D11 vs_5_0 ps_5_0, D3D11)'
    assert GPU['windows'][12]['renderer'].startswith('ANGLE (NVIDIA, NVIDIA GeForce RTX 5060 (0x00002D05)')
    assert GPU['macos'][0]['renderer'] == 'ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)'
    assert all(e['vendor'].startswith('Google Inc. (') for e in GPU['windows'] + GPU['macos'])
    print(f'PASS: data/timezones.txt ({len(zones)} names, sorted, case-sensitive, all 25 UI zones, no GMT) and data/gpu_profiles_150.json (13 + 6 profiles)')
    return zones


def load_builder():
    if str(SOURCE / 'tools') not in sys.path:
        sys.path.insert(0, str(SOURCE / 'tools'))
    import repair_canvas
    return repair_canvas


def builder_check():
    """tools/repair_canvas.py：在 <目标>.partial-<pid> 里写好 chrome.dll 和 fp-engine.json、回读核对后才改名（目标目录一出现就带着清单）；
    失败不留目标目录；以前中断留下的 <目标>.partial-* 只提示、不删除。"""
    repair_canvas = load_builder()
    assert repair_canvas.recipe_name(True, True, True, True, True) == 'privacy'
    assert repair_canvas.recipe_name(True, False, False, False, False) == 'canvas-font'
    assert repair_canvas.recipe_name(False, False, False, True, False) == 'canvas'
    assert repair_canvas.recipe_name(False, False, False, False, False) == 'canvas'
    assert repair_canvas.recipe_name(True, True, False, True, True) == \
        'custom:canvas+cjk-font-filter+core-cjk-allowlist+core-font-exception+system-font-names'
    with tempfile.TemporaryDirectory(prefix='fp-builder-test-') as directory:
        tmp = Path(directory).resolve()
        source = make_engine(tmp, 'source')
        (source / 'sub').mkdir()
        (source / 'sub/x.bin').write_bytes(b'x' * 10)
        original = (source / 'chrome.dll').read_bytes()
        data = bytearray(original)
        data[5:9] = b'ABCD'
        target = tmp / 'chromium-privacy-150'
        # 改名的那一刻清单已经在 .partial 里：有目标目录就一定有清单
        renames, real_rename = [], Path.rename

        def watching_rename(self, destination):
            renames.append((self.name, Path(destination).name, (self / 'fp-engine.json').is_file()))
            return real_rename(self, destination)
        Path.rename = watching_rename
        try:
            manifest = repair_canvas.write_engine(source, target, data, [(5, b'ABCD')], 'privacy', VERSION)
        finally:
            Path.rename = real_rename
        assert renames == [(f'chromium-privacy-150.partial-{os.getpid()}', 'chromium-privacy-150', True)], renames
        assert sorted(p.name for p in tmp.iterdir()) == ['chromium-privacy-150', 'source'], list(tmp.iterdir())
        assert (target / 'chrome.dll').read_bytes() == bytes(data) and (source / 'chrome.dll').read_bytes() == original
        assert (target / 'sub/x.bin').read_bytes() == b'x' * 10 and (target / 'locales/en-US.pak').exists()
        assert (target / f'{VERSION}.manifest').exists() and not (source / 'fp-engine.json').exists()
        raw = (target / 'fp-engine.json').read_bytes()
        saved = json.loads(raw.decode('utf-8'))
        assert saved == manifest and list(saved) == ['schema', 'id', 'recipe', 'sourceVersion', 'chromeDllSize', 'builtAt']
        assert (saved['schema'], saved['id'], saved['recipe'], saved['sourceVersion'], saved['chromeDllSize']) == \
            (1, 'chromium-privacy-150', 'privacy', VERSION, len(data)), saved
        assert datetime.fromisoformat(saved['builtAt']).tzinfo is not None
        assert b'\r' not in raw and not raw.startswith(b'\xef\xbb\xbf')
        # 目标已存在：拒绝，不动它，也不留临时目录
        before = (target / 'chrome.dll').read_bytes()
        try:
            repair_canvas.write_engine(source, target, data, [], 'privacy', VERSION)
            raise AssertionError('an existing engine was overwritten')
        except FileExistsError:
            pass
        assert (target / 'chrome.dll').read_bytes() == before and not list(tmp.glob('*.partial-*'))
        # 中途失败（回读核对报错、写坏的字节、复制不全）：目标目录不出现，临时目录删掉
        failing = tmp / 'chromium-canvas-fixed-150'
        real_verify = repair_canvas._verify_build

        def broken(*_):
            raise OSError('模拟：回读不一致')

        def corrupting(source_dir, partial, payload, changes):
            (partial / 'chrome.dll').write_bytes(b'\0' * len(payload))
            return real_verify(source_dir, partial, payload, changes)

        def incomplete(source_dir, partial, payload, changes):
            (partial / 'sub/x.bin').unlink()
            return real_verify(source_dir, partial, payload, changes)

        def bad_manifest(source_dir, partial, payload, changes):
            (partial / 'fp-engine.json').write_text('{"id": "chromium-privacy-150"}', encoding='utf-8')
            return real_verify(source_dir, partial, payload, changes)
        for replacement, changes in ((broken, []), (corrupting, [(5, b'ABCD')]), (corrupting, []), (incomplete, []),
                                     (bad_manifest, [])):
            repair_canvas._verify_build = replacement
            try:
                repair_canvas.write_engine(source, failing, data, changes, 'canvas', VERSION)
                raise AssertionError(f'{replacement.__name__}: the build did not fail')
            except OSError:
                pass
            finally:
                repair_canvas._verify_build = real_verify
            assert not failing.exists() and not list(tmp.glob('*.partial-*')), replacement.__name__
        # 写清单失败：以前目标目录已经改好名、只是没有清单（启动器当成“未验证”的旧构建）；现在目标目录不出现
        real_write_text = Path.write_text

        def failing_write_text(self, *args, **kwargs):
            if self.name == 'fp-engine.json':
                raise OSError('模拟：写清单失败')
            return real_write_text(self, *args, **kwargs)
        Path.write_text = failing_write_text
        try:
            repair_canvas.write_engine(source, failing, data, [], 'canvas', VERSION)
            raise AssertionError('a failed manifest write did not fail the build')
        except OSError:
            pass
        finally:
            Path.write_text = real_write_text
        assert not failing.exists() and not list(tmp.glob('*.partial-*')), list(tmp.iterdir())
        # 以前被强行中断的构建留下的 <目标>.partial-*：开始构建时提示可以删除，但不自动删除（进程号可能被复用）
        stale = tmp / 'chromium-canvas-fixed-150.partial-1'
        (stale / 'locales').mkdir(parents=True)
        (stale / 'chrome.dll').write_bytes(b'left over')
        other_stale = tmp / 'chromium-privacy-150.partial-2'
        other_stale.mkdir()
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            built = repair_canvas.write_engine(source, failing, data, [], 'canvas', VERSION)
        text = printed.getvalue()
        assert str(stale) in text and '中断的构建留下的' in text and '可以删除' in text, text
        assert str(other_stale) not in text, ('a partial directory of another target was reported', text)
        assert stale.is_dir() and (stale / 'chrome.dll').read_bytes() == b'left over' and other_stale.is_dir()
        assert built['id'] == 'chromium-canvas-fixed-150' and built['recipe'] == 'canvas'
        assert json.loads((failing / 'fp-engine.json').read_text('utf-8')) == built
        printed = io.StringIO()
        shutil.rmtree(failing)
        shutil.rmtree(stale)
        with contextlib.redirect_stdout(printed):
            repair_canvas.write_engine(source, failing, data, [], 'canvas', VERSION)
        assert 'partial' not in printed.getvalue(), printed.getvalue()
    print('PASS: tools/repair_canvas.py writes chrome.dll and fp-engine.json in <target>.partial-<pid>, verifies the read-back, '
          'then renames (the target never exists without its manifest); failures leave no target and no partial directory; '
          'leftover partial directories of the same target are reported and kept')


def new_fields_check():
    repair_canvas = load_builder()
    with tempfile.TemporaryDirectory(prefix='fp-fields-test-') as directory:
        root = Path(directory).resolve()
        for engine in ENGINES:
            # 原版内核少几个语言包：语言按“该环境实际用的内核”核对。sr-Latn：带文字子标签、但内核有同名语言包的写法
            locales = [x for x in LOCALES if x not in ('ja', 'zh-TW', 'ko')] if engine == 'chromium' else LOCALES + ['sw-KE', 'sr-Latn']
            make_engine(root, engine, locales)
        shutil.copy2(SOURCE / 'fp.ps1', root / 'fp.ps1')
        shutil.copytree(SOURCE / 'data', root / 'data')
        install_wrapper(root)
        (root / 'profiles').mkdir()
        privacy_dir = root / 'chromium-privacy-150'
        listener = socket.socket()
        listener.bind(('127.0.0.1', 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        closed = free_port()
        n_data = root / 'profiles' / 'N' / 'data'

        cases, ok, bad = [], {}, {}

        def good(cid, cfg, engine='chromium-privacy-150', *, urls=(), version=VERSION, **kw):
            params = dict(kw.pop('params', None) or {})
            if urls:
                params['Url'] = list(urls)
            cases.append(case(cid, config=cfg, params=params or None, **kw))
            ok[cid] = (cfg, engine, list(urls), version)

        def refuse(cid, cfg, code, *needles, **kw):
            cases.append(case(cid, config=cfg, **kw))
            bad[cid] = (code, needles)

        # FP-01 时区：先过字符集，再区分大小写精确命中名单
        for tz in ('America/New_York', 'UTC', 'Etc/UTC', 'Asia/Calcutta', 'Asia/Kolkata', 'US/Eastern', 'Etc/GMT+5',
                   'Europe/Kyiv', 'Europe/Kiev'):
            good(f'tz-ok {tz}', cfg_of(timezone=tz))
        for tz, hint in (('America/NewYork', None), ('america/new_york', 'America/New_York'), ('US/EASTERN', 'US/Eastern'),
                         ('Mars/Base', None), ('GMT', None), ('Etc/GMT', None), ('utc', 'UTC')):
            refuse(f'tz-bad {tz}', cfg_of(timezone=tz), 'INVALID_CONFIG', f'时区「{tz}」内核不认识，会悄悄回落到本机时区',
                   *([f'正确写法：{hint}'] if hint else []))
        for tz in ('UTC ', '', 'America/New York'):
            refuse(f'tz-charset {tz!r}', cfg_of(timezone=tz), 'INVALID_CONFIG', '时区或语言无效')
        # FP-01 语言（约定 C）：内核按主语言处理的写法，并且该环境实际用的内核要有语言包
        for lang in ('en-US', 'en-AU', 'de-DE', 'de', 'zh-HK', 'zh-TW', 'es-MX', 'es-419', 'en', 'pt', 'pt-AO', 'fil',
                     'sw-KE', 'ja-JP', 'sr-Latn', 'pt-BR'):
            good(f'lang-ok {lang}', cfg_of(lang=lang))
        for lang in ('zz-ZZ', 'english', 'de-DE-x-y-z', 'sw-TZ', 'iw', 'fr-CA-QC-XX', 'x-klingon', 'en-', 'no', 'tl', 'xx'):
            refuse(f'lang-bad {lang}', cfg_of(lang=lang), 'INVALID_CONFIG', f'语言「{lang}」内核没有对应语言包，Intl 会回落到本机区域')
        # 文字子标签、三段、变体：内核不按主语言处理，Intl 回落到本机区域（内核实测：de-CH-1996、ca-ES-valencia、zh-Hant-TW 等）
        for lang in ('zh-Hant-TW', 'sr-Latn-RS', 'de-CH-1996', 'ca-ES-valencia', 'de-DE-x1', 'en-US-POSIX', 'zh-Hant', 'zh-hant',
                     'en-Latn-US', 'sr-latn', 'en-POSIX', 'de-1996', 'en-12'):
            refuse(f'lang-form {lang}', cfg_of(lang=lang), 'INVALID_CONFIG',
                   f'语言「{lang}」内核不按主语言处理这种写法，会回落到本机区域，请写成“语言-地区”，例如 zh-TW')
        # 大小写不规范：网页会原样看到（EN-us → navigator.language 'EN-us'）
        for lang, fixed in (('EN-us', 'en-US'), ('en-us', 'en-US'), ('ZH-cn', 'zh-CN'), ('eN', 'en'), ('De', 'de'),
                            ('PT-br', 'pt-BR'), ('de-de', 'de-DE')):
            refuse(f'lang-case {lang}', cfg_of(lang=lang), 'INVALID_CONFIG', f'语言「{lang}」大小写不规范（正确写法：{fixed}）')
        refuse('lang-zh', cfg_of(lang='zh'), 'INVALID_CONFIG', '语言「zh」要写明地区：请写成 zh-CN 或 zh-TW')
        refuse('lang-charset', cfg_of(lang='en_US'), 'INVALID_CONFIG', '时区或语言无效')
        refuse('lang-engine', cfg_of(lang='ja-JP', engine='chromium'), 'INVALID_CONFIG', '语言「ja-JP」内核没有对应语言包')
        good('lang-engine-ok', cfg_of(lang='en-GB', engine='chromium'), 'chromium')
        # FP-04 gpu：real 时在唯一的 --disable-spoofing 末尾加 gpu；缺失 / seed 与以前逐字节相同
        good('gpu-real', cfg_of(gpu='real'))
        good('gpu-real-noise', cfg_of(gpu='real', canvas='noise'))
        good('gpu-real-chromium', cfg_of(gpu='real', engine='chromium'), 'chromium')
        good('gpu-real-canvas', cfg_of(gpu='real', engine='chromium-canvas-fixed-150'), 'chromium-canvas-fixed-150')
        good('gpu-real-font', cfg_of(gpu='real', engine='chromium-canvas-font-fixed-150'), 'chromium-canvas-font-fixed-150')
        good('gpu-real-native', cfg_of(gpu='real', platform=''))
        good('gpu-seed', cfg_of(gpu='seed'))
        good('gpu-null', cfg_of(gpu=None))
        good('legacy', cfg_of())
        good('gpu-seed-macos', cfg_of(gpu='seed', platform='macos'))
        # group / note：启动器不读（取值由本机服务校验），参数与没有这两个字段时逐字节相同
        good('group-note', cfg_of(group='店铺 A 组', note='第一行\n第二行'))
        good('group-note-odd', cfg_of(group=123, note=['--no-sandbox']))
        good('gpu-seed-linux', cfg_of(gpu='seed', platform='linux'))
        for i, value in enumerate(('REAL', 'Real', '', 'true', 1, True, ['real'], {'a': 1})):
            refuse(f'gpu-bad {i}', cfg_of(gpu=value), 'INVALID_CONFIG', 'gpu 无效')
        for platform in ('macos', 'MacOS', 'linux'):
            refuse(f'gpu-real-{platform}', cfg_of(gpu='real', platform=platform), 'INVALID_CONFIG', 'gpu 只能是 seed')
        # FP-04 完整版本号：engine 且品牌为 Chrome 时传内核版本
        good('fv-engine', cfg_of(fullVersion='engine'))
        good('fv-engine-edge', cfg_of(fullVersion='engine', brand='Edge'))
        good('fv-engine-nobrand', cfg_of(fullVersion='engine', brand=''))
        good('fv-engine-opera', cfg_of(fullVersion='engine', brand='Opera'))
        good('fv-seed', cfg_of(fullVersion='seed'))
        good('fv-engine-chromium', cfg_of(fullVersion='engine', gpu='real', engine='chromium'), 'chromium')
        for i, value in enumerate(('ENGINE', VERSION, '', 1, True, ['engine'])):
            refuse(f'fv-bad {i}', cfg_of(fullVersion=value), 'INVALID_CONFIG', 'fullVersion 无效')
        # 品牌白名单只提醒；CPU 超过本机只提醒
        for brand in ('Opera', 'chrome', 'Vivaldi', 'Foo'):
            good(f'brand {brand}', cfg_of(brand=brand))
        good('cpu-high', cfg_of(hardwareConcurrency=1024))
        good('cpu-host', cfg_of(hardwareConcurrency=CPU))
        # FP-02 本机代理：预检端口，失效即断网；不出系统代理 / TUN 提醒
        socks, http = f'socks5://127.0.0.1:{port}', f'http://127.0.0.1:{port}'
        other = f'"{privacy_dir / "chrome.exe"}" --fingerprint=1 --user-data-dir="{root / "profiles/Other/data"}" ' \
                f'--proxy-server={socks} --lang=en-US'
        outside = f'"C:\\x\\chrome.exe" --user-data-dir="{root / "elsewhere/Other/data"}" --proxy-server={socks}'
        third = f'"{privacy_dir / "chrome.exe"}" --user-data-dir="{root / "profiles/Third/data"}" --proxy-server=socks5://127.0.0.1:{closed}'
        renderer = f'"{privacy_dir / "chrome.exe"}" --type=renderer --user-data-dir="{root / "profiles/Other/data"}" --proxy-server={socks}'
        good('lp-socks', cfg_of(localProxy=socks), net=net())
        good('lp-http-url', cfg_of(localProxy=http), urls=['https://claude.ai/', 'https://example.invalid/?a=b'], net=net())
        good('lp-empty', cfg_of(localProxy=''), net=net())
        good('lp-legacy', cfg_of(proxy='http://legacy.invalid:9000'))
        good('lp-shared', cfg_of(localProxy=socks), procs=[other, outside, third, renderer])
        # 共用出口按 127.0.0.1:端口 比较，不分 http / socks5（混合端口两种都收）；端口要整段相同
        other_http = f'"{privacy_dir / "chrome.exe"}" --fingerprint=2 --user-data-dir="{root / "profiles/Other2/data"}" ' \
                     f'--proxy-server={http} --lang=en-US'
        longer = f'"{privacy_dir / "chrome.exe"}" --user-data-dir="{root / "profiles/Longer/data"}" --proxy-server=socks5://127.0.0.1:{port}0'
        good('lp-shared-scheme', cfg_of(localProxy=socks), procs=[other_http, longer])
        good('lp-require', cfg_of(localProxy=socks, requireProxy=True), net=net())
        refuse('lp-down', cfg_of(localProxy=f'socks5://127.0.0.1:{closed}'), 'PROXY_DOWN',
               f'本机代理端口 {closed} 没有在监听：失效即断网，不会改走系统代理')
        for i, value in enumerate(('http://10.0.0.2:7890', 'http://u:p@127.0.0.1:7890', 'socks4://127.0.0.1:1080',
                                   'socks5://localhost:1080', 'http://127.0.0.1:0', 'http://127.0.0.1:65536',
                                   'http://127.0.0.1:07890', ' http://127.0.0.1:7890', 'http://127.0.0.1:7890 ',
                                   'HTTP://127.0.0.1:7890', 'https://127.0.0.1:7890', 'http://127.0.0.1:7890/',
                                   'http://127.0.0.1', 'http://[::1]:7890', 'http://127.0.0.2:7890', ['http://127.0.0.1:7890'],
                                   7890, True)):
            refuse(f'lp-bad {i}', cfg_of(localProxy=value), 'INVALID_CONFIG', 'localProxy 无效')
        # requireProxy（约定 A，Get-FpDirectRisk）：没有本机代理时，系统代理要也管 HTTPS、没有 PAC、例外列表不是 *，
        # 或者 TUN 接管了外网路由且 IPv6 不绕过它，才算有代理。拒绝文字逐字核对（exact）。
        exact = {}

        def refuse_net(cid, network, *reasons):
            refuse(cid, cfg_of(requireProxy=True), 'NO_PROXY', blocked(*reasons), net=network)
            exact[cid] = blocked(*reasons)
        refuse_net('rp-none', net(), RISK['R7'])
        good('rp-system', cfg_of(requireProxy=True), net=net(system=True))
        good('rp-system-v6', cfg_of(requireProxy=True), net=net(system=True, tuns=['Clash'], ipv6=['WLAN']))
        refuse_net('rp-pac', net(pac=True), RISK['R2'].format(PAC_URL))
        good('rp-tun', cfg_of(requireProxy=True), net=net(tuns=['Wintun Userspace Tunnel']))
        good('rp-tun-pac', cfg_of(requireProxy=True), net=net(pac=True, tuns=['Mihomo']))
        refuse_net('rp-tun-noroute', net(tuns=['Tailscale'], tun_route=False), RISK['R5'].format('Tailscale'))
        refuse_net('rp-tun-pac-noroute', net(pac=True, tuns=['ZeroTier One'], tun_route=False),
                   RISK['R5'].format('ZeroTier One'), RISK['R2'].format(PAC_URL))
        refuse_net('rp-tun-v6', net(tuns=['Clash'], ipv6=['WLAN']), RISK['R6'].format('WLAN'))
        refuse_net('rp-tun-v6-two', net(tuns=['Clash', 'Wintun'], ipv6=['WLAN', 'Ethernet']), RISK['R6'].format('WLAN, Ethernet'))
        # 系统代理和 PAC 同时设：Chromium 优先按 PAC 脚本决定，系统代理不算（launcher-1）
        refuse_net('rp-system-pac', net(system=True, pac=True), RISK['R1'].format(PAC_URL))
        refuse_net('rp-system-pac-tun-noroute', net(system=True, pac=True, tuns=['Tailscale'], tun_route=False),
                   RISK['R1'].format(PAC_URL), RISK['R5'].format('Tailscale'))
        good('rp-system-pac-tun', cfg_of(requireProxy=True), net=net(system=True, pac=True, tuns=['Clash']))
        # 按协议写的系统代理：没有 https= 或 socks= 时 HTTPS 直连；socks= 是回落，算数
        refuse_net('rp-http-only', net(system=True, server='http=127.0.0.1:7890'), RISK['R3'].format('http=127.0.0.1:7890'))
        refuse_net('rp-ftp-only', net(system=True, server='ftp=127.0.0.1:7890'), RISK['R3'].format('ftp=127.0.0.1:7890'))
        refuse_net('rp-socks5-key', net(system=True, server='http=127.0.0.1:7890;socks5=127.0.0.1:7891'),
                   RISK['R3'].format('http=127.0.0.1:7890;socks5=127.0.0.1:7891'))
        good('rp-http-socks', cfg_of(requireProxy=True), net=net(system=True, server='http=127.0.0.1:7890;socks=127.0.0.1:7891'))
        good('rp-http-https', cfg_of(requireProxy=True), net=net(system=True, server='http=127.0.0.1:7890;https=127.0.0.1:7890'))
        good('rp-https-spaced', cfg_of(requireProxy=True), net=net(system=True, server='ftp=127.0.0.1:1; HTTPS = 127.0.0.1:7890'))
        good('rp-http-only-tun', cfg_of(requireProxy=True), net=net(system=True, server='http=127.0.0.1:7890', tuns=['Clash']))
        # 例外列表里有单独一个 *：所有网站都不走代理
        refuse_net('rp-bypass-all', net(system=True, override='<local>; * ;10.*'), RISK['R4'])
        good('rp-bypass-local', cfg_of(requireProxy=True), net=net(system=True, override='<local>;*.local;127.*;<-loopback>'))
        # TUN：查路由出错时写明原因；有能用的系统代理时 TUN 不接管也能打开
        refuse_net('rp-route-error', net(tuns=['Clash'], route_error='Find-NetRoute 不可用'),
                   RISK['R5b'].format('Clash', 'Find-NetRoute 不可用'))
        good('rp-system-tun-noroute', cfg_of(requireProxy=True), net=net(system=True, tuns=['Tailscale'], tun_route=False))
        # 旧的或不完整的网络摘要（缺 TunRoute / ProxyHttps / ProxyBypassAll）：无法确认，拒绝
        for key in ('TunRoute', 'ProxyHttps', 'ProxyBypassAll'):
            refuse_net(f'rp-missing {key}', {k: v for k, v in net(system=True, tuns=['Wintun']).items() if k != key}, RISK['R8'])
        good('rp-false', cfg_of(requireProxy=False), net=net())
        good('rp-false-pac', cfg_of(requireProxy=False), net=net(pac=True))
        # 一般提醒（没设 requireProxy）：同一套原因，去掉 IPv6（它有单独一条提醒）
        for cid, network in (('w-none', net()), ('w-pac', net(pac=True)), ('w-tun-noroute', net(tuns=['Tailscale'], tun_route=False)),
                             ('w-tun-v6', net(tuns=['Clash'], ipv6=['WLAN'])), ('w-system', net(system=True)),
                             ('w-system-pac', net(system=True, pac=True)), ('w-http-only', net(system=True, server='http=127.0.0.1:7890')),
                             ('w-socks', net(system=True, server='socks=127.0.0.1:7891')), ('w-tun', net(tuns=['Clash'])),
                             ('w-route-error', net(tuns=['Clash'], route_error='查询路由表出错：模拟'))):
            good(cid, cfg_of(), net=network)
        for i, value in enumerate(('true', 1, 0, [True])):
            refuse(f'rp-bad {i}', cfg_of(requireProxy=value), 'INVALID_CONFIG', 'requireProxy 无效')
        # FP-06 固定内核：不存在不回退；id 区分大小写
        plain = dict(seed=4242, platform='windows', brand='Chrome', timezone='UTC', lang='en-US')
        good('eng-canvas', {**plain, 'engine': 'chromium-canvas-fixed-150'}, 'chromium-canvas-fixed-150')
        good('eng-font', {**plain, 'engine': 'chromium-canvas-font-fixed-150'}, 'chromium-canvas-font-fixed-150')
        good('eng-chromium', {**plain, 'engine': 'chromium'}, 'chromium')
        good('eng-privacy', {**plain, 'engine': 'chromium-privacy-150'})
        good('eng-empty', {**plain, 'engine': ''})
        for i, value in enumerate(('..\\x', 'chromium-privacy-150 --x', 'Chromium', 'CHROMIUM-PRIVACY-150',
                                   'chromium-privacy-151', ['chromium'], 5, True)):
            refuse(f'eng-bad {i}', {**plain, 'engine': value}, 'INVALID_CONFIG', 'engine 无效')
        # 启动状态：换内核提醒；读不了的 state.json 当作没有
        good('st-1', dict(plain))
        good('st-2', {**plain, 'engine': 'chromium-canvas-fixed-150'}, 'chromium-canvas-fixed-150', fresh=False)
        good('st-3', {**plain, 'engine': 'chromium-canvas-fixed-150'}, 'chromium-canvas-fixed-150', fresh=False)
        for i, state in enumerate(('garbage', '[]', '{"engine": 5, "lastLaunched": 1}', '{"lastLaunched": "x", "engine": "chromium"}',
                                   '{"engine": "chromium"}', '')):
            good(f'st-bad {i}', dict(plain), state=state)
        # 新环境：gpu（macos / linux 不写）和 fullVersion: engine
        cases.append(case('new-win', name='New Win'))
        cases.append(case('new-mac', name='New Mac', params={'Platform': 'macos'}))
        cases.append(case('new-linux', name='New Linux', params={'Platform': 'Linux'}))
        cases.append(case('new-bad-tz', name='Never', params={'Timezone': 'America/NewYork'}))
        cases.append(case('new-bad-lang', name='Never Lang', params={'Lang': 'zz-ZZ'}))
        # 命令行 -Platform macos / linux 打开真实显卡的已有环境：显卡改为按种子档案，和平台一起保存（launcher-10）
        platform_cases = {'plat-mac': (cfg_of(gpu='real'), 'macos'), 'plat-linux': (cfg_of(gpu='real'), 'Linux'),
                          'plat-mac-seed': (cfg_of(gpu='seed'), 'macos'), 'plat-mac-nogpu': (cfg_of(), 'macos'),
                          'plat-win-real': (cfg_of(gpu='real', platform='linux'), 'windows')}
        for cid, (cfg, platform) in platform_cases.items():
            cases.append(case(cid, config=cfg, params={'Platform': platform}))
        # fingerprint.json 语法错误：报错只带位置，不带原文（旧 proxy 里可能有账号密码）
        leak = '{"seed": 31337, "timezone": "UTC", "proxy": "http://alice:S3CRET-PW@203.0.113.7:8080" "lang": "en-US"}'
        bare = '{"seed": 31337, "proxy": http://alice:S3CRET-PW@203.0.113.7:8080}'
        for cid, text in (('json-leak', leak), ('json-bare', bare)):
            cases.append(case(cid, config=text))
            cases.append(case(f'{cid}-plan', op='plan', config=text))
        # Get-FpLaunchPlan：Expected 与契约一致；只读，不连端口
        plans = {'exp-real': (cfg_of(gpu='real', fullVersion='engine'), 'chromium-privacy-150'),
                 'exp-seed': (cfg_of(gpu='seed'), 'chromium-privacy-150'),
                 'exp-native': (cfg_of(platform='', seed=13012), 'chromium-privacy-150'),
                 'exp-mac': (cfg_of(platform='macos', seed=13001), 'chromium-privacy-150'),
                 'exp-linux': (cfg_of(platform='linux'), 'chromium-privacy-150'),
                 'exp-noise': (cfg_of(canvas='noise', deviceMemory=4), 'chromium-privacy-150'),
                 'exp-chromium': ({**plain, 'engine': 'chromium'}, 'chromium'),
                 'exp-edge': (cfg_of(brand='Edge', fullVersion='engine'), 'chromium-privacy-150'),
                 'exp-proxy': (cfg_of(localProxy=f'socks5://127.0.0.1:{closed}', gpu='real'), 'chromium-privacy-150'),
                 'exp-lang': (cfg_of(lang='de', deviceMemory=0.5), 'chromium-privacy-150')}
        for cid, (cfg, _) in plans.items():
            cases.append(case(cid, op='plan', config=cfg))
        cases.append(case('exp-new', op='plan', name='Plan New'))
        # 对外函数
        evals = {
            'ev-zones': "@{ v = [string[]]@(Get-FpTimezones) }",
            'ev-locales': "@{ v = [string[]]@(Get-FpLocales (Join-Path $Root 'chromium-privacy-150')); "
                          "chromium = [string[]]@(Get-FpLocales (Join-Path $Root 'chromium')); "
                          "none = [string[]]@(Get-FpLocales (Join-Path $Root 'nope')); empty = [string[]]@(Get-FpLocales '') }",
            'ev-tz': "@{ ok = Test-FpTimezone 'America/New_York'; utc = Test-FpTimezone 'UTC'; case = Test-FpTimezone 'america/new_york'; "
                     "bad = Test-FpTimezone 'Mars/Base'; num = Test-FpTimezone 5; nul = Test-FpTimezone $null; "
                     "inj = Test-FpTimezone 'UTC --no-sandbox'; arr = Test-FpTimezone @('UTC') }",
            'ev-lang': "$d = Join-Path $Root 'chromium-privacy-150'; @{ ok = Test-FpLang 'en-AU' $d; bad = Test-FpLang 'zz-ZZ' $d; "
                       "chromium = Test-FpLang 'ja-JP' (Join-Path $Root 'chromium'); nodir = Test-FpLang 'en-US' $null; "
                       "arr = Test-FpLang @('en-US') $d }",
            'ev-gpu': "$out = @(); foreach ($s in 13000..13025) { foreach ($p in 'windows', 'macos', 'linux', '', 'MacOS') { "
                      "$g = Get-FpGpuProfile $s $p; $out += ,@($s, $p, $(if ($g) { $g.vendor } else { $null }), "
                      "$(if ($g) { $g.renderer } else { $null })) } }; @{ v = $out; big = (Get-FpGpuProfile '9223372036854775807' 'windows').renderer; "
                      "badseed = $null -eq (Get-FpGpuProfile 'abc' 'windows'); zero = $null -eq (Get-FpGpuProfile 0 'windows') }",
            'ev-port': f"$w = [Diagnostics.Stopwatch]::StartNew(); $c = Test-FpLocalPort {closed}; "
                       f"@{{ open = Test-FpLocalPort {port}; closed = $c; ms = $w.ElapsedMilliseconds }}",
            'ev-proxyport': "@{ v = @(foreach ($x in 'http://127.0.0.1:1', 'socks5://127.0.0.1:65535', 'http://127.0.0.1:65536', "
                            "'socks5://127.0.0.1:080', 'http://localhost:80', 'HTTP://127.0.0.1:80') { Get-FpLocalProxyPort $x }); "
                            "num = Get-FpLocalProxyPort 8080; nul = Get-FpLocalProxyPort $null }",
            'ev-engine': "@{ version = Get-FpEngineVersion (Join-Path $Root 'chromium-privacy-150'); "
                         "missing = Get-FpEngineVersion (Join-Path $Root 'nope'); empty = Get-FpEngineVersion ''; "
                         "check = Get-FpEngineCheck 'chromium-privacy-150'; checkObj = Get-FpEngineCheck (Resolve-FpEngine $null); "
                         "auto = (Resolve-FpEngine $null).Id; pinned = (Resolve-FpEngine ([pscustomobject]@{ engine = 'chromium' })).Id; "
                         "resolved = Resolve-FpEngine ([pscustomobject]@{ engine = 'chromium-canvas-fixed-150' }); "
                         "ids = [string[]]$FpEngineIds; chrome = $Chrome; natural = $NaturalMode; label = $EngineLabel; "
                         "spoofing = $DisableSpoofing; repaired = $CanvasRepaired }",
            'ev-engine-bad-id': "Get-FpEngineCheck 'nope'",
            # 本机实际的网络摘要（只读）：字段齐全、类型对；TunRoute / TunRouteError 来自 Get-FpTunRoute，requireProxy 的判定直接用它
            'ev-net': "$n = Get-FpNetworkSummary; $again = Get-FpTunRoute $n.TunAdapters; "
                      "@{ keys = [string[]]@($n.PSObject.Properties.Name); route = $n.TunRoute; routeError = $n.TunRouteError; "
                      "again = $again.Routed; againError = $again.Error; system = $n.SystemProxy; https = $n.ProxyHttps; "
                      "httpsWant = [bool]($n.SystemProxy -and (Test-FpProxyHttps $n.ProxyServer)); bypass = $n.ProxyBypassAll; "
                      "auto = $n.AutoDetect; tuns = [string[]]@($n.TunAdapters); block = Get-FpRequireProxyBlock $n; "
                      "risk = [string[]]@(Get-FpDirectRisk $n) }",
            'ev-resolve-invalid': "Resolve-FpEngine ([pscustomobject]@{ engine = 'Chromium' })",
            # 系统代理是否也管 HTTPS、例外列表是不是 *、自动检测设置（只显示）
            'ev-proxy-flags': "@{ https = [bool[]]@(foreach ($s in " + ps_list(HTTPS_CASES) + ") { Test-FpProxyHttps $s }); "
                              "bypass = [bool[]]@(foreach ($o in " + ps_list(BYPASS_CASES) + ") { Test-FpProxyBypassAll $o }); "
                              "autoOn = Get-FpAutoDetect ([byte[]]@(70, 0, 0, 0, 5, 0, 0, 0, 9)); "
                              "autoOff = Get-FpAutoDetect ([byte[]]@(70, 0, 0, 0, 5, 0, 0, 0, 3)); "
                              "autoShort = Get-FpAutoDetect ([byte[]]@(70, 0, 0)); autoNull = Get-FpAutoDetect $null; "
                              "autoText = Get-FpAutoDetect 'x' }",
            'ev-risk-shapes': "@{ nul = [string[]]@(Get-FpDirectRisk $null); hash = [string[]]@(Get-FpDirectRisk @{ ProxyHttps = $true }); "
                              "blockNull = Get-FpRequireProxyBlock $null }",
            # 本机摘要的 TunRoute / TunRouteError 取自 Get-FpTunRoute：假路由都不走 TUN、或查询出错时（本机有 TUN 网卡才看得出）
            'ev-net-wiring': "function Find-NetRoute { [CmdletBinding()] param([string]$RemoteIPAddress) "
                             "[pscustomobject]@{ InterfaceAlias = 'Fp Test NIC' } }; $a = Get-FpNetworkSummary; "
                             "function Find-NetRoute { [CmdletBinding()] param([string]$RemoteIPAddress) throw '模拟' }; "
                             "$b = Get-FpNetworkSummary; @{ tuns = [string[]]@($a.TunAdapters); aRoute = $a.TunRoute; "
                             "aError = $a.TunRouteError; bRoute = $b.TunRoute; bError = $b.TunRouteError }",
        }
        # Get-FpTunRoute：测试在自己的作用域里定义假的 Find-NetRoute（函数优先于 cmdlet），记下查过的地址
        record = "$global:fpRouteAsked = New-Object System.Collections.ArrayList; "

        def fake_route(alias):
            return ("function Find-NetRoute { [CmdletBinding()] param([string]$RemoteIPAddress) "
                    "[void]$global:fpRouteAsked.Add($RemoteIPAddress); $alias = " + alias + "; if ($alias) { "
                    "[pscustomobject]@{ InterfaceAlias = $alias; IPAddress = '198.18.0.1' }; "
                    "[pscustomobject]@{ InterfaceAlias = $alias; DestinationPrefix = '0.0.0.0/1' } } }; ")

        def route_eval(setup, tuns="@('Clash')"):
            return (record + setup + f"$r = Get-FpTunRoute {tuns}; "
                    "@{ routed = $r.Routed; error = $r.Error; asked = [string[]]$global:fpRouteAsked.ToArray() }")
        routes = {
            'rt-all': (route_eval(fake_route("'Clash'")), True, ''),
            'rt-two-tuns': (route_eval(fake_route("'Clash'"), "@('Tailscale', 'Clash')"), True, ''),
            # Tailscale / ZeroTier：只接管组网流量，外网走 WLAN
            'rt-none-routed': (route_eval(fake_route("'WLAN'"), "@('Tailscale')"), False, ''),
            # 只有一个地址走物理网卡也不算（分流 VPN）；1.1.1.1 这类 DNS 地址单独进隧道不算
            'rt-partial': (route_eval(fake_route("$(if ($RemoteIPAddress -eq '151.101.0.1') { 'WLAN' } else { 'Clash' })")), False, ''),
            'rt-last': (route_eval(fake_route("$(if ($RemoteIPAddress -eq '172.217.0.1') { 'WLAN' } else { 'Clash' })")), False, ''),
            'rt-dns-only': (route_eval(fake_route("$(if ($RemoteIPAddress -eq '1.1.1.1') { 'Clash' } else { 'WLAN' })")), False, ''),
            'rt-no-route': (route_eval(fake_route('$null')), False, ''),
            'rt-throw': (route_eval("function Find-NetRoute { [CmdletBinding()] param([string]$RemoteIPAddress) "
                                    "throw \"模拟：路由表读不了`n第二行\" }; "), False, '查询路由表出错：模拟：路由表读不了'),
            # NetTCPIP 模块不存在：调用时 CommandNotFoundException
            'rt-missing': (route_eval("Set-Alias -Name Find-NetRoute -Value Fp-Missing-Command; "), False, 'Find-NetRoute 不可用'),
            'rt-empty': (route_eval(fake_route("'Clash'"), '@()'), False, ''),
            'rt-null': (route_eval(fake_route("'Clash'"), '$null'), False, ''),
        }
        for cid, (code, _, _) in routes.items():
            evals[cid] = code
        for cid, code in evals.items():
            cases.append(case(cid, op='eval', name=None, code=code))

        results = probe(root, cases)

        def check_launched(cid, cfg, engine, urls, version):
            r = results[cid]
            assert r['ok'] and r['launches'] == 1, (cid, r)
            launch = r['launch']
            assert launch['FilePath'] == str(root / engine / 'chrome.exe'), (cid, launch['FilePath'])
            assert launch['WorkingDirectory'] == str(root / engine), (cid, launch)
            expected = launch_args(root, 'N', cfg, engine, urls, version)
            assert launch['Arguments'] == expected, (cid, launch['Arguments'], expected)
            assert r['prefs'] and r['config'] == json.dumps(cfg, ensure_ascii=False), (cid, r['config'])
            state = json.loads(r['state'])
            assert list(state) == ['lastLaunched', 'engine', 'engineVersion'] and state['engine'] == engine, (cid, state)
            assert state['engineVersion'] == version and abs(state['lastLaunched'] / 1000 - time.time()) < 600, (cid, state)
            assert r['value']['Engine'] == engine and r['value']['LocalProxy'] == (cfg.get('localProxy') or ''), (cid, r['value'])
            return launch['Arguments'], r['warnings']

        def check_refused(cid, code, needles):
            r = results[cid]
            assert not r['ok'] and r['code'] == code, (cid, r)
            for needle in needles:
                assert needle in r['message'], (cid, needle, r['message'])
            assert r['launches'] == 0 and not r['prefs'] and r['state'] is None, (cid, r)
            sent = next(c for c in cases if c['id'] == cid)
            assert r['config'] == sent.get('config'), (cid, 'a refused launch rewrote fingerprint.json')

        launched = {cid: check_launched(cid, *spec) for cid, spec in ok.items()}
        for cid, (code, needles) in bad.items():
            check_refused(cid, code, needles)
        for tz in ('America/NewYork', 'Mars/Base', 'GMT'):
            assert '正确写法' not in results[f'tz-bad {tz}']['message']
        for cid, message in exact.items():
            assert results[cid]['message'] == message, (cid, results[cid]['message'], message)
        print(f'PASS: {len(ok)} launches with exact arguments and {len(bad)} refusals (no Start-Process, no Preferences, '
              'no state.json, config unchanged) across timezone / lang / gpu / fullVersion / localProxy / requireProxy / engine')

        # 一般提醒：可能直连的原因与 requireProxy 相同（去掉 IPv6，它有单独一条），IPv6 和 socks= 提醒不变
        def net_warnings(cid):
            return [w for w in launched[cid][1] if w.startswith(('当前流量可能直连', 'IPv6 默认路由', '系统代理含 socks='))]

        def direct(*reasons):
            return '当前流量可能直连：' + '；'.join(reasons) + '。'
        v6_warning = ('IPv6 默认路由走网卡 WLAN（有公网 IPv6），没有经过 TUN：未开系统代理时，支持 IPv6 的网站（含 claude.ai）'
                      '可能绕过 TUN 直连并看到真实 IPv6。请在代理软件开启 IPv6 接管，或在该网卡关闭 IPv6。')
        expected_warnings = {
            'w-none': [direct(RISK['R7'])], 'lp-empty': [direct(RISK['R7'])], 'rp-false': [direct(RISK['R7'])],
            'w-pac': [direct(RISK['R2'].format(PAC_URL))], 'rp-false-pac': [direct(RISK['R2'].format(PAC_URL))],
            'w-tun-noroute': [direct(RISK['R5'].format('Tailscale'))], 'w-tun-v6': [v6_warning],
            'w-system': [], 'w-tun': [], 'w-system-pac': [direct(RISK['R1'].format(PAC_URL))],
            'w-http-only': [direct(RISK['R3'].format('http=127.0.0.1:7890'))],
            'w-socks': ['系统代理含 socks=（socks=127.0.0.1:7891）：Chromium 按 SOCKS4 使用，HTTPS 和 WebSocket 连接的域名会在本机解析，'
                        'DNS 可能不经代理。建议只用代理软件的 HTTP / 混合端口。'],
            'w-route-error': [direct(RISK['R5b'].format('Clash', '查询路由表出错：模拟'))],
        }
        for cid, want in expected_warnings.items():
            assert net_warnings(cid) == want, (cid, net_warnings(cid), want)
        print('PASS: requireProxy refuses system proxy + PAC, per-protocol proxies without https= / socks=, a bypass list of *, '
              'an unrouted or unverifiable TUN and incomplete summaries, with the exact contract reasons; the general warning '
              'gives the same reasons (without IPv6) for profiles without requireProxy')

        def warnings(cid):
            return launched[cid][1]
        # 已有环境：没有新字段、gpu=seed、gpu=null 的参数逐字节相同
        assert launched['gpu-seed'][0] == launched['gpu-null'][0] == launched['legacy'][0]
        assert launched['group-note'][0] == launched['group-note-odd'][0] == launched['legacy'][0]
        assert flag(launched['legacy'][0], 'disable-spoofing') == 'canvas,audio,clientrects'
        assert flag(launched['gpu-real'][0], 'disable-spoofing') == 'canvas,audio,clientrects,gpu'
        assert flag(launched['gpu-real-noise'][0], 'disable-spoofing') == 'gpu'
        assert flag(launched['gpu-real-chromium'][0], 'disable-spoofing') == 'canvas,gpu'
        assert flag(launched['gpu-real-canvas'][0], 'disable-spoofing') == 'gpu'
        assert flag(launched['gpu-real-font'][0], 'disable-spoofing') == 'gpu'
        assert flag(launched['fv-engine'][0], 'fingerprint-brand-version') == VERSION
        brand_at = launched['fv-engine'][0].index('--fingerprint-brand=Chrome')
        assert launched['fv-engine'][0][brand_at + 1] == f'--fingerprint-brand-version={VERSION}'
        for cid in ('fv-engine-edge', 'fv-engine-nobrand', 'fv-engine-opera', 'fv-seed', 'legacy'):
            assert flag(launched[cid][0], 'fingerprint-brand-version') is None, cid
        for brand in ('Opera', 'chrome', 'Vivaldi', 'Foo'):
            assert f'内核不识别品牌 {brand}，效果等同不指定（Opera / Vivaldi 也是）' in warnings(f'brand {brand}'), warnings(f'brand {brand}')
            assert f'--fingerprint-brand={brand}' in launched[f'brand {brand}'][0]
        for cid in ('legacy', 'fv-engine-edge', 'fv-engine-nobrand'):
            assert not any('内核不识别品牌' in w for w in warnings(cid)), (cid, warnings(cid))
        assert any(f'CPU 线程数 1024 超过本机的 {CPU} 个' in w for w in warnings('cpu-high')), warnings('cpu-high')
        assert flag(launched['cpu-high'][0], 'fingerprint-hardware-concurrency') == '1024'
        assert not any('超过本机' in w for w in warnings('cpu-host') + warnings('legacy'))
        for cid in ('lp-socks', 'lp-http-url', 'lp-shared', 'lp-shared-scheme', 'lp-require'):
            args = launched[cid][0]
            assert len([a for a in args if a.startswith('--proxy')]) == 1 and not any('bypass' in a for a in args), (cid, args)
            assert (args[:args.index('--')] if '--' in args else args)[-1].startswith('--proxy-server='), args
            assert not any('系统代理' in w or 'TUN' in w for w in warnings(cid)), (cid, warnings(cid))
        assert launched['lp-http-url'][0][-3:] == ['--', 'https://claude.ai/', 'https://example.invalid/?a=b']
        assert [w for w in warnings('lp-shared') if '共用出口' in w] == ['与正在运行的「Other」共用出口'], warnings('lp-shared')
        assert [w for w in warnings('lp-shared-scheme') if '共用出口' in w] == ['与正在运行的「Other2」共用出口'], warnings('lp-shared-scheme')
        assert not any('共用出口' in w for w in warnings('lp-socks'))
        assert '这个环境固定使用原版内核：Canvas 伪装已禁用。' in warnings('eng-chromium')
        assert flag(launched['eng-canvas'][0], 'text-contrast') is None and flag(launched['eng-canvas'][0], 'fingerprint-memory') is None
        assert flag(launched['eng-canvas'][0], 'disable-spoofing') is None
        changed = '上次用 chromium-privacy-150 打开，这次用 chromium-canvas-fixed-150：内核不同，指纹会变化'
        assert changed in warnings('st-2'), warnings('st-2')
        assert not any('上次用' in w for w in warnings('st-1') + warnings('st-3')), (warnings('st-1'), warnings('st-3'))
        for i in range(6):
            assert not any('上次用' in w for w in warnings(f'st-bad {i}')), warnings(f'st-bad {i}')
        print('PASS: gpu token per engine, brand-version only for Chrome right after --fingerprint-brand, brand / CPU warnings, '
              'proxy-server as the last switch without bypass list or system-proxy warnings, shared-exit warning, '
              'engine-change warning, unreadable state.json ignored')

        # 新环境默认值
        new_win = json.loads(results['new-win']['config'])
        assert results['new-win']['ok'] and new_win['gpu'] == 'real' and new_win['fullVersion'] == 'engine', new_win
        assert results['new-win']['launch']['Arguments'] == launch_args(root, 'New Win', new_win, 'chromium-privacy-150')
        new_mac = json.loads(results['new-mac']['config'])
        assert 'gpu' not in new_mac and 'hardwareConcurrency' not in new_mac and new_mac['fullVersion'] == 'engine', new_mac
        assert new_mac['platform'] == 'macos'
        assert results['new-mac']['launch']['Arguments'] == launch_args(root, 'New Mac', new_mac, 'chromium-privacy-150')
        new_linux = json.loads(results['new-linux']['config'])
        assert 'gpu' not in new_linux and 'hardwareConcurrency' in new_linux and new_linux['fullVersion'] == 'engine', new_linux
        for cid, needle in (('new-bad-tz', '时区「America/NewYork」内核不认识'), ('new-bad-lang', '语言「zz-ZZ」内核没有对应语言包')):
            r = results[cid]
            assert not r['ok'] and r['code'] == 'INVALID_CONFIG' and needle in r['message'], r
            assert not r['dir'] and r['launches'] == 0, ('a refused new environment left a directory', r)
        print('PASS: new environments store gpu (not for macOS / Linux) and fullVersion: engine; a refused new environment leaves no directory')

        # -Platform macos / linux：真实显卡改为按种子档案并保存，提醒一次；其他组合照旧
        notice = '显卡改为按种子档案：macOS / Linux 不能用真实显卡'
        for cid, (cfg, platform) in platform_cases.items():
            r = results[cid]
            assert r['ok'] and r['launches'] == 1, (cid, r)
            saved = json.loads(r['config'])
            switched = cfg.get('gpu') == 'real' and platform.lower() != 'windows'
            assert saved == {**cfg, 'platform': platform.lower(), **({'gpu': 'seed'} if switched else {})}, (cid, saved)
            assert r['warnings'].count(notice) == (1 if switched else 0), (cid, r['warnings'])
            assert r['launch']['Arguments'] == launch_args(root, 'N', saved, 'chromium-privacy-150'), (cid, r['launch'])
        # fingerprint.json 语法错误：INVALID_CONFIG，消息只带位置（取得到时），不带原文；不启动、不改文件
        for cid, text in (('json-leak', leak), ('json-bare', bare)):
            for key in (cid, f'{cid}-plan'):
                r = results[key]
                assert not r['ok'] and r['code'] == 'INVALID_CONFIG' and r['launches'] == 0 and not r['prefs'], (key, r)
                assert r['config'] == text and not any(s in r['message'] for s in ('S3CRET', 'alice', '203.0.113.7', 'http')), (key, r)
        assert re.fullmatch(r'环境「N」的 fingerprint\.json 不是有效的 JSON（第 \d+ 个字符附近），请手动修复',
                            results['json-leak']['message']), results['json-leak']['message']
        assert results['json-bare']['message'] == '环境「N」的 fingerprint.json 不是有效的 JSON，请手动修复', results['json-bare']
        print('PASS: -Platform macos / linux switches a real GPU to the seed profile, saves it with the platform and says so; '
              'a fingerprint.json with a syntax error is refused with its position only, never its content')

        # Expected（契约第 4 节）
        for cid, (cfg, engine) in plans.items():
            r = results[cid]
            assert r['ok'] and r['launches'] == 0 and not r['prefs'] and r['state'] is None, (cid, r)
            plan = r['value']
            assert list(plan['Expected']) == EXPECTED_KEYS, (cid, list(plan['Expected']))
            assert plan['Expected'] == expected_for(cfg, engine), (cid, plan['Expected'], expected_for(cfg, engine))
            assert plan['Args'] == launch_args(root, 'N', cfg, engine) and plan['Engine'] == engine and not plan['IsNew'], cid
            assert plan['Dir'] == str(root / 'profiles/N') and plan['Data'] == str(n_data), cid
        assert results['exp-native']['value']['Expected']['webgl']['renderer'] == GPU['windows'][13012 % 13]['renderer']
        assert results['exp-mac']['value']['Expected']['webgl']['renderer'] == GPU['macos'][13001 % 6]['renderer']
        assert results['exp-linux']['value']['Expected']['webgl'] is None
        assert results['exp-real']['value']['Expected']['fullVersion'] == VERSION
        assert results['exp-chromium']['value']['Expected']['text'] is None
        assert results['exp-chromium']['value']['Expected']['hardwareConcurrency'] is None
        new_plan = results['exp-new']
        assert new_plan['ok'] and new_plan['value']['IsNew'] and new_plan['value']['Save'] and not new_plan['dir'], new_plan
        assert new_plan['value']['Expected']['gpu'] == 'real' and new_plan['value']['Expected']['fullVersion'] == VERSION
        print('PASS: Get-FpLaunchPlan returns Expected exactly as in the contract (engine, brand, fullVersion, lang, '
              'acceptLanguage, hardware, text, gpu / webgl profile, localProxy) without writing files or connecting')

        # 对外函数
        def value(cid):
            assert results[cid]['ok'], results[cid]
            return results[cid]['value']
        assert value('ev-zones')['v'] == (SOURCE / 'data/timezones.txt').read_text('utf-8').split('\n')[:-1]
        locales = value('ev-locales')
        assert locales['v'] == sorted(LOCALES + ['sw-KE', 'sr-Latn']) and locales['none'] == [] and locales['empty'] == [], locales
        assert 'ja' not in locales['chromium'] and 'en-US' in locales['chromium']
        tz = value('ev-tz')
        assert tz['ok'] == '' and tz['utc'] == '', tz
        assert tz['case'] == '时区「america/new_york」内核不认识，会悄悄回落到本机时区（正确写法：America/New_York）', tz
        assert tz['bad'] == '时区「Mars/Base」内核不认识，会悄悄回落到本机时区', tz
        assert all(tz[k] for k in ('num', 'nul', 'inj', 'arr')), tz
        lang = value('ev-lang')
        assert lang['ok'] == '' and lang['bad'] == '语言「zz-ZZ」内核没有对应语言包，Intl 会回落到本机区域', lang
        assert lang['chromium'] and lang['nodir'] and lang['arr'], lang
        gpu = value('ev-gpu')
        for seed, platform, vendor, renderer in gpu['v']:
            table = {'windows': 'windows', '': 'windows', 'macos': 'macos', 'MacOS': 'macos'}.get(platform)
            want = GPU[table][seed % len(GPU[table])] if table else None
            assert (vendor, renderer) == ((want['vendor'], want['renderer']) if want else (None, None)), (seed, platform)
        assert gpu['big'] == GPU['windows'][9223372036854775807 % 13]['renderer'] and gpu['badseed'] and gpu['zero'], gpu
        assert value('ev-port')['open'] is True and value('ev-port')['closed'] is False, value('ev-port')
        assert value('ev-port')['ms'] < 5000, value('ev-port')
        assert value('ev-proxyport') == {'v': [1, 65535, 0, 0, 0, 0], 'num': 0, 'nul': 0}, value('ev-proxyport')
        engine = value('ev-engine')
        assert engine['version'] == VERSION and engine['missing'] is None and engine['empty'] is None, engine
        assert engine['check'] == 'unverified' and engine['checkObj'] == 'unverified', engine
        assert engine['auto'] == 'chromium-privacy-150' and engine['pinned'] == 'chromium', engine
        assert engine['resolved'] == {'Id': 'chromium-canvas-fixed-150', 'Dir': str(root / 'chromium-canvas-fixed-150'),
                                      'Chrome': str(root / 'chromium-canvas-fixed-150/chrome.exe'),
                                      'Label': '150 修复内核（Canvas）', 'NaturalMode': False, 'CanvasRepaired': True,
                                      'BaseSpoofing': ''}, engine['resolved']
        assert engine['ids'] == list(ENGINES), engine
        assert engine['chrome'] == str(privacy_dir / 'chrome.exe') and engine['natural'] is True and engine['repaired'] is True
        assert engine['spoofing'] == '' and engine['label'].startswith('150 隐私内核'), engine
        assert results['ev-engine-bad-id']['code'] == 'INVALID_CONFIG'
        real_net = value('ev-net')
        assert real_net['keys'] == NET_KEYS, real_net
        assert isinstance(real_net['route'], bool) and (real_net['tuns'] or not real_net['route']), real_net
        assert isinstance(real_net['routeError'], str) and (real_net['route'], real_net['routeError']) == \
            (real_net['again'], real_net['againError']), real_net
        assert isinstance(real_net['https'], bool) and real_net['https'] == real_net['httpsWant'], real_net
        assert isinstance(real_net['bypass'], bool) and (real_net['system'] or not real_net['bypass']), real_net
        assert real_net['auto'] is None or isinstance(real_net['auto'], bool), real_net
        assert real_net['block'] == (blocked(*real_net['risk']) if real_net['risk'] else ''), real_net
        wiring = value('ev-net-wiring')
        assert (wiring['aRoute'], wiring['aError'], wiring['bRoute']) == (False, '', False), wiring
        assert wiring['bError'] == ('查询路由表出错：模拟' if wiring['tuns'] else ''), wiring
        assert results['ev-resolve-invalid']['code'] == 'INVALID_CONFIG' and 'engine 无效' in results['ev-resolve-invalid']['message']
        # Get-FpTunRoute：4 个地址的出口网卡全是 TUN 才算接管；查不了时写明原因
        for cid, (_, routed, error) in routes.items():
            got = value(cid)
            assert got['routed'] is routed and got['error'] == error, (cid, got)
        for cid in ('rt-all', 'rt-two-tuns', 'rt-last'):
            assert value(cid)['asked'] == ROUTE_PROBES, (cid, value(cid))
        assert value('rt-dns-only')['asked'] == ROUTE_PROBES[:1] and value('rt-empty')['asked'] == value('rt-null')['asked'] == []
        flags = value('ev-proxy-flags')
        assert flags['https'] == [want for _, want in HTTPS_CASES], flags
        assert flags['bypass'] == [want for _, want in BYPASS_CASES], flags
        assert (flags['autoOn'], flags['autoOff'], flags['autoShort'], flags['autoNull'], flags['autoText']) == (True, False, None, None, None)
        # 测试里合成网络摘要用的 Python 复刻与 Test-FpProxyHttps 一致
        assert [covers_https(v) for v, _ in HTTPS_CASES] == flags['https']
        assert value('ev-risk-shapes') == {'nul': [RISK['R8']], 'hash': [RISK['R8']], 'blockNull': blocked(RISK['R8'])}, value('ev-risk-shapes')
        print('PASS: Get-FpTimezones / Test-FpTimezone / Get-FpLocales / Test-FpLang / Get-FpGpuProfile / Test-FpLocalPort / '
              'Get-FpEngineVersion / Get-FpEngineCheck / Resolve-FpEngine return the documented values; script-level $Chrome etc. kept')
        print('PASS: Get-FpTunRoute needs all four probe addresses on the TUN (not 1.1.1.1), reports a failing or missing '
              'Find-NetRoute; Test-FpProxyHttps / Test-FpProxyBypassAll / Get-FpAutoDetect; the real summary has every field')

        # 显卡档案只给自检页算 WebGL 预期值：缺了或读不了时，没有 gpu 字段的旧环境照常启动（参数逐字节不变），
        # Expected.webgl 为 null，只多一条提醒；Linux、真实显卡用不到它，不提醒
        gpu_file = root / 'data/gpu_profiles_150.json'
        gpu_good = gpu_file.read_bytes()
        gpu_warning = '显卡档案 data\\gpu_profiles_150.json 缺失或读不了'
        for label, content in (('broken', b'{ "windows": [ broken'), ('shape', b'{"windows": 5, "macos": [{"vendor": 1}]}'), ('missing', None)):
            if content is None:
                gpu_file.unlink()
            else:
                gpu_file.write_bytes(content)
            cfg_mac = cfg_of(platform='macos')
            cfg_mac.pop('hardwareConcurrency')
            specs = {'legacy': cfg_of(), 'mac': cfg_mac, 'linux': cfg_of(platform='linux'), 'real': cfg_of(gpu='real')}
            cases = [case(f'g-{k}', config=v) for k, v in specs.items()]
            cases += [case(f'gp-{k}', op='plan', config=v) for k, v in specs.items()]
            results = probe(root, cases)
            for k, cfg in specs.items():
                r = results[f'g-{k}']
                assert r['ok'] and r['launches'] == 1, (label, k, r)
                assert r['launch']['Arguments'] == launch_args(root, 'N', cfg, 'chromium-privacy-150'), (label, k, r['launch'])
                warned = any(gpu_warning in w for w in r['warnings'])
                assert warned == (k in ('legacy', 'mac')), (label, k, r['warnings'])
                plan = results[f'gp-{k}']
                assert plan['ok'] and plan['value']['Expected']['webgl'] is None, (label, k, plan)
                assert {**plan['value']['Expected'], 'webgl': None} == {**expected_for(cfg, 'chromium-privacy-150'), 'webgl': None}, (label, k)
            (root / 'profiles/N/fingerprint.json').write_text(json.dumps(cfg_of()), encoding='utf-8')
            code, output, launch = cli(root, 'N', extra_env={'TEST_NET': json.dumps(net(system=True))})
            assert code == 0 and launch and gpu_warning in output, (label, output)
            assert launch['Arguments'] == launch_args(root, 'N', cfg_of(), 'chromium-privacy-150'), launch
        gpu_file.write_bytes(gpu_good)
        print('PASS: a missing or unreadable data\\gpu_profiles_150.json only costs the check page its WebGL profile '
              '(same switches, a warning for seed profiles, none for Linux / real GPU); the command line still launches')

        # 命令行：新环境默认值、-Brand、本机代理、requireProxy、可替换的 Test-FpLocalPort / Get-NetworkProxySummary
        code, output, launch = cli(root, 'CLI New')
        assert code == 0 and launch, output
        cli_new = json.loads((root / 'profiles/CLI New/fingerprint.json').read_text('utf-8'))
        assert cli_new['gpu'] == 'real' and cli_new['fullVersion'] == 'engine', cli_new
        assert launch['Arguments'] == launch_args(root, 'CLI New', cli_new, 'chromium-privacy-150')
        assert '新建并启动 环境「CLI New」' in output and '网络跟随系统代理 / TUN' in output, output
        code, output, launch = cli(root, 'CLI Mac', {'Platform': 'macos'})
        cli_mac = json.loads((root / 'profiles/CLI Mac/fingerprint.json').read_text('utf-8'))
        assert code == 0 and 'gpu' not in cli_mac and cli_mac['fullVersion'] == 'engine', (output, cli_mac)
        # 已有的真实显卡环境改成 macOS：不再报 INVALID_CONFIG，显卡改为按种子档案一起保存，并提醒
        code, output, launch = cli(root, 'CLI New', {'Platform': 'macos'}, extra_env={'TEST_NET': json.dumps(net(system=True))})
        cli_new_mac = json.loads((root / 'profiles/CLI New/fingerprint.json').read_text('utf-8'))
        assert code == 0 and launch and cli_new_mac == {**cli_new, 'platform': 'macos', 'gpu': 'seed'}, (output, cli_new_mac)
        assert '显卡改为按种子档案：macOS / Linux 不能用真实显卡' in output, output
        assert launch['Arguments'] == launch_args(root, 'CLI New', cli_new_mac, 'chromium-privacy-150')
        # 语法错误的 fingerprint.json：命令行报错只带位置，不带原文
        (root / 'profiles/N/fingerprint.json').write_text(leak, encoding='utf-8')
        code, output, launch = cli(root, 'N')
        assert code != 0 and launch is None and '环境「N」的 fingerprint.json 不是有效的 JSON（第 ' in output, output
        assert 'S3CRET' not in output and 'alice' not in output, output
        (root / 'profiles/N/fingerprint.json').write_text(json.dumps(cfg_of(localProxy=socks)), encoding='utf-8')
        code, output, launch = cli(root, 'N')
        assert code == 0 and launch and f'网络走本机代理 {socks}（失效即断网）' in output, output
        down = cfg_of(localProxy=f'http://127.0.0.1:{closed}')
        (root / 'profiles/N/fingerprint.json').write_text(json.dumps(down), encoding='utf-8')
        code, output, launch = cli(root, 'N')
        assert code != 0 and launch is None and f'本机代理端口 {closed} 没有在监听' in output, output
        code, output, launch = cli(root, 'N', extra_env={'TEST_PORT_OPEN': '1'})
        assert code == 0 and launch and f'--proxy-server=http://127.0.0.1:{closed}' in launch['Arguments'], output
        (root / 'profiles/N/fingerprint.json').write_text(json.dumps(cfg_of(requireProxy=True)), encoding='utf-8')
        code, output, launch = cli(root, 'N', extra_env={'TEST_NET': json.dumps(net())})
        assert code != 0 and launch is None and blocked(RISK['R7']) in output, output
        code, output, launch = cli(root, 'N', extra_env={'TEST_NET': json.dumps(net(tuns=['wintun']))})
        assert code == 0 and launch, output
        code, output, launch = cli(root, 'N', extra_env={'TEST_NET': json.dumps(net(pac=True))})
        assert code != 0 and launch is None and blocked(RISK['R2'].format(PAC_URL)) in output, output
        code, output, launch = cli(root, 'N', extra_env={'TEST_NET': json.dumps(net(tuns=['Tailscale'], tun_route=False))})
        assert code != 0 and launch is None and blocked(RISK['R5'].format('Tailscale')) in output, output
        code, output, launch = cli(root, 'N', extra_env={'TEST_NET': json.dumps(net(system=True, pac=True))})
        assert code != 0 and launch is None and blocked(RISK['R1'].format(PAC_URL)) in output, output
        timezones = root / 'data/timezones.txt'
        timezones.rename(root / 'data/timezones.moved')
        code, output, launch = cli(root, 'N')
        assert code != 0 and launch is None and r'缺少数据文件 data\timezones.txt' in output, output
        (root / 'data/timezones.moved').rename(timezones)
        print('PASS: command line writes the new defaults, reports the local proxy route, refuses PROXY_DOWN / NO_PROXY, '
              'honours wrapper-defined Test-FpLocalPort / Get-NetworkProxySummary, and refuses to start without data files')

        # 内核变体：没有版本、两个 .manifest（退回 ProductVersion）、构建清单、固定的内核不存在
        canvas_dir, font_dir = root / 'chromium-canvas-fixed-150', root / 'chromium-canvas-font-fixed-150'
        (canvas_dir / f'{VERSION}.manifest').unlink()
        (font_dir / '150.0.7871.187.manifest').write_bytes(b'<assembly/>')
        shutil.copy2(Path(os.environ['SystemRoot']) / 'System32/hostname.exe', font_dir / 'chrome.exe')
        shutil.rmtree(root / 'chromium')
        shutil.rmtree(privacy_dir)
        source = make_engine(root / 'build-source', 'chromium-privacy-150', LOCALES + ['sw-KE'])
        built = repair_canvas.write_engine(source, privacy_dir, (source / 'chrome.dll').read_bytes() + b'patched', [],
                                           'privacy', VERSION)
        cases, ok, bad = [], {}, {}
        refuse('b-noversion', cfg_of(engine='chromium-canvas-fixed-150', fullVersion='engine'), 'INVALID_CONFIG',
               '读不到内核 chromium-canvas-fixed-150 的版本')
        good('b-noversion-seed', cfg_of(engine='chromium-canvas-fixed-150', fullVersion='seed'), 'chromium-canvas-fixed-150',
             version=None)
        good('b-noversion-edge', cfg_of(engine='chromium-canvas-fixed-150', fullVersion='engine', brand='Edge'),
             'chromium-canvas-fixed-150', version=None)
        refuse('b-missing', cfg_of(engine='chromium'), 'ENGINE_MISSING', '固定使用的内核 chromium 不存在', '不会改用其他内核')
        good('b-built', cfg_of(fullVersion='engine', gpu='real'))
        cases.append(case('b-version', op='eval', name=None, code=(
            "$d = Join-Path $Root 'chromium-canvas-font-fixed-150'; @{ got = Get-FpEngineVersion $d; "
            "want = [string](Get-Item -LiteralPath (Join-Path $d 'chrome.exe')).VersionInfo.ProductVersion; "
            "none = Get-FpEngineVersion (Join-Path $Root 'chromium-canvas-fixed-150'); "
            "checks = @(foreach ($id in $FpEngineIds) { Get-FpEngineCheck $id }) }")))
        results = probe(root, cases)
        versions = results['b-version']['value']
        assert re.fullmatch(r'\d+(\.\d+){3}', versions['want']) and versions['got'] == versions['want'], versions
        assert versions['none'] is None and versions['checks'] == ['ok', 'unverified', 'unverified', 'unverified'], versions
        cases.append(case('b-prodver', config=cfg_of(engine='chromium-canvas-font-fixed-150', fullVersion='engine')))
        ok['b-prodver'] = (cfg_of(engine='chromium-canvas-font-fixed-150', fullVersion='engine'),
                           'chromium-canvas-font-fixed-150', [], versions['want'])
        results = probe(root, cases)
        for cid, spec in ok.items():
            check_launched(cid, *spec)
        for cid, (code, needles) in bad.items():
            check_refused(cid, code, needles)
        assert built['chromeDllSize'] == (privacy_dir / 'chrome.dll').stat().st_size
        # 构建清单对不上：拒绝启动（不回退）；读不了的清单也算对不上
        manifest_file = privacy_dir / 'fp-engine.json'
        good_manifest = manifest_file.read_text('utf-8')
        size = (privacy_dir / 'chrome.dll').stat().st_size
        # 配方也要与目录对应（约定 E）：同一版本各配方的 chrome.dll 大小相同，只比大小分不出隐私内核目录里放的是 Canvas 内核
        variants = {'id': json.dumps({**built, 'id': 'chromium-canvas-fixed-150'}),
                    'size': json.dumps({**built, 'chromeDllSize': size + 1}),
                    'size-text': json.dumps({**built, 'chromeDllSize': str(size)}),
                    'garbage': '{not json', 'empty': '', 'list': '[]',
                    'recipe': json.dumps({**built, 'recipe': 'canvas'}), 'recipe-case': json.dumps({**built, 'recipe': 'Privacy'}),
                    'recipe-custom': json.dumps({**built, 'recipe': 'custom:canvas+cjk-font-filter+system-font-names'}),
                    'recipe-missing': json.dumps({k: v for k, v in built.items() if k != 'recipe'}),
                    'recipe-number': json.dumps({**built, 'recipe': 1})}
        for label, text in variants.items():
            manifest_file.write_text(text, encoding='utf-8')
            cases, ok, bad = [], {}, {}
            refuse(f'm-{label}', cfg_of(), 'ENGINE_MISMATCH', '内核 chromium-privacy-150 的构建清单 fp-engine.json 与目录不符')
            cases.append(case('m-check', op='eval', name=None, code="Get-FpEngineCheck 'chromium-privacy-150'"))
            results = probe(root, cases)
            check_refused(f'm-{label}', 'ENGINE_MISMATCH', bad[f'm-{label}'][1])
            assert results['m-check']['value'] == 'mismatch', (label, results['m-check'])
        manifest_file.write_text(good_manifest, encoding='utf-8')
        (privacy_dir / 'chrome.dll').unlink()
        results = probe(root, [case('m-nodll', op='eval', name=None, code="Get-FpEngineCheck 'chromium-privacy-150'")])
        assert results['m-nodll']['value'] == 'mismatch', results['m-nodll']
        # 另外两个补丁内核目录：配方对应就是 ok，Canvas + 字体目录里放了隐私配方的清单就是 mismatch
        for directory, engine_id, recipe in ((canvas_dir, 'chromium-canvas-fixed-150', 'canvas'),
                                             (font_dir, 'chromium-canvas-font-fixed-150', 'privacy')):
            (directory / 'fp-engine.json').write_text(json.dumps({**built, 'id': engine_id, 'recipe': recipe,
                                                                  'chromeDllSize': (directory / 'chrome.dll').stat().st_size}),
                                                      encoding='utf-8')
        results = probe(root, [case('m-others', op='eval', name=None, code=(
            "@{ canvas = Get-FpEngineCheck 'chromium-canvas-fixed-150'; font = Get-FpEngineCheck 'chromium-canvas-font-fixed-150' }"))])
        assert results['m-others']['value'] == {'canvas': 'ok', 'font': 'mismatch'}, results['m-others']
        for directory in (canvas_dir, font_dir):
            (directory / 'fp-engine.json').unlink()
        listener.close()
        print('PASS: engine version from the unique <version>.manifest or chrome.exe ProductVersion, refusal without a version, '
              'ENGINE_MISSING without fallback, builder manifest accepted, ENGINE_MISMATCH for wrong id / recipe / size / '
              'unreadable manifest')


# ---------- 自己的代理（remoteProxy） ----------
RELAY_OK = dict(ok='1', port='54321', via='', warn='', detail='')
SECRET = 'dpapi:' + 'QUJD' * 20
REMOTE = dict(remoteProxy='http://gate.example.com:8000', remoteProxyUser='user-cc-us', remoteProxyPassword=SECRET)


def own_proxy_check():
    """remoteProxy：先启动转发程序，它登录成功才打开浏览器，--proxy-server 是它的端口；不成功、配置不对都不打开。"""
    with tempfile.TemporaryDirectory(prefix='fp-own-proxy-test-') as directory:
        root = Path(directory).resolve()
        make_engine(root, 'chromium-privacy-150')
        shutil.copy2(SOURCE / 'fp.ps1', root / 'fp.ps1')
        shutil.copytree(SOURCE / 'data', root / 'data')
        install_wrapper(root)
        (root / 'profiles').mkdir()
        engine_dir = root / 'chromium-privacy-150'
        plain = {k: v for k, v in REMOTE.items() if k == 'remoteProxy'}

        def running(name):
            return f'"{engine_dir / "chrome.exe"}" --fingerprint=1 --user-data-dir="{root / "profiles" / name / "data"}" --proxy-server=socks5://127.0.0.1:50001'
        cases, ok, bad = [], {}, {}

        def good(cid, cfg, *, relay=RELAY_OK, urls=(), **kw):
            cases.append(case(cid, config=cfg, params={'Url': list(urls)} if urls else None, relay=relay, **kw))
            ok[cid] = (cfg, list(urls))

        def refuse(cid, cfg, code, *needles, relay=RELAY_OK, started=False, **kw):
            cases.append(case(cid, config=cfg, relay=relay, **kw))
            bad[cid] = (code, needles, started)
        # 其他环境：A 用同一个代理同一个账号，B 同一个地址、账号不同（网站看到的出口不同），C 没有代理
        for name, seed, extra in (('Own A', 501, REMOTE), ('Own B', 502, REMOTE | {'remoteProxyUser': 'user-cc-jp'}), ('Own C', 503, {}),
                                  ('Own D', 504, REMOTE | {'remoteProxy': 'HTTP://GATE.example.com:8000'})):
            cases.append(case(f'make {name}', op='eval', name=name, code='1',
                              config=dict(seed=seed, platform='windows', brand='Chrome', timezone='UTC', lang='en-US', **extra)))
        no_net, sys_net = net(), net(system=True)
        good('own', cfg_of(**REMOTE), net=no_net)
        good('own-url', cfg_of(**REMOTE), net=no_net, urls=['https://example.invalid/?a=b'])
        good('own-open', cfg_of(**plain), net=no_net)
        good('own-empty-login', cfg_of(**plain, remoteProxyUser='', remoteProxyPassword=''), net=no_net)
        good('own-null-login', cfg_of(**plain, remoteProxyUser=None, remoteProxyPassword=None), net=no_net)
        good('own-user-only', cfg_of(**plain, remoteProxyUser='token-123'), net=no_net)
        good('own-local-empty', cfg_of(**REMOTE, localProxy='', requireProxy=True), net=no_net)
        for i, url in enumerate(('socks5://1.2.3.4:1080', 'https://proxy.example:443', 'socks5://[2001:db8::1]:1080', 'http://a_b.example-1.com:1',
                                 'http://localhost:65535', 'http://127.0.0.1:9')):
            good(f'own-form {i}', cfg_of(remoteProxy=url), net=no_net)
        good('own-front', cfg_of(**REMOTE), net=sys_net)
        good('own-shared', cfg_of(**REMOTE), net=no_net, procs=[running(n) for n in ('Own A', 'Own B', 'Own C')])
        good('own-warn', cfg_of(**REMOTE), net=no_net, relay=RELAY_OK | {'warn': 'TARGET', 'detail': 'HTTP 503'})
        # 清掉以后与没有这几个字段时一样
        good('own-off', cfg_of(remoteProxy='', remoteProxyUser='left', remoteProxyPassword=SECRET))
        secret_url = 'http://alice:S3CRET@gate.example.com:8000'
        for i, value in enumerate((secret_url, 'http://gate.example.com', 'http://gate.example.com:0', 'http://gate.example.com:65536', 'http://gate.example.com:08000',
                                   'gate.example.com:8000', 'socks4://1.2.3.4:1080', 'socks5h://1.2.3.4:1080', 'HTTP://gate.example.com:8000', 'http://gate.example.com:8000/',
                                   ' http://gate.example.com:8000', 'http://gate.example.com:8000 --x', 'http://-a.com:80', 'http://a..b:80', 'http://1.2.3:80',
                                   'http://1.2.3.256:80', 'http://[::1]:x', 'http://[1.2.3.4]:80', 'http://[::g]:80', 'http://网站.com:80', 'http://' + 'x' * 64 + '.com:80',
                                   8000, True, ['http://1.2.3.4:80'], {'server': 'x'})):
            refuse(f'own-bad {i}', cfg_of(remoteProxy=value), 'INVALID_CONFIG', 'remoteProxy 无效')
        for i, value in enumerate(('a:b', 'a\nb', 'x' * 256, '甲' * 86, 5, ['a'])):
            refuse(f'own-user-bad {i}', cfg_of(**{**REMOTE, 'remoteProxyUser': value}), 'INVALID_CONFIG', 'remoteProxyUser 无效')
        for i, value in enumerate(('hunter2', 'dpapi:', 'dpapi:not base64!', SECRET + ' ', 5, 'dpapi:' + 'A' * 5000)):
            refuse(f'own-secret-bad {i}', cfg_of(**{**REMOTE, 'remoteProxyPassword': value}), 'INVALID_CONFIG', 'remoteProxyPassword 无效')
        refuse('own-secret-only', cfg_of(**plain, remoteProxyPassword=SECRET), 'INVALID_CONFIG', '有代理密码但没有账号')
        refuse('own-both', cfg_of(**REMOTE, localProxy='http://127.0.0.1:7890'), 'INVALID_CONFIG', '同时有 remoteProxy 和 localProxy')
        # 转发程序没登录上：说明原因，不打开
        tail = '。没有打开：失效即断网，不会改走系统代理'
        at = 'gate.example.com:8000'
        messages = {
            ('DNS', ''): '找不到代理服务器 gate.example.com：域名解析不到，请检查地址',
            ('CONNECT', 'ConnectionRefused'): f'连不上代理 {at}：对方拒绝了连接，或网络不通，请检查地址和端口',
            ('TIMEOUT', ''): f'连不上代理 {at}：一直没有回应，请检查地址和端口，以及现在的网络能不能连到它',
            ('SILENT', ''): f'代理 {at} 连上了，但一直没有回应：类型可能选错了，或代理服务有问题',
            ('CLOSED', ''): f'代理 {at} 连上后马上断开了：端口或类型可能不对，或它只放行白名单里的 IP',
            ('PROTOCOL', ''): f'{at} 的回应不像 HTTP 代理：请检查端口、代理类型和账号的写法',
            ('PROTOCOL', 'HTTP 400'): f'{at} 的回应不像 HTTP 代理（HTTP 400）：请检查端口、代理类型和账号的写法',
            ('TYPE', 'socks5'): f'{at} 是 SOCKS5 代理，不是 HTTP：请把类型改成 SOCKS5',
            ('TLS', ''): f'HTTPS 代理 {at} 的证书不受信任，没有登录',
            ('AUTH', 'HTTP 407'): f'代理 {at} 拒绝了账号或密码（HTTP 407）',
            ('AUTH', ''): f'代理 {at} 拒绝了账号或密码',
            ('AUTH_REQUIRED', 'HTTP 407'): f'代理 {at} 要账号密码，还没有填（HTTP 407）',
            ('NO_LOGIN', ''): f'代理 {at} 不收账号密码，多半是按 IP 白名单放行：去掉账号密码再试',
            ('PAYMENT', 'HTTP 402'): f'代理 {at} 说要付费（HTTP 402）：流量或套餐可能已经用完',
            ('INTERNAL', '没有回应'): '代理转发程序出错（INTERNAL 没有回应）',
        }
        for (code, detail), text in messages.items():
            refuse(f'own-down {code} {detail}', cfg_of(**REMOTE), 'PROXY_DOWN', text + tail, relay={'error': code, 'detail': detail}, started=True, net=no_net)
        # 每种代号在 Relay.cs 里都有，反过来也都有说明（MITM 只在检测时出现）
        source = (SOURCE / 'packaging/launcher/Relay.cs').read_text('utf-8')
        known = set(re.findall(r'"([A-Z]{2,}(?:_[A-Z]+)*)"', source))
        described = set(re.findall(r"^        '([A-Z_]+)' \{ return", (SOURCE / 'fp.ps1').read_text('utf-8-sig'), re.M))
        internal = {'LIMIT', 'VIA', 'INTERNAL', 'DIAL', 'TALK', 'FP_RELAY_TEST_CERT'}  # 只在 Relay.cs 内部用，或没有专门的说明
        assert known - internal <= described and described <= known, (known - internal - described, described - known)
        refuse('own-no-port', cfg_of(**REMOTE), '', '没有给出端口', relay={'ok': '1', 'port': '0'}, started=True, net=no_net)
        refuse('own-running', cfg_of(**REMOTE), 'RUNNING', '请先关闭环境', net=no_net, procs=[running('N')])
        # 去连代理时先经过的系统代理：只用手动设置的 HTTP 代理；代理在本机或局域网、没有系统代理、只有 socks= 或 PAC 时不用
        fronts = [('gate.example.com:8000', dict(system=True), 'http://127.0.0.1:7890'), ('gate.example.com:8000', dict(), ''),
                  ('gate.example.com:8000', dict(system=True, server='http://10.0.0.5:3128/'), 'http://10.0.0.5:3128'),
                  ('gate.example.com:8000', dict(system=True, server='http=127.0.0.1:1;https=127.0.0.1:2;socks=127.0.0.1:3'), 'http://127.0.0.1:2'),
                  ('gate.example.com:8000', dict(system=True, server=' http=127.0.0.1:1 ; ftp=x '), 'http://127.0.0.1:1'),
                  ('gate.example.com:8000', dict(system=True, server='socks=127.0.0.1:3'), ''), ('gate.example.com:8000', dict(pac=True), ''),
                  ('gate.example.com:8000', dict(system=True, server='127.0.0.1'), ''), ('gate.example.com:7890', dict(system=True, server='gate.example.com:7890'), ''),
                  ('127.0.0.1:8000', dict(system=True), ''), ('192.168.1.9:8000', dict(system=True), ''), ('172.20.0.1:80', dict(system=True), ''),
                  ('172.32.0.1:80', dict(system=True), 'http://127.0.0.1:7890'), ('10.1.1.1:80', dict(system=True), ''), ('nas:80', dict(system=True), ''),
                  ('[fd00::1]:80', dict(system=True), ''), ('[2001:db8::1]:80', dict(system=True), 'http://127.0.0.1:7890')]
        for i, (server, network, _) in enumerate(fronts):
            cases.append(case(f'front {i}', op='eval', name=None, net=net(**network), code=f"@{{ v = Get-FpFrontProxy $case.net (Get-FpRemoteProxy 'http://{server}') }}"))
        cases.append(case('front null', op='eval', name=None, code="@{ v = Get-FpFrontProxy $null (Get-FpRemoteProxy 'http://gate.example.com:1') }"))
        # 图形界面先启动好转发程序再打开：配置中途改过就不用它
        cases.append(case('early', op='eval', config=cfg_of(**REMOTE), relay=RELAY_OK, code=
                          '$r = Start-FpProfileRelay (Get-FpLaunchPlan -Name N) $null; while ($null -eq $r.Reply) { $r.Reply = Receive-FpRelay $r }; '
                          "(Start-FingerprintProfile -Name N -Relay $r -WarningAction SilentlyContinue).RemoteProxy"))
        cases.append(case('early-changed', op='eval', config=cfg_of(**REMOTE), relay=RELAY_OK, code=
                          '$r = Start-FpProfileRelay (Get-FpLaunchPlan -Name N) $null; $r.Reply = @{ ok = 1; port = 1 }; '
                          "$f = Join-Path $ProfilesDir 'N\\fingerprint.json'; [IO.File]::WriteAllText($f, [IO.File]::ReadAllText($f).Replace('user-cc-us', 'user-cc-de')); "
                          "Start-FingerprintProfile -Name N -Relay $r"))
        cases.append(case('early-removed', op='eval', config=cfg_of(**REMOTE), relay=RELAY_OK, code=
                          '$r = Start-FpProfileRelay (Get-FpLaunchPlan -Name N) $null; $r.Reply = @{ ok = 1; port = 1 }; '
                          "$f = Join-Path $ProfilesDir 'N\\fingerprint.json'; [IO.File]::WriteAllText($f, [IO.File]::ReadAllText($f).Replace('remoteProxy\"', 'gone\"')); "
                          "Start-FingerprintProfile -Name N -Relay $r"))
        # It waits a minute for the browser and then leaves (the interface was busy with something else)
        cases.append(case('early-gone', op='eval', config=cfg_of(**REMOTE), relay=RELAY_OK, code=
                          '$r = Start-FpProfileRelay (Get-FpLaunchPlan -Name N) $null; $r.Reply = @{ ok = 1; port = 1 }; '
                          '$r | Add-Member -NotePropertyMembers @{ Process = [pscustomobject]@{ HasExited = $true } }; Start-FingerprintProfile -Name N -Relay $r'))
        results = probe(root, cases)

        for cid, (cfg, urls) in ok.items():
            r = results[cid]
            assert r['ok'] and r['launches'] == 1 and r['prefs'], (cid, r)
            assert r['launch']['Arguments'] == launch_args(root, 'N', cfg, 'chromium-privacy-150', urls), (cid, r['launch'])
            assert r['config'] == json.dumps(cfg, ensure_ascii=False), (cid, r['config'])
            text = json.dumps(r['launch'])
            assert 'user-cc-us' not in text and 'dpapi' not in text and 'gate.example.com' not in text, (cid, text)
            if cfg['remoteProxy']:
                assert r['value']['RemoteProxy'] == cfg['remoteProxy'] and r['value']['LocalProxy'] == '', (cid, r['value'])
                sent, = r['relays']
                assert sent == dict(Url=cfg['remoteProxy'], User=cfg.get('remoteProxyUser') or '', Secret=cfg.get('remoteProxyPassword') or '',
                                    Via='http://127.0.0.1:7890' if cid == 'own-front' else '', Data=str(root / 'profiles/N/data'), Urls=None), (cid, sent)
                assert not any('可能直连' in w or 'IPv6' in w for w in r['warnings']), (cid, r['warnings'])
            else:
                assert not r['relays'] and r['value']['RemoteProxy'] == '', (cid, r)
        assert results['own-url']['launch']['Arguments'][-3:] == ['--proxy-server=socks5://127.0.0.1:54321', '--', 'https://example.invalid/?a=b']
        shared = [w for w in results['own-shared']['warnings'] if '同一个代理' in w]
        assert shared == ['与正在运行的「Own A」用同一个代理账号，出口可能相同'], results['own-shared']['warnings']
        assert not any('同一个代理' in w for w in results['own']['warnings'])
        assert results['own-warn']['warnings'][-1] == f'代理 {at} 能登录，但没能连到测试网站（HTTP 503）：这个节点可能暂时不可用。环境已打开，网页可能暂时打不开', results['own-warn']['warnings']
        for cid, (code, needles, started) in bad.items():
            r = results[cid]
            assert not r['ok'] and r['code'] == code and all(n in r['message'] for n in needles), (cid, r)
            assert r['launches'] == 0 and not r['prefs'] and r['state'] is None, (cid, r)
            assert len(r['relays']) == int(started), (cid, r['relays'])  # 配置不对、正在运行时连转发程序都不启动
            assert 'S3CRET' not in r['message'] and 'hunter2' not in r['message'] and SECRET not in r['message'], (cid, r['message'])
        for i, (server, _, want) in enumerate(fronts):
            assert results[f'front {i}']['value']['v'] == want, (server, fronts[i], results[f'front {i}'])
        assert results['front null']['value']['v'] == ''
        r = results['early']
        assert r['ok'] and r['value'] == REMOTE['remoteProxy'] and r['launches'] == 1 and len(r['relays']) == 1, r
        for cid in ('early-changed', 'early-removed'):
            r = results[cid]
            assert not r['ok'] and r['code'] == 'PROXY_DOWN' and '刚刚改过' in r['message'] and r['launches'] == 0, r
        r = results['early-gone']
        assert not r['ok'] and r['code'] == 'PROXY_DOWN' and '已经退出' in r['message'] and r['launches'] == 0 and not r['prefs'] and r['state'] is None, r
        print(f'PASS: remoteProxy: {len(ok)} launches put only the relay port on the command line, after it has logged in; {len(bad)} refusals (bad values, login '
              'failures with their reasons, already running) start no browser and never quote the credentials; the system proxy in front, shared logins and '
              'the relay started early by the interface')


def menu_check():
    """交互菜单：菜单头按 Get-FpDirectRisk 显示网络；选好环境、真正启动前重新取网络摘要再判定 requireProxy；
    [E] 只改大小写也会保存，固定的内核不存在时改语言给出提示、不中断；配置损坏时报出环境名，不带原文。"""
    with tempfile.TemporaryDirectory(prefix='fp-menu-test-') as directory:
        root = Path(directory).resolve()
        make_engine(root, 'chromium-privacy-150')
        shutil.copy2(SOURCE / 'fp.ps1', root / 'fp.ps1')
        shutil.copytree(SOURCE / 'data', root / 'data')
        install_wrapper(root)
        profiles = root / 'profiles'

        def write(name, cfg):
            (profiles / name).mkdir(parents=True, exist_ok=True)
            text = cfg if isinstance(cfg, str) else json.dumps(cfg)
            (profiles / name / 'fingerprint.json').write_text(text, encoding='utf-8')
            return (profiles / name / 'fingerprint.json').read_bytes()

        def config(name):
            return json.loads((profiles / name / 'fingerprint.json').read_text('utf-8-sig'))

        def menu(answers, network, after=None):
            (root / 'answers.json').write_text(json.dumps(answers), encoding='utf-8')
            result_file = root / 'result.json'
            if result_file.exists():
                result_file.unlink()
            env = os.environ | {'TEST_ROOT': str(root), 'TEST_RESULT': str(result_file), 'TEST_ANSWERS': str(root / 'answers.json'),
                                'TEST_NAME': '', 'TEST_RUNNING': '0', 'TEST_SEED': '', 'TEST_PROCS': '', 'TEST_PARAMS': '',
                                'TEST_NET': json.dumps(network), 'TEST_NET_AFTER': json.dumps(after) if after else ''}
            result = powershell(root / 'wrapper.ps1', env=env)
            output = (result.stdout + result.stderr).decode('oem', errors='replace')
            launch = json.loads(result_file.read_text('utf-8-sig')) if result_file.exists() else None
            return result.returncode, output, launch

        write('A Need Proxy', cfg_of(requireProxy=True))
        # 菜单头：可能直连时显示第一条原因；有保护时显示起作用的 TUN 或系统代理（不再因为有 TUN 或 PAC 就显示正常）
        # （⚠ 在 OEM 代码页里输出成 ?，只比对原因文字）
        heads = ((net(tuns=['Tailscale'], tun_route=False), f' {RISK["R5"].format("Tailscale")}）'),
                 (net(pac=True), f' {RISK["R2"].format(PAC_URL)}）'),
                 (net(system=True, pac=True), f' {RISK["R1"].format(PAC_URL)}）'),
                 (net(system=True, server='http=127.0.0.1:7890'), f' {RISK["R3"].format("http=127.0.0.1:7890")}）'),
                 (net(), f' {RISK["R7"]}）'), (net(tuns=['Clash'], ipv6=['WLAN']), f' {RISK["R6"].format("WLAN")}）'),
                 (net(system=True), '（已检测到系统代理：127.0.0.1:7890）'), (net(tuns=['Clash']), '（已检测到 TUN：Clash）'),
                 (net(system=True, tuns=['Tailscale'], tun_route=False), '（已检测到系统代理：127.0.0.1:7890）'))
        for network, want in heads:
            code, output, launch = menu([''], network)
            line = next((x for x in output.splitlines() if '网络：跟随系统代理 / TUN（' in x), '')
            assert code == 0 and launch is None and line.endswith(want), (want, output)
            assert ('已检测到' in line) == want.startswith('（已检测到'), (want, line)
        # 停在菜单时关掉了代理：真正启动前重新判定，按设置不打开；反过来打开了代理就能启动
        code, output, launch = menu(['1'], net(system=True), net())
        assert code != 0 and launch is None and blocked(RISK['R7']) in output, output
        code, output, launch = menu(['1'], net(), net(system=True))
        assert code == 0 and launch, output
        print('PASS: the menu header shows the first direct-connection reason (or the working proxy / TUN), and the menu '
              're-reads the network before launching a requireProxy profile')

        # [E]：只改大小写也保存（以前 -ne 不区分大小写，回答“未作任何修改”）
        write('B Case', cfg_of(timezone='asia/tokyo', lang='EN-us'))
        code, output, launch = menu(['E', '2', 'Asia/Tokyo', 'en-US', ''], net(system=True))
        assert code == 0 and launch is None and '已更新环境「B Case」' in output, output
        assert (config('B Case')['timezone'], config('B Case')['lang']) == ('Asia/Tokyo', 'en-US'), config('B Case')
        write('B Case', cfg_of(timezone='asia/tokyo'))
        code, output, launch = menu(['E', '2', '3', '', ''], net(system=True))
        assert code == 0 and config('B Case')['timezone'] == 'Asia/Tokyo', output
        before = write('B Case', cfg_of(lang='EN-us'))
        code, output, launch = menu(['E', '2', '', 'en-us', ''], net(system=True))
        assert code != 0 and '语言「en-us」大小写不规范（正确写法：en-US）' in output, output
        assert (profiles / 'B Case/fingerprint.json').read_bytes() == before
        # 固定的内核不存在：改语言给出提示（不抛未处理的异常），语言不改，同时改的时区照常保存
        write('C Pinned', cfg_of(engine='chromium-canvas-fixed-150', timezone='UTC'))
        code, output, launch = menu(['E', '3', 'Asia/Tokyo', 'de-DE', ''], net(system=True))
        assert code == 0 and launch is None and '出错' not in output, output
        assert '语言没有修改：固定使用的内核 chromium-canvas-fixed-150 不存在' in output and '图形界面修改内核' in output, output
        assert (config('C Pinned')['timezone'], config('C Pinned')['lang']) == ('Asia/Tokyo', 'en-US'), config('C Pinned')
        before = write('C Pinned', cfg_of(engine='chromium-canvas-fixed-150'))
        code, output, launch = menu(['E', '3', '', 'de-DE', ''], net(system=True))
        assert code == 0 and '未作任何修改' in output and (profiles / 'C Pinned/fingerprint.json').read_bytes() == before, output
        print('PASS: [E] saves case-only fixes of the time zone / language and, when the pinned engine is missing, '
              'skips the language with a readable hint instead of an unhandled error')

        # 配置损坏：菜单报出是哪个环境，不带文件原文（旧 proxy 的账号密码）
        write('D Broken', '{"seed": 1, "proxy": "http://alice:S3CRET-PW@203.0.113.7:8080" "lang": "en-US"}')
        code, output, launch = menu([''], net(system=True))
        assert code != 0 and '环境「D Broken」的 fingerprint.json 不是有效的 JSON（第 ' in output, output
        assert 'S3CRET' not in output and 'alice' not in output, output
        print('PASS: a broken fingerprint.json is reported by name in the menu, without its content')


# ---------- 已有环境的参数逐字节不变：与改动前的启动器直接对照 ----------
# tests/fixtures/fp_prechange.ps1 是加入新字段（契约第 3 节）之前的 fp.ps1 原样副本，只用作对照，不会安装。
PRECHANGE = SOURCE / 'tests/fixtures/fp_prechange.ps1'


def legacy_cases():
    """没有新字段的已有环境：种子（含文字种子、超过 2^53 的大种子）、平台、品牌（含内核不认的）、时区（含别名）、语言、
    旧的身份字段（含越界值、文字数字）、旧 proxy 和未知字段的组合，缩进与否、带 BOM，外加 -Url 和会保存配置的命令行覆盖。"""
    zones = ['America/New_York', 'UTC', 'Asia/Calcutta', 'Asia/Kolkata', 'Europe/London', 'Asia/Shanghai', 'Etc/GMT+5',
             'US/Eastern', 'Asia/Tokyo', 'America/Sao_Paulo']
    langs = ['en-US', 'zh-CN', 'ja-JP', 'de', 'de-DE', 'pt-BR', 'es-419', 'en-GB', 'fr-FR', 'zh-HK', 'ko-KR', 'en']
    platforms = ['windows', 'macos', 'linux', '', 'Windows', 'MacOS', None]
    brands = ['Chrome', 'Edge', '', None, 'Opera', 'chrome', 'Chromium']
    seeds = [1, 7, 13, 26000, 123456789, 2147483646, 9007199254740993, 987654321012345678]
    extras = [{}, {'canvas': 'noise'}, {'canvas': 'natural'}, {'hardwareConcurrency': 12},
              {'hardwareConcurrency': 6, 'textContrast': 0.55, 'textGamma': 1.5}, {'textContrast': 0.55}, {'deviceMemory': 8},
              {'deviceMemory': 64}, {'hardwareConcurrency': '8'}, {'proxy': 'http://legacy.invalid:9000'},
              {'proxy': {'type': 'socks5', 'host': 'x'}, 'unknownKey': [1, 2, {'a': None}]}, {'created': '2026-01-01 10:00:00'},
              {'canvas': 'noise', 'textContrast': 0.7, 'textGamma': 2.0, 'deviceMemory': 4}, {'hardwareConcurrency': 2048},
              {'hardwareConcurrency': 0}, {'textContrast': 0.285, 'textGamma': 1.005, 'deviceMemory': 1.005}]
    configs = []
    for k in range(48):
        cfg = {'seed': seeds[k % len(seeds)] if k % 11 else str(10 + k), 'platform': platforms[k % len(platforms)],
               'brand': brands[(k // 2) % len(brands)], 'timezone': zones[k % len(zones)], 'lang': langs[(k * 5) % len(langs)]}
        cfg = {key: value for key, value in cfg.items() if value is not None}
        cfg.update(extras[k % len(extras)])
        configs.append(cfg)
    synthetic = net(system=True)
    cases = [case(f'L{k}', config=json.dumps(cfg, indent=3 if k % 2 else None, ensure_ascii=False), net=synthetic)
             for k, cfg in enumerate(configs)]
    cases.append(case('bom', config='\ufeff' + json.dumps(configs[0]), net=synthetic))
    for k, urls in enumerate((['https://claude.ai/'], ['https://claude.ai/', 'https://example.invalid/x?a=b'])):
        cases.append(case(f'url{k}', config=json.dumps(configs[k]), params={'Url': urls}, net=synthetic))
    overrides = [{'Timezone': 'Asia/Tokyo'}, {'Lang': 'zh-CN'}, {'Platform': 'macos'}, {'Platform': 'linux'}, {'Brand': 'Edge'},
                 {'Brand': 'none'}, {'Seed': 424242}, {'Timezone': 'Europe/Paris', 'Lang': 'fr', 'Platform': 'windows', 'Brand': 'Chrome'}]
    for k, params in enumerate(overrides):
        for j in (0, 4, 12):
            cases.append(case(f'ov{k}-{j}', config=json.dumps(configs[j], indent=3), params=params, net=synthetic))
    return cases


def legacy_oracle_check():
    """改动前的启动器（fixtures）与现在的启动器对同一批旧环境：成败、启动的内核、参数和保存后的 fingerprint.json 逐字节相同
    （安装目录的路径换成 <ROOT>）。按三种内核布局各跑一遍：有隐私内核（自然模式）、只有 Canvas 修复内核、只有原版内核。"""
    cases = legacy_cases()
    layouts = {'privacy': list(ENGINES), 'canvas': ['chromium', 'chromium-canvas-fixed-150'], 'stock': ['chromium']}
    compared = 0
    for label, engines in layouts.items():
        got = {}
        for side, launcher in (('before', PRECHANGE), ('now', SOURCE / 'fp.ps1')):
            with tempfile.TemporaryDirectory(prefix=f'fp-legacy-{side}-') as directory:
                root = Path(directory).resolve()
                for engine in engines:
                    make_engine(root, engine)
                shutil.copy2(launcher, root / 'fp.ps1')
                if side == 'before':  # it still loads the extension that has been retired since
                    (root / 'extensions/claude-privacy').mkdir(parents=True)
                    for name in ('manifest.json', 'rules.json'):
                        (root / 'extensions/claude-privacy' / name).write_text('{}', encoding='utf-8')
                shutil.copytree(SOURCE / 'data', root / 'data')
                install_wrapper(root)
                (root / 'profiles').mkdir()
                results = probe(root, cases)

                def norm(text):
                    return None if text is None else text.replace(str(root), '<ROOT>')
                got[side] = {cid: (r['ok'], r['code'], r['launches'],
                                   r['launch'] and [norm(a) for a in r['launch']['Arguments'] if side == 'now' or not a.startswith('--load-extension=')],
                                   r['launch'] and norm(r['launch']['FilePath']), norm(r['config']), r['prefs'])
                             for cid, r in results.items()}
        for c in cases:
            before, now = got['before'][c['id']], got['now'][c['id']]
            assert before[0], (label, c['id'], 'the pre-change launcher refused this legacy config', before)
            assert before == now, (label, c['id'], before, now)
            compared += 1
    print(f'PASS: {compared} launches of existing profiles without new fields ({len(cases)} configs x {len(layouts)} engine layouts, '
          'with -Url and command-line overrides) give byte-identical switches (without the retired --load-extension), engine and saved fingerprint.json as the pre-change launcher')


CHECKS = {f'launches {part}': functools.partial(launches, part) for part in ('flows', 'config 1', 'config 2', 'command', 'install')}
CHECKS |= {f.__name__: f for f in (data_files_check, builder_check, new_fields_check, own_proxy_check, menu_check, legacy_oracle_check)}

if __name__ == '__main__':
    names = [a for a in sys.argv[1:] if a != '--fail-fast']
    if len(names) == 1:  # python tests/test_launcher.py own_proxy_check
        CHECKS[names[0]]()
        sys.exit()
    # 各段互不依赖、各用自己的临时目录：每段一个进程，同时跑。--fail-fast（变异检查用）：一段失败就停下其余的
    with tempfile.TemporaryDirectory(prefix='fp-launcher-log-') as logs:
        jobs = {}
        for i, name in enumerate(names or CHECKS):
            log = open(Path(logs) / f'{i}.txt', 'w+b')
            jobs[name] = subprocess.Popen([sys.executable, '-X', 'utf8', __file__, name], stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW), log
        while any(job.poll() is None for job, _ in jobs.values()):
            if '--fail-fast' in sys.argv and any(job.poll() for job, _ in jobs.values()):
                for job, _ in jobs.values():
                    subprocess.run(['taskkill', '/T', '/F', '/PID', str(job.pid)], capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            time.sleep(.2)
        failed = [name for name, (job, _) in jobs.items() if job.returncode]
        for job, log in jobs.values():
            log.seek(0)
            print(log.read().decode('utf-8', 'replace').rstrip(), flush=True)
            log.close()
    assert not failed, f'failed: {failed}'
    print('All launcher/installer checks passed. No real browser or user profile was used.')
