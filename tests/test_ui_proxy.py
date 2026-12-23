"""Tests for environments with their own proxy (remoteProxy), through the interface's local service: storing it, opening an
environment, and "检测代理". The relay is the real FingerprintProxy.exe (the RELAY_TEST build, see test_relay.py); the upstream
proxies, the two web sites it asks for the exit address and the browser are made up and run on 127.0.0.1.

Requires: pip install cryptography
"""
import base64
import ctypes
import ctypes.wintypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_relay import LOGIN, Browser, Proxy, Server, build, dead_port, make_certificate, take, web_site, echo_site  # noqa: E402
from test_ui_server import FILES, Fixture, Service, env_for, lines, make_install, synthetic_net  # noqa: E402
from test_launcher import SOURCE, launch_args  # noqa: E402

USER, PASSWORD = LOGIN
GEO, TRACE = 'ipinfo.io:443', 'www.cloudflare.com:443'
PROBE = TRACE  # the launcher asks the proxy for this address first (fp.ps1 $FpProbeTarget)
BASE = dict(platform='windows', brand='Chrome', timezone='UTC', lang='en-US')


def unprotect(value):
    """What Windows gives back for a stored password (current user, the launcher's entropy)."""
    class Blob(ctypes.Structure):
        _fields_ = [('size', ctypes.wintypes.DWORD), ('data', ctypes.POINTER(ctypes.c_char))]
    assert value.startswith('dpapi:'), value
    raw = base64.b64decode(value[6:], validate=True)
    entropy = b'FingerprintBrowser.RemoteProxy.v1'
    source, salt, out = Blob(len(raw), ctypes.create_string_buffer(raw, len(raw))), Blob(len(entropy), ctypes.create_string_buffer(entropy, len(entropy))), Blob()
    assert ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(source), None, ctypes.byref(salt), None, None, 1, ctypes.byref(out)), ctypes.GetLastError()
    text = ctypes.string_at(out.data, out.size).decode('utf-8')
    ctypes.windll.kernel32.LocalFree(out.data)
    return text


def relays(root):
    """Command lines of the relays started from this install directory that are still running."""
    code = "[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; Get-CimInstance Win32_Process -Filter \"Name='FingerprintProxy.exe'\" | ForEach-Object { $_.CommandLine }"
    r = subprocess.run(['powershell.exe', '-NoProfile', '-Command', code], capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
    return [line for line in r.stdout.decode('utf-8').splitlines() if str(root).lower() in line.lower()]


def stored(t):
    """createProfile / updateProfile / listProfiles / exportProfiles / importProfiles with the three fields."""
    svc, fx = t.svc, t.fx
    address = 'http://gate.example.com:8000'

    def file(name='代理'):
        return fx.config(name)
    made = svc.ok('createProfile', dict(BASE, name='代理', seed='101', remoteProxy=address, remoteProxyUser=USER, remoteProxyPassword=PASSWORD))
    cfg = file()
    assert (cfg['remoteProxy'], cfg['remoteProxyUser'], unprotect(cfg['remoteProxyPassword'])) == (address, USER, PASSWORD), cfg
    assert PASSWORD not in fx.raw('代理').decode('utf-8')
    for view in (made, next(p for p in svc.ok('listProfiles') if p['name'] == '代理')):
        assert view['remoteProxy'] == address and view['remoteProxyUser'] == USER and view['hasRemoteProxyPassword'] is True and view['exit'] is None, view
        assert 'remoteProxyPassword' not in view and 'dpapi' not in json.dumps(view), view
    # Two passwords encrypted alike would tell which environments share one
    first = cfg['remoteProxyPassword']
    svc.ok('updateProfile', '代理', {'remoteProxyPassword': PASSWORD})
    assert file()['remoteProxyPassword'] != first and unprotect(file()['remoteProxyPassword']) == PASSWORD
    # Left out: kept. The password belongs to the login, not to the address
    kept = file()['remoteProxyPassword']
    svc.ok('updateProfile', '代理', {'remoteProxy': 'socks5://[2001:db8::1]:1080', 'remoteProxyUser': 'other'})
    assert (file()['remoteProxy'], file()['remoteProxyUser'], file()['remoteProxyPassword']) == ('socks5://[2001:db8::1]:1080', 'other', kept)
    # null / '' delete; without a login no password stays behind, without an address no login
    for gone in (None, ''):
        svc.ok('updateProfile', '代理', {'remoteProxyPassword': gone})
        assert 'remoteProxyPassword' not in file() and file()['remoteProxyUser'] == 'other'
        svc.ok('updateProfile', '代理', {'remoteProxyPassword': 'x'})
        svc.ok('updateProfile', '代理', {'remoteProxyUser': gone})
        assert not {'remoteProxyUser', 'remoteProxyPassword'} & set(file()) and file()['remoteProxy']
        svc.ok('updateProfile', '代理', {'remoteProxyUser': 'u', 'remoteProxyPassword': 'x'})
        view = svc.ok('updateProfile', '代理', {'remoteProxy': gone})
        assert not {'remoteProxy', 'remoteProxyUser', 'remoteProxyPassword'} & set(file()) and view['hasRemoteProxyPassword'] is False, file()
        svc.ok('updateProfile', '代理', {'remoteProxy': address, 'remoteProxyUser': 'other', 'remoteProxyPassword': 'x'})
    # Changing to a port on this computer drops the proxy in the same patch, and back; both at once is refused
    before = fx.raw('代理')
    err = svc.error(400, 'updateProfile', '代理', {'localProxy': 'http://127.0.0.1:7890'})
    assert list(err['fields']) == ['remoteProxy'] and '只能用一个' in err['message'] and fx.raw('代理') == before, err
    svc.ok('updateProfile', '代理', {'localProxy': 'http://127.0.0.1:7890', 'remoteProxy': None})
    assert not {'remoteProxy', 'remoteProxyUser', 'remoteProxyPassword'} & set(file()) and file()['localProxy']
    svc.ok('updateProfile', '代理', {'localProxy': None, 'remoteProxy': address, 'remoteProxyUser': USER, 'remoteProxyPassword': PASSWORD})
    before = fx.raw('代理')
    secret_url = 'http://alice:S3CRET@gate.example.com:8000'
    for patch, field in (({'remoteProxy': secret_url}, 'remoteProxy'), ({'remoteProxy': 'gate.example.com:8000'}, 'remoteProxy'), ({'remoteProxy': 5}, 'remoteProxy'),
                         ({'remoteProxy': 'ftp://x:1'}, 'remoteProxy'), ({'remoteProxyUser': 'a:b'}, 'remoteProxyUser'), ({'remoteProxyUser': 'a\nb'}, 'remoteProxyUser'),
                         ({'remoteProxyUser': 'x' * 256}, 'remoteProxyUser'), ({'remoteProxyPassword': 'a\tb'}, 'remoteProxyPassword'),
                         ({'remoteProxyPassword': '甲' * 86}, 'remoteProxyPassword'), ({'remoteProxyPassword': 5}, 'remoteProxyPassword'),
                         ({'remoteProxyPassword': ['x']}, 'remoteProxyPassword'), ({'remoteProxyPassword': '\ud800'}, 'remoteProxyPassword')):
        err = svc.error(400, 'updateProfile', '代理', patch)
        assert list(err['fields']) == [field] and 'S3CRET' not in json.dumps(err), (patch, err)
        assert fx.raw('代理') == before, patch
    for fields, field in (({'remoteProxyUser': 'u'}, 'remoteProxy'), ({'remoteProxyPassword': 'p'}, 'remoteProxy'),
                          ({'remoteProxy': address, 'remoteProxyPassword': 'p'}, 'remoteProxyUser'), ({'remoteProxy': address, 'localProxy': 'http://127.0.0.1:1'}, 'remoteProxy')):
        err = svc.error(400, 'createProfile', dict(BASE, name='不建', seed='102', **fields))
        assert list(err['fields']) == [field] and not (fx.profiles / '不建').exists(), (fields, err)
    # However the request spells it, the script only ever sees the encrypted value; other text that looks like it stays as it is
    odd = '引号" 反斜杠\\ 斜杠/ 😀 é'
    note = '"remoteProxyPassword": "只是备注"'
    body = ('{"args" : ["代理", {"note": %s, "\\u0072emoteProxyPassword"\n:\t%s , "group":"组" }]}' % (json.dumps(note), json.dumps(odd))).encode('utf-8')
    status, view, _ = svc.api('updateProfile', body=body)
    assert status == 200 and unprotect(file()['remoteProxyPassword']) == odd and file()['note'] == note and file()['group'] == '组', (status, view)
    # A password as long as allowed; one that looks like a stored value is still only a password
    for value in ('x' * 255, 'dpapi:' + 'QUJD' * 8):
        svc.ok('updateProfile', '代理', {'remoteProxyPassword': value})
        assert unprotect(file()['remoteProxyPassword']) == value
    # Written by hand with the login in the address: the launcher refuses it, the interface never gets to see it
    fx.write('手改', dict(BASE, seed=103, remoteProxy=secret_url, remoteProxyPassword='plain'))
    view = next(p for p in svc.ok('listProfiles') if p['name'] == '手改')
    assert view['remoteProxy'] == 'http://***' and view['hasRemoteProxyPassword'] is True and 'S3CRET' not in json.dumps(view), view
    err = svc.error(400, 'launchProfile', '手改')
    assert err['code'] == 'INVALID_CONFIG' and 'S3CRET' not in err['message'] and 'plain' not in err['message'], err
    # In any other wrong form as well; a mere typing mistake is shown as it is
    for value, shown in (('socks5://1.2.3.4:8000:user:S3CRET', 'socks5://***'), ('1.2.3.4:8000:user:S3CRET', '***'), (['http://user:S3CRET@1.2.3.4:8000'], 'http://***'), ({'password': 'S3CRET'}, '***'),
                         ('http://gate.example.com:70000', 'http://gate.example.com:70000'), ('gate.example.com', 'gate.example.com'), ('', '')):
        fx.write('手改', dict(BASE, seed=103, remoteProxy=value))
        view = next(p for p in svc.ok('listProfiles') if p['name'] == '手改')
        assert view['remoteProxy'] == shown and 'S3CRET' not in json.dumps(view), (value, view)
    fx.write('手改', dict(BASE, seed=103, remoteProxy=secret_url, remoteProxyPassword='plain'))
    # Export: the address only. Import: opens once the login is filled in again
    svc.ok('updateProfile', '代理', {'remoteProxyUser': USER, 'remoteProxyPassword': PASSWORD})
    content = svc.ok('exportProfiles', ['代理'])['content']
    exported, = json.loads(content)['profiles']
    assert exported['config']['remoteProxy'] == address and not re.search(r'dpapi|remoteProxyUser|remoteProxyPassword"|customer', content.replace(json.dumps(note)[1:-1], '')), content
    for identity in ('regenerate', 'keep'):
        if identity == 'keep':
            content = content.replace('"seed":101', '"seed":104')
        result = svc.ok('importProfiles', content, {'onConflict': 'rename', 'identity': identity})
        new, = result['created']
        assert new['remoteProxy'] == address and new['hasRemoteProxyPassword'] is False and 'remoteProxyUser' not in file(new['name']), (identity, result)
    err = svc.error(400, 'exportProfiles', ['手改'])
    assert err['code'] == 'INVALID_CONFIG' and 'S3CRET' not in err['message'] and 'plain' not in err['message'], err
    assert not lines(fx.file('TEST_LAUNCHES'))
    return ('the proxy, its login and its password are stored separately, the password only as Windows encrypted it for this user (before the script sees it); '
            'the interface and exports never get it back; no login stays behind without its proxy')


def opening(t):
    """launchProfile: the relay logs in first; the rest of the interface keeps working meanwhile."""
    svc, fx, root = t.svc, t.fx, t.root
    launches = fx.file('TEST_LAUNCHES')

    def browsers():
        return [e for e in map(json.loads, lines(launches)) if e['FilePath'].endswith('chrome.exe')]
    slow = [0]

    class Slow(Proxy):
        def serve(self, sock, number):
            time.sleep(slow[0])
            super().serve(sock, number)
    up = Slow('socks5', t.sites, login=LOGIN)
    fields = dict(remoteProxy=f'socks5://127.0.0.1:{up.port}', remoteProxyUser=USER, remoteProxyPassword=PASSWORD)
    for name, seed in (('甲', 201), ('乙', 202)):
        svc.ok('createProfile', dict(BASE, name=name, seed=str(seed), **fields))
    slow[0] = 4
    done = {}

    def launch(name, *args):
        started = time.monotonic()
        done[name] = svc.api('launchProfile', name, *args)[:2] + (time.monotonic() - started,)
    threads = [threading.Thread(target=launch, args=('甲', {'url': 'https://example.invalid/a'})), threading.Thread(target=launch, args=('乙',))]
    for thread in threads:
        thread.start()
        time.sleep(.5)
    waits = []
    while any(thread.is_alive() for thread in threads):  # the service answers other requests while both proxies take their time
        started = time.monotonic()
        assert svc.ok('listRunning') == []
        waits.append(time.monotonic() - started)
        time.sleep(.1)
    assert len(waits) > 10 and sorted(waits)[len(waits) // 2] < .5 and max(waits) < 2, waits
    slow[0] = 0
    for name in ('甲', '乙'):
        status, value, took = done[name]
        assert status == 200 and value['name'] == name and took > 3.5, (name, done[name])
    opened = {re.search(r'profiles\\(.)\\data', e['Arguments'][1]).group(1): e['Arguments'] for e in browsers()}
    assert set(opened) == {'甲', '乙'}, opened
    for name, args in opened.items():
        port = int(re.search(r'^--proxy-server=socks5://127\.0\.0\.1:(\d+)$', '\n'.join(args), re.M).group(1))
        want = launch_args(root, name, fx.config(name), 'chromium-privacy-150', ['https://example.invalid/a'] if name == '甲' else ())
        assert args == [a.replace(':54321', f':{port}') for a in want], (args, want)
        b = Browser(t.exes['chrome'], fx.profiles / name / 'data', port)
        t.started.append(b)
        s, code = b.open('echo.test', 443)
        s.sendall(b'through')
        assert code == 0 and take(s, 7) == b'through' and up.seen[-1][:2] == ('echo.test:443', LOGIN)
    # Nobody else on this computer can read the login from a command line, and it is not in any file or output
    text = '\n'.join(relays(root)) + launches.read_text('utf-8') + '\n'.join(svc.lines)
    assert len(relays(root)) == 2 and PASSWORD not in text and USER not in text and 'dpapi' not in text, text
    for file in root.rglob('*'):
        if file.is_file() and file.suffix in ('.json', '.txt', '.jsonl', '.log', '') and 'chromium' not in file.parts[len(root.parts)]:
            assert PASSWORD.encode() not in file.read_bytes(), file
    # The other one is running with the same login: said when this one opens
    fx.running('乙')
    assert svc.ok('launchProfile', '甲')['warnings'] == ['与正在运行的「乙」用同一个代理账号，出口可能相同']
    fx.running()
    # Refused: why, and nothing is opened or left running
    count = len(browsers())
    before = len(relays(root))
    svc.ok('updateProfile', '甲', {'remoteProxyPassword': 'wrong'})
    err = svc.error(409, 'launchProfile', '甲')
    assert err['code'] == 'PROXY_DOWN' and err['message'] == f'代理 127.0.0.1:{up.port} 拒绝了账号或密码。没有打开：失效即断网，不会改走系统代理', err
    svc.ok('updateProfile', '甲', {'remoteProxy': f'http://127.0.0.1:{up.port}', 'remoteProxyPassword': PASSWORD})
    err = svc.error(409, 'launchProfile', '甲')
    assert '是 SOCKS5 代理，不是 HTTP：请把类型改成 SOCKS5' in err['message'], err
    svc.ok('updateProfile', '甲', {'remoteProxy': f'http://127.0.0.1:{dead_port()}'})
    assert '连不上代理' in svc.error(409, 'launchProfile', '甲')['message']
    # The proxy lets us in but cannot reach the test site: opens, with a warning
    down = Proxy('http', {}, login=LOGIN)
    svc.ok('updateProfile', '甲', {'remoteProxy': f'http://127.0.0.1:{down.port}'})
    assert svc.ok('launchProfile', '甲')['warnings'] == [f'代理 127.0.0.1:{down.port} 能登录，但没能连到测试网站（HTTP 502）：这个节点可能暂时不可用。环境已打开，网页可能暂时打不开']
    count += 1
    # Already running, or a bad configuration: the proxy is not even asked
    svc.ok('updateProfile', '甲', {'remoteProxy': f'socks5://127.0.0.1:{up.port}'})
    asked = up.count
    fx.running('甲')
    assert svc.error(409, 'launchProfile', '甲')['code'] == 'RUNNING'
    fx.running()
    cfg = fx.config('甲')
    fx.write('甲', cfg | {'lang': 'zz-ZZ'})
    assert svc.error(400, 'launchProfile', '甲')['code'] == 'INVALID_CONFIG'
    fx.write('甲', cfg | {'remoteProxyPassword': 'dpapi:' + 'QUJD' * 20})  # encrypted on another computer
    err = svc.error(400, 'launchProfile', '甲')
    assert err['code'] == 'INVALID_CONFIG' and '解不开' in err['message'], err
    fx.write('甲', cfg)
    assert up.count == asked and len(browsers()) == count
    # Changed while its proxy was still being logged in to: that login is not used
    slow[0] = 2
    thread = threading.Thread(target=launch, args=('甲',))
    thread.start()
    time.sleep(1)
    svc.ok('updateProfile', '甲', {'remoteProxyUser': 'somebody-else'})
    thread.join()
    slow[0] = 0
    status, value, _ = done['甲']
    assert status == 409 and value['error']['code'] == 'PROXY_DOWN' and '刚刚改过' in value['error']['message'] and len(browsers()) == count, value
    time.sleep(1)
    now = relays(root)
    assert len(now) == before + 1, ('refused openings leave no relay behind', now)  # + the one opened with a warning, still waiting for its browser
    # Through the system proxy, when one is on
    front = Proxy('http', {'far.test:1080': up.port})
    fx.file('TEST_NET').write_text(json.dumps(synthetic_net(system=True, ProxyServer=f'127.0.0.1:{front.port}')), encoding='utf-8')
    svc.ok('updateProfile', '乙', {'remoteProxy': 'socks5://far.test:1080'})
    svc.ok('launchProfile', '乙')
    assert front.seen and front.seen[0][0] == 'far.test:1080' and up.seen[-1][:2] == (PROBE, LOGIN), (front.seen, up.seen[-1])
    # Without the relay program: says to install again
    (root / 'FingerprintProxy.exe').rename(root / 'away.exe')
    assert '缺少代理转发程序' in svc.error(409, 'launchProfile', '乙')['message']
    (root / 'away.exe').rename(root / 'FingerprintProxy.exe')
    return ('opening logs in to the proxy first and puts only the relay port on the browser\'s command line; meanwhile the interface keeps answering; refusals say why, '
            'open nothing and leave no relay; the login is on no command line, in no file and in no output')


def checking(t):
    """checkProxy: where the traffic comes out, remembered per environment."""
    svc, fx = t.svc, t.fx
    pages = {'heads': [], 'ipinfo.io': (200, json.dumps({'ip': '198.51.100.7', 'city': 'São\u0007 Paulo', 'region': 'SP', 'country': 'BR', 'org': 'AS1 ' + 'x' * 200,
                                                        'timezone': 'America/Sao_Paulo', 'loc': '1,2'})),
             'www.cloudflare.com': (200, 'fl=1\nip=198.51.100.7\nts=1\nloc=BR\n')}
    web = Server(web_site(pages), tls=t.tls)
    sites = {GEO: web.port, TRACE: web.port}
    up = Proxy('http', sites, login=LOGIN)
    address = f'http://127.0.0.1:{up.port}'
    now = time.time() * 1000
    given = {'remoteProxy': address, 'remoteProxyUser': USER, 'remoteProxyPassword': PASSWORD}
    result = svc.ok('checkProxy', given)
    assert list(result) == ['ip', 'country', 'region', 'city', 'org', 'timezone', 'checkedAt', 'ms', 'via', 'rotating', 'previous'], list(result)  # as the mock (rules())
    assert result == {'ip': '198.51.100.7', 'country': 'BR', 'region': 'SP', 'city': 'São  Paulo', 'org': ('AS1 ' + 'x' * 200)[:100], 'timezone': 'America/Sao_Paulo',
                      'checkedAt': result['checkedAt'], 'ms': result['ms'], 'via': '', 'rotating': False, 'previous': None}, result
    assert abs(result['checkedAt'] - now) < 60000 and 0 <= result['ms'] < 20000
    assert all('FingerprintBrowser' not in h and USER not in h for h in pages['heads']), pages['heads']  # nothing tells the sites who asks
    # A saved environment: by name alone, or with changes that are not saved yet; the saved password is used when none is given
    svc.ok('createProfile', dict(BASE, name='丙', seed='301', **given))
    result = svc.ok('checkProxy', {'name': '丙'})
    saved = json.loads((fx.profiles / '丙' / 'exit.json').read_text('utf-8'))
    digest = hashlib.sha256(f'{address}|{USER}'.encode()).hexdigest().upper()  # which proxy it was, without naming the login
    assert saved['ip'] == '198.51.100.7' and saved['proxy'] == digest and PASSWORD not in json.dumps(saved) and USER not in json.dumps(saved), saved

    def exit_of(name='丙'):
        return next(p for p in svc.ok('listProfiles') if p['name'] == name)['exit']
    assert exit_of() == {k: result[k] for k in ('ip', 'country', 'region', 'city', 'org', 'timezone', 'checkedAt')}, exit_of()
    pages['www.cloudflare.com'] = (200, 'ip=198.51.100.99\nloc=BR\n')
    pages['ipinfo.io'] = (200, json.dumps({'ip': '198.51.100.8', 'country': 'JP', 'timezone': 'Asia/Tokyo'}))
    again = svc.ok('checkProxy', {'name': '丙', 'remoteProxy': address, 'remoteProxyUser': USER})
    assert again['rotating'] is True and again['previous'] == {k: result[k] for k in again['previous']} and again['previous']['ip'] == '198.51.100.7', again
    assert (again['ip'], again['country'], again['city'], again['timezone']) == ('198.51.100.8', 'JP', '', 'Asia/Tokyo') and exit_of()['ip'] == '198.51.100.8'
    # Something else than what is saved: not remembered for this environment
    other = Proxy('socks5', sites, login=('x', 'y'))
    result = svc.ok('checkProxy', {'name': '丙', 'remoteProxy': f'socks5://127.0.0.1:{other.port}', 'remoteProxyUser': 'x', 'remoteProxyPassword': 'y'})
    assert result['previous'] is None and exit_of()['ip'] == '198.51.100.8' and json.loads((fx.profiles / '丙' / 'exit.json').read_text('utf-8'))['proxy'] == digest
    # The exit belongs to that proxy and login: gone once either changes, back when it is changed back
    svc.ok('updateProfile', '丙', {'remoteProxyUser': 'new-session'})
    assert exit_of() is None
    svc.ok('updateProfile', '丙', {'remoteProxyUser': USER})
    assert exit_of()['ip'] == '198.51.100.8'
    for broken in ('', '[]', '{"proxy": 5}', json.dumps({'proxy': digest, 'ip': 5, 'checkedAt': 1})):
        (fx.profiles / '丙' / 'exit.json').write_text(broken, encoding='utf-8')
        assert exit_of() is None, broken
    # One of the two sites does not answer, or gives nonsense: what the other one knows
    pages['ipinfo.io'] = (429, 'too many requests')
    result = svc.ok('checkProxy', {'name': '丙'})
    assert (result['ip'], result['country'], result['timezone'], result['rotating']) == ('198.51.100.99', 'BR', '', None), result
    pages['ipinfo.io'] = (200, json.dumps({'ip': 'x', 'country': 'nope', 'timezone': '../x'}))
    pages['www.cloudflare.com'] = (200, 'ip=2001:db8::5\nloc=zz\n')
    result = svc.ok('checkProxy', {'name': '丙'})
    assert (result['ip'], result['country'], result['timezone']) == ('2001:db8::5', '', ''), result
    pages['ipinfo.io'] = (200, json.dumps({'ip': '198.51.100.8', 'country': 'JP', 'timezone': 'Asia/Tokyo'}))
    assert svc.ok('checkProxy', {'name': '丙'})['rotating'] is None  # IPv4 and IPv6 of the same exit
    pages['ipinfo.io'] = pages['www.cloudflare.com'] = (200, 'hello')
    err = svc.error(409, 'checkProxy', {'name': '丙'})
    assert err['code'] == 'PROXY_DOWN' and '没有给出结果' in err['message'], err
    # A port on this computer works the same way, without a login and never through the system proxy
    pages['ipinfo.io'] = (200, json.dumps({'ip': '198.51.100.8', 'country': 'JP', 'timezone': 'Asia/Tokyo'}))
    pages['www.cloudflare.com'] = (200, 'ip=198.51.100.8\nloc=JP\n')
    local = Proxy('http', sites)
    fx.file('TEST_NET').write_text(json.dumps(synthetic_net(system=True, ProxyServer=f'127.0.0.1:{dead_port()}')), encoding='utf-8')
    svc.ok('createProfile', dict(BASE, name='丁', seed='302', localProxy=f'http://127.0.0.1:{local.port}'))
    assert svc.ok('checkProxy', {'name': '丁'})['country'] == 'JP' and exit_of('丁')['ip'] == '198.51.100.8'
    assert svc.ok('checkProxy', {'localProxy': f'http://127.0.0.1:{local.port}'})['via'] == '' and len(local.seen) == 4
    # Why it does not work
    err = svc.error(409, 'checkProxy', dict(given, remoteProxyPassword='wrong'))
    assert err['code'] == 'PROXY_DOWN' and err['message'] == f'代理 127.0.0.1:{up.port} 拒绝了账号或密码（HTTP 407）', err
    svc.ok('createProfile', dict(BASE, name='戊', seed='303'))
    assert svc.error(400, 'checkProxy', {'name': '戊'})['code'] == 'INVALID_CONFIG'
    assert svc.error(404, 'checkProxy', {'name': '没有'})['code'] == 'NOT_FOUND'
    for target, field in ((None, 'remoteProxy'), ({}, 'remoteProxy'), ({'remoteProxy': 'x'}, 'remoteProxy'), (dict(given, remoteProxyUser='a:b'), 'remoteProxyUser'),
                          ({'localProxy': 'http://10.0.0.1:1'}, 'localProxy'), (dict(given, url='https://example.invalid/'), 'url')):
        assert list(svc.error(400, 'checkProxy', target)['fields']) == [field], target
    # Several at once
    with ThreadPoolExecutor(6) as pool:
        assert all(r['ip'] == '198.51.100.8' for r in pool.map(lambda _: svc.ok('checkProxy', given), range(6)))
    time.sleep(1)
    assert not relays(t.root), 'a finished check leaves no relay behind'
    return ('检测代理 reports address, place, provider and time zone of the exit over the proxy only, notices a proxy that changes it with every connection, remembers it per '
            'environment and forgets it with the proxy; works for unsaved values, saved environments and ports on this computer')


RULE_RUNNER = r'''
'use strict';
const fs = require('fs'), path = require('path'), vm = require('vm');
const [dir, file] = process.argv.slice(2);
const store = {};
global.window = global;
global.localStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } };
global.setTimeout = ((orig) => (fn, ms, ...rest) => orig(fn, 0, ...rest))(global.setTimeout);
for (const f of ['rules.js', 'mock-api.js', 'util.js']) vm.runInThisContext(fs.readFileSync(path.join(dir, f), 'utf8'), { filename: f });
FP.state = {};
const { addresses, users, lines } = JSON.parse(fs.readFileSync(file, 'utf8'));
(async () => {
  const locales = (await FP.api.getChoices()).locales, zones = (await FP.api.getChoices()).timezones;
  await FP.api.checkProxy({ name: '美西-住宅代理' });
  process.stdout.write(JSON.stringify({
    addresses: addresses.map((v) => !!FP.rules.parseRemoteProxy(v)), users: users.map((v) => FP.rules.remoteProxyUser(v)),
    lines: lines.map((v) => { const p = FP.rules.parseProxyText(v); return p && [p.scheme, p.host, p.port, p.user, p.password]; }),
    exit: await FP.api.checkProxy({ name: '美西-住宅代理' }), exitZone: zones.includes('America/Sao_Paulo'),
    langs: ['US', 'JP', 'BR', 'MO', 'IR', 'XX', ''].map((c) => FP.langOfCountry(c, locales)),
    bad: [...'ABCDEFGHIJKLMNOPQRSTUVWXYZ'].flatMap((a) => [...'ABCDEFGHIJKLMNOPQRSTUVWXYZ'].map((b) => FP.langOfCountry(a + b, locales))).filter((l) => l && FP.rules.lang(l, locales)),
  }));
})();
'''
# A proxy as vendors write it, one per line -> scheme, host, port, login, password (None: not recognised)
LINES = [
    ('http://user:pass@1.2.3.4:8000', ['http', '1.2.3.4', 8000, 'user', 'pass']), ('socks5h://u:p%40ss@Gate.Example.com:7000/', ['socks5', 'gate.example.com', 7000, 'u', 'p@ss']),
    ('1.2.3.4:8000:user:pa:ss', ['', '1.2.3.4', 8000, 'user', 'pa:ss']), ('user:pa@ss@gate.example.com:7000', ['', 'gate.example.com', 7000, 'user', 'pa@ss']),
    ('user:pass:gate.example.com:7000', ['', 'gate.example.com', 7000, 'user', 'pass']), ('gate.example.com:7000@user:pass', ['', 'gate.example.com', 7000, 'user', 'pass']),
    (' gate.example.com:7000 ', ['', 'gate.example.com', 7000, '', '']), ('1.2.3.4|8000|user|pa|ss', ['', '1.2.3.4', 8000, 'user', 'pa|ss']),
    ('1.2.3.4\t8000\tuser\tpass', ['', '1.2.3.4', 8000, 'user', 'pass']), ('1.2.3.4:8000 user pass', ['', '1.2.3.4', 8000, 'user', 'pass']),
    ('1.2.3.4, 8000, user, pass', ['', '1.2.3.4', 8000, 'user', 'pass']), ('socks5://1.2.3.4:8000:user:pass{店铺一}', ['socks5', '1.2.3.4', 8000, 'user', 'pass']),
    ('1.2.3.4:8000:user:pass[https://x.example/refresh?a=1]', ['', '1.2.3.4', 8000, 'user', 'pass']), ('[2001:db8::1]:1080:user:pass', ['', '[2001:db8::1]', 1080, 'user', 'pass']),
    ('http://user@h.example:1', ['http', 'h.example', 1, 'user', '']), ('shop1:12345:gate.example.com:7000', ['', 'gate.example.com', 7000, 'shop1', '12345']),
    ('1.2.3.4:8000:user:p@ss', ['', '1.2.3.4', 8000, 'user', 'p@ss']), ('http://u:100%@h.example:80', ['http', 'h.example', 80, 'u', '100%']), ('localhost:7890', ['', 'localhost', 7890, '', '']),
    ('ss://abc', None), ('hello', None), ('1.2.3.4', None), ('1.2.3.4:99999', None), ('', None), ('a:b:c:d', None), ('http://', None), ('1.2.3.400:80', None),
    # an address alone is only a host; without brackets nobody can tell where an IPv6 address ends
    ('2a02:4780:10:1234::1', None), ('::1', None), ('2a02:4780:10:1234:5:6:7:8', None), ('socks5://2a02:4780::1', None), ('2a02:4780:10:1234::1:8080:user:pass', None),
    ('2a02:4780::1 8080 user pass', ['', '[2a02:4780::1]', 8080, 'user', 'pass']), ('cafe:8080:user:pass', ['', 'cafe', 8080, 'user', 'pass']), ('db:8080:user::x', ['', 'db', 8080, 'user', ':x']),
    # logins with separators in them, and logins that are mail addresses
    ('gate.example.com:7000:abc;sessid.7:secret', ['', 'gate.example.com', 7000, 'abc;sessid.7', 'secret']), ('abc;sessid.7:secret:gate.example.com:7000', ['', 'gate.example.com', 7000, 'abc;sessid.7', 'secret']),
    ('abc;sessid.7:se,cret@gate.example.com:7000', ['', 'gate.example.com', 7000, 'abc;sessid.7', 'se,cret']), ('proxy:7000:a,b|c:p;w', ['', 'proxy', 7000, 'a,b|c', 'p;w']),
    ('gate.example.com:7000:user@mail.com:12345', ['', 'gate.example.com', 7000, 'user@mail.com', '12345']), ('socks5://gate.example.com:7000:user@mail.com:12345', ['socks5', 'gate.example.com', 7000, 'user@mail.com', '12345']),
    ('user@mail.com:12345@gate.example.com:7000', ['', 'gate.example.com', 7000, 'user@mail.com', '12345']), ('gate.example.com:7000@user@mail.com:12345', ['', 'gate.example.com', 7000, 'user@mail.com', '12345']),
    ('user@mail.com:12345:gate.example.com:7000', ['', 'gate.example.com', 7000, 'user@mail.com', '12345']), ('1.2.3.4 8000 user@mail.com 12345', ['', '1.2.3.4', 8000, 'user@mail.com', '12345']),
    ('1.2.3.4:8000 user:pass', ['', '1.2.3.4', 8000, 'user', 'pass']), ('1.2.3.4:8000;user:pass', ['', '1.2.3.4', 8000, 'user', 'pass']), ('1.2.3.4:8000|user|pa:ss', ['', '1.2.3.4', 8000, 'user', 'pa:ss']),
    ('gate.example.com:7000:user:pass US', None)]  # a note behind it: not taken as part of the password


def rules(t):
    """The interface (rules.js) and the launcher (fp.ps1) accept the same addresses and logins; the mock answers like the service."""
    node = shutil.which('node')
    if not node:
        return 'SKIPPED (node not found): the same rules in rules.js and fp.ps1'
    hosts = ['gate.example.com', 'GATE.example.com', 'a_b.c-d.example', 'localhost', 'x', '-a.com', 'a-.com', 'a..b', '.a', 'a.', 'x' * 63 + '.com', 'x' * 64 + '.com', ('x' * 60 + '.') * 4 + 'abc', ('x' * 60 + '.') * 5 + 'abc',
             '1.2.3.4', '0.0.0.0', '255.255.255.255', '256.1.1.1', '1.2.3', '1.2.3.4.5', '01.2.3.4', '1234', '[::1]', '[2001:db8::1]', '[2001:DB8:0:0:0:0:0:1]', '[::ffff:1.2.3.4]', '[1.2.3.4]', '[::g]', '[]', '[:]', '[1::2::3]',
             '[1:2:3:4:5:6:7:8:9]', '::1', '网站.com', 'a b', 'a@b', 'a/b', 'a%b', "a'b", 'a"b', 'a;b']
    addresses = [f'{scheme}://{host}:8000' for host in hosts for scheme in ('http',)] + [f'{s}://gate.example.com:8000' for s in ('https', 'socks5', 'socks4', 'socks5h', 'ftp', 'HTTP', '')] + \
        [f'http://gate.example.com{tail}' for tail in ('', ':', ':0', ':1', ':65535', ':65536', ':080', ':8000/', ':8000 ', ':8000\n', ':-1', ':8e3')] + ['', ' ', 5, None, True, ['http://a:1'], {}]
    users = ['', 'a', 'a b', 'a:b', 'a\tb', 'a\u0085b', '甲' * 85, '甲' * 86, 'x' * 255, 'x' * 256, '😀', 5, None, ['a']]
    data = t.root / 'rules.json'
    data.write_text(json.dumps(dict(addresses=addresses, users=users, lines=[line for line, _ in LINES])), encoding='utf-8')
    (t.root / 'rules.js').write_text(RULE_RUNNER, encoding='utf-8')
    r = subprocess.run([node, str(t.root / 'rules.js'), str(SOURCE / 'ui/js'), str(data)], capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr.decode('utf-8', 'replace')
    js = json.loads(r.stdout.decode('utf-8'))
    code = ("$d = Get-Content -LiteralPath (Join-Path $env:FP_ROOT 'rules.json') -Raw -Encoding UTF8 | ConvertFrom-Json; $tokens = $null; $errors = $null; "
            "$ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $env:FP_ROOT 'fp.ps1'), [ref]$tokens, [ref]$errors); "
            "foreach ($n in 'Get-FpRemoteProxy', 'Test-FpProxyUser') { $f = $ast.Find({ param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $x.Name -eq $n }, $true); . ([scriptblock]::Create($f.Extent.Text)) }; "
            "[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; "
            "ConvertTo-Json -Compress -InputObject @{ addresses = [bool[]]@(foreach ($v in $d.addresses) { $null -ne (Get-FpRemoteProxy $v) }); users = [string[]]@(foreach ($v in $d.users) { Test-FpProxyUser $v }) }")
    r = subprocess.run(['powershell.exe', '-NoProfile', '-Command', code], capture_output=True, timeout=60, env=os.environ | {'FP_ROOT': str(t.root)}, creationflags=subprocess.CREATE_NO_WINDOW)
    ps = json.loads(r.stdout.decode('utf-8'))
    # foreach enumerates the array [ 'http://a:1' ] and null / '' away on neither side: compare what both saw
    assert len(ps['addresses']) == len(js['addresses']) == len(addresses), (len(ps['addresses']), len(addresses))
    odd = [(a, x, y) for a, x, y in zip(addresses, ps['addresses'], js['addresses']) if x != y]
    assert not odd, odd
    good = ['gate.example.com', 'GATE.example.com', 'a_b.c-d.example', 'localhost', 'x', 'x' * 63 + '.com', ('x' * 60 + '.') * 4 + 'abc', '1.2.3.4', '0.0.0.0', '255.255.255.255',
            '[::1]', '[2001:db8::1]', '[2001:DB8:0:0:0:0:0:1]', '[::ffff:1.2.3.4]']
    assert [a for a, yes in zip(addresses, js['addresses']) if yes] == [f'http://{h}:8000' for h in good] + [
        'https://gate.example.com:8000', 'socks5://gate.example.com:8000', 'http://gate.example.com:1', 'http://gate.example.com:65535'], js['addresses']
    for user, x, y in zip(users, ps['users'], js['users']):
        assert x == y or user in ('', None), (user, x, y)  # '' and null mean "no login" and are not checked
    for (line, want), got in zip(LINES, js['lines']):
        assert got == want, (line, got, want)
    assert js['langs'] == ['en-US', 'ja-JP', 'pt-BR', 'zh-HK', '', '', ''] and js['bad'] == [] and js['exitZone'], js
    # The mock's answer has the shape of the service's (checked against the real one in checking())
    exit_ = js['exit']
    assert list(exit_) == ['ip', 'country', 'region', 'city', 'org', 'timezone', 'checkedAt', 'ms', 'via', 'rotating', 'previous'], exit_
    assert list(exit_['previous']) == ['ip', 'country', 'region', 'city', 'org', 'timezone', 'checkedAt'] and exit_['rotating'] is False, exit_
    return (f'fp.ps1 and rules.js agree on {len(addresses)} addresses and {len(users)} logins; {len(LINES)} ways vendors write a proxy are read correctly; the language suggested for a '
            'country is one the engine has')


class Section:
    def __init__(self, base, exes, tls, thumb, name):
        self.root = base / f'安装 {name}'
        self.root.mkdir()
        make_install(self.root)
        self.exes, self.tls, self.fx, self.started = exes, tls, Fixture(self.root), []
        echo = Server(echo_site)
        self.sites = {PROBE: echo.port, 'echo.test:443': echo.port}
        (self.root / 'FingerprintProxy.exe').write_bytes(exes['test'].read_bytes())
        self.fx.file('TEST_NET').write_text(json.dumps(synthetic_net()), encoding='utf-8')
        self.svc = Service(self.root, env_for(self.root) | {'FP_RELAY_TEST_CERT': thumb})

    def close(self):
        self.svc.stop()
        for x in self.started:
            x.close()
        subprocess.run(['powershell.exe', '-NoProfile', '-Command', "Get-Process FingerprintProxy -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $env:FP_RELAY } | Stop-Process -Force"],
                       env=os.environ | {'FP_RELAY': str(self.root / 'FingerprintProxy.exe')}, capture_output=True, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    with tempfile.TemporaryDirectory(prefix='fp-ui-proxy #%测试-', ignore_cleanup_errors=True) as directory:
        base = Path(directory).resolve()
        with ThreadPoolExecutor(2) as pool:
            exes = dict(zip(('test', 'chrome'), pool.map(lambda what: build(base, what), ('test', 'chrome'))))
        tls, thumb = make_certificate(base)

        def run(fn):
            section = Section(base, exes, tls, thumb, fn.__name__)
            try:
                return fn(section)
            finally:
                section.close()
        groups = (stored, opening, checking, rules)
        with ThreadPoolExecutor(len(groups)) as pool:
            jobs = [(fn.__name__, pool.submit(run, fn)) for fn in groups]
        failed = [name for name, job in jobs if job.exception()]
        for name, job in jobs:
            print(f'PASS: {job.result()}' if name not in failed else f'FAIL ({name}): ' + ''.join(traceback.format_exception(job.exception())), flush=True)
        assert not failed, f'failed: {failed}'
    print('All proxy checks of the interface passed. No real proxy, web site or browser was used.')


if __name__ == '__main__':
    main()
