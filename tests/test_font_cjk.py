"""Headless Chromium regression tests for Simplified/Traditional Chinese font hiding.

Verifies original vs patched kernel across windows/macos/linux platform modes:
- Canvas 2D measureText (ASCII + CJK probe strings)
- OffscreenCanvas & Web Worker measureText
- DOM span offsetWidth
- @font-face local("Microsoft YaHei")
- Preservation of Western control fonts & readable CJK fallback glyph rendering
- Clean opt-out via --disable-spoofing=font
"""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request

import websocket


CJK_FONTS = [
    'Microsoft YaHei', 'Microsoft YaHei UI', '微软雅黑', 'microsoft yahei', 'MICROSOFT YAHEI',
    'Microsoft JhengHei', 'Microsoft JhengHei UI', '微軟正黑體',
    'SimSun', '宋体', 'NSimSun', '新宋体', 'SimSun-ExtB',
    'SimHei', '黑体', 'FangSong', '仿宋', 'KaiTi', '楷体',
    'PMingLiU', '新細明體', 'PMingLiU-ExtB', 'MingLiU', '細明體', 'MingLiU-ExtB', 'MingLiU_HKSCS',
    'DFKai-SB', '標楷體', 'BiauKai', 'BiauKaiTC', 'BiauKaiHK',
    'DengXian', '等线', 'YouYuan', '幼圆', 'LiSu', '隶书',
    'PingFang SC', 'PingFang TC', 'PingFang HK', 'PingFang MO', '苹方-简', '蘋方-繁',
    'Hiragino Sans GB', '冬青黑体简体中文',
    'Heiti SC', 'Heiti TC', 'STHeiti', 'STSong', 'STKaiti', 'STFangsong', 'STXihei',
    'Songti SC', 'Songti TC', 'Kaiti SC', 'Kaiti TC', 'Yuanti SC', 'Yuanti TC',
    'LiHei Pro', 'LiSong Pro', 'Adobe Song Std', 'Adobe Ming Std',
    'Noto Sans SC', 'Noto Sans TC', 'Noto Sans HK', 'Noto Sans CJK SC', 'Noto Sans CJK TC',
    'Source Han Sans SC', 'Source Han Sans TC', 'WenQuanYi Micro Hei',
]

WESTERN_CONTROL = ['Arial', 'Times New Roman', 'Georgia', 'Courier New', 'Segoe UI']

PROBE_JS = r'''(async function(cjk, western) {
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

  let localFaceLoaded = false;
  try {
    const ff = new FontFace('ProbeYaHei', 'local("Microsoft YaHei")');
    await ff.load();
    localFaceLoaded = (ff.status === 'loaded');
  } catch (e) {
    localFaceLoaded = false;
  }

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
    canvasWest, localFaceLoaded,
    pxYi: charPx('一'), pxFan: charPx('繁'),
  };
})(%s, %s)'''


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
            expr = PROBE_JS % (json.dumps(CJK_FONTS, ensure_ascii=False), json.dumps(WESTERN_CONTROL))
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


def verify(original, candidate):
    if original is not None:
        orig_win = run_probe(original, 'windows')
        print(f'Original (windows): canvasCjk={len(orig_win["canvasCjk"])}, domCjk={len(orig_win["domCjk"])}')
        assert len(orig_win['canvasCjk']) > 0, 'Expected unpatched Windows kernel to expose CJK fonts as baseline'

    for plat in ('windows', 'macos', 'linux'):
        res = run_probe(candidate, plat)
        print(f'Candidate ({plat}): canvasCjk={len(res["canvasCjk"])}, offscreen={len(res["offscreenCjk"])}, '
              f'worker={len(res["workerCjk"])}, dom={len(res["domCjk"])}, '
              f'west={len(res["canvasWest"])}, localFace={res["localFaceLoaded"]}, '
              f'pxYi={res["pxYi"]}, pxFan={res["pxFan"]}')
        assert res['canvasCjk'] == [], (plat, 'Canvas CJK leak', res['canvasCjk'])
        assert res['offscreenCjk'] == [], (plat, 'OffscreenCanvas CJK leak', res['offscreenCjk'])
        assert res['workerCjk'] == [], (plat, 'Worker CJK leak', res['workerCjk'])
        assert res['domCjk'] == [], (plat, 'DOM CJK leak', res['domCjk'])
        assert not res['localFaceLoaded'], (plat, '@font-face local() CJK leak')
        assert len(res['canvasWest']) >= 3, (plat, 'Western control fonts broken', res['canvasWest'])
        if plat == 'windows':
            assert res['pxYi'] > 0 and res['pxFan'] > res['pxYi'] * 3, (
                'CJK fallback rendering broken on windows', res['pxYi'], res['pxFan']
            )

    opt_out = run_probe(candidate, 'windows', disable_font=True)
    print(f'Candidate opt-out (--disable-spoofing=font): canvasCjk={len(opt_out["canvasCjk"])}, localFace={opt_out["localFaceLoaded"]}')
    assert len(opt_out['canvasCjk']) > 0, '--disable-spoofing=font opt-out failed'
    print('PASS: 0 CJK fonts detected across Canvas/Offscreen/Worker/DOM/@font-face (windows/macos/linux), Western fonts and CJK fallback preserved, opt-out works.')
    print('Original profiles and installed binaries were not modified by this test.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--original', type=Path, default=None)
    parser.add_argument('--candidate', type=Path, required=True)
    options = parser.parse_args()
    verify(
        options.original.resolve(strict=True) if options.original else None,
        options.candidate.resolve(strict=True),
    )
