"""The proxy form of the editor, the two proxy dialogs and the network page, used with keyboard and mouse (DevTools input events) in a
headless Chrome. The interface runs on its mock data (ui/js/mock-api.js); proxy checks are answered by the test itself, one by one.

Requires: pip install websocket-client, and Google Chrome (skipped without it). Nothing is fetched from the network, the clipboard is
not touched. Run one part with: python tests/test_ui_forms.py <part>
"""
import functools
import http.server
import json
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import websocket

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ui_server import CHROME, CHROME_ISOLATE, SOURCE  # noqa: E402

OWN = '美西-住宅代理'  # mock data: http://gate.example-proxy.com:7000 with a login and a stored password, checked before
OWN_USER = 'customer-shop01-cc-us-session-a81f'
FRESH = '日区-住宅代理'  # socks5://198.51.100.40:1080, never checked
KEYS = {'Tab': (9, 'Tab', None), 'Enter': (13, 'Enter', '\r'), 'Escape': (27, 'Escape', None)}
# Proxy checks wait until the test answers them; every change that is saved is written down
HOOKS = r'''
(() => {
  window.__checks = [];
  FP.api.checkProxy = (target, signal) => new Promise((resolve, reject) => {
    const c = { target, state: 'open' };
    c.answer = (x) => { c.state = 'answered'; resolve(x); };
    c.fail = (m) => { c.state = 'failed'; reject(Object.assign(new Error(m), { code: 'PROXY_DOWN' })); };
    signal?.addEventListener('abort', () => { if (c.state === 'open') c.state = 'aborted'; reject(Object.assign(new Error('gone'), { code: 'ABORTED' })); });
    __checks.push(c);
  });
  window.__saved = [];
  const update = FP.api.updateProfile;
  FP.api.updateProfile = (name, patch) => { __saved.push(JSON.parse(JSON.stringify(patch))); return update(name, patch); };
  window.__exit = (more) => ({ ip: '203.0.113.9', country: 'US', region: 'New York', city: 'New York', org: 'AS1 Test', timezone: 'America/New_York',
    checkedAt: Date.now(), ms: 680, via: '', rotating: false, previous: null, ...more });
})()
'''


class Page:
    """One tab with the interface in it."""

    def __init__(self, port, url):
        target = json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            urllib.request.Request(f'http://127.0.0.1:{port}/json/new?about:blank', method='PUT'), timeout=20))
        self.ws = websocket.create_connection(target['webSocketDebuggerUrl'], timeout=60, suppress_origin=True, http_no_proxy=['127.0.0.1'])
        self.serial = 0
        self.call('Emulation.setFocusEmulationEnabled', enabled=True)
        self.call('Page.enable')
        self.call('Page.addScriptToEvaluateOnNewDocument', source="window.__errs = []; addEventListener('error', (e) => __errs.push(e.message)); "
                                                                  "addEventListener('unhandledrejection', (e) => __errs.push(String(e.reason)));")
        self.url = url
        self.load()

    def load(self):
        self.call('Page.navigate', url=self.url)
        self.until("window.FP?.state && !FP.state.loading && FP.state.choices && document.querySelectorAll('#table-wrap tr[data-row]').length > 5", 'the list')
        self.js(HOOKS)

    def call(self, method, **params):
        self.serial += 1
        self.ws.send(json.dumps({'id': self.serial, 'method': method, 'params': params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get('id') == self.serial:
                assert 'error' not in m, (method, m['error'])
                return m.get('result', {})

    def js(self, code):
        r = self.call('Runtime.evaluate', expression=code, awaitPromise=True, returnByValue=True)
        assert 'exceptionDetails' not in r, (code, r['exceptionDetails'].get('exception', {}).get('description'))
        return r['result'].get('value')

    def until(self, code, what, seconds=15):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.js(f'!!({code})'):
                return
            time.sleep(.05)
        raise AssertionError(f'timed out: {what}; focus {self.focus()}; dialog {self.js("document.querySelector(\'#dialog-root\')?.innerText")!r}; '
                             f'net {self.js("document.querySelector(\'[data-field=localProxy]\')?.innerText")!r}; foot {self.js("document.querySelector(\'#edit-foot\')?.innerText")!r}')

    # ---- keyboard and mouse ----
    def press(self, key, ctrl=False, shift=False):
        code, name, text = KEYS[key]
        event = dict(key=name, code=name, windowsVirtualKeyCode=code, modifiers=(2 if ctrl else 0) | (8 if shift else 0))
        self.call('Input.dispatchKeyEvent', type='keyDown', **event, **({'text': text} if text and not ctrl else {}))
        self.call('Input.dispatchKeyEvent', type='keyUp', **event)

    def type(self, text):
        for c in text:
            self.call('Input.dispatchKeyEvent', type='keyDown', key=c, text=c, unmodifiedText=c)
            self.call('Input.dispatchKeyEvent', type='keyUp', key=c)

    def select_all(self):
        event = dict(key='a', code='KeyA', windowsVirtualKeyCode=65, modifiers=2)
        self.call('Input.dispatchKeyEvent', type='keyDown', commands=['selectAll'], **event)
        self.call('Input.dispatchKeyEvent', type='keyUp', **event)

    def click(self, selector):
        """Click like a person: once more if the form was redrawn (a list arrived) between pressing and letting go."""
        for _ in range(4):
            self.js(f"window.__hit = false; addEventListener('click', (e) => {{ window.__hit = !!e.target.closest({json.dumps(selector)}); }}, {{ capture: true, once: true }})")
            self.click_once(selector)
            if self.js('__hit'):
                return
        raise AssertionError(f'the click does not arrive: {selector}')

    def click_once(self, selector):
        # cards and dialogs open with a short animation, and the form is redrawn when a list arrives: wait until the target stands still
        at = self.js(f"(async () => {{ const spot = () => {{ const e = document.querySelector({json.dumps(selector)}); if (!e) return null; e.scrollIntoView({{ block: 'nearest', behavior: 'instant' }}); "
                     "const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; }; let last = spot(); "
                     "for (let i = 0; i < 40; i++) { await new Promise((go) => setTimeout(go, 40)); const now = spot(); if (now && String(now) === String(last)) return now; last = now; } return last; })()")
        assert at, f'nothing to click: {selector}'
        for kind, buttons in (('mouseMoved', 0), ('mousePressed', 1), ('mouseReleased', 0)):
            self.call('Input.dispatchMouseEvent', type=kind, x=at[0], y=at[1], button='left' if kind != 'mouseMoved' else 'none', buttons=buttons, clickCount=1 if kind != 'mouseMoved' else 0)

    def paste(self, text):
        """Paste into the focused element, without the real clipboard."""
        self.js(f"(() => {{ const d = new DataTransfer(); d.setData('text/plain', {json.dumps(text)}); "
                "document.activeElement.dispatchEvent(new ClipboardEvent('paste', { clipboardData: d, bubbles: true, cancelable: true })); })()")

    # ---- the editor ----
    def focus(self):
        return self.js("(() => { const e = document.activeElement, d = e?.dataset || {}; return d.f || d.ed || d.dialog || d.row || d.key || d.action || e?.id || e?.tagName; })()")

    def edit(self, name):
        self.js(f"void FP.app.openEditor({{ mode: 'edit', name: {json.dumps(name)} }})")
        self.until("document.querySelector('#edit-scroll [data-card=\"fp-net\"]')", 'the editor')
        if not self.js("document.querySelector('[data-card=\"fp-net\"]').classList.contains('is-open')"):
            self.click('[data-card-id="fp-net"]')
        self.js('__saved.length = 0; __checks.length = 0')

    def fields(self):
        return self.js("['remoteScheme', 'remoteHost', 'remotePort', 'remoteUser', 'remotePassword'].map((f) => document.querySelector(`.edit [data-f=\"${f}\"]`)?.value)")

    def enter(self, field, text):
        self.click(f'.edit [data-f="{field}"]')
        assert self.focus() == field, (field, self.focus())
        self.select_all()
        self.type(text)

    def net(self):
        return self.js("document.querySelector('[data-field=localProxy]').innerText")

    def leave(self):
        self.js("FP.app.navigate('profiles', { force: true })")
        self.until("document.querySelector('#table-wrap tr[data-row]')", 'the list')

    def save(self, how=None):
        """Save, and return what was sent."""
        self.click('#edit-foot [data-ed="save"]') if how is None else how()
        self.until("FP.state.page === 'profiles' && __saved.length", 'saved')
        return self.js('__saved.pop()')

    def reload_list(self):
        """What happens when the list is read again somewhere else; the open form is redrawn within a second."""
        self.js("(async () => { window.__old = document.querySelector('#edit-scroll > *'); FP.app.setProfiles(await FP.api.listProfiles()); })()")
        self.until("!__old.isConnected", 'the form redrawn')


def splitting(p):
    """A whole line in the host box is taken apart in place, however the box is left."""
    line = 'gate.example.com:7000:user:pass'
    want = ['http', 'gate.example.com', '7000', 'user', 'pass']
    # pasted over something typed
    p.edit(OWN)
    p.enter('remoteHost', '1.2.3.4:8000')
    p.select_all()
    p.paste(line)
    assert p.fields() == want and p.focus() == 'remoteHost', (p.fields(), p.focus())
    p.until('__checks.length === 1', 'the check after pasting')
    assert p.js('__checks[0].target') == dict(remoteProxy='http://gate.example.com:7000', remoteProxyUser='user', remoteProxyPassword='pass', name=OWN)
    p.js('__checks[0].answer(__exit())')
    p.until("document.querySelector('[data-field=localProxy]').innerText.includes('203.0.113.9')", 'the result')
    assert p.save() == dict(remoteProxy='http://gate.example.com:7000', remoteProxyUser='user', remoteProxyPassword='pass')
    p.load()
    # the list is read again while typing: nothing is taken apart, the cursor stays
    p.edit(OWN)
    p.enter('remoteHost', 'gate.example.com:70')
    p.reload_list()
    assert p.fields()[1:3] == ['gate.example.com:70', '7000'] and p.focus() == 'remoteHost', (p.fields(), p.focus())
    p.type('01')
    p.press('Tab')
    assert p.fields() == ['http', 'gate.example.com', '7001', OWN_USER, ''] and p.focus() == 'remotePort', (p.fields(), p.focus())
    # also when nothing is typed after the redraw
    p.enter('remoteHost', 'gate2.example.com:7002')
    p.reload_list()
    p.press('Tab')
    assert p.fields()[1:3] == ['gate2.example.com', '7002'], p.fields()
    # another window comes to the front: the box is not left
    p.enter('remoteHost', 'gate3.example.com:7003')
    p.js("document.activeElement.dispatchEvent(new FocusEvent('focusout', { bubbles: true }))")
    assert p.fields()[1] == 'gate3.example.com:7003'
    # a click on the next box: what is typed next goes there
    p.enter('remoteUser', 'someone')
    assert p.fields() == ['http', 'gate3.example.com', '7003', 'someone', ''] and p.focus() == 'remoteUser', (p.fields(), p.focus())
    # Enter
    p.enter('remoteHost', 'socks5://u1:p1@gate4.example.com:7004')
    p.press('Enter')
    p.until('__checks.length === 1', 'the check after Enter')
    assert p.fields() == ['socks5', 'gate4.example.com', '7004', 'u1', 'p1'] and p.js('__checks[0].target.remoteProxy') == 'socks5://gate4.example.com:7004', p.fields()
    # straight to the buttons
    p.enter('remoteHost', 'gate5.example.com:7005')
    p.click('[data-ed="check-exit"]')
    p.until('__checks.length === 2', 'the check after a click')
    assert p.js("[__checks[0].state, __checks[1].target.remoteProxy]") == ['aborted', 'socks5://gate5.example.com:7005'], 'the older check is not waited for'
    p.enter('remoteHost', 'gate6.example.com:7006')
    assert p.save() == dict(remoteProxy='socks5://gate6.example.com:7006', remoteProxyUser='u1', remoteProxyPassword='p1')
    p.edit(OWN)
    p.enter('remoteHost', 'gate7.example.com:7007')
    assert p.save(lambda: p.press('Enter', ctrl=True)) == dict(remoteProxy='socks5://gate7.example.com:7007')
    # an address without a port is only a host
    p.edit(OWN)
    p.enter('remoteHost', '2a02:4780:10:1234::1')
    p.press('Tab')
    assert p.fields()[1:] == ['2a02:4780:10:1234::1', '7007', 'u1', ''], p.fields()
    p.click('[data-f="remoteHost"]')
    p.paste('2a02:4780:10:1234::1')
    assert p.fields()[1:] == ['2a02:4780:10:1234::1', '7007', 'u1', ''], p.fields()
    assert p.save() == dict(remoteProxy='socks5://[2a02:4780:10:1234::1]:7007')
    # a line nobody can read may have the password in it: it is not repeated anywhere else
    p.edit(OWN)
    p.enter('remoteHost', 'gate.example.com:7000:user:se cret')
    p.press('Tab')
    page = p.js("document.querySelector('.edit').textContent")  # also what is not shown just now, such as the summary of the closed card
    assert 'cret' not in page and '主机只能是域名或 IP' in page and p.js("document.querySelector('#edit-foot [data-ed=save]').disabled"), page
    p.leave()
    return 'a whole line pasted or typed into the host box is taken apart in place (paste, Tab, click, Enter, 检测代理, 保存, Ctrl+Enter); redrawing the form while typing changes nothing; an IPv6 address stays a host'


def answers(p):
    """The result of a check belongs to the proxy, the account and the password it was made with."""
    ok = '接通用了 0.68 秒'

    def check(answer):
        n = p.js('__checks.length')
        p.click('[data-ed="check-exit"]')
        p.until(f'__checks.length === {n + 1}', 'a check')
        p.js(f'__checks[{n}].{answer}')
        time.sleep(.1)
    p.edit(OWN)
    assert '203.0.113.24' in p.net(), p.net()  # seen by the last check, before the form was opened
    check('answer(__exit())')
    assert ok in p.net()
    p.click('[data-f="remotePassword"]')
    p.type('x')
    assert ok not in p.net(), 'another password'
    check("fail('代理拒绝了账号或密码')")
    assert '代理不能用' in p.net() and '拒绝了账号或密码' in p.net()
    p.click('[data-f="remotePassword"]')
    p.type('y')
    assert '代理不能用' not in p.net(), 'the wrong password was corrected'
    check('answer(__exit())')
    assert ok in p.net()
    p.enter('remotePassword', ' ')
    p.call('Input.dispatchKeyEvent', type='keyDown', key='Backspace', code='Backspace', windowsVirtualKeyCode=8)
    p.call('Input.dispatchKeyEvent', type='keyUp', key='Backspace', code='Backspace', windowsVirtualKeyCode=8)
    check('answer(__exit())')
    assert ok in p.net() and p.js("!document.querySelector('[data-ed=clear-password]').hidden")
    p.click('[data-ed="clear-password"]')
    assert ok not in p.net() and p.js("document.querySelector('[data-ed=clear-password]').hidden && document.querySelector('[data-f=remotePassword]').placeholder") == '密码', 'no password'
    # changed while the check runs
    n = p.js('__checks.length')
    p.click('[data-ed="check-exit"]')
    p.until(f'__checks.length === {n + 1}', 'a check')
    p.click('[data-f="remotePassword"]')
    p.type('z')
    assert p.js("!document.querySelector('[data-ed=check-exit]').disabled"), 'the new password can be checked at once'
    p.js(f'__checks[{n}].answer(__exit())')
    time.sleep(.1)
    assert ok not in p.net(), 'the answer was for the old password'
    # the account is case sensitive, unlike the host. The list has the exit that was seen last (above)
    p.leave()
    p.edit(OWN)
    assert '203.0.113.9' in p.net() and '203.0.113.24' not in p.net()
    p.enter('remoteUser', OWN_USER.replace('a81f', 'A81F'))
    assert '203.0.113.9' not in p.net()
    p.enter('remoteUser', OWN_USER)
    p.enter('remoteHost', 'GATE.example-proxy.com')
    assert '203.0.113.9' in p.net()
    p.press('Tab')
    p.click('#edit-foot [data-ed="save"]')
    p.until("FP.state.page === 'profiles'", 'back')
    assert p.js('__saved.length') == 0, 'the same host in capital letters is not a change'
    # a check of the stored proxy reaches the list without saving
    p.edit(FRESH)
    check("answer(__exit({ country: 'JP', city: 'Tokyo', region: 'Tokyo', timezone: 'Asia/Tokyo' }))")
    p.leave()
    assert p.js(f"FP.app.byName({json.dumps(FRESH)}).exit") | {'checkedAt': 0} == dict(ip='203.0.113.9', country='JP', region='Tokyo', city='Tokyo', org='AS1 Test', timezone='Asia/Tokyo', checkedAt=0)
    p.edit(FRESH)
    assert '203.0.113.9' in p.net()
    # ... one with something else in the form does not
    p.enter('remotePort', '1081')
    check("answer(__exit({ ip: '203.0.113.10' }))")
    p.leave()
    seen = p.js(f"[FP.app.byName({json.dumps(FRESH)}).exit?.ip, __checks.at(-1).target]")
    assert seen[0] == '203.0.113.9' and seen[1]['remoteProxy'].endswith(':1081'), seen
    # the zone of the exit is not known: said so, instead of nothing
    p.edit(FRESH)
    check("answer(__exit({ timezone: '' }))")
    assert '没有查到出口的时区' in p.net()
    # a running environment can be checked, but nothing in it changed
    p.js(f"FP.app.byName({json.dumps(FRESH)}).running = true")
    p.leave()
    p.edit(FRESH)
    check("fail('这是 HTTP 代理：请把类型改成 HTTP')")
    assert '请把类型改成 HTTP' in p.net() and not p.js("document.querySelector('[data-ed=use-type], [data-ed=clear-password]:not([hidden])')")
    p.leave()
    return 'results of a check disappear with the password, account or address they were made for, also while it runs; those of the stored proxy reach the list; an unknown time zone is said to be unknown'


def broken(p):
    """Hand-edited values are shown, kept until the user deals with them, and can be got rid of."""
    def edit(name, **values):
        p.js(f"Object.assign(FP.app.byName({json.dumps(name)}), {json.dumps(values)})")
        p.edit(name)

    def save_blocked():
        return p.js("document.querySelector('#edit-foot [data-ed=save]').disabled")
    # an account that is a number
    edit(OWN, remoteProxyUser=12345678)
    assert '原值 12345678' in p.net() and save_blocked(), p.net()
    p.enter('remotePort', '7001')
    assert '原值 12345678' in p.net() and save_blocked(), 'changing the port does not settle it'
    p.click('input[data-radio="netMode"][value="system"]')
    p.click('input[data-radio="netMode"][value="remote"]')
    assert '原值 12345678' in p.net() and save_blocked(), 'switching there and back does not settle it'
    p.enter('remoteUser', '12345678')
    assert '原值' not in p.net()
    assert p.save() == dict(remoteProxy='http://gate.example-proxy.com:7001', remoteProxyUser='12345678')
    p.load()
    # a password without an account
    edit(OWN, remoteProxyUser=None)
    assert '有密码但没有账号' in p.net() and save_blocked(), p.net()
    p.click('[data-ed="clear-password"]')
    assert '有密码但没有账号' not in p.net() and p.save() == dict(remoteProxyPassword=None)
    p.load()
    # an account and a password left behind without an address
    left = '新加坡-日常'
    edit(left, remoteProxyUser='old', hasRemoteProxyPassword=True)
    p.click('input[data-radio="netMode"][value="local"]')
    p.enter('proxyPort', '7890')
    assert p.save() == dict(remoteProxy=None, localProxy='http://127.0.0.1:7890')
    p.load()
    edit(left, remoteProxyUser='old', hasRemoteProxyPassword=True)
    p.click('input[data-radio="netMode"][value="remote"]')
    p.enter('remoteHost', '1.2.3.4')
    p.enter('remotePort', '8000')
    assert p.save() == dict(remoteProxy='http://1.2.3.4:8000', remoteProxyUser=None, remoteProxyPassword=None)
    p.load()
    # what the launcher says about the proxy is shown also when another exit is chosen
    p.edit(left)
    p.js("FP.api.updateProfile = async () => { throw new FP.ValidationError({ remoteProxy: '请填写代理地址' }); }")
    p.click('input[data-radio="netMode"][value="local"]')
    p.enter('proxyPort', '7890')
    p.click('#edit-foot [data-ed="save"]')
    p.until("document.querySelector('#err-localProxy')?.textContent === '请填写代理地址'", 'the message')
    p.load()
    # going there and back changes nothing, also when the file has the host in capital letters
    edit(OWN, remoteProxy='http://GATE.example-proxy.com:7000')
    for mode in ('local', 'system', 'remote'):
        p.click(f'input[data-radio="netMode"][value="{mode}"]')
    p.click('#edit-foot [data-ed="save"]')
    p.until("FP.state.page === 'profiles'", 'back')
    assert p.js('__saved.length') == 0
    # the exit's time zone, then 保存 at once: the note is not in the way
    p.edit(OWN)
    p.click('[data-ed="use-exit-zone"]')
    p.until("document.querySelector('.notify')", 'the note')
    assert p.save() == dict(timezone='America/New_York')
    # a password that was typed is not kept after leaving
    p.edit(OWN)
    p.enter('remotePassword', 'not kept')
    p.leave()
    p.js("FP.state.page = 'edit'; window.__form = document.createElement('div'); __form.innerHTML = FP.editor.render(); FP.state.page = 'profiles'")
    assert p.js("__form.querySelector('[data-f=remotePassword]').value") == ''
    return 'an account that is a number, a password without an account and leftovers without an address are shown and settled only by the user; no note covers 保存; a typed password is forgotten on leaving'


def dialogs(p):
    """检测代理 for many environments: four at a time, cancelled with the dialog, honest about what it does not know."""
    names = p.js("FP.state.profiles.filter((x) => !x.running && !x.configError).slice(0, 8).map((x) => x.name)")
    assert len(names) == 8
    p.js(f"Promise.all({json.dumps(names)}.map((n, i) => FP.api.updateProfile(n, {{ remoteProxy: `http://1.2.3.4:${{8000 + i}}`, remoteProxyUser: 'u', localProxy: null, timezone: 'America/Los_Angeles', lang: 'en-US' }})))"
         ".then(() => FP.app.reloadList())")
    p.js(f"void FP.proxy.checkDialog({json.dumps(names)})")
    p.until('__checks.length === 4', 'four checks')
    time.sleep(.2)
    assert p.js('__checks.length') == 4, 'the others wait'
    p.js('__checks[0].answer(__exit())')
    p.until('__checks.length === 5', 'the next one')
    p.press('Escape')
    p.until("!document.querySelector('.dialog')", 'closed')
    states = p.js("__checks.map((c) => c.state)")
    assert states == ['answered'] + ['aborted'] * 4, f'closing stops them: {states}'
    p.js('__checks.length = 0')
    p.js(f"void FP.proxy.checkDialog({json.dumps(names[:4])})")
    p.until('__checks.length === 4', 'a new dialog gets its turn at once', seconds=2)
    p.js("__checks[0].answer(__exit({ timezone: '' })); __checks[1].answer(__exit({ timezone: 'Mars/Base' })); __checks[2].answer(__exit({ timezone: 'America/Los_Angeles' })); __checks[3].answer(__exit({ timezone: 'America/Los_Angeles' }))")
    p.until("document.querySelector('#px-sum')?.textContent.includes('没有核对')", 'the summary')
    text = p.js("document.querySelector('.dialog').innerText")
    assert '2 个的代理能用，但不知道出口的时区' in text and '一致' not in text and text.count('时区未知') == 2, text
    p.press('Escape')
    # one environment, from its menu: the list is redrawn behind the dialog, the keyboard goes back to where it was
    more = f'#table-wrap tr[data-row="{names[0]}"] [data-action="row-menu"]'
    p.js('__checks.length = 0')
    p.click(more)
    p.click('.menu [data-action="check-proxy"]')
    p.until('__checks.length === 1', 'the check')
    p.js(f"window.__row = document.querySelector({json.dumps(more)}); __checks[0].answer(__exit())")
    p.until("document.querySelector('[data-dialog=primary]') && !__row.isConnected", 'done and the list redrawn')
    p.press('Escape')
    assert p.js(f"document.activeElement === document.querySelector({json.dumps(more)})"), p.focus()
    # the network page shares the queue and does not take the focus away
    p.js("__checks.length = 0; FP.app.navigate('network')")
    p.until("document.querySelectorAll('[data-action=check-exit]').length >= 8", 'the network page')
    p.js("for (const b of [...document.querySelectorAll('[data-action=check-exit]')].slice(0, 6).map((b) => b.dataset.key)) document.querySelector(`[data-action=check-exit][data-key=\"${CSS.escape(b)}\"]`).click()")
    time.sleep(.2)
    assert p.js('__checks.length') == 4 and p.js("document.querySelector('#content').innerText.split('等待中').length - 1") == 2
    p.click('#search')
    p.js("__checks[0].fail('连不上代理')")
    p.until('__checks.length === 5', 'the next one')
    p.until("document.querySelector('#content').innerText.includes('连不上代理')", 'the message')
    assert p.focus() == 'search'
    return 'checks run four at a time in the whole interface and stop with their dialog; unknown time zones are not called matching; the focus goes back to the menu that opened the dialog and is not taken from elsewhere'


def main():
    if not Path(CHROME).exists():
        print('SKIP: the proxy forms (Chrome not found)')
        return
    parts = [fn for fn in (splitting, answers, broken, dialogs) if not sys.argv[1:] or fn.__name__ in sys.argv[1:]]
    assert parts, 'no such part'

    class Files(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):
            pass

    class Server(http.server.ThreadingHTTPServer):
        def handle_error(self, *args):  # Chrome drops its spare connections when it is closed
            pass
    server = Server(('127.0.0.1', 0), functools.partial(Files, directory=str(SOURCE / 'ui')))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory(prefix='fp-ui-forms-', ignore_cleanup_errors=True) as d:
        chrome = subprocess.Popen([CHROME, '--headless=new', f'--user-data-dir={d}', '--no-first-run', '--no-default-browser-check', '--disable-extensions', *CHROME_ISOLATE,
                                   '--disable-background-timer-throttling', '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows',
                                   '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', '--window-size=1280,820', 'about:blank'],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            active = Path(d) / 'DevToolsActivePort'
            for _ in range(300):
                if active.exists() and active.read_text().strip():
                    break
                time.sleep(.1)
            port = int(active.read_text().splitlines()[0])

            def run(fn):
                page = Page(port, f'http://127.0.0.1:{server.server_port}/index.html')
                result = fn(page)
                assert page.js('__errs') == [], page.js('__errs')
                return result
            with ThreadPoolExecutor(len(parts)) as pool:
                jobs = [(fn.__name__, pool.submit(run, fn)) for fn in parts]
            failed = [name for name, job in jobs if job.exception()]
            for name, job in jobs:
                print(f'PASS: {job.result()}' if name not in failed else f'FAIL ({name}): ' + ''.join(traceback.format_exception(job.exception())), flush=True)
            assert not failed, f'failed: {failed}'
        finally:
            subprocess.run(['taskkill', '/PID', str(chrome.pid), '/T', '/F'], capture_output=True)
            chrome.wait(20)
            server.shutdown()
    print('All checks of the proxy forms passed. No real proxy or web site was used.')


if __name__ == '__main__':
    main()
