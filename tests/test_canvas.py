"""Real headless Canvas regression, using only fresh temporary profiles.

Dependencies: websocket-client, Pillow. No requests to real websites.
"""
import argparse
import base64
import io
import json
from pathlib import Path
import subprocess
import tempfile
import time
import urllib.request

from PIL import Image
from test_extension import CDP


PROBE = r'''(async () => {
  function paint(canvas, width, height) {
    canvas.width=width; canvas.height=height;
    const ctx=canvas.getContext('2d');
    ctx.fillStyle='#f60'; ctx.fillRect(0,0,width,height);
    ctx.fillStyle='#069'; ctx.font='18px Arial'; ctx.fillText('Canvas privacy test',2,28);
    ctx.fillStyle='#a2c'; ctx.beginPath(); ctx.arc(width*.7,height*.5,height*.3,0,Math.PI*2); ctx.fill();
    return ctx;
  }
  function b64(array) {
    let result='';
    for(let offset=0;offset<array.length;offset+=16384)
      result+=String.fromCharCode(...array.subarray(offset,offset+16384));
    return btoa(result);
  }
  async function inspect(offscreen,width,height) {
    const canvas=offscreen?new OffscreenCanvas(width,height):document.createElement('canvas');
    const ctx=paint(canvas,width,height);
    const metrics={};
    const tm=ctx.measureText('Canvas privacy test');
    for(const field of ['width','actualBoundingBoxLeft','actualBoundingBoxRight',
        'fontBoundingBoxAscent','fontBoundingBoxDescent','actualBoundingBoxAscent',
        'actualBoundingBoxDescent','emHeightAscent','emHeightDescent','hangingBaseline',
        'alphabeticBaseline','ideographicBaseline']) metrics[field]=tm[field];
    const read=()=>b64(ctx.getImageData(0,0,width,height).data);
    const raw=read();
    let stable=true;
    for(let i=0;i<20;i++) stable=stable && read()===raw;
    const crop=width>150?b64(ctx.getImageData(5,7,150,40).data):null;
    const one=width>150?b64(ctx.getImageData(12,20,1,1).data):null;
    const png=offscreen?null:canvas.toDataURL('image/png').split(',')[1];
    if(png) for(let i=0;i<3;i++) stable=stable && canvas.toDataURL('image/png').split(',')[1]===png;
    const blob=offscreen?await canvas.convertToBlob({type:'image/png'}):await new Promise(r=>canvas.toBlob(r,'image/png'));
    let invalid='no error';
    try {ctx.getImageData(0,0,0,1)}catch(error){invalid=error.name}
    return {width,height,metrics,emptyWidth:ctx.measureText('').width,raw,crop,one,png,
      blob:b64(new Uint8Array(await blob.arrayBuffer())),stable,after:read(),invalid};
  }
  const page=await inspect(false,220,60);
  const offscreen=await inspect(true,220,60);
  const source='const paint='+paint.toString()+';const b64='+b64.toString()+';const inspect='+inspect.toString()+
    ';inspect(true,220,60).then(v=>postMessage(v));';
  const objectURL=URL.createObjectURL(new Blob([source],{type:'text/javascript'}));
  const worker=new Worker(objectURL);
  const workerResult=await new Promise((resolve,reject)=>{
    worker.onmessage=e=>resolve(e.data); worker.onerror=e=>reject(new Error(e.message));
  });
  worker.terminate(); URL.revokeObjectURL(objectURL);
  const small=await inspect(false,1,1);
  const odd=await inspect(false,257,129);
  const transparent=document.createElement('canvas'); transparent.width=9; transparent.height=7;
  const tx=transparent.getContext('2d'); tx.fillStyle='rgba(39,91,143,.5)';tx.fillRect(0,0,9,7);
  const transparency=b64(tx.getImageData(0,0,9,7).data);
  const glCanvas=document.createElement('canvas'); glCanvas.width=16; glCanvas.height=8;
  const gl=glCanvas.getContext('webgl2',{preserveDrawingBuffer:true});
  if(!gl)throw new Error('WebGL2 unavailable');
  gl.clearColor(.25,.5,.75,1);gl.clear(gl.COLOR_BUFFER_BIT);
  gl.pixelStorei(gl.PACK_ROW_LENGTH,13);gl.pixelStorei(gl.PACK_SKIP_ROWS,2);gl.pixelStorei(gl.PACK_SKIP_PIXELS,1);
  const glBuffer=new Uint8Array(13*8*4+32).fill(0xa5);
  gl.readPixels(0,0,7,3,gl.RGBA,gl.UNSIGNED_BYTE,glBuffer.subarray(16,glBuffer.length-16));
  const glError=gl.getError();
  gl.pixelStorei(gl.PACK_ROW_LENGTH,0);gl.pixelStorei(gl.PACK_SKIP_ROWS,0);gl.pixelStorei(gl.PACK_SKIP_PIXELS,0);
  const packed=new Uint16Array(8*8+16).fill(0xa5a5);
  gl.readPixels(0,0,8,8,gl.RGBA,gl.UNSIGNED_SHORT_4_4_4_4,packed.subarray(8,packed.length-8));
  return {page,offscreen,worker:workerResult,small,odd,transparency,
    gl:{data:b64(glBuffer),error:glError,packed:b64(new Uint8Array(packed.buffer)),packedError:gl.getError()}};
})()'''


def run(chrome, seed, disabled):
    with tempfile.TemporaryDirectory(prefix='fp-canvas-test-') as directory:
        profile=Path(directory).resolve()
        args=[str(chrome),'--headless=new',f'--user-data-dir={profile}',f'--fingerprint={seed}',
              '--no-first-run','--no-default-browser-check','--disable-background-networking',
              '--disable-component-update','--disable-sync','--disable-quic',
              '--proxy-server=http://127.0.0.1:9','--proxy-bypass-list=<-loopback>',
              '--remote-debugging-address=127.0.0.1','--remote-debugging-port=0','about:blank']
        if disabled: args.insert(1,'--disable-spoofing=canvas')
        startup=subprocess.STARTUPINFO()
        startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow=subprocess.SW_HIDE
        process=subprocess.Popen(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                 startupinfo=startup,creationflags=subprocess.CREATE_NO_WINDOW)
        cdp=None
        try:
            active=profile/'DevToolsActivePort'
            deadline=time.monotonic()+20
            while not active.exists() and time.monotonic()<deadline:
                if process.poll() is not None: raise RuntimeError(f'Test browser exited {process.returncode}')
                time.sleep(.1)
            port=int(active.read_text().splitlines()[0])
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f'http://127.0.0.1:{port}/json/list',timeout=5) as response:
                page=next(t for t in json.load(response) if t['type']=='page')
            cdp=CDP(page['webSocketDebuggerUrl'])
            result=cdp.evaluate(PROBE)
            print(f'Observed seed={seed}, canvasDisabled={disabled}, width={result["page"]["metrics"]["width"]}')
            return result
        finally:
            if cdp is not None:
                try: cdp.call('Browser.close')
                finally: cdp.ws.close()
            if process.poll() is None:
                try: process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.terminate()  # Only this test's fresh process.
                    process.wait(timeout=5)


def raw(value):
    return base64.b64decode(value)


def decoded(value):
    return Image.open(io.BytesIO(raw(value))).convert('RGBA')


def verify(original, candidate):
    baseline=run(original,10101,True)
    first=run(candidate,10101,False)
    repeat=run(candidate,10101,False)
    other=run(candidate,20202,False)
    opted_out=run(candidate,10101,True)
    for kind in ['page','offscreen','worker','small','odd']:
        assert opted_out[kind]['raw']==baseline[kind]['raw'],(kind,'disable-spoofing opt-out failed')
        assert opted_out[kind]['metrics']==baseline[kind]['metrics'],(kind,'text opt-out failed')
    for label,result in [('baseline',baseline),('first',first),('repeat',repeat),('other',other)]:
        for kind in ['page','offscreen','worker','small','odd']:
            scene=result[kind]
            pixels=raw(scene['raw'])
            assert scene['stable'] and scene['raw']==scene['after'], (label,kind,'cumulative mutation')
            assert decoded(scene['blob']).tobytes()==pixels,(label,kind,'Blob differs from getImageData')
            if scene['png']:
                assert decoded(scene['png']).tobytes()==pixels,(label,kind,'toDataURL differs')
            assert scene['emptyWidth']==0 and scene['invalid']=='IndexSizeError'
            if scene['crop']:
                image=Image.frombytes('RGBA',(scene['width'],scene['height']),pixels)
                assert image.crop((5,7,155,47)).tobytes()==raw(scene['crop']),(label,kind,'subrect differs')
                assert image.crop((12,20,13,21)).tobytes()==raw(scene['one']),(label,kind,'single pixel differs')
        for kind in ['offscreen','worker']:
            assert result[kind]['raw']==result['page']['raw'],(label,kind,'context mismatch')
            assert result[kind]['metrics']==result['page']['metrics'],(label,kind,'text metrics mismatch')
        gl=result['gl']
        assert gl==baseline['gl'],(label,'native WebGL readback changed')
        assert gl['error']==0
        assert raw(gl['data'])[:16]==b'\xa5'*16 and raw(gl['data'])[-16:]==b'\xa5'*16
        assert raw(gl['packed'])[:16]==b'\xa5'*16 and raw(gl['packed'])[-16:]==b'\xa5'*16
        assert result['transparency']==baseline['transparency'],(label,'translucent pixels modified')
    for kind in ['page','offscreen','worker','odd']:
        assert first[kind]['raw']==repeat[kind]['raw'],(kind,'unstable seed')
        assert first[kind]['metrics']==repeat[kind]['metrics'],(kind,'unstable text metrics')
        assert first[kind]['blob']==repeat[kind]['blob'],(kind,'unstable encoded Blob')
        if first[kind]['png']:
            assert first[kind]['png']==repeat[kind]['png'],(kind,'unstable encoded PNG')
            assert first[kind]['png']!=other[kind]['png'],(kind,'PNG seed separation missing')
        assert first[kind]['raw']!=other[kind]['raw'],(kind,'no seed separation')
        a,b=raw(baseline[kind]['raw']),raw(first[kind]['raw'])
        assert a!=b,(kind,'spoofing is inactive')
        assert max(abs(x-y) for x,y in zip(a,b))<=1,(kind,'large pixel error')
        assert a[3::4]==b[3::4],(kind,'alpha changed')
        for field,value in baseline[kind]['metrics'].items():
            assert abs(first[kind]['metrics'][field]-value)<=max(abs(value)*0.000011,1e-10),(kind,field)
    print('PASS: seeded pixels/metrics, DOM/Offscreen/Worker, PNG/Blob consistency, subrect/1px, repeated reads, native GL/canaries, alpha preservation')
    print('Original profiles and installed binaries were not modified by this test.')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--original',required=True,type=Path)
    parser.add_argument('--candidate',required=True,type=Path)
    options=parser.parse_args()
    verify(options.original.resolve(strict=True),options.candidate.resolve(strict=True))
