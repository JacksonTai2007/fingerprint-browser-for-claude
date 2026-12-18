"""Headless Chromium regression tests for Simplified/Traditional Chinese font hiding.

Verifies original vs patched kernel across windows/macos/linux platform modes:
- Supplemental (language FOD), Office/WPS and third-party CJK families stay hidden on every platform
  (Canvas 2D, OffscreenCanvas, Web Worker, DOM span widths, @font-face local()).
- CJK families that ship in every Windows 10/11 image (Microsoft YaHei/JhengHei, SimSun, the
  MingLiU *-ExtB faces and their localized names) are visible on the windows platform exactly as
  installed (the original kernel with font spoofing off; its seeded random hiding no longer removes
  them), because a "Windows" without them matches no real Windows; on macos/linux they are hidden
  as before.
- Western control fonts and readable CJK fallback glyphs are preserved.
- Clean opt-out via --disable-spoofing=font.
"""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request

import websocket


# Present in every Windows 10/11 image (learn.microsoft.com windows_10/11_font_list base table).
CORE_CJK = [
    'Microsoft YaHei', 'Microsoft YaHei UI', '微软雅黑', 'microsoft yahei', 'MICROSOFT YAHEI',
    'Microsoft JhengHei', 'Microsoft JhengHei UI', '微軟正黑體',
    'SimSun', '宋体', 'NSimSun', '新宋体', 'SimSun-ExtB',
    'MingLiU-ExtB', 'PMingLiU-ExtB', 'MingLiU_HKSCS-ExtB', '細明體-ExtB',
    # Blink strips one weight/stretch suffix; full-width letters match case-insensitively
    'Microsoft YaHei Medium', 'Microsoft YaHei UI Semibold', 'SimSun Condensed', '微软雅黑 Semibold',
    'Microsoft JhengHei Black', 'ｍｓ ゴシック', 'ＭＳ ゴシック',
    'Microsoft YaHei Regular', 'SimSun regular', '宋体 Regular', 'ＭＳ ゴシック Regular', 'PMingLiU-ExtB Regular',
]

# @font-face local() takes full and PostScript names (any language) of the same core faces.
LOCAL_CORE = ['Microsoft YaHei', 'MicrosoftYaHei', 'Microsoft YaHei Bold', 'MicrosoftYaHei-Bold',
              'Microsoft YaHei UI Bold', '微软雅黑 Bold', 'Microsoft YaHei Fett', 'Microsoft JhengHei Bold',
              'MicrosoftJhengHeiRegular', '游ゴシック Bold', '游ゴシック Regular', 'SimSun', 'NSimSun',
              # localized full names match case-insensitively (Cyrillic, Latin-1, Greek, Latin Extended-A)
              'MICROSOFT YAHEI ПОЛУЖИРНЫЙ', 'microsoft yahei полужирный', 'MICROSOFT YAHEI FÉLKÖVÉR',
              'Microsoft JhengHei ΈΝΤΟΝΑ', 'Microsoft YaHei UI TUČNÉ']
LOCAL_HIDDEN = ['SimHei', 'KaiTi', 'DengXian', 'FangSong', 'DengXian Light', 'STXihei', 'PMingLiU', 'MingLiU',
                'DFKai-SB', 'Microsoft YaHei Mono']

# Language Features on Demand, Office/WPS/third-party and macOS CJK families: always hidden.
HIDDEN_CJK = [
    'SimHei', '黑体', 'FangSong', '仿宋', 'KaiTi', '楷体', 'DengXian', '等线',
    'PMingLiU', '新細明體', 'MingLiU', '細明體', 'MingLiU_HKSCS',
    'DFKai-SB', '標楷體', 'BiauKai', 'BiauKaiTC', 'BiauKaiHK',
    'YouYuan', '幼圆', 'LiSu', '隶书', 'STXihei', 'STKaiti', 'STSong', 'STFangsong', 'STZhongsong',
    'FZShuTi', 'FZYaoTi', 'SimSun-ExtG', 'Microsoft YaHei Mono',
    'PingFang SC', 'PingFang TC', 'PingFang HK', 'PingFang MO', '苹方-简', '蘋方-繁',
    'Hiragino Sans GB', '冬青黑体简体中文',
    'Heiti SC', 'Heiti TC', 'STHeiti', 'Songti SC', 'Songti TC', 'Kaiti SC', 'Kaiti TC', 'Yuanti SC', 'Yuanti TC',
    'LiHei Pro', 'LiSong Pro', 'Adobe Song Std', 'Adobe Ming Std',
    'Noto Sans SC', 'Noto Sans TC', 'Noto Sans HK', 'Noto Sans CJK SC', 'Noto Sans CJK TC',
    'Source Han Sans SC', 'Source Han Sans TC', 'WenQuanYi Micro Hei',
]

WESTERN_CONTROL = ['Arial', 'Times New Roman', 'Georgia', 'Courier New', 'Segoe UI']

PROBE_JS = r'''(async function(cjk, western, localCoreNames, localHiddenNames) {
  const bases = ['monospace', 'sans-serif', 'serif'];
  const samples = ['mmmmmmmmmmlli', 'BESbswy', '测试中文繁體字永'];
  function probeCanvas(ctx, list) {
    const baseW = {};
    for (const s of samples) {
      baseW[s] = {};
      for (const b of bases) {
        ctx.font = '72px ' + b;
        baseW[s][b] = ctx.measureText(s).width;
      }
    }
    const hits = [];
    for (const f of list) {
      let hit = false;
      for (const b of bases) {
        ctx.font = '72px "' + f + '", ' + b;
        for (const s of samples) {
          if (ctx.measureText(s).width !== baseW[s][b]) hit = true;
        }
      }
      if (hit) hits.push(f);
    }
    return hits;
  }

  const c = document.createElement('canvas');
  c.width = 1000; c.height = 100;
  const ctx = c.getContext('2d');
  const canvasCjk = probeCanvas(ctx, cjk);
  const canvasWest = probeCanvas(ctx, western);

  const oc = new OffscreenCanvas(1000, 100);
  const offscreenCjk = probeCanvas(oc.getContext('2d'), cjk);

  const workerSrc = `self.onmessage = e => {
    const {cjk, bases, samples} = e.data;
    const oc = new OffscreenCanvas(1000, 100);
    const ctx = oc.getContext('2d');
    const baseW = {};
    for (const s of samples) { baseW[s] = {}; for (const b of bases) { ctx.font = '72px ' + b; baseW[s][b] = ctx.measureText(s).width; } }
    const hits = [];
    for (const f of cjk) {
      let hit = false;
      for (const b of bases) { ctx.font = '72px "' + f + '", ' + b; for (const s of samples) if (ctx.measureText(s).width !== baseW[s][b]) hit = true; }
      if (hit) hits.push(f);
    }
    self.postMessage(hits);
  };`;
  const workerCjk = await new Promise(res => {
    const w = new Worker(URL.createObjectURL(new Blob([workerSrc], {type: 'text/javascript'})));
    w.onmessage = e => { w.terminate(); res(e.data); };
    w.postMessage({cjk, bases, samples});
  });

  const span = document.createElement('span');
  span.style.fontSize = '72px';
  span.style.position = 'absolute';
  span.style.visibility = 'hidden';
  span.textContent = 'mmmmmmmmmmlli';
  document.body.appendChild(span);
  const domBase = {};
  for (const b of bases) { span.style.fontFamily = b; domBase[b] = span.offsetWidth; }
  const domCjk = [];
  for (const f of cjk) {
    let hit = false;
    for (const b of bases) { span.style.fontFamily = '"' + f + '", ' + b; if (span.offsetWidth !== domBase[b]) hit = true; }
    if (hit) domCjk.push(f);
  }

  async function localLoads(name) {
    try {
      const ff = new FontFace('Probe' + Math.random().toString(36).slice(2), 'local("' + name + '")');
      await ff.load();
      return ff.status === 'loaded';
    } catch (e) {
      return false;
    }
  }
  const localCore = {}; for (const n of localCoreNames) localCore[n] = await localLoads(n);
  const localHidden = {}; for (const n of localHiddenNames) localHidden[n] = await localLoads(n);

  // Distinct glyph rendering check (ensures real CJK fallback glyphs, not tofu boxes)
  function charPx(ch) {
    ctx.clearRect(0, 0, 80, 80);
    ctx.fillStyle = '#000';
    ctx.font = '32px "Microsoft YaHei", sans-serif';
    ctx.fillText(ch, 5, 42);
    const d = ctx.getImageData(0, 0, 80, 80).data;
    let cnt = 0;
    for (let i = 3; i < d.length; i += 4) if (d[i] > 0) cnt++;
    return cnt;
  }

  return {
    canvasCjk, offscreenCjk, workerCjk, domCjk,
    canvasWest, localCore, localHidden,
    pxYi: charPx('一'), pxFan: charPx('繁'),
  };
})(%s, %s, %s, %s)'''


def run_probe(chrome, platform, disable_font=False):
    with tempfile.TemporaryDirectory(prefix='fp-font-test-') as directory:
        profile = Path(directory).resolve()
        args = [
            str(chrome), '--headless=new', f'--user-data-dir={profile}',
            '--fingerprint=10101', f'--fingerprint-platform={platform}',
            '--lang=en-US', '--accept-lang=en-US,en', '--timezone=America/New_York',
            '--no-first-run', '--no-default-browser-check',
            '--disable-background-networking', '--disable-component-update',
            '--disable-sync', '--disable-quic',
            '--proxy-server=http://127.0.0.1:9', '--proxy-bypass-list=<-loopback>',
            '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0', 'about:blank',
        ]
        if disable_font:
            args.append('--disable-spoofing=font')
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        process = subprocess.Popen(
            args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        ws = None
        try:
            active = profile / 'DevToolsActivePort'
            deadline = time.monotonic() + 30
            while not active.exists() and time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f'Test browser exited {process.returncode}')
                time.sleep(0.1)
            port = int(active.read_text().splitlines()[0])
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f'http://127.0.0.1:{port}/json/list', timeout=5) as response:
                page = next(t for t in json.load(response) if t['type'] == 'page')
            ws = websocket.create_connection(page['webSocketDebuggerUrl'], timeout=60, suppress_origin=True)
            expr = PROBE_JS % (json.dumps(CORE_CJK + HIDDEN_CJK, ensure_ascii=False), json.dumps(WESTERN_CONTROL),
                               json.dumps(LOCAL_CORE, ensure_ascii=False), json.dumps(LOCAL_HIDDEN, ensure_ascii=False))
            ws.send(json.dumps({
                'id': 1, 'method': 'Runtime.evaluate',
                'params': {'expression': expr, 'awaitPromise': True, 'returnByValue': True},
            }))
            while True:
                msg = json.loads(ws.recv())
                if msg.get('id') == 1:
                    return msg['result']['result']['value']
        finally:
            if ws is not None:
                try:
                    ws.send(json.dumps({'id': 2, 'method': 'Browser.close'}))
                except Exception:
                    pass
                ws.close()
            if process.poll() is None:
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    process.wait(timeout=5)


def split(hits):
    return [f for f in hits if f in CORE_CJK], [f for f in hits if f in HIDDEN_CJK]


def verify(original, candidate):
    baseline = run_probe(original, 'windows')
    # What this Windows has installed: the original kernel without font spoofing (no hiding at all).
    installed = run_probe(original, 'windows', disable_font=True)
    base_core, base_hidden = split(baseline['canvasCjk'])
    print(f'Original (windows): core={len(base_core)}, hidden-class={len(base_hidden)}, dom={len(baseline["domCjk"])}')
    assert base_hidden, ('This machine exposes no supplemental/third-party CJK font on the original kernel; '
                         'install one (e.g. the Chinese Simplified supplemental fonts) to make this test meaningful')
    base_local_hidden = [n for n, ok in baseline['localHidden'].items() if ok]
    assert base_local_hidden, ('No supplemental CJK font loads through @font-face local() on the original kernel; '
                               'the local() check would pass vacuously')
    print(f'Original local(): core={sum(baseline["localCore"].values())}/{len(LOCAL_CORE)}, hidden-class={base_local_hidden}')
    print(f'Installed (original, --disable-spoofing=font): core={len(split(installed["canvasCjk"])[0])}, '
          f'local core={sum(installed["localCore"].values())}/{len(LOCAL_CORE)}')

    for plat in ('windows', 'macos', 'linux'):
        res = run_probe(candidate, plat)
        print(f'Candidate ({plat}): canvasCjk={len(res["canvasCjk"])}, offscreen={len(res["offscreenCjk"])}, '
              f'worker={len(res["workerCjk"])}, dom={len(res["domCjk"])}, '
              f'west={len(res["canvasWest"])}, localCore={sum(res["localCore"].values())}, '
              f'localHidden={sum(res["localHidden"].values())}, pxYi={res["pxYi"]}, pxFan={res["pxFan"]}')
        for key in ('canvasCjk', 'offscreenCjk', 'workerCjk', 'domCjk'):
            core, hidden = split(res[key])
            assert hidden == [], (plat, key, 'supplemental/third-party CJK leak', hidden)
            if plat == 'windows':
                expected = split(installed[key])[0]
                assert core == expected, (plat, key, 'Windows core CJK fonts differ from the installed set', core, expected)
            else:
                assert core == [], (plat, key, 'Windows core CJK fonts visible on a non-Windows platform', core)
        assert not any(res['localHidden'].values()), (plat, '@font-face local() leak', res['localHidden'])
        if plat == 'windows':
            assert res['localCore'] == installed['localCore'], (plat, '@font-face local() of core faces differs',
                                                                res['localCore'], installed['localCore'])
        else:
            assert not any(res['localCore'].values()), (plat, '@font-face local() of core faces on non-Windows')
        assert len(res['canvasWest']) >= 3, (plat, 'Western control fonts broken', res['canvasWest'])
        if plat == 'windows':
            assert res['pxYi'] > 0 and res['pxFan'] > res['pxYi'] * 3, (
                'CJK fallback rendering broken on windows', res['pxYi'], res['pxFan']
            )

    opt_out = run_probe(candidate, 'windows', disable_font=True)
    print(f'Candidate opt-out (--disable-spoofing=font): canvasCjk={len(opt_out["canvasCjk"])}, '
          f'localHidden={sum(opt_out["localHidden"].values())}')
    assert split(opt_out['canvasCjk'])[1], '--disable-spoofing=font opt-out failed'
    assert opt_out['localHidden'] == installed['localHidden'], '--disable-spoofing=font opt-out did not restore local()'
    print('PASS: supplemental/third-party CJK hidden on Canvas/Offscreen/Worker/DOM/@font-face (windows/macos/linux), '
          'Windows core CJK visible exactly as installed on windows and hidden elsewhere, Western fonts and CJK fallback preserved, opt-out works.')
    print('Original profiles and installed binaries were not modified by this test.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--original', type=Path, required=True)
    parser.add_argument('--candidate', type=Path, required=True)
    options = parser.parse_args()
    verify(options.original.resolve(strict=True), options.candidate.resolve(strict=True))
