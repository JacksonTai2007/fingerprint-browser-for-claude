"""Headless A/B regression for the privacy engine patches and the launcher's natural mode.

Uses only fresh temporary profiles. Pages are synthesized through CDP Fetch interception behind an
unreachable loopback proxy, except the Device-Memory check, which talks to a local 127.0.0.1 server.
Nothing is sent to real websites.

Checks:
- CSS system fonts (menu / small-caption / status-bar, and the system-ui generic) report Segoe UI
  instead of the Windows UI font (e.g. Microsoft YaHei UI); --disable-spoofing=font restores the original.
- speechSynthesis.getVoices() only contains voices whose language matches --lang=; without --lang= the
  list equals the original kernel's. The switch is read like Chromium reads it: quoted values count, and
  switch-like text inside a quoted --user-data-dir path (an environment named "x --lang=zh-CN") does not.
- Natural mode (the launcher's --disable-spoofing=canvas,audio,clientrects + --text-contrast/--text-gamma):
  solid and 1px pixel traps read back exactly, measureText equals the DOM width, text rendering differs per
  parameter set and is stable across restarts; a known buffer played through an OfflineAudioContext comes
  back unchanged; at 100% scaling text rects lie on Blink's 1/64 px LayoutUnit grid and Range rects equal
  element rects, and at 100% and 125% the rects equal those of unmodified Chromium (original kernel without
  --fingerprint). With the kernel's noise on (reference) the audio buffer and the rects are observably altered.
- Base Windows fonts: for five seeds (chosen so that upstream hides e.g. Franklin Gothic, 맑은 고딕, Nirmala Text,
  Sans Serif Collection, Malgun Gothic) the kernel's seeded random font hiding never removes any name
  DirectWrite gives a base font file (canvas width and @font-face local() probes match this machine's
  installed set), while other fonts (Office / user-installed) stay hidden exactly as in the original kernel;
  with a macos platform the candidate equals the original.
- --fingerprint-memory set to this machine's Chromium bucket makes navigator.deviceMemory and the
  Device-Memory request header agree.

Requires: websocket-client.
"""
import argparse
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from test_extension import CDP

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import dwrite_names  # noqa: E402
import font_allowlist  # noqa: E402
# The launcher's natural mode (fp.ps1): no Canvas readback, audio or ClientRects noise.
NATURAL = '--disable-spoofing=canvas,audio,clientrects'


SYSTEM_FONTS_JS = r'''(() => {
  const el = document.createElement('div'); document.body.appendChild(el);
  const out = {};
  for (const k of ['menu', 'small-caption', 'status-bar']) { el.style.font = k; out[k] = getComputedStyle(el).fontFamily; }
  const c = document.createElement('canvas').getContext('2d');
  const w = f => { c.font = '40px ' + f; return c.measureText('mmmmmmmmmmlli BESbswy 0123').width; };
  out.systemUiIsSegoe = w('system-ui') === w('"Segoe UI"');
  return out;
})()'''

VOICES_JS = r'''new Promise(res => {
  if (!window.speechSynthesis) return res(null);
  const get = () => speechSynthesis.getVoices().map(v => [v.name, v.lang]);
  let n = 0; const tick = () => { const v = get(); if (v.length || ++n > 24) return res(v); setTimeout(tick, 250); }; tick();
})'''

CANVAS_JS = r'''(() => {
  const c = document.createElement('canvas'); c.width = 320; c.height = 120; const x = c.getContext('2d');
  x.fillStyle = '#fff'; x.fillRect(0, 0, 320, 120);
  x.fillStyle = '#123'; x.font = '18px Arial'; x.fillText('Cwm fjordbank glyphs vext quiz', 4, 24);
  x.font = '22px "Times New Roman"'; x.fillText('Sphinx of black quartz 0123', 4, 54);
  x.font = '16px "Segoe UI"'; x.fillText('\u{1F600} text', 4, 84);
  const d = x.getImageData(0, 0, 320, 120).data; let h = 0;
  for (let i = 0; i < d.length; i++) h = (h * 31 + d[i]) | 0;
  const t = document.createElement('canvas'); t.width = 8; t.height = 8; const tx = t.getContext('2d');
  const cols = [];
  for (let i = 0; i < 64; i++) {
    const r = (i * 37 + 11) % 256, g = (i * 91 + 7) % 256, b = (i * 53 + 3) % 256;
    cols.push([r, g, b]); tx.fillStyle = `rgb(${r},${g},${b})`; tx.fillRect(i % 8, (i / 8) | 0, 1, 1);
  }
  const td = tx.getImageData(0, 0, 8, 8).data; let mods = 0;
  for (let i = 0; i < 64; i++) for (let k = 0; k < 3; k++) if (td[i * 4 + k] !== cols[i][k]) mods++;
  const s = document.createElement('canvas'); s.width = 4; s.height = 4; const sx = s.getContext('2d');
  sx.fillStyle = '#ffffff'; sx.fillRect(0, 0, 4, 4);
  const white = Array.from(sx.getImageData(1, 1, 1, 1).data);
  const span = document.createElement('span'); span.style.font = '16px Arial'; span.textContent = 'Hello world';
  document.body.appendChild(span);
  const m = document.createElement('canvas').getContext('2d'); m.font = '16px Arial';
  return { hash: h, pixelTrapMods: mods, white, domWidth: span.getBoundingClientRect().width,
           canvasWidth: m.measureText('Hello world').width };
})()'''


AUDIO_JS = r'''(async () => {
  const known = new Float32Array(256).map((_, i) => Math.sin(i * 0.37) * 0.5);
  const ctx = new OfflineAudioContext(1, 256, 44100); const buf = ctx.createBuffer(1, 256, 44100);
  buf.copyToChannel(known, 0);
  const back = new Float32Array(256); buf.copyFromChannel(back, 0);
  const src = ctx.createBufferSource(); src.buffer = buf; src.connect(ctx.destination); src.start(0);
  const out = (await ctx.startRendering()).getChannelData(0);
  return { readBackChanged: back.some((v, i) => v !== known[i]),
           passthroughChanged: out.some((v, i) => v !== known[i]) };
})()'''

RECTS_JS = r'''(() => {
  const host = document.createElement('div'); host.style.cssText = 'position:absolute;left:13.3px;top:7.7px;width:600px';
  document.body.appendChild(host);
  const items = [['17px Arial', 'Hello rects world'], ['15.5px "Times New Roman"', 'Sphinx of black quartz'],
                 ['13px "Segoe UI"', 'The quick brown fox jumps'], ['21px Georgia', 'Pack my box 0123']];
  let offGrid = 0, values = 0, mismatch = 0; const all = [];
  const onGrid = v => Math.abs(v * 64 - Math.round(v * 64)) < 1e-6;
  for (const [font, text] of items) {
    const s = document.createElement('span'); s.style.font = font; s.textContent = text; host.appendChild(s);
    host.appendChild(document.createElement('br'));
    const r = document.createRange(); r.selectNodeContents(s);
    const el = Array.from(s.getClientRects()).map(x => [x.x, x.y, x.width, x.height]);
    const rg = Array.from(r.getClientRects()).map(x => [x.x, x.y, x.width, x.height]);
    const boxes = [s.getBoundingClientRect(), r.getBoundingClientRect()].map(x => [x.x, x.y, x.width, x.height]);
    for (const v of [...el.flat(), ...rg.flat(), ...boxes.flat()]) { values++; if (!onGrid(v)) offGrid++; }
    if (JSON.stringify(el) !== JSON.stringify(rg)) mismatch++;
    all.push(el, rg, boxes);
  }
  return { values, offGrid, mismatch, dpr: devicePixelRatio, rects: JSON.stringify(all) };
})()'''

FONTS_JS = r'''(async (fonts) => {
  const c = document.createElement('canvas').getContext('2d'); const bases = ['monospace', 'sans-serif', 'serif'];
  const samples = ['mmmmmmmmmmlli', 'BESbswy 0123', 'ÀÉÎõü ΑΒΓ АБВ', ''];
  const base = {};
  for (const b of bases) { base[b] = {}; for (const t of samples) { c.font = '72px ' + b; base[b][t] = c.measureText(t).width; } }
  const has = f => bases.some(b => samples.some(t => { c.font = '72px "' + f + '", ' + b; return c.measureText(t).width !== base[b][t]; }));
  const local = async n => {
    try { const ff = new FontFace('Probe' + Math.random().toString(36).slice(2), 'local("' + n + '")'); await ff.load(); return ff.status === 'loaded'; }
    catch (e) { return false; }
  };
  const canvas = fonts.filter(has); const loaded = [];
  for (const f of fonts) if (await local(f)) loaded.push(f);
  return { canvas, local: loaded };
})(%s)'''


def launch(chrome, profile, extra, raw=''):
    """`raw` is appended verbatim to the command line (quoted forms the list API would not produce).
    The profile is passed like fp.ps1 does: --user-data-dir="<path>"."""
    args = [str(chrome), '--headless=new', '--no-first-run',
            '--no-default-browser-check', '--disable-background-networking', '--disable-component-update',
            '--disable-sync', '--disable-quic', '--remote-debugging-address=127.0.0.1',
            '--remote-debugging-port=0', *extra]
    command = subprocess.list2cmdline(args) + f' --user-data-dir="{profile}" {raw} about:blank'
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    return subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW)


def session(chrome, extra, scripts, *, offline=True, page='https://probe.invalid/fixture', raw='', subdir=''):
    """Start a fresh profile, open `page`, evaluate each script, return their values."""
    with tempfile.TemporaryDirectory(prefix='fp-privacy-test-', ignore_cleanup_errors=True) as directory:
        profile = Path(directory).resolve() / subdir if subdir else Path(directory).resolve()
        proxy = ['--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=<-loopback>'] if offline else \
                ['--proxy-server=http://127.0.0.1:9']
        process = launch(chrome, profile, proxy + list(extra), raw)
        cdp = None
        try:
            active = profile / 'DevToolsActivePort'
            deadline = time.monotonic() + 30
            while not active.exists() and time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f'Test browser exited {process.returncode}')
                time.sleep(.1)
            port = int(active.read_text().splitlines()[0])
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f'http://127.0.0.1:{port}/json/list', timeout=5) as response:
                tab = next(t for t in json.load(response) if t['type'] == 'page')
            cdp = CDP(tab['webSocketDebuggerUrl'])
            if offline:
                cdp.call('Fetch.enable', {'patterns': [{'urlPattern': '*', 'requestStage': 'Request'}]})
                cdp.navigate(page)
            else:
                for _ in range(2):  # the second load carries the Accept-CH opt-in from the first response
                    cdp.call('Page.navigate', {'url': page})
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        try:
                            if cdp.evaluate('location.href + document.readyState') == page + 'complete':
                                break
                        except RuntimeError:
                            pass  # execution context replaced during navigation
                        time.sleep(.1)
            return [cdp.evaluate(script) for script in scripts]
        finally:
            if cdp is not None:
                try:
                    cdp.call('Browser.close')
                finally:
                    cdp.ws.close()
            if process.poll() is None:
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.terminate()  # Only the fresh test process started above.
                    process.wait(timeout=5)
            time.sleep(1)


def chromium_memory_bucket():
    """Same approximation as Chromium's ApproximatedDeviceMemory (nearest power of two, 0.25-32 GB)."""
    class MemoryStatus(ctypes.Structure):
        _fields_ = [('dwLength', ctypes.c_uint32), ('dwMemoryLoad', ctypes.c_uint32),
                    ('ullTotalPhys', ctypes.c_uint64), ('ullAvailPhys', ctypes.c_uint64),
                    ('ullTotalPageFile', ctypes.c_uint64), ('ullAvailPageFile', ctypes.c_uint64),
                    ('ullTotalVirtual', ctypes.c_uint64), ('ullAvailVirtual', ctypes.c_uint64),
                    ('ullAvailExtendedVirtual', ctypes.c_uint64)]
    status = MemoryStatus(dwLength=ctypes.sizeof(MemoryStatus))
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise OSError('GlobalMemoryStatusEx failed')
    mb = status.ullTotalPhys // (1024 * 1024)
    lower = 1
    while lower * 2 <= mb:
        lower *= 2
    approx = lower if mb - lower <= lower * 2 - mb else lower * 2
    return min(32.0, max(0.25, approx / 1024))


def primary(lang):
    return lang.replace('_', '-').split('-')[0].lower()


def check_system_fonts(original, candidate):
    base = ['--fingerprint=10101', '--lang=en-US', '--accept-lang=en-US,en']
    orig, = session(original, base, [SYSTEM_FONTS_JS])
    if all(orig[k] == '"Segoe UI"' for k in ('menu', 'small-caption', 'status-bar')) and orig['systemUiIsSegoe']:
        print('System fonts: SKIPPED - this Windows already uses Segoe UI, so the replacement cannot be observed')
        return False
    cand, = session(candidate, base, [SYSTEM_FONTS_JS])
    opt, = session(candidate, base + ['--disable-spoofing=font'], [SYSTEM_FONTS_JS])
    quoted, = session(candidate, base, [SYSTEM_FONTS_JS], raw='"--disable-spoofing=canvas, font"')
    print(f'System fonts: original={orig} candidate={cand} opt-out={opt} quoted opt-out={quoted}')
    for key in ('menu', 'small-caption', 'status-bar'):
        assert cand[key] == '"Segoe UI"', (key, cand[key])
        assert opt[key] == orig[key], (key, 'opt-out differs from the original kernel', opt[key], orig[key])
        assert quoted[key] == orig[key], (key, 'quoted --disable-spoofing value not honored', quoted[key])
    assert cand['systemUiIsSegoe'], 'system-ui still resolves to the OS UI font'
    assert opt['systemUiIsSegoe'] == orig['systemUiIsSegoe'] == quoted['systemUiIsSegoe']
    return True


def check_voices(original, candidate):
    orig, = session(original, ['--fingerprint=10101', '--lang=en-US'], [VOICES_JS])
    if not orig:
        print('Voices: SKIPPED - this Windows exposes no speech voices; language filtering cannot be observed')
        return False
    langs = sorted({primary(lang) for _, lang in orig})
    absent = next(code for code in ('fi', 'is', 'eu', 'cy', 'ga', 'xh') if code not in langs)
    present = langs[0]
    region = next(lang for _, lang in orig if primary(lang) == present)
    expected = sorted(v for v in orig if primary(v[1]) == present)
    keep, = session(candidate, ['--fingerprint=10101', f'--lang={region}'], [VOICES_JS])
    none, = session(candidate, ['--fingerprint=10101', f'--lang={absent}'], [VOICES_JS])
    every, = session(candidate, ['--fingerprint=10101'], [VOICES_JS])
    quoted, = session(candidate, ['--fingerprint=10101'], [VOICES_JS], raw=f'--lang="{region}"')
    quoted_absent, = session(candidate, ['--fingerprint=10101'], [VOICES_JS], raw=f'--lang="{absent}"')
    decoy, = session(candidate, ['--fingerprint=10101', f'--lang={absent}'], [VOICES_JS], subdir=f'x --lang={region}')
    print(f'Voices: original={len(orig)} {langs}; --lang={region} -> {len(keep)}; --lang={absent} -> {len(none)}; '
          f'no --lang -> {len(every)}; --lang="{region}" -> {len(quoted)}; --lang="{absent}" -> {len(quoted_absent)}; '
          f'path decoy -> {len(decoy)}')
    assert sorted(keep) == expected, (keep, orig)
    assert none == [], none
    assert sorted(every) == sorted(orig), 'without --lang every voice must stay visible'
    assert sorted(quoted) == expected, ('quoted --lang value not honored', quoted)
    assert quoted_absent == [], ('quoted --lang value ignored (filter fell back to keeping everything)', quoted_absent)
    assert decoy == [], ('switch-like text inside the profile path was taken for --lang', decoy)
    return True


def check_natural_canvas(candidate):
    base = ['--fingerprint=10101', NATURAL, '--lang=en-US']
    first, = session(candidate, base + ['--text-contrast=0.85', '--text-gamma=1.8'], [CANVAS_JS])
    again, = session(candidate, base + ['--text-contrast=0.85', '--text-gamma=1.8'], [CANVAS_JS])
    other, = session(candidate, base + ['--text-contrast=1.15', '--text-gamma=1.55'], [CANVAS_JS])
    noise, = session(candidate, ['--fingerprint=10101', '--lang=en-US'], [CANVAS_JS])
    print(f'Natural canvas: hashes {first["hash"]} / {again["hash"]} / {other["hash"]}, traps {first["pixelTrapMods"]}, '
          f'white {first["white"]}, measureText {first["canvasWidth"]} vs DOM {first["domWidth"]}; '
          f'noise mode traps {noise["pixelTrapMods"]}')
    for result in (first, again, other):
        assert result['pixelTrapMods'] == 0, 'natural mode modified 1px pixel traps'
        assert result['white'] == [255, 255, 255, 255], 'natural mode modified a solid fill'
        assert result['canvasWidth'] == result['domWidth'], 'measureText differs from the DOM width'
    assert first['hash'] == again['hash'], 'text rendering is not stable for one parameter set'
    assert first['hash'] != other['hash'], 'text rendering parameters do not change the Canvas output'
    assert noise['pixelTrapMods'] > 0, 'reference: pixel-noise mode should be observable by traps'


def check_natural_noise(original, candidate):
    def counts(rects):
        return {k: rects[k] for k in ('values', 'offGrid', 'mismatch', 'dpr')}
    for seed in (10101, 30303):
        natural = session(candidate, [f'--fingerprint={seed}', NATURAL, '--lang=en-US'], [AUDIO_JS, RECTS_JS])
        noise = session(candidate, [f'--fingerprint={seed}', '--lang=en-US'], [AUDIO_JS, RECTS_JS])
        print(f'Natural audio/rects (seed {seed}): natural audio={natural[0]} rects={counts(natural[1])}; '
              f'noise audio={noise[0]} rects={counts(noise[1])}')
        audio, rects = natural
        assert not audio['readBackChanged'] and not audio['passthroughChanged'], ('natural mode altered audio', audio)
        assert rects['dpr'] == 1 and rects['values'] >= 32 and rects['offGrid'] == 0, (
            'natural mode text rects off the 1/64 px grid at 100% scaling', counts(rects))
        assert rects['mismatch'] == 0, ('natural mode Range rects differ from element rects', counts(rects))
        # Reference: the probes do see the kernel's noise when it is on.
        assert noise[0]['passthroughChanged'], ('reference: audio noise should alter a passed-through buffer', noise[0])
        assert noise[1]['offGrid'] > 0, ('reference: ClientRects noise should leave the 1/64 px grid', counts(noise[1]))
    # At any scale natural mode gives exactly the rects of unmodified Chromium (original kernel, no --fingerprint);
    # at 125% neither stays on the 1/64 CSS px grid, so the grid test above only applies at 100%.
    for scale in ('1', '1.25'):
        extra = [f'--force-device-scale-factor={scale}', '--lang=en-US']
        stock, = session(original, extra, [RECTS_JS])
        ours, = session(candidate, ['--fingerprint=10101', NATURAL] + extra, [RECTS_JS])
        print(f'Rects at scale {scale}: stock {counts(stock)}, natural {counts(ours)}')
        assert stock['dpr'] == ours['dpr'] == float(scale), (stock['dpr'], ours['dpr'])
        assert ours['rects'] == stock['rects'], ('natural mode rects differ from unmodified Chromium', scale)


# Fonts outside the Windows base image (Office / user-installed); seeded hiding must stay as in the original.
# (Not "Arial Narrow" or "Franklin Gothic Heavy": a core name plus one Blink suffix is always kept.)
OTHER_FONTS = ['Aptos', 'Book Antiqua', 'Franklin Gothic Book', 'Franklin Gothic Demi', 'Bookman Old Style', 'Century', 'Century Gothic', 'Garamond',
               'Gill Sans MT', 'Lucida Bright', 'Tw Cen MT', 'Agency FB', 'Algerian', 'Bauhaus 93', 'Bodoni MT',
               'Broadway', 'Castellar', 'Chiller', 'Cooper Black', 'Elephant', 'Forte', 'Gigi', 'Haettenschweiler',
               'Jokerman', 'Magneto', 'Mistral', 'Onyx', 'Papyrus', 'Perpetua', 'Ravie', 'Rockwell', 'Stencil',
               'Vivaldi', 'Wide Latin', 'Leelawadee', 'Microsoft Uighur', 'Bookshelf Symbol 7',
               'MS Reference Sans Serif', 'MS Outlook', 'Lucida Sans']


def check_core_fonts(original, candidate):
    spec = json.loads((ROOT / 'tools' / 'font_150_patch.json').read_text('utf-8'))['tables']
    # Never-hidden names come from DirectWrite, not from the table under test: every name it gives the faces of
    # the base font files (families in every locale, en-us full names, PostScript names), plus CJK base fonts and
    # core names with one Blink suffix.
    base = font_allowlist.core_candidates(font_allowlist.base_fonts(dwrite_names.system_fonts(), Path('C:/Windows/Fonts')))
    core = list(dict.fromkeys(base + ['Microsoft YaHei', 'Microsoft YaHei UI', 'Microsoft JhengHei', 'SimSun', 'NSimSun',
                                      'Yu Gothic', 'MS Gothic', 'MS PGothic', 'Arial Medium', 'Segoe UI Regular',
                                      'Calibri Condensed', 'Tahoma Heavy']))
    fonts = core + [f for f in OTHER_FONTS if f not in core]
    script = FONTS_JS % json.dumps(fonts)
    installed, = session(original, ['--fingerprint=10101', '--disable-spoofing=font', '--lang=en-US'], [script])
    core_hidden_by_original = other_hidden = 0
    # Upstream's seeded hash hides these base names for these seeds (e.g. 20385: Franklin Gothic and 맑은 고딕,
    # 26819: Nirmala Text, 39248: Sans Serif Collection, 30303: Malgun Gothic); 10101 hides an Office font.
    expected_hidden = {20385: ['Franklin Gothic', '맑은 고딕'], 30303: ['Malgun Gothic']}
    for seed in (10101, 20385, 26819, 30303, 39248):
        orig, = session(original, [f'--fingerprint={seed}', '--lang=en-US'], [script])
        cand, = session(candidate, [f'--fingerprint={seed}', '--lang=en-US'], [script])
        for probe in ('canvas', 'local'):
            have = set(installed[probe])
            orig_missing = [f for f in fonts if f in have and f not in orig[probe]]
            cand_missing = [f for f in fonts if f in have and f not in cand[probe]]
            print(f'Core fonts (seed {seed}, {probe}): original hides {orig_missing}; candidate hides {cand_missing}')
            assert not [f for f in cand_missing if f in core], (seed, probe, 'core Windows font hidden', cand_missing)
            assert [f for f in cand_missing if f not in core] == [f for f in orig_missing if f not in core], (
                seed, probe, 'non-core font hiding differs from the original kernel', cand_missing, orig_missing)
            assert not [f for f in cand[probe] if f not in have], (seed, probe, 'font visible that is not installed')
            core_hidden_by_original += len([f for f in orig_missing if f in core])
            other_hidden += len([f for f in orig_missing if f not in core])
            if probe == 'canvas':
                for name in expected_hidden.get(seed, []):
                    assert name not in have or name in orig_missing, (seed, 'reference: original should hide', name)
    assert core_hidden_by_original, 'reference: the original kernel should hide some core font for these seeds'
    # Other platforms take the kernel's platform-font-list path, which the patch does not touch.
    tokens = spec['tokens']
    plain = [f for f in fonts if f.isascii() and not any(t in f.lower() for t in tokens)]
    plain_script = FONTS_JS % json.dumps(plain)
    orig_mac, = session(original, ['--fingerprint=30303', '--fingerprint-platform=macos', '--lang=en-US'], [plain_script])
    cand_mac, = session(candidate, ['--fingerprint=30303', '--fingerprint-platform=macos', '--lang=en-US'], [plain_script])
    print(f'Core fonts (macos platform): original {len(orig_mac["canvas"])}/{len(orig_mac["local"])}, '
          f'candidate {len(cand_mac["canvas"])}/{len(cand_mac["local"])} visible (canvas/local) of {len(plain)}')
    assert cand_mac == orig_mac, ('macos platform font behavior differs from the original kernel', cand_mac, orig_mac)
    if not other_hidden:
        print('Core fonts: non-core random hiding not observable (none of the listed Office fonts is installed here)')
    return other_hidden > 0


class Recorder(BaseHTTPRequestHandler):
    seen = []

    def do_GET(self):
        Recorder.seen.append({k.lower(): v for k, v in self.headers.items()})
        body = b'<!doctype html><title>memory</title>ok'
        self.send_response(200)
        self.send_header('Content-Type', 'text/html')
        self.send_header('Accept-CH', 'Device-Memory, Sec-CH-Device-Memory')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def check_device_memory(candidate):
    bucket = chromium_memory_bucket()
    value = f'{bucket:g}'
    server = ThreadingHTTPServer(('127.0.0.1', 0), Recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        page = f'http://127.0.0.1:{server.server_address[1]}/page'
        # Seed 10101 would report 8 through the kernel's seeded JS value; the flag pins the real bucket.
        js, = session(candidate, ['--fingerprint=10101', f'--fingerprint-memory={value}'],
                      ["fetch(location.href + '?sub', {credentials: 'omit'}).then(() => navigator.deviceMemory)"],
                      offline=False, page=page)
    finally:
        server.shutdown()
    hinted = [h for h in Recorder.seen if 'device-memory' in h]
    print(f'Device memory: bucket={value}, navigator.deviceMemory={js}, headers={[h["device-memory"] for h in hinted]}')
    assert float(js) == bucket, (js, bucket)
    assert hinted and all(float(h['device-memory']) == bucket for h in hinted), hinted
    assert all(float(h.get('sec-ch-device-memory', value)) == bucket for h in hinted), hinted


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--original', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, required=True)
    options = parser.parse_args()
    sys.stdout.reconfigure(errors='backslashreplace')  # font names in any script on any console code page
    original = options.original.resolve(strict=True)
    candidate = options.candidate.resolve(strict=True)
    checked = {
        'system font names': check_system_fonts(original, candidate),
        '--lang voice filter': check_voices(original, candidate),
        'non-core fonts keep the seeded random hiding': check_core_fonts(original, candidate),
    }
    check_natural_canvas(candidate)
    check_natural_noise(original, candidate)
    check_device_memory(candidate)
    passed = [name for name, ok in checked.items() if ok] + [
        'base Windows fonts never randomly hidden under any DirectWrite name (canvas and local(), five seeds; '
        'macos unchanged)',
        'natural Canvas (exact traps, DOM-consistent text, per-profile text rendering)',
        'natural audio and ClientRects (exact passthrough; at 100% on the 1/64 px grid with Range = element '
        'rects; at 100% and 125% identical to unmodified Chromium)',
        'Device-Memory JS/header agreement']
    print('PASS: ' + ', '.join(passed))
    skipped = [name for name, ok in checked.items() if not ok]
    if skipped:
        print('SKIPPED (not observable on this Windows): ' + ', '.join(skipped))
    print('Original profiles and installed binaries were not modified by this test.')
