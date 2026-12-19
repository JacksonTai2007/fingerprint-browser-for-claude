"""Tests for building the newest engine on this machine (fp-engine.ps1, used by install.ps1 and the interface).

Everything runs on small synthetic engines and a synthetic patch file in temporary directories; nothing is launched.
Checks the single-pass copy and patch (changes inside, across and at the ends of the 4 MB chunks), the build manifest,
that a wrong source, a failed read-back or a broken patch file leaves nothing behind, that leftovers of interrupted
builds are only removed when no build holds them, and that install.ps1 builds the engine by itself.

With --original <chromium directory> also checks the committed data/engine_privacy_150.json against
tools/repair_canvas.py (needs pefile and keystone-engine) and builds the real engine in a temporary directory.
"""
import argparse
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
VERSION = '150.0.7871.186'
CHUNK = 1 << 22
PATCH = 'data/engine_privacy_150.json'


def powershell(code, *, timeout=300, env=None):
    """Run a script block after dot-sourcing fp-engine.ps1; returns (exit code, parsed JSON of the last line or text)."""
    with tempfile.TemporaryDirectory(prefix='fp-engine-ps-') as d:
        script = Path(d) / 'run.ps1'
        script.write_text("$ErrorActionPreference = 'Stop'\n[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false\n"
                          f". '{ROOT / 'fp-engine.ps1'}'\n" + code, encoding='utf-8-sig')
        r = subprocess.run([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)], capture_output=True, timeout=timeout,
                           env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    out = r.stdout.decode('utf-8').strip()
    assert r.returncode == 0, out + r.stderr.decode('utf-8', 'replace')
    return json.loads(out.splitlines()[-1])


def build(root, before='', hook=''):
    """New-FpEngineBuild + Run in one PowerShell; returns {state, message, percent} or {error}."""
    return powershell(f"""
$root = '{root}'
{before}
try {{
    $b = New-FpEngineBuild $root
    {hook}
    $b.Run()
    ConvertTo-Json -Compress ([ordered]@{{ state = $b.State; message = $b.Message; percent = $b.Percent }})
}} catch {{ ConvertTo-Json -Compress ([ordered]@{{ error = $_.Exception.Message }}) }}
""")


def synthetic(root, size=2 * CHUNK + 12345, seed=7):
    """An install directory with a small original engine and a patch file for it; returns the patched chrome.dll."""
    rnd = random.Random(seed)
    original = root / 'chromium'
    (original / 'locales').mkdir(parents=True)
    (original / 'Dictionaries').mkdir()  # an empty directory is kept, like in the upstream archive
    dll = bytearray(rnd.randbytes(size))
    (original / 'chrome.dll').write_bytes(dll)
    (original / 'chrome.exe').write_bytes(b'MZ synthetic browser, never started')
    (original / f'{VERSION}.manifest').write_text('synthetic', encoding='utf-8')
    (original / 'locales/en-US.pak').write_bytes(b'pak')
    (original / 'empty.bin').write_bytes(b'')
    (original / 'debug.log').write_text('runtime log', encoding='utf-8')
    for path in original.rglob('*'):
        if path.is_file():
            os.utime(path, (1_700_000_000, 1_700_000_000))
    # first byte, inside a chunk, across both chunk borders, adjacent changes, last byte
    spans = [(0, 1), (100, 7), (CHUNK - 3, 10), (CHUNK + 7, 2), (2 * CHUNK - 1, 2), (size - 1, 1)]
    patched = bytearray(dll)
    changes = []
    for offset, length in spans:
        blob = bytes((b ^ 0x5A) for b in dll[offset:offset + length])
        patched[offset:offset + length] = blob
        changes.append({'offset': offset, 'bytes': blob.hex()})
    write_patch(root, dll, patched, changes)
    return bytes(patched)


def write_patch(root, dll, patched, changes, **override):
    (root / 'data').mkdir(exist_ok=True)
    doc = {'schema': 1, 'id': 'chromium-privacy-150', 'recipe': 'privacy', 'sourceVersion': VERSION, 'chromeDllSize': len(dll),
           'sourceSha256': hashlib.sha256(dll).hexdigest(), 'resultSha256': hashlib.sha256(patched).hexdigest(), 'changes': changes}
    doc.update(override)
    (root / PATCH).write_text(json.dumps(doc), encoding='utf-8')
    return doc


def tree(directory):
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in directory.rglob('*') if p.is_file()}


def names(root):
    return sorted(p.name for p in root.iterdir())


def build_checks():
    with tempfile.TemporaryDirectory(prefix='fp-engine 构建 [1]-') as d:
        root = Path(d).resolve()
        patched = synthetic(root)
        source = tree(root / 'chromium')
        result = build(root)
        assert result == {'state': 'done', 'message': '', 'percent': 100}, result
        engine = root / 'chromium-privacy-150'
        assert names(root) == ['chromium', 'chromium-privacy-150', 'data'], names(root)
        got = tree(engine)
        manifest = json.loads(got.pop('fp-engine.json').decode('utf-8'))
        assert list(manifest) == ['schema', 'id', 'recipe', 'sourceVersion', 'chromeDllSize', 'builtAt'], manifest
        assert (manifest['schema'], manifest['id'], manifest['recipe'], manifest['sourceVersion'], manifest['chromeDllSize']) == \
            (1, 'chromium-privacy-150', 'privacy', VERSION, len(patched)), manifest
        assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d', manifest['builtAt']), manifest
        want = {k: v for k, v in source.items() if k != 'debug.log'} | {'chrome.dll': patched}
        assert got.keys() == want.keys(), got.keys() ^ want.keys()
        assert got == want, [k for k in want if got[k] != want[k]]
        assert (engine / 'Dictionaries').is_dir(), 'an empty directory was dropped'
        assert (engine / 'chrome.exe').stat().st_mtime == 1_700_000_000, 'file times are kept'
        assert tree(root / 'chromium') == source, 'the original engine was changed'
        again = build(root)
        assert '已经装好' in again['error'], again
        assert tree(engine).keys() == want.keys() | {'fp-engine.json'}
        print('PASS: one pass copies the original engine and applies every change (first / last byte, across chunk borders), writes the manifest, '
              'leaves out debug.log, keeps the original untouched and refuses to build over an existing engine')

        # ---------- nothing is left behind when something is wrong ----------
        shutil.rmtree(engine)
        dll = root / 'chromium/chrome.dll'
        good = dll.read_bytes()
        flipped = bytearray(good)
        flipped[CHUNK // 2] ^= 1
        dll.write_bytes(flipped)
        result = build(root)
        assert result['state'] == 'failed' and 'SHA-256' in result['message'], result
        assert names(root) == ['chromium', 'data'], names(root)
        dll.write_bytes(good)
        for hook, needle in (("$b.AfterWrite = { param($p) $f = [IO.File]::OpenWrite(\"$p\\chrome.dll\"); $f.WriteByte(1); $f.Dispose() }", '核对不通过'),
                             ("$b.AfterWrite = { param($p) throw 'disk gone' }", 'disk gone'),
                             ("$b.AfterWrite = { param($p) Remove-Item -LiteralPath \"$p\\chrome.dll\" }", 'chrome.dll')):
            result = build(root, hook=hook)
            assert result['state'] == 'failed' and needle in result['message'], (hook, result)
            assert names(root) == ['chromium', 'data'], (hook, names(root))
        # refused before anything is written
        dll.write_bytes(good[:-1])
        assert f'不是 {VERSION}' in build(root)['error']
        dll.write_bytes(good)
        (root / 'chromium/chrome.exe').rename(root / 'chrome.exe.off')
        assert '没有原版内核' in build(root)['error']
        (root / 'chrome.exe.off').rename(root / 'chromium/chrome.exe')
        engine.mkdir()
        assert '不完整' in build(root)['error']
        engine.rmdir()
        doc = json.loads((root / PATCH).read_text('utf-8'))
        for change in ({'schema': 2}, {'sourceSha256': 'x'}, {'resultSha256': doc['resultSha256'].upper()}, {'chromeDllSize': '5'}, {'changes': []},
                       {'changes': doc['changes'][::-1]}, {'changes': [{'offset': len(good), 'bytes': '00'}]}, {'changes': [{'offset': 1, 'bytes': '0'}]},
                       {'changes': [{'offset': 1, 'bytes': 'zz'}]}, {'changes': [{'offset': -1, 'bytes': '00'}]}, {'changes': [{'offset': 5, 'bytes': '0000'}, {'offset': 6, 'bytes': '00'}]}):
            (root / PATCH).write_text(json.dumps(doc | change), encoding='utf-8')
            assert '补丁文件内容不对' in build(root)['error'], change
        (root / PATCH).write_text('{', encoding='utf-8')
        assert '补丁文件读不了' in build(root)['error']
        (root / PATCH).unlink()
        assert '补丁文件读不了' in build(root)['error']
        (root / PATCH).write_text(json.dumps(doc), encoding='utf-8')
        assert names(root) == ['chromium', 'data'], names(root)
        print('PASS: another chrome.dll (by SHA-256 or size), a bad read-back, an error half way, a missing original engine, an incomplete target and '
              'every malformed patch file are refused or rolled back without leaving a directory')

        # ---------- leftovers of interrupted builds ----------
        for name, lock in (('free', True), ('held', True), ('foreign', False)):
            stale = root / f'chromium-privacy-150.partial-{name}'
            stale.mkdir()
            (stale / 'chrome.dll').write_bytes(b'half')
            if lock:
                (stale / '.lock').write_bytes(b'')
        result = build(root, before="$held = [IO.File]::Open(\"$root\\chromium-privacy-150.partial-held\\.lock\", 'Open', 'ReadWrite', 'None')")
        assert result['state'] == 'done', result
        assert names(root) == ['chromium', 'chromium-privacy-150', 'chromium-privacy-150.partial-foreign', 'chromium-privacy-150.partial-held', 'data'], names(root)
        for name in ('held', 'foreign'):
            shutil.rmtree(root / f'chromium-privacy-150.partial-{name}')
        # A build that is killed half way leaves its lock behind, so the next build cleans up after it
        shutil.rmtree(engine)
        marker = root / 'data/half-way'
        script = root / 'data/killed.ps1'
        script.write_text(f". '{ROOT / 'fp-engine.ps1'}'\n$b = New-FpEngineBuild '{root}'\n"
                          f"$b.AfterWrite = {{ param($p) [IO.File]::WriteAllText('{marker}', $p); Start-Sleep 120 }}\n$b.Run()\n", encoding='utf-8-sig')
        victim = subprocess.Popen([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(script)], creationflags=subprocess.CREATE_NO_WINDOW)
        for _ in range(600):
            if marker.exists() and marker.read_text('utf-8'):
                break
            time.sleep(.05)
        partial = root / f'chromium-privacy-150.partial-{victim.pid}'
        assert partial.is_dir() and not engine.exists(), names(root)
        victim.kill()
        victim.wait(timeout=30)
        assert (partial / '.lock').is_file() and (partial / 'chrome.dll').is_file(), 'the killed build left no lock: nobody could tell it is dead'
        assert build(root)['state'] == 'done'
        assert names(root) == ['chromium', 'chromium-privacy-150', 'data'] and not (engine / '.lock').exists(), names(root)
        print('PASS: a leftover .partial directory is removed only when its lock is free: a killed build is cleaned up by the next one, a build in use '
              'and a directory without a lock stay')


def background_check():
    """Start() runs in the background with progress for the interface."""
    with tempfile.TemporaryDirectory(prefix='fp-engine-bg-') as d:
        root = Path(d).resolve()
        synthetic(root, size=30 * CHUNK + 5)
        seen = powershell(f"""
$b = New-FpEngineBuild '{root}'
$first = $b.State
$b.Start()
$states = New-Object System.Collections.Generic.List[string]
$percents = New-Object System.Collections.Generic.List[int]
while ($b.State -eq 'running') {{ $states.Add($b.State); $percents.Add($b.Percent); Start-Sleep -Milliseconds 5 }}
ConvertTo-Json -Compress ([ordered]@{{ first = $first; state = $b.State; percent = $b.Percent; percents = [int[]]$percents }})
""")
        assert seen['first'] == 'idle' and seen['state'] == 'done' and seen['percent'] == 100, seen
        percents = seen['percents']
        assert percents and percents == sorted(percents) and max(percents) <= 99, percents
        print(f'PASS: a background build reports rising progress ({len(percents)} samples, 100 only when the directory is in place)')


def install_checks():
    """install.ps1 from a source copy whose patch matches the synthetic engine: builds it, and says why when it cannot."""
    files = [line.strip() for line in (ROOT / 'packaging/app-files.txt').read_text('utf-8').splitlines() if line.strip() and not line.startswith('#')]
    with tempfile.TemporaryDirectory(prefix='fp-engine-install-') as d:
        base = Path(d).resolve()
        source, target = base / 'source', base / 'target dir'
        for rel in files + ['install.ps1', 'packaging/app-files.txt']:
            (source / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, source / rel)
        target.mkdir()

        def install(*args):
            r = subprocess.run([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(source / 'install.ps1'), '-InstallDir', str(target),
                                '-NoShortcut', *args], capture_output=True, timeout=300, creationflags=subprocess.CREATE_NO_WINDOW)
            return r.returncode, (r.stdout + r.stderr).decode('oem', 'replace')
        code, out = install()
        assert code != 0 and 'chromium' in out and not (target / 'fp.ps1').exists(), (code, out)
        patched = synthetic(target)
        (target / PATCH).replace(source / PATCH)
        shutil.rmtree(target / 'data')
        profile = target / 'profiles/甲/fingerprint.json'
        profile.parent.mkdir(parents=True)
        profile.write_text('{"seed": 1}', encoding='utf-8')
        code, out = install('-NoEngine')
        assert code == 0 and not (target / 'chromium-privacy-150').exists(), (code, out)
        code, out = install()
        assert code == 0 and (target / 'chromium-privacy-150/chrome.dll').read_bytes() == patched, (code, out)
        assert profile.read_text('utf-8') == '{"seed": 1}'
        stamp = (target / 'chromium-privacy-150/fp-engine.json').read_bytes()
        code, out = install()
        assert code == 0 and (target / 'chromium-privacy-150/fp-engine.json').read_bytes() == stamp, 'an installed engine was rebuilt'
        for rel in files:
            assert (target / rel).read_bytes() == (source / rel).read_bytes(), rel
        shutil.rmtree(target / 'chromium-privacy-150')
        (target / 'chromium/chrome.dll').write_bytes(b'another version')
        code, out = install()
        assert code == 0 and not (target / 'chromium-privacy-150').exists(), (code, out)
        print(f'PASS: install.ps1 copies exactly the {len(files)} listed files, builds the newest engine from the original one (not with -NoEngine, not '
              'again when it is there), still succeeds without it when the original engine does not fit, and refuses a directory without any engine')


def real_check(original):
    sys.path.insert(0, str(ROOT / 'tools'))
    import repair_canvas
    committed = (ROOT / PATCH).read_text('utf-8')
    with tempfile.TemporaryDirectory(prefix='fp-engine-real-') as d:
        root = Path(d).resolve()
        exported = root / 'patch.json'
        data = repair_canvas.build(original, None, export=exported)
        assert exported.read_text('utf-8') == committed, f'{PATCH} is out of date: run tools/repair_canvas.py --export-patch again'
        (root / 'data').mkdir()
        (root / PATCH).write_text(committed, encoding='utf-8')
        started = time.time()
        result = powershell(f"$b = New-FpEngineBuild '{root}' '{original}'; $b.Run(); ConvertTo-Json -Compress ([ordered]@{{ state = $b.State; message = $b.Message }})")
        assert result == {'state': 'done', 'message': ''}, result
        assert (root / 'chromium-privacy-150/chrome.dll').read_bytes() == data
        print(f'PASS: the real engine built by fp-engine.ps1 ({time.time() - started:.0f}s) equals tools/repair_canvas.py byte for byte, and the '
              'committed patch file is up to date')


def committed_patch_check():
    raw = (ROOT / PATCH).read_bytes()
    assert b'\r' not in raw and not raw.startswith(b'\xef\xbb\xbf')
    doc = json.loads(raw)
    canvas = json.loads((ROOT / 'tools/canvas_150_patch.json').read_text('utf-8'))
    assert (doc['schema'], doc['id'], doc['recipe'], doc['sourceVersion'], doc['chromeDllSize']) == \
        (1, 'chromium-privacy-150', 'privacy', canvas['version'], canvas['dll_size']), doc['id']
    notices = (ROOT / 'THIRD-PARTY-NOTICES.txt').read_text('utf-8')
    assert f'共 {len(doc["changes"])} 处' in notices and f'({len(doc["changes"])} places' in notices, 'the notices name another number of changes'
    listing = json.loads((ROOT / 'packaging/engine-files.json').read_text('utf-8'))
    by_path = {f['path']: f for f in listing['files']}
    assert len(by_path) == 76 and by_path['chrome.dll']['size'] == doc['chromeDllSize'] and listing['sha256'] in notices, listing['archive']
    print(f'PASS: the committed patch ({len(doc["changes"])} changes) matches the documented build; notices and the upstream file list agree')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--original', type=Path, help='the original engine directory (chromium), only read')
    args = parser.parse_args()
    committed_patch_check()
    build_checks()
    background_check()
    install_checks()
    if args.original:
        real_check(args.original.resolve())
    print('All engine build checks passed.')
