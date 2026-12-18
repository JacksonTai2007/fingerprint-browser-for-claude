"""自检页（check/）离线测试。

1. 静态检查：index.html 的 CSP 与约定逐字相同，没有内联脚本、内联样式和 on* 属性；check.js 不用拼 HTML 的接口，
   不引用任何网络接口；约定的 21 个规则 id 都在；有 node 时跑 node --check。
2. 纯函数：在无头浏览器（隐私内核，没有就用本机 Chrome）的空白页里只加载 check.js，
   用合成的 observed / expected 逐条断言 FPCheck.evaluate（全部一致时没有 warn），另测 decodeExpected。
3. 真实内核（有 D:\\fp-build\\chromium-privacy-150\\chrome.exe 时）：内核参数、Expected 和体检页网址都取自启动器本身——
   在临时安装目录（名字带空格、# 和中文）里跑 fp.ps1 的 Get-FpLaunchPlan，再用 fp-ui.ps1 的 Get-UiCheckUrl 生成
   file:///…/check/index.html#e=<base64url(Expected)>，即界面「体检」会打开的同一个网址：
   - 自然模式、gpu real、--fingerprint-brand-version、时区、语言：没有 warn；重载一次并记录网络请求，只能是 file: / blob: / data:；
   - gpu seed 且种子 % 13 == 0（Intel 档）：启动器给出 Intel 档案，gpu.vendorMatch 为 warn，gpu.expected 为 ok；
   - 拼错的时区：启动器拒绝启动；直接传给内核、预期写同一个值：tz.fallback 为 warn；
   - 不带 #e=：需要预期值的项全部为 na。
   全部 --headless=new、全新临时 user-data-dir、死代理 127.0.0.1:9；结束后关闭浏览器、删除临时目录，并核对内核目录没有变化。

用法：python tests/test_selfcheck.py [--chrome 浏览器路径] [--kernel 内核目录] [--skip-kernel]
依赖：websocket-client。
"""
import argparse
import base64
import contextlib
import copy
import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import websocket

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / 'check'
KERNEL_DIR = Path(r'D:\fp-build\chromium-privacy-150')
SYSTEM_CHROME = Path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; worker-src blob:; "
       "base-uri 'none'; form-action 'none'")
RULE_IDS = ['tz.fallback', 'intl.locale', 'lang.languages', 'hw.concurrency', 'hw.memory', 'ua.brand', 'ua.fullVersion',
            'ua.platform', 'gpu.vendorMatch', 'gpu.expected', 'canvas.trap', 'canvas.measureText', 'audio.passthrough',
            'rects.grid', 'webrtc.leak', 'perm.geolocation', 'touch.platform', 'fonts.case', 'fonts.cjkLang', 'voices.lang',
            'screen.window']
# 只看采集结果自身的项：有预期值时照常判定；没有预期值时与其他项一样是 na（契约第 7 节：只显示采集结果）。
SELF_RULES = {'gpu.vendorMatch', 'webrtc.leak', 'perm.geolocation', 'fonts.case', 'screen.window'}
STATUSES = {'ok', 'warn', 'info', 'na'}

UA_WIN = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) '
          'Chrome/150.0.0.0 Safari/537.36')
UA_MAC = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) '
          'Chrome/150.0.0.0 Safari/537.36')
RTX4060L = 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU (0x000028E0) Direct3D11 vs_5_0 ps_5_0, D3D11)'
# 隐私内核 windows 档案 0（uint64(seed) % 13 == 0），data/gpu_profiles_150.json 存在时以它为准。
INTEL0 = {'vendor': 'Google Inc. (Intel)',
          'renderer': 'ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x000046A6) Direct3D11 vs_5_0 ps_5_0, D3D11)'}
APPLE_M4 = {'vendor': 'Google Inc. (Apple)', 'renderer': 'ANGLE (Apple, ANGLE Metal Renderer: Apple M4, Unspecified Version)'}
CJK_ALL = ['SimHei', 'DengXian', 'KaiTi', 'FangSong', 'MingLiU', 'PMingLiU', 'MingLiU_HKSCS', 'DFKai-SB',
           'Meiryo', 'MS Mincho', 'Yu Mincho', 'BIZ UDGothic', 'Batang', 'Dotum', 'Gulim', 'Gungsuh']


# ---------------------------------------------------------------- 浏览器

class CDP:
    def __init__(self, url):
        self.ws = websocket.create_connection(url, timeout=1, suppress_origin=True,
                                              http_no_proxy=['127.0.0.1', 'localhost'])
        self.serial = 0
        self.replies = {}
        self.events = []

    def pump(self):
        try:
            message = json.loads(self.ws.recv())
        except websocket.WebSocketTimeoutException:
            return
        if 'id' in message:
            self.replies[message['id']] = message
        else:
            self.events.append(message)

    def call(self, method, params=None, timeout=30):
        self.serial += 1
        ident = self.serial
        self.ws.send(json.dumps({'id': ident, 'method': method, 'params': params or {}}))
        deadline = time.monotonic() + timeout
        while ident not in self.replies and time.monotonic() < deadline:
            self.pump()
        reply = self.replies.pop(ident, None)
        if reply is None or 'error' in reply:
            raise RuntimeError(f'CDP {method} 失败：{reply}')
        return reply['result']

    def evaluate(self, expression, timeout=60):
        result = self.call('Runtime.evaluate', {'expression': expression, 'awaitPromise': True, 'returnByValue': True},
                           timeout)
        if 'exceptionDetails' in result:
            raise RuntimeError(f'页面脚本出错：{result["exceptionDetails"]}')
        return result['result'].get('value')


def write_preferences(data):
    # 与 fp.ps1 的 Protect-Profile 相同的首选项：拒绝定位 / 本机字体 / 本机网络，WebRTC 禁止非代理 UDP，关闭预测。
    default = data / 'Default'
    default.mkdir(parents=True)
    denied = {k: 2 for k in ('geolocation', 'local_fonts', 'local_network_access', 'local_network', 'loopback_network')}
    prefs = {
        'profile': {'default_content_setting_values': denied,
                    'content_settings': {'exceptions': {k: {} for k in denied}}},
        'webrtc': {'ip_handling_policy': 'disable_non_proxied_udp', 'ip_handling_url': []},
        'net': {'network_prediction_options': 2},
    }
    (default / 'Preferences').write_text(json.dumps(prefs), encoding='utf-8')


class Browser:
    """无头浏览器：全新临时 user-data-dir、死代理；url 放在 -- 之后，与启动器一样。"""

    def __init__(self, chrome, switches, url, extension=False):
        self.temp = Path(tempfile.mkdtemp(prefix='fp-selfcheck-'))
        self.process = None
        self.cdp = None
        data = self.temp / 'data'
        write_preferences(data)
        args = [str(chrome), '--headless=new', f'--user-data-dir={data}', '--no-first-run', '--no-default-browser-check',
                '--profile-directory=Default', '--disable-quic', '--proxy-server=http://127.0.0.1:9',
                '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', *switches]
        if extension:
            # 复制一份防护扩展，避免浏览器往仓库目录里写东西
            copy_dir = self.temp / 'claude-privacy'
            shutil.copytree(ROOT / 'extensions' / 'claude-privacy', copy_dir)
            args.append(f'--load-extension={copy_dir}')
        args += ['--', url]
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        try:
            self.process = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                            startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW)
            active = data / 'DevToolsActivePort'
            deadline = time.monotonic() + 30
            port = None
            while time.monotonic() < deadline and port is None:
                if self.process.poll() is not None:
                    raise RuntimeError(f'浏览器提前退出：{self.process.returncode}')
                try:
                    port = int(active.read_text().splitlines()[0])
                except (OSError, ValueError, IndexError):
                    time.sleep(.1)
            if port is None:
                raise RuntimeError('等不到 DevToolsActivePort')
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            tab = None
            while time.monotonic() < deadline and tab is None:
                with opener.open(f'http://127.0.0.1:{port}/json/list', timeout=5) as response:
                    tab = next((t for t in json.load(response) if t.get('type') == 'page'), None)
                if tab is None:
                    time.sleep(.2)
            if tab is None:
                raise RuntimeError('找不到页面标签')
            self.cdp = CDP(tab['webSocketDebuggerUrl'])
        except Exception:
            self.close()
            raise

    def wait_check(self, timeout=90):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                state = self.cdp.evaluate('(() => { const c = window.__fpCheck; return c && c.done && !window.__fpOld ? c : null; })()')
            except RuntimeError:
                state = None
            if state:
                return state
            time.sleep(.3)
        raise AssertionError('自检页没有在时限内完成（window.__fpCheck.done）')

    def close(self):
        if self.cdp is not None:
            try:
                self.cdp.call('Browser.close', timeout=5)
            except Exception:
                pass
            try:
                self.cdp.ws.close()
            except Exception:
                pass
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.process.terminate()  # 只结束本测试自己启动的进程
                self.process.wait(timeout=10)
        for _ in range(50):
            try:
                shutil.rmtree(self.temp)
            except FileNotFoundError:
                break
            except OSError:
                time.sleep(.2)
        assert not self.temp.exists(), f'临时目录没删掉：{self.temp}'

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# ---------------------------------------------------------------- 1. 静态检查

def static_checks():
    html = (CHECK / 'index.html').read_text(encoding='utf-8')
    js = (CHECK / 'check.js').read_text(encoding='utf-8')
    css = (CHECK / 'check.css').read_text(encoding='utf-8')
    for name in ('index.html', 'check.js', 'check.css'):
        raw = (CHECK / name).read_bytes()
        assert not raw.startswith(b'\xef\xbb\xbf') and b'\r' not in raw, f'{name} 应为 UTF-8 无 BOM + LF'
    metas = re.findall(r'<meta\s+http-equiv="Content-Security-Policy"\s+content="([^"]*)"', html)
    assert metas == [CSP], f'CSP 与约定不同：{metas}'
    assert html.index('Content-Security-Policy') < html.index('<link rel="stylesheet"'), 'CSP 必须在样式和脚本之前'
    scripts = re.findall(r'<script\b([^>]*)>(.*?)</script>', html, re.S)
    assert scripts and all('src=' in attrs and not body.strip() for attrs, body in scripts), '不能有内联脚本'
    assert not re.search(r'<style\b', html, re.I) and not re.search(r'\sstyle\s*=', html, re.I), '不能有内联样式'
    assert not re.search(r'\son[a-z]+\s*=', html, re.I), '不能有 on* 事件属性'
    assert not re.search(r'(src|href)\s*=\s*"(https?:)?//', html, re.I), '不能引用网络资源'
    assert 'href="../ui/css/tokens.css"' in html and 'href="check.css"' in html and 'src="check.js"' in html
    assert not re.search(r'@import|url\(\s*["\']?(https?:)?//', css, re.I), 'check.css 不能引用网络资源'
    banned = ['innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'new Function', 'fetch(',
              'XMLHttpRequest', 'WebSocket', 'EventSource', 'sendBeacon', 'import(', 'importScripts', 'setAttribute(\'style']
    found = [b for b in banned if b in js]
    assert not found, f'check.js 不能使用：{found}'
    missing = [r for r in RULE_IDS if f"'{r}'" not in js]
    assert not missing, f'check.js 缺少规则：{missing}'
    node = shutil.which('node')
    if node:
        subprocess.run([node, '--check', str(CHECK / 'check.js')], check=True)
    print(f'静态检查通过：CSP、无内联脚本 / 样式、无网络接口、21 个规则 id{"、node --check" if node else ""}')


# ---------------------------------------------------------------- 2. evaluate 合成用例

def base_observed():
    return {
        'v': 1,
        'navigator': {'userAgent': UA_WIN, 'platform': 'Win32', 'language': 'en-US', 'languages': ['en-US', 'en'],
                      'hardwareConcurrency': 8, 'deviceMemory': 32, 'maxTouchPoints': 10},
        'pointer': {'anyCoarse': True, 'anyFine': True},
        'uaData': {
            'brands': [{'brand': 'Not;A=Brand', 'version': '8'}, {'brand': 'Chromium', 'version': '150'},
                       {'brand': 'Google Chrome', 'version': '150'}],
            'mobile': False, 'platform': 'Windows',
            'high': {'platformVersion': '19.0.0', 'uaFullVersion': '150.0.7871.186',
                     'fullVersionList': [{'brand': 'Not;A=Brand', 'version': '8.0.0.0'},
                                         {'brand': 'Chromium', 'version': '150.0.7871.186'},
                                         {'brand': 'Google Chrome', 'version': '150.0.7871.186'}]},
        },
        'worker': {'userAgent': UA_WIN, 'platform': 'Win32', 'languages': ['en-US', 'en'], 'hardwareConcurrency': 8,
                   'deviceMemory': 32, 'timeZone': 'America/New_York'},
        'intl': {'timeZone': 'America/New_York', 'locale': 'en-US', 'offsetsFrom': 'America/New_York'},
        'screen': {'width': 1920, 'height': 1080, 'availWidth': 1920, 'availHeight': 1032, 'outerWidth': 1280,
                   'outerHeight': 800, 'devicePixelRatio': 1},
        'webgl': {'unmaskedVendor': 'Google Inc. (NVIDIA)', 'unmaskedRenderer': RTX4060L},
        'webgpu': {'available': True, 'default': {'vendor': 'nvidia', 'architecture': 'lovelace'},
                   'highPerformance': {'vendor': 'nvidia', 'architecture': 'lovelace'},
                   'lowPower': {'vendor': 'nvidia', 'architecture': 'lovelace'}},
        'canvas': {'trapMods': 0, 'trapTotal': 64, 'white': [255, 255, 255, 255]},
        # 隐私内核自然模式实测值：宽度是 1/65536 的整数倍，DOM 宽度 = 向上取到 1/64
        'measureText': [{'font': '16px Arial', 'text': 'Hello world', 'canvas': 79.140625, 'dom': 79.140625},
                        {'font': '17px Arial', 'text': 'Hello rects world', 'canvas': 125.64892578125, 'dom': 125.65625},
                        {'font': '14px Tahoma', 'text': 'abcdefghij', 'canvas': 63.7314453125, 'dom': 63.734375}],
        'audio': {'readBackChanged': False, 'passthroughChanged': False},
        'rects': {'values': 64, 'offGrid': 0, 'mismatch': 0, 'dpr': 1},
        'webrtc': {'available': True, 'candidates': [], 'addresses': []},
        'permissions': {'geolocation': 'denied'},
        'fonts': {'caseProbe': {'Book Antiqua': [True, True, True], 'Garamond': [True, True, True],
                                'Papyrus': [False, False, False]},
                  'cjk': {n: False for n in CJK_ALL}},
        'voices': [{'name': 'Microsoft David - English (United States)', 'lang': 'en-US', 'localService': True,
                    'default': True}],
    }


def base_expected():
    return {'v': 1, 'engine': {'id': 'chromium-privacy-150', 'version': '150.0.7871.186', 'naturalMode': True},
            'platform': 'windows', 'brand': 'Chrome', 'fullVersion': '150.0.7871.186', 'lang': 'en-US',
            'acceptLanguage': ['en-US', 'en'], 'timezone': 'America/New_York', 'hardwareConcurrency': 8,
            'deviceMemory': 32, 'canvas': 'natural', 'text': {'contrast': 0.66, 'gamma': 1.6}, 'gpu': 'real',
            'webgl': None, 'localProxy': ''}


BASE_STATUS = {r: 'ok' for r in RULE_IDS}
BASE_STATUS['fonts.cjkLang'] = 'na'  # en-US 不是中日韩语言


def case(name, observed=None, expected=None, want=None, no_expected=False, has=None, lacks=None):
    """observed / expected 是对基线的修改函数；want 只列需要断言的规则。
    has / lacks：{规则 id: 文字}，该规则的 detail 必须包含 / 不能包含这段文字。"""
    o = base_observed()
    e = None if no_expected else base_expected()
    if observed:
        observed(o)
    if expected and e is not None:
        expected(e)
    return {'name': name, 'observed': o, 'expected': e, 'want': want or {}, 'has': has or {}, 'lacks': lacks or {}}


def set_tz(o, zone, offsets_from=None):
    o['intl']['timeZone'] = zone
    o['intl']['offsetsFrom'] = offsets_from or zone
    o['worker']['timeZone'] = zone


def set_langs(o, langs, locale):
    o['navigator']['languages'] = langs
    o['navigator']['language'] = langs[0]
    o['worker']['languages'] = list(langs)
    o['intl']['locale'] = locale


def edge_brand(o):
    o['navigator']['userAgent'] = o['worker']['userAgent'] = UA_WIN + ' Edg/150.0.0.0'
    o['uaData']['brands'] = [{'brand': 'Not;A=Brand', 'version': '8'}, {'brand': 'Chromium', 'version': '150'},
                             {'brand': 'Microsoft Edge', 'version': '150'}]
    o['uaData']['high']['fullVersionList'] = [{'brand': 'Not;A=Brand', 'version': '8.0.0.0'},
                                              {'brand': 'Chromium', 'version': '150.0.7871.187'},
                                              {'brand': 'Microsoft Edge', 'version': '150.0.4078.65'}]
    o['uaData']['high']['uaFullVersion'] = '150.0.4078.65'


def no_brand(o):
    o['uaData']['brands'] = [{'brand': 'Not;A=Brand', 'version': '8'}, {'brand': 'Chromium', 'version': '150'}]
    o['uaData']['high']['fullVersionList'] = [{'brand': 'Not;A=Brand', 'version': '8.0.0.0'},
                                              {'brand': 'Chromium', 'version': '150.0.7871.187'}]
    o['uaData']['high']['uaFullVersion'] = '150.0.7871.187'


def macos(o):
    o['navigator'].update({'userAgent': UA_MAC, 'platform': 'MacIntel'})
    o['worker'].update({'userAgent': UA_MAC, 'platform': 'MacIntel'})
    o['uaData']['platform'] = 'macOS'
    o['webgl'] = {'unmaskedVendor': APPLE_M4['vendor'], 'unmaskedRenderer': APPLE_M4['renderer']}


def mac_expected(e):
    e.update({'platform': 'macos', 'gpu': 'seed', 'webgl': dict(APPLE_M4), 'hardwareConcurrency': None})


def gl(o, renderer, vendor):
    o['webgl'] = {'unmaskedVendor': vendor, 'unmaskedRenderer': renderer}


def noisy(o):
    o['canvas']['trapMods'] = 98
    o['measureText'][0].update({'canvas': 79.1403526334217, 'dom': 79.140625})
    o['audio']['passthroughChanged'] = True
    o['rects'].update({'offGrid': 33})


def zh_cn(o):
    set_langs(o, ['zh-CN', 'zh'], 'zh-CN')
    o['voices'] = [{'name': f'Microsoft {n} - Chinese (Simplified, PRC)', 'lang': 'zh-CN', 'localService': True,
                    'default': n == 'Huihui'} for n in ('Huihui', 'Kangkang', 'Yaoyao')]


def zh_cn_expected(e):
    e.update({'lang': 'zh-CN', 'acceptLanguage': ['zh-CN', 'zh']})


def synthetic_cases():
    gpu_seed = lambda e: e.update({'gpu': 'seed', 'webgl': dict(INTEL0)})  # noqa: E731
    return [
        case('全部一致：没有 warn', want=BASE_STATUS),
        case('时区回落到本机', lambda o: set_tz(o, 'Asia/Singapore'), want={'tz.fallback': 'warn'}),
        case('时区别名 Asia/Kolkata → Asia/Calcutta', lambda o: set_tz(o, 'Asia/Calcutta'),
             lambda e: e.update({'timezone': 'Asia/Kolkata'}), {'tz.fallback': 'ok'}),
        case('时区别名 US/Eastern → America/New_York', expected=lambda e: e.update({'timezone': 'US/Eastern'}),
             want={'tz.fallback': 'ok'}),
        case('时区别名 Etc/UTC → UTC', lambda o: set_tz(o, 'UTC'), lambda e: e.update({'timezone': 'Etc/UTC'}),
             {'tz.fallback': 'ok'}),
        case('时区别名反过来：网页 Asia/Kolkata，预期 Asia/Calcutta', lambda o: set_tz(o, 'Asia/Kolkata'),
             lambda e: e.update({'timezone': 'Asia/Calcutta'}), {'tz.fallback': 'ok'}),
        # 偏移相同但名字不同的时区不是别名：网页读 resolvedOptions().timeZone 就能看出来（--timezone 没生效、回落到本机时最常见）
        case('偏移相同、名字不同：预期 Asia/Hong_Kong，网页 Asia/Singapore', lambda o: set_tz(o, 'Asia/Singapore'),
             lambda e: e.update({'timezone': 'Asia/Hong_Kong'}), {'tz.fallback': 'warn'},
             has={'tz.fallback': '网页读到的时区名是 Asia/Singapore，与设置的 Asia/Hong_Kong 不同'}),
        case('偏移相同、名字不同：预期 Asia/Singapore，网页 Asia/Shanghai', lambda o: set_tz(o, 'Asia/Shanghai'),
             lambda e: e.update({'timezone': 'Asia/Singapore'}), {'tz.fallback': 'warn'}),
        case('偏移相同、名字不同：预期 Asia/Taipei，网页 Asia/Shanghai', lambda o: set_tz(o, 'Asia/Shanghai'),
             lambda e: e.update({'timezone': 'Asia/Taipei'}), {'tz.fallback': 'warn'}),
        case('偏移相同、名字不同：预期 Australia/Perth，网页 Asia/Shanghai', lambda o: set_tz(o, 'Asia/Shanghai'),
             lambda e: e.update({'timezone': 'Australia/Perth'}), {'tz.fallback': 'warn'}),
        case('偏移相同、名字不同：预期 Europe/Paris，网页 Europe/Berlin', lambda o: set_tz(o, 'Europe/Berlin'),
             lambda e: e.update({'timezone': 'Europe/Paris'}), {'tz.fallback': 'warn'}),
        case('拼错的时区：内核不认识', lambda o: set_tz(o, 'Asia/Singapore'),
             lambda e: e.update({'timezone': 'America/New_Yrok'}), {'tz.fallback': 'warn'}),
        case('小写时区：内核回落', lambda o: set_tz(o, 'Asia/Singapore'),
             lambda e: e.update({'timezone': 'america/new_york'}), {'tz.fallback': 'warn'}),
        case('Intl 时区与 Date 偏移不一致', lambda o: o['intl'].update({'offsetsFrom': 'Asia/Singapore'}),
             want={'tz.fallback': 'warn'}),
        case('Intl 区域回落（zz-ZZ）', lambda o: set_langs(o, ['zz-ZZ', 'zz'], 'zh-CN'),
             lambda e: e.update({'lang': 'zz-ZZ', 'acceptLanguage': ['zz-ZZ', 'zz']}),
             {'intl.locale': 'warn', 'lang.languages': 'ok'}),
        case('语言包映射 en-AU → en-GB 属正常', lambda o: set_langs(o, ['en-AU', 'en'], 'en-GB'),
             lambda e: e.update({'lang': 'en-AU', 'acceptLanguage': ['en-AU', 'en']}),
             {'intl.locale': 'ok', 'lang.languages': 'ok'}),
        case('navigator.languages 与预期不同', lambda o: o['intl'].update({'locale': 'de'}),
             lambda e: e.update({'lang': 'de-DE', 'acceptLanguage': ['de-DE', 'de']}),
             {'lang.languages': 'warn', 'intl.locale': 'ok'}),
        case('Worker 语言列表与页面不同', lambda o: o['worker'].update({'languages': ['zh-CN']}),
             want={'lang.languages': 'warn'}),
        case('CPU 与内存与预期不同', lambda o: (o['navigator'].update({'hardwareConcurrency': 16, 'deviceMemory': 8}),
                                       o['worker'].update({'hardwareConcurrency': 16, 'deviceMemory': 8})),
             want={'hw.concurrency': 'warn', 'hw.memory': 'warn'}),
        case('Worker 的 CPU 与页面不同', lambda o: o['worker'].update({'hardwareConcurrency': 32}),
             want={'hw.concurrency': 'warn', 'hw.memory': 'ok'}),
        case('CPU / 内存未指定', expected=lambda e: e.update({'hardwareConcurrency': None, 'deviceMemory': None}),
             want={'hw.concurrency': 'na', 'hw.memory': 'na'}),
        case('预期 Chrome 却没有 Google Chrome 品牌', no_brand, lambda e: e.update({'fullVersion': None}),
             {'ua.brand': 'warn'}),
        case('旧式 GREASE 品牌（前导空格）不算品牌',
             lambda o: (no_brand(o), o['uaData']['brands'][0].update({'brand': ' Not A;Brand', 'version': '99'})),
             lambda e: e.update({'brand': '', 'fullVersion': None}), {'ua.brand': 'ok'}),
        # “与内核一致”只对 Chrome 生效：其他品牌不给这条建议
        case('Edge 品牌一致，完整版本按种子', edge_brand, lambda e: e.update({'brand': 'Edge', 'fullVersion': None}),
             {'ua.brand': 'ok', 'ua.fullVersion': 'info', 'ua.platform': 'ok'},
             has={'ua.fullVersion': '品牌不是 Chrome 时完整版本号由内核按种子生成'}, lacks={'ua.fullVersion': '可在编辑页改为'}),
        case('不指定品牌', no_brand, lambda e: e.update({'brand': '', 'fullVersion': None}),
             {'ua.brand': 'ok', 'ua.fullVersion': 'info'}, lacks={'ua.fullVersion': '可在编辑页改为'}),
        case('Chrome 品牌、完整版本按种子：可改为与内核一致',
             lambda o: (o['uaData']['high'].update({'uaFullVersion': '150.0.7871.187'}),
                        [b.update({'version': '150.0.7871.187'}) for b in o['uaData']['high']['fullVersionList'][1:]]),
             lambda e: e.update({'fullVersion': None}), {'ua.fullVersion': 'info'},
             has={'ua.fullVersion': '可在编辑页改为“与内核一致”'}),
        case('内核不识别的品牌 Opera', no_brand, lambda e: e.update({'brand': 'Opera', 'fullVersion': None}),
             {'ua.brand': 'warn'}),
        case('任意品牌 Foo 写进 UA', lambda o: (no_brand(o), o['navigator'].update({'userAgent': UA_WIN + ' foo/foo'})),
             lambda e: e.update({'brand': 'Foo', 'fullVersion': None}), {'ua.brand': 'warn'}),
        case('brand-version 改了主版本：Sec-CH-UA 与 UA 矛盾',
             lambda o: o['uaData']['brands'][1].update({'version': '151'}), want={'ua.brand': 'warn'}),
        case('完整版本不是内核版本', lambda o: (o['uaData']['high'].update({'uaFullVersion': '150.0.7871.187'}),
                                       [b.update({'version': '150.0.7871.187'}) for b in o['uaData']['high']['fullVersionList'][1:]]),
             want={'ua.fullVersion': 'warn'}),
        case('声明 macOS 却是 Windows 的 UA 和触点', expected=mac_expected,
             want={'ua.platform': 'warn', 'touch.platform': 'warn', 'gpu.expected': 'warn', 'hw.concurrency': 'na'}),
        case('macOS 自洽的部分（WebGPU 仍是本机 NVIDIA）',
             lambda o: (macos(o), o['navigator'].update({'maxTouchPoints': 0}), o['pointer'].update({'anyCoarse': False})),
             mac_expected,
             {'ua.platform': 'ok', 'touch.platform': 'ok', 'gpu.expected': 'ok', 'gpu.vendorMatch': 'warn'}),
        case('种子 Intel 档与 WebGPU NVIDIA 矛盾', lambda o: gl(o, INTEL0['renderer'], INTEL0['vendor']), gpu_seed,
             {'gpu.vendorMatch': 'warn', 'gpu.expected': 'ok'}),
        case('NVIDIA 架构不同（RTX 3060 Ampere 对 lovelace）',
             lambda o: gl(o, 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)',
                          'Google Inc. (NVIDIA)'), want={'gpu.vendorMatch': 'warn'}),
        case('NVIDIA 架构不同（RTX 5060 Ti Blackwell 对 lovelace）',
             lambda o: gl(o, 'ANGLE (NVIDIA, NVIDIA GeForce RTX 5060 Ti (0x00002D04) Direct3D11 vs_5_0 ps_5_0, D3D11)',
                          'Google Inc. (NVIDIA)'), want={'gpu.vendorMatch': 'warn'}),
        case('同架构的种子档案（RTX 4060 台式）',
             lambda o: gl(o, 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 (0x00002882) Direct3D11 vs_5_0 ps_5_0, D3D11)',
                          'Google Inc. (NVIDIA)'), want={'gpu.vendorMatch': 'ok'}),
        case('没有 WebGPU：无法比对', lambda o: o.update({'webgpu': {'available': False}}), want={'gpu.vendorMatch': 'na'}),
        case('有 WebGPU 但没有适配器', lambda o: o['webgpu'].update({'default': None, 'highPerformance': None,
                                                              'lowPower': None}),
             want={'gpu.vendorMatch': 'na'}),
        case('双显卡：默认适配器是核显，高性能适配器与 WebGL 一致',
             lambda o: o['webgpu'].update({'default': {'vendor': 'intel', 'architecture': 'gen-12lp'},
                                           'lowPower': {'vendor': 'intel', 'architecture': 'gen-12lp'}}),
             want={'gpu.vendorMatch': 'info'}),
        case('预期种子档案与实际渲染器不同', expected=gpu_seed, want={'gpu.expected': 'warn', 'gpu.vendorMatch': 'ok'}),
        # 显卡档案表缺失或读不了：启动器照常启动，预期里 webgl 为 null；内核仍按种子伪装，只是没法比对
        case('按种子但没有预期档案（Windows）：无法比对', lambda o: gl(o, INTEL0['renderer'], INTEL0['vendor']),
             lambda e: e.update({'gpu': 'seed', 'webgl': None}), {'gpu.expected': 'na'},
             has={'gpu.expected': 'gpu_profiles_150.json'}),
        case('按种子但没有预期档案（macOS）：无法比对', macos, lambda e: (mac_expected(e), e.update({'webgl': None})),
             {'gpu.expected': 'na'}),
        case('按种子但没有预期档案（不指定平台）：无法比对', expected=lambda e: e.update({'platform': '', 'gpu': 'seed', 'webgl': None}),
             want={'gpu.expected': 'na'}),
        case('声明 Linux 却报 Direct3D 渲染器', expected=lambda e: e.update({'platform': 'linux', 'gpu': 'seed', 'webgl': None}),
             want={'gpu.expected': 'warn', 'ua.platform': 'warn'}),
        case('噪声：像素陷阱、measureText、音频、ClientRects', noisy,
             want={'canvas.trap': 'warn', 'canvas.measureText': 'warn', 'audio.passthrough': 'warn', 'rects.grid': 'warn'}),
        case('measureText 与 DOM 宽度对不上', lambda o: o['measureText'][1].update({'dom': 126.65625}),
             want={'canvas.measureText': 'warn'}),
        case('Range 与元素矩形不同', lambda o: o['rects'].update({'mismatch': 2}), want={'rects.grid': 'warn'}),
        case('缩放 125%：不查 1/64 网格', lambda o: (o['rects'].update({'offGrid': 40, 'dpr': 1.25}),
                                             o['screen'].update({'devicePixelRatio': 1.25}),
                                             o['measureText'][1].update({'dom': 125.6}), o['canvas'].update({'trapMods': 0})),
             want={'rects.grid': 'ok', 'canvas.measureText': 'ok'}),
        case('噪声模式：四项不判定', noisy, lambda e: e.update({'canvas': 'noise'}),
             {'canvas.trap': 'na', 'canvas.measureText': 'na', 'audio.passthrough': 'na', 'rects.grid': 'na'}),
        case('非自然模式内核：四项不判定', noisy, lambda e: e['engine'].update({'naturalMode': False}),
             {'canvas.trap': 'na', 'canvas.measureText': 'na', 'audio.passthrough': 'na', 'rects.grid': 'na'}),
        case('WebRTC 出现裸私网 IP', lambda o: o['webrtc'].update({'addresses': ['192.168.1.23'], 'candidates': [
            'candidate:1 1 udp 2122260223 192.168.1.23 54321 typ host generation 0']}), want={'webrtc.leak': 'warn'}),
        case('WebRTC 出现 IPv6 链路本地地址', lambda o: o['webrtc'].update({'addresses': ['fe80::1c2b:3a4d']}),
             want={'webrtc.leak': 'warn'}),
        case('WebRTC 只有 mDNS 主机名', lambda o: o['webrtc'].update({'addresses': ['3f2a8c1e-1b2c-4d5e-8f90-1234567890ab.local']}),
             want={'webrtc.leak': 'ok'}),
        case('WebRTC 带网卡后缀的 IPv6', lambda o: o['webrtc'].update({'addresses': ['fe80::1%12']}),
             want={'webrtc.leak': 'warn'}),
        case('WebRTC 只有回环地址', lambda o: o['webrtc'].update({'addresses': ['127.0.0.1', '::1']}),
             want={'webrtc.leak': 'ok'}),
        case('没有 WebRTC', lambda o: o.update({'webrtc': {'available': False}}), want={'webrtc.leak': 'na'}),
        case('定位权限不是 denied', lambda o: o['permissions'].update({'geolocation': 'prompt'}),
             want={'perm.geolocation': 'warn'}),
        case('读不到定位权限', lambda o: o.update({'permissions': None}), want={'perm.geolocation': 'na'}),
        case('同一字体大小写可见性不同', lambda o: o['fonts']['caseProbe'].update({'Book Antiqua': [True, True, False]}),
             want={'fonts.case': 'info'}),
        case('探测的字体本机都没有', lambda o: o['fonts'].update({'caseProbe': {'Papyrus': [False, False, False]}}),
             want={'fonts.case': 'na'}),
        case('中文环境：有中文语音、看不到语言包字体', zh_cn, zh_cn_expected,
             {'fonts.cjkLang': 'info', 'voices.lang': 'ok', 'intl.locale': 'ok', 'lang.languages': 'ok'}),
        case('日文环境：能看到 Meiryo', lambda o: (set_langs(o, ['ja-JP', 'ja'], 'ja'), o['fonts']['cjk'].update({'Meiryo': True}),
                                             o.update({'voices': []})),
             lambda e: e.update({'lang': 'ja-JP', 'acceptLanguage': ['ja-JP', 'ja']}),
             {'fonts.cjkLang': 'ok', 'voices.lang': 'info', 'intl.locale': 'ok'}),
        case('英文环境却只有中文系统语音', lambda o: o.update({'voices': [
            {'name': 'Microsoft Huihui - Chinese (Simplified, PRC)', 'lang': 'zh-CN', 'localService': True, 'default': True}]}),
             want={'voices.lang': 'warn'}),
        case('没有任何语音', lambda o: o.update({'voices': []}), want={'voices.lang': 'info'}),
        case('语音混有其他语言', lambda o: o['voices'].append(
            {'name': 'Microsoft Huihui - Chinese (Simplified, PRC)', 'lang': 'zh-CN', 'localService': True, 'default': False}),
             want={'voices.lang': 'info'}),
        case('窗口比屏幕大', lambda o: o['screen'].update({'outerWidth': 2000, 'outerHeight': 1200}),
             want={'screen.window': 'warn'}),
        case('最大化窗口带不可见边框不算', lambda o: o['screen'].update({'outerWidth': 1936, 'outerHeight': 1048}),
             want={'screen.window': 'ok'}),
        case('可用区域比屏幕大（缩放算了两次）', lambda o: o['screen'].update({'width': 1228, 'height': 691,
                                                                   'availWidth': 1536, 'availHeight': 826,
                                                                   'outerWidth': 1000, 'outerHeight': 600}),
             want={'screen.window': 'warn'}),
        case('没有预期值：所有比对项都是 na（自洽项也不判定）', no_expected=True, want={r: 'na' for r in RULE_IDS}),
        case('没有预期值时，自洽项的矛盾也不判定', lambda o: (o['permissions'].update({'geolocation': 'prompt'}),
                                                          o['screen'].update({'outerWidth': 2000, 'outerHeight': 1200})),
             no_expected=True, want={r: 'na' for r in RULE_IDS}),
        case('采集结果为空：不出错，全部 na', lambda o: o.clear(), want={r: 'na' for r in RULE_IDS}),
    ]


EVAL_GLUE = r'''((cases) => cases.map((c) => {
  const prep = (o) => {
    const x = JSON.parse(JSON.stringify(o));
    if (x.intl && x.intl.offsetsFrom) {
      x.intl.offsets = FPCheck.zoneOffsets(x.intl.offsetsFrom, FPCheck.sampleTimes.concat([Date.now()]));
      delete x.intl.offsetsFrom;
    }
    return x;
  };
  const o = prep(c.observed);
  const before = JSON.stringify([o, c.expected]);
  const report = FPCheck.evaluate(o, c.expected);
  const again = FPCheck.evaluate(o, c.expected);
  return { report, pure: JSON.stringify(report) === JSON.stringify(again) && JSON.stringify([o, c.expected]) === before };
}))(%s)'''

DECODE_GLUE = r'''((items) => items.map((h) => FPCheck.decodeExpected(h)))(%s)'''


def b64url(data):
    return base64.urlsafe_b64encode(data).decode('ascii').rstrip('=')


def check_report_shape(report, label):
    assert [r['id'] for r in report] == RULE_IDS, f'{label}：规则顺序或数量不对：{[r["id"] for r in report]}'
    for r in report:
        assert set(r) == {'id', 'section', 'status', 'title', 'detail'}, f'{label}：字段不对：{r}'
        assert r['status'] in STATUSES, f'{label}：状态不对：{r}'
        assert isinstance(r['title'], str) and r['title'] and isinstance(r['detail'], str) and r['detail'], r
        assert isinstance(r['section'], str) and r['section'], r


def unit_tests(chrome):
    cases = synthetic_cases()
    assert len(cases) >= 15
    with Browser(chrome, [], 'about:blank') as browser:
        # 只加载 check.js：空白页里没有 #fp-check，脚本只提供 FPCheck，不会自动采集
        browser.cdp.evaluate((CHECK / 'check.js').read_text(encoding='utf-8') + '\n;0')
        assert browser.cdp.evaluate('typeof FPCheck.evaluate === "function" && !window.__fpCheck') is True
        rules = browser.cdp.evaluate('FPCheck.rules.map((r) => r.id)')
        assert rules == RULE_IDS, rules
        payload = [{'observed': c['observed'], 'expected': c['expected']} for c in cases]
        results = browser.cdp.evaluate(EVAL_GLUE % json.dumps(payload, ensure_ascii=False))
        failures = []
        for c, res in zip(cases, results):
            report = res['report']
            check_report_shape(report, c['name'])
            assert res['pure'], f'{c["name"]}：evaluate 不是纯函数（结果不稳定或改了输入）'
            got = {r['id']: r['status'] for r in report}
            for rid, status in c['want'].items():
                if got[rid] != status:
                    detail = next(r['detail'] for r in report if r['id'] == rid)
                    failures.append(f'{c["name"]}：{rid} 应为 {status}，实际 {got[rid]}（{detail}）')
            details = {r['id']: r['detail'] for r in report}
            for rid, text in c['has'].items():
                if text not in details[rid]:
                    failures.append(f'{c["name"]}：{rid} 的说明应包含「{text}」，实际：{details[rid]}')
            for rid, text in c['lacks'].items():
                if text in details[rid]:
                    failures.append(f'{c["name"]}：{rid} 的说明不应包含「{text}」，实际：{details[rid]}')
            if c['name'].startswith('全部一致') and 'warn' in got.values():
                failures.append(f'{c["name"]}：出现 warn：{[r for r in report if r["status"] == "warn"]}')
        assert not failures, '\n'.join(failures)

        # 预期值解码
        exp = base_expected()
        exp['note'] = '中文 ✓'
        text = json.dumps(exp, ensure_ascii=False).encode('utf-8')
        hashes = ['#e=' + b64url(text),
                  '#e=' + base64.urlsafe_b64encode(text).decode('ascii'),  # 带填充也认
                  '', '#x=1', '#e=***', '#e=' + b64url(b'[1,2]'), '#e=' + b64url(b'{"v":2}'),
                  '#e=' + b64url(b'\xff\xfe{"v":1}'), '#e=' + b64url(b'{"v":1')]
        decoded = browser.cdp.evaluate(DECODE_GLUE % json.dumps(hashes))
        assert decoded[0] == {'expected': exp, 'error': ''}, decoded[0]
        assert decoded[1] == {'expected': exp, 'error': ''}, decoded[1]
        assert decoded[2] == {'expected': None, 'error': ''} and decoded[3] == {'expected': None, 'error': ''}
        for bad in decoded[4:]:
            assert bad['expected'] is None and bad['error'], bad
        zones = timezone_whitelist_sweep(browser)
    print(f'evaluate：{len(cases)} 组合成用例全部符合（含全部一致时没有 warn、纯函数）；decodeExpected 9 种输入正确')
    if zones:
        print(f'时区名单：data/timezones.txt 的 {zones} 个时区按内核的规范名回报时，tz.fallback 都是 ok')
    return len(cases)


SWEEP_GLUE = r'''((zones, observed, expected) => {
  const bad = [];
  for (const z of zones) {
    const canon = FPCheck.canonicalZone(z);
    if (!canon) { bad.push(z + '：浏览器不认识'); continue; }
    const o = JSON.parse(JSON.stringify(observed));
    o.intl.timeZone = canon;
    o.intl.offsets = FPCheck.zoneOffsets(canon, FPCheck.sampleTimes.concat([Date.now()]));
    const r = FPCheck.evaluate(o, Object.assign({}, expected, { timezone: z })).find((x) => x.id === 'tz.fallback');
    if (r.status !== 'ok') bad.push(z + '：' + r.status + ' ' + r.detail);
  }
  return bad;
})(%s, %s, %s)'''


def timezone_whitelist_sweep(browser):
    # 启动器放行的每个时区，内核按规范名回报时都不应被判成回落（防止名单内的值误报）
    whitelist = ROOT / 'data' / 'timezones.txt'
    if not whitelist.exists():
        return 0
    zones = [z for z in whitelist.read_text(encoding='utf-8').splitlines() if z]
    bad = browser.cdp.evaluate(SWEEP_GLUE % (json.dumps(zones), json.dumps(base_observed()), json.dumps(base_expected())))
    assert not bad, '名单内的时区被误判：\n' + '\n'.join(bad[:20])
    return len(zones)


# ---------------------------------------------------------------- 3. 真实内核

def kernel_version(kernel_dir):
    found = [p.name[:-len('.manifest')] for p in kernel_dir.iterdir()
             if re.fullmatch(r'\d+\.\d+\.\d+\.\d+\.manifest', p.name)]
    if len(found) == 1:
        return found[0]
    out = subprocess.run(['powershell', '-NoProfile', '-Command',
                          f"(Get-Item -LiteralPath '{kernel_dir / 'chrome.exe'}').VersionInfo.ProductVersion"],
                         capture_output=True, text=True, check=True).stdout.strip()
    assert re.fullmatch(r'\d+(\.\d+){3}', out), f'取不到内核版本：{out}'
    return out


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong), ('ullTotalPhys', ctypes.c_ulonglong),
                ('ullAvailPhys', ctypes.c_ulonglong), ('ullTotalPageFile', ctypes.c_ulonglong),
                ('ullAvailPageFile', ctypes.c_ulonglong), ('ullTotalVirtual', ctypes.c_ulonglong),
                ('ullAvailVirtual', ctypes.c_ulonglong), ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]


def memory_bucket():
    # 与 fp.ps1 的 Get-RealDeviceMemory 相同：物理内存取最近的 2 的幂（GB），范围 0.25–32。
    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    assert ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    mb = status.ullTotalPhys // (1024 * 1024)
    lower = 1
    while lower * 2 <= mb:
        lower *= 2
    approx = lower if mb - lower <= lower * 2 - mb else lower * 2
    value = min(32.0, max(0.25, approx / 1024))
    return int(value) if value == int(value) else value


def gpu_profile_0():
    data = ROOT / 'data' / 'gpu_profiles_150.json'
    if data.exists():
        table = json.loads(data.read_text(encoding='utf-8'))['windows']
        entry = next(p for p in table if p['index'] == 0)
        assert entry['renderer'] == INTEL0['renderer'] and entry['vendor'] == INTEL0['vendor'], entry
        return {'vendor': entry['vendor'], 'renderer': entry['renderer']}
    return dict(INTEL0)


def snapshot(directory):
    # 内核目录不应被改动（debug.log 是浏览器自己的启动日志，不计）
    return sorted((str(p.relative_to(directory)), p.stat().st_size, p.stat().st_mtime_ns)
                  for p in directory.rglob('*') if p.is_file() and p.name != 'debug.log')


def check_url(expected=None, raw_hash=None):
    url = (CHECK / 'index.html').resolve().as_uri()
    if raw_hash is not None:
        return url + raw_hash
    if expected is not None:
        return url + '#e=' + b64url(json.dumps(expected, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    return url


# 在 fp.ps1 的作用域里（test_launcher 的探针）取启动器真实的 Get-FpLaunchPlan，再用 fp-ui.ps1 里真实的
# Get-UiCheckUrl（从语法树取出，不启动服务）算出界面「体检」会打开的网址。
PLAN_CODE = r'''
$ast = [System.Management.Automation.Language.Parser]::ParseFile('%s', [ref]$null, [ref]$null)
$fn = $ast.Find({ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -ceq 'Get-UiCheckUrl' }, $true)
. ([scriptblock]::Create($fn.Extent.Text))
$plan = Get-FpLaunchPlan -Name '%s'
[ordered]@{ Args = $plan.Args; Engine = $plan.Engine.Id; Url = (Get-UiCheckUrl $plan.Expected) }
'''


@contextlib.contextmanager
def launcher_plans(kernel_dir, version, profiles):
    """profiles: { 环境名: fingerprint.json }。临时安装目录（名字带空格、# 和中文，体检页网址要转义）里放 fp.ps1、data\\、
    check\\、ui\\css\\tokens.css 和扩展；chromium-privacy-150 是假目录（占位 chrome.exe，从不执行），版本清单和语言包名
    与真实内核相同。产出 { 环境名: (内核参数, Expected, 体检页网址) 或 (None, 错误类别, 错误信息) }，浏览器在这个目录
    还在时打开网址；内核参数去掉了 --user-data-dir / --load-extension（由 Browser 换成自己的临时目录和扩展副本）。"""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_launcher import case, install_wrapper, make_engine, probe
    locales = sorted(p.stem for p in (kernel_dir / 'locales').glob('*.pak'))
    with tempfile.TemporaryDirectory(prefix='fp-selfcheck 安装 #') as directory:
        root = Path(directory).resolve()
        make_engine(root, 'chromium')
        make_engine(root, 'chromium-privacy-150', locales=locales, version=version)
        shutil.copy2(ROOT / 'fp.ps1', root / 'fp.ps1')
        for folder in ('extensions', 'data', 'check'):
            shutil.copytree(ROOT / folder, root / folder, ignore=shutil.ignore_patterns('_metadata'))
        (root / 'ui' / 'css').mkdir(parents=True)
        shutil.copy2(ROOT / 'ui' / 'css' / 'tokens.css', root / 'ui' / 'css' / 'tokens.css')
        install_wrapper(root)
        cases = []
        for name, cfg in profiles.items():
            (root / 'profiles' / name).mkdir(parents=True)
            (root / 'profiles' / name / 'fingerprint.json').write_text(json.dumps(cfg), encoding='utf-8')
            cases.append(case(name, op='eval', name=None, code=PLAN_CODE % (ROOT / 'fp-ui.ps1', name)))
        results = probe(root, cases)
        page = (root / 'check' / 'index.html').as_uri() + '#e='
        out = {}
        for name in profiles:
            r = results[name]
            if not r['ok']:
                out[name] = (None, r['code'], r['message'])
                continue
            value = r['value']
            assert value['Engine'] == 'chromium-privacy-150', value
            url, encoded = value['Url'], value['Url'][len(page):]
            assert url.startswith(page) and re.fullmatch(r'[A-Za-z0-9_-]+', encoded), (url, page)
            expected = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)).decode('utf-8'))
            switches = [a for a in value['Args'] if not a.startswith(('--user-data-dir=', '--load-extension='))]
            assert len(switches) == len(value['Args']) - 2 and not any(re.search(r'[\s"]', a) for a in switches), value['Args']
            out[name] = (switches, expected, url)
        yield out


# 用替身替换 navigator.clipboard.writeText 后点「复制报告」，测试不会写入本机剪贴板
COPY_GLUE = r'''(async () => {
  let text = null;
  Object.defineProperty(navigator.clipboard, 'writeText', { configurable: true, value: async (t) => { text = t; } });
  document.getElementById('fp-copy').click();
  for (let i = 0; i < 50 && text === null; i++) await new Promise((r) => setTimeout(r, 20));
  await new Promise((r) => setTimeout(r, 20));
  return { text, status: document.getElementById('fp-status').textContent };
})()'''


def statuses(state):
    return {r['id']: r['status'] for r in state['report']}


def describe(state, ids=None):
    return '; '.join(f'{r["id"]}={r["status"]}（{r["detail"]}）' for r in state['report']
                     if ids is None or r['id'] in ids)


def kernel_runs(kernel_dir):
    chrome = kernel_dir / 'chrome.exe'
    before = snapshot(kernel_dir)
    version = kernel_version(kernel_dir)
    cpu = 8 if (os.cpu_count() or 8) >= 8 else os.cpu_count()
    memory = memory_bucket()
    expected = {'v': 1, 'engine': {'id': kernel_dir.name, 'version': version, 'naturalMode': True},
                'platform': 'windows', 'brand': 'Chrome', 'fullVersion': version, 'lang': 'en-US',
                'acceptLanguage': ['en-US', 'en'], 'timezone': 'America/New_York', 'hardwareConcurrency': cpu,
                'deviceMemory': memory, 'canvas': 'natural', 'text': {'contrast': 0.66, 'gamma': 1.6}, 'gpu': 'real',
                'webgl': None, 'localProxy': ''}
    # 参数和预期值都来自启动器本身（fp.ps1 Get-FpLaunchPlan + fp-ui.ps1 Get-UiCheckUrl），不是复刻
    base = dict(seed=24680, platform='windows', brand='Chrome', timezone='America/New_York', lang='en-US',
                hardwareConcurrency=cpu, textContrast=0.66, textGamma=1.6, gpu='real', fullVersion='engine')
    wrong = 'America/New_Yrok'
    with launcher_plans(kernel_dir, version, {
            'a': base, 'b-intel': dict(base, seed=26000, gpu='seed'), 'b-nvidia': dict(base, seed=26005, gpu='seed'),
            'c': dict(base, timezone=wrong)}) as plans:
        kernel_cases(chrome, plans, expected, wrong)
    after = snapshot(kernel_dir)
    assert before == after, '内核目录被改动了'
    print('内核目录没有变化，浏览器已全部关闭，临时目录已删除')


def kernel_cases(chrome, plans, expected, wrong):
    switches, got_expected, url = plans['a']
    assert got_expected == expected, f'启动器的 Expected 与约定不同：{got_expected}'
    # 拼错的时区：启动器拒绝启动（内核会悄悄回落），下面 (c) 直接把它传给内核
    assert plans['c'][0] is None and plans['c'][1] == 'INVALID_CONFIG' and '内核不认识' in plans['c'][2], plans['c']

    # (a) 一致的自然模式环境，gpu real
    assert '--disable-spoofing=canvas,audio,clientrects,gpu' in switches, switches
    assert f'--fingerprint-brand-version={expected["fullVersion"]}' in switches, switches
    with Browser(chrome, switches, url, extension=True) as browser:
        state = browser.wait_check()
        got = statuses(state)
        assert 'warn' not in got.values(), f'一致的环境出现 warn：{describe(state)}'
        must_ok = [r for r in RULE_IDS if r not in ('gpu.vendorMatch', 'fonts.case', 'fonts.cjkLang', 'voices.lang')]
        bad = [r for r in must_ok if got[r] != 'ok']
        assert not bad, f'应为 ok：{describe(state, bad)}'
        assert got['fonts.cjkLang'] == 'na', describe(state, ['fonts.cjkLang'])
        observed = state['observed']
        adapter = (observed.get('webgpu') or {}).get('default')
        assert adapter, f'WebGPU 没有适配器，无法完成显卡比对：{observed.get("webgpu")}，{observed.get("errors")}'
        assert got['gpu.vendorMatch'] == 'ok', describe(state, ['gpu.vendorMatch'])
        host_family = adapter['vendor'].lower()
        # 重载一次并记录网络请求：只允许本地文件、blob 和 data
        browser.cdp.call('Network.enable')
        browser.cdp.evaluate('window.__fpOld = 1')
        browser.cdp.call('Page.reload', {'ignoreCache': True})
        again = browser.wait_check()
        while True:
            before_count = len(browser.cdp.events)
            browser.cdp.pump()
            if len(browser.cdp.events) == before_count:
                break
        urls = [ev['params']['request']['url'] for ev in browser.cdp.events
                if ev.get('method') == 'Network.requestWillBeSent']
        assert urls, '没有记录到任何请求，网络监听没有生效'
        remote = [u for u in urls if not u.startswith(('file:', 'blob:', 'data:'))]
        assert not remote, f'自检页发出了网络请求：{remote}'
        assert any(u.endswith('/check/check.js') for u in urls) and any(u.endswith('/ui/css/tokens.css') for u in urls), urls
        assert statuses(again) == got, f'重载后结果不同：{describe(again)}'
        copied = browser.cdp.evaluate(COPY_GLUE)
        report = json.loads(copied['text'])
        assert report['format'] == 'fingerprint-browser.selfcheck' and report['version'] == 1, report.keys()
        assert report['report'] == again['report'] and report['expected'] == expected, '复制的报告与页面结果不同'
        assert copied['status'] == '报告已复制到剪贴板', copied['status']
    print(f'内核 (a) 启动器的参数（自然模式 + gpu real + brand-version {expected["fullVersion"]} + America/New_York + en-US）'
          f'和体检网址（安装目录名带空格、#、中文）：没有 warn；重载后 {len(urls)} 个请求都是 file:/blob:/data:；「复制报告」给出完整 JSON')

    # (b) gpu seed，种子 % 13 == 0 → Intel 档；本机若本身是 Intel 显卡，改用 NVIDIA 档（余数 5）以保证厂商不同
    key, profile, seed = ('b-intel', gpu_profile_0(), 26000) if host_family != 'intel' else \
        ('b-nvidia', {'vendor': 'Google Inc. (NVIDIA)', 'renderer': RTX4060L}, 26005)
    seeded_switches, seeded, seeded_url = plans[key]
    assert seeded == dict(expected, gpu='seed', webgl=profile), f'启动器的 webgl 档案不是 {profile}：{seeded}'
    assert '--disable-spoofing=canvas,audio,clientrects' in seeded_switches and f'--fingerprint={seed}' in seeded_switches, seeded_switches
    with Browser(chrome, seeded_switches, seeded_url, extension=True) as browser:
        state = browser.wait_check()
        got = statuses(state)
        assert got['gpu.vendorMatch'] == 'warn', describe(state, ['gpu.vendorMatch'])
        assert got['gpu.expected'] == 'ok', describe(state, ['gpu.expected'])
        others = [r for r, s in got.items() if s == 'warn' and r != 'gpu.vendorMatch']
        assert not others, f'除 gpu.vendorMatch 外不应有 warn：{describe(state, others)}'
    print(f'内核 (b) gpu seed、种子 {seed}（% 13 = {seed % 13}）：gpu.vendorMatch = warn，gpu.expected = ok')

    # (c) 拼错的时区：启动器拒绝；直接传给内核、预期写同一个值时 tz.fallback 为 warn
    typo = dict(expected, timezone=wrong)
    typo_switches = [f'--timezone={wrong}' if a.startswith('--timezone=') else a for a in switches]
    assert typo_switches != switches
    with Browser(chrome, typo_switches, check_url(typo), extension=True) as browser:
        state = browser.wait_check()
        got = statuses(state)
        assert got['tz.fallback'] == 'warn', describe(state, ['tz.fallback'])
        assert state['observed']['intl']['timeZone'] != wrong
        others = [r for r, s in got.items() if s == 'warn' and r != 'tz.fallback']
        assert not others, f'除 tz.fallback 外不应有 warn：{describe(state, others)}'
    print(f'内核 (c) 时区 {wrong}：启动器拒绝（INVALID_CONFIG）；直接传给内核时 tz.fallback = warn（网页看到 {state["observed"]["intl"]["timeZone"]}）')

    # (d) 不带预期值：只显示采集结果，所有比对项都是 na
    with Browser(chrome, switches, check_url(), extension=True) as browser:
        state = browser.wait_check()
        got = statuses(state)
        bad = [r for r in RULE_IDS if got[r] != 'na']
        assert not bad, f'没有预期值时应为 na：{describe(state, bad)}'
        assert state.get('expected') is None and state['observed'], describe(state)
    print(f'内核 (d) 不带 #e=：{len(RULE_IDS)} 项都是 na，只显示采集结果')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--chrome', type=Path, help='跑纯函数用例的浏览器（默认隐私内核，没有就用本机 Chrome）')
    parser.add_argument('--kernel', type=Path, default=KERNEL_DIR, help='隐私内核目录')
    parser.add_argument('--skip-kernel', action='store_true', help='不跑真实内核部分')
    options = parser.parse_args()
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    static_checks()
    kernel = options.kernel / 'chrome.exe'
    chrome = options.chrome or (kernel if kernel.exists() else SYSTEM_CHROME)
    if not chrome.exists():
        raise SystemExit(f'找不到浏览器：{chrome}（用 --chrome 指定）')
    unit_tests(chrome.resolve())
    if options.skip_kernel:
        print('按 --skip-kernel 跳过真实内核部分')
    elif kernel.exists():
        kernel_runs(options.kernel.resolve())
    else:
        print(f'没有 {kernel}：跳过真实内核部分')
    print('自检页测试全部通过')


if __name__ == '__main__':
    main()
