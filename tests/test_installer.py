"""Tests for the installer (packaging/).

Without arguments: static checks of the file list, versions, ids, line endings and the launcher build; nothing is installed.

With --setup <FingerprintBrowser-x.y.z-x64-Setup.exe> also installs for real into a temporary directory (its name has a
space and Chinese characters), silently and without a desktop shortcut, and checks: every file, the Windows uninstall entry
and Start menu shortcut, upgrades in place (profiles untouched, the same engine skipped while a browser is using it, a
different engine refused while in use and repaired afterwards, a copy that fails half way leaves the old version working),
refused locations, uninstall keeping the profiles and /DELETEDATA=1 removing them. The installer registers itself for the current user while the test runs, so the test refuses to
run when the product is already installed with it; an existing desktop shortcut is only compared, never changed.
"""
import argparse
import ctypes
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
QUIET = dict(creationflags=subprocess.CREATE_NO_WINDOW)
ISS = (ROOT / 'packaging/FingerprintBrowser.iss').read_text('utf-8-sig')
APP_ID = re.search(r'^AppId=\{(\{[0-9A-F-]{36}\})\s*$', ISS, re.M).group(1)
UNINSTALL_KEY = rf'Software\Microsoft\Windows\CurrentVersion\Uninstall\{APP_ID}_is1'
VERSION = re.search(r"^\$FpVersion = '(\d+\.\d+\.\d+)'\r?$", (ROOT / 'fp.ps1').read_text('utf-8-sig'), re.M).group(1)
ENGINE = 'chromium-privacy-150'


def app_files():
    return [line.strip() for line in (ROOT / 'packaging/app-files.txt').read_text('utf-8').splitlines() if line.strip() and not line.startswith('#')]


def static_checks():
    files = app_files()
    assert len(files) == len(set(files)) and all((ROOT / f).is_file() for f in files), files
    # A new file of the interface, check page, data or extension must be listed (or be one of the known exceptions)
    for folder in ('ui', 'check', 'data', 'extensions/claude-privacy'):
        have = {p.relative_to(ROOT).as_posix() for p in (ROOT / folder).rglob('*') if p.is_file() and '_metadata' not in p.parts}
        assert have - set(files) == ({'ui/js/mock-api.js'} if folder == 'ui' else set()), have - set(files)
    assert not [f for f in files if f.startswith(('profiles', 'ui-data', 'chromium', 'tools', 'tests', 'packaging'))], files
    assert ISS.count(APP_ID) == 2, 'the version check must read the uninstall entry of the same AppId'
    engine = re.search(r'^#define EngineId "([^"]+)"', ISS, re.M).group(1)
    first = re.search(r"\$FpEngineTable = @\(\s*\[pscustomobject\]@\{ Id = '([^']+)'", (ROOT / 'fp.ps1').read_text('utf-8-sig')).group(1)
    patch = json.loads((ROOT / 'data/engine_privacy_150.json').read_text('utf-8'))
    assert engine == first == patch['id'] == ENGINE, (engine, first, patch['id'])
    assert f'## {VERSION}' in (ROOT / 'CHANGELOG.md').read_text('utf-8'), f'CHANGELOG.md has no entry for {VERSION}'
    for name in re.findall(r'assets\\([\w.-]+)', ISS):
        assert (ROOT / 'packaging/assets' / name).is_file(), name
    for path in [*ROOT.glob('*.ps1'), *(ROOT / 'packaging').glob('*.ps1'), ROOT / 'packaging/FingerprintBrowser.iss']:
        raw = path.read_bytes()
        assert raw.startswith(b'\xef\xbb\xbf') and raw.count(b'\n') == raw.count(b'\r\n'), f'{path.name}: needs a BOM and CRLF (Windows PowerShell 5.1)'
    with tempfile.TemporaryDirectory(prefix='fp-launcher-') as d:
        exe = Path(d) / 'FingerprintBrowser.exe'
        r = subprocess.run([PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(ROOT / 'packaging/build-launcher.ps1'), '-OutFile', str(exe)],
                           capture_output=True, timeout=120, **QUIET)
        assert r.returncode == 0 and exe.is_file(), (r.stdout + r.stderr).decode('oem', 'replace')
        assert [p.name for p in Path(d).iterdir()] == [exe.name]
        info = file_version(exe)
        assert (info['ProductVersion'], info['FileVersion'], info['ProductName']) == (VERSION, VERSION + '.0', '指纹浏览器'), info
        assert exe.read_bytes().count(b'PerMonitorV2') == 1 and b'asInvoker' in exe.read_bytes()
    print(f'PASS: the {len(files)} listed files are complete, ids and versions agree ({VERSION}), scripts have BOM and CRLF, and the launcher builds with '
          'its version, manifest and icon')


def file_version(path):
    code = ("[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; $v = (Get-Item -LiteralPath $env:FP_FILE).VersionInfo; "
            "ConvertTo-Json -Compress @{ ProductVersion = \"$($v.ProductVersion)\".Trim(); FileVersion = \"$($v.FileVersion)\".Trim(); ProductName = \"$($v.ProductName)\".Trim() }")
    r = subprocess.run([PS, '-NoProfile', '-Command', code], capture_output=True, timeout=60, env=os.environ | {'FP_FILE': str(path)}, **QUIET)
    return json.loads(r.stdout.decode('utf-8'))


def uninstall_entry():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
            return {winreg.EnumValue(key, i)[0]: winreg.EnumValue(key, i)[1] for i in range(winreg.QueryInfoKey(key)[1])}
    except FileNotFoundError:
        return None


def folder(name):
    r = subprocess.run([PS, '-NoProfile', '-Command', f"[Console]::OutputEncoding = New-Object Text.UTF8Encoding $false; [Environment]::GetFolderPath('{name}')"],
                       capture_output=True, timeout=60, **QUIET)
    return Path(r.stdout.decode('utf-8').strip())


def snapshot(directory):
    return {p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in directory.rglob('*') if p.is_file()}


class Locked:
    """Holds a file open without sharing, like another program that is using it."""

    def __init__(self, path):
        create = ctypes.WinDLL('kernel32', use_last_error=True).CreateFileW
        create.restype = ctypes.c_void_p
        self.handle = create(str(path), 0x80000000, 0, None, 3, 0, None)
        assert self.handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()

    def close(self):
        ctypes.WinDLL('kernel32').CloseHandle(ctypes.c_void_p(self.handle))


def engine_check(target):
    """Get-FpEngineCheck of the installed launcher for the newest engine: what it would do with this directory."""
    code = ("$t = $null; $e = $null; $ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $env:FP_ROOT 'fp.ps1'), [ref]$t, [ref]$e); "
            "foreach ($n in 'Get-FpEngineInfo', 'Get-FpEngineCheck') { $f = $ast.Find({ param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst] "
            "-and $x.Name -eq $n }, $true); . ([scriptblock]::Create($f.Extent.Text)) }; "
            f"$FpEngineTable = @([pscustomobject]@{{ Id = '{ENGINE}'; Recipe = 'privacy' }}); $Root = $env:FP_ROOT; Get-FpEngineCheck '{ENGINE}'")
    r = subprocess.run([PS, '-NoProfile', '-Command', code], capture_output=True, timeout=60, env=os.environ | {'FP_ROOT': str(target)}, **QUIET)
    return r.stdout.decode('oem').strip()


def install_checks(setup):
    assert uninstall_entry() is None, '指纹浏览器已经用安装程序装在这台电脑上：这个测试会改它的卸载信息，先卸载（环境数据默认保留）再跑'
    info = file_version(setup)
    assert info['ProductVersion'] == VERSION, (info, VERSION)
    start_menu, desktop = folder('Programs') / '指纹浏览器.lnk', folder('Desktop') / '指纹浏览器.lnk'
    assert not start_menu.exists(), start_menu
    desktop_before = desktop.read_bytes() if desktop.exists() else None
    with tempfile.TemporaryDirectory(prefix='fp-setup 测试-', ignore_cleanup_errors=True) as d:
        base = Path(d).resolve()
        target, log = base / '指纹 浏览器', base / 'setup.log'

        def run(directory, *args):
            log.unlink(missing_ok=True)
            r = subprocess.run(f'"{setup}" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /MERGETASKS="!desktopicon" /DIR="{directory}" /LOG="{log}" {" ".join(args)}',
                               timeout=900, **QUIET)
            return r.returncode

        def uninstall(*args):
            code = subprocess.run(f'"{target / "unins000.exe"}" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART {" ".join(args)}', timeout=300, **QUIET).returncode
            for _ in range(100):  # the uninstaller finishes from a copy of itself
                if uninstall_entry() is None and not (target / 'unins000.exe').exists():
                    break
                time.sleep(.1)
            return code
        browser = None
        try:
            # ---------- locations that cannot work ----------
            blocked = Path(os.environ['SystemRoot']) / 'fp-setup-test'
            for bad in (r'\\localhost\c$\fp-setup-test', r'relative\path', base / ('x' * 120), Path(base.anchor), blocked):
                assert run(bad) == 1 and uninstall_entry() is None and not (Path(bad) / 'fp.ps1').exists(), bad
            print('PASS: a network path, a relative path, a path that is too long, a drive root and a directory without write access are refused '
                  '(exit 1) and nothing is installed')

            # ---------- fresh install ----------
            profile = target / 'profiles/甲'
            (profile / 'data/Default').mkdir(parents=True)
            (profile / 'fingerprint.json').write_text('{"seed": 4242, "platform": "windows", "brand": "Chrome", "timezone": "Asia/Tokyo", "lang": "ja-JP"}', encoding='utf-8')
            jar = profile / 'data/keep.bin'  # a file the browser itself never touches
            jar.write_bytes(b'stands for the browser data')
            # Directories an older install.ps1 made: the uninstaller did not create them, it still has to remove them when empty
            for rel in app_files():
                (target / rel).parent.mkdir(parents=True, exist_ok=True)
            # Data that is hard to delete: a path over 260 characters, as browser profiles have them
            deep = target / 'profiles/甲/data' / ('d' * 100) / ('e' * 100) / ('f' * 100)
            os.makedirs('\\\\?\\' + str(deep))
            Path('\\\\?\\' + str(deep / 'file')).write_bytes(b'x')
            data = snapshot(target / 'profiles')
            started = time.time()
            assert run(target) == 0, log.read_text('utf-8-sig')[-3000:]
            took = time.time() - started
            assert snapshot(target / 'profiles') == data and engine_check(target) == 'ok'
            for rel in app_files():
                assert (target / rel).read_bytes() == (ROOT / rel).read_bytes(), rel
            engine = target / ENGINE
            patch = json.loads((ROOT / 'data/engine_privacy_150.json').read_text('utf-8'))
            listing = {f['path']: f['size'] for f in json.loads((ROOT / 'packaging/engine-files.json').read_text('utf-8'))['files']}
            have = {p.relative_to(engine).as_posix(): p.stat().st_size for p in engine.rglob('*') if p.is_file()}
            assert have.pop('fp-engine.json') and have == listing, set(have.items()) ^ set(listing.items())
            assert hashlib.sha256((engine / 'chrome.dll').read_bytes()).hexdigest() == patch['resultSha256']
            assert sorted(p.name for p in target.iterdir()) == sorted(
                {Path(f).parts[0] for f in app_files()} | {'FingerprintBrowser.exe', ENGINE, 'profiles', 'unins000.dat', 'unins000.exe'})
            entry = uninstall_entry()
            assert (entry['DisplayName'], entry['DisplayVersion'], entry['InstallLocation'].rstrip('\\')) == ('指纹浏览器', VERSION, str(target)), entry
            assert entry['EstimatedSize'] > 400_000 and entry['DisplayIcon'] == str(target / 'FingerprintBrowser.exe'), entry
            assert start_menu.is_file() and (desktop.read_bytes() if desktop.exists() else None) == desktop_before
            print(f'PASS: a silent install ({took:.0f}s) puts exactly the listed files and the whole newest engine in place, registers the uninstaller and the '
                  'Start menu shortcut, and leaves existing profiles and the desktop shortcut alone')

            # ---------- upgrade in place ----------
            browser = subprocess.Popen([str(engine / 'chrome.exe'), '--headless', '--no-first-run', f'--user-data-dir={profile / "data"}',
                                        '--proxy-server=127.0.0.1:9', '--disable-background-networking', 'about:blank'],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **QUIET)
            time.sleep(3)
            assert browser.poll() is None, 'the installed engine did not start'
            (target / 'fp.ps1').write_text('# old', encoding='utf-8')
            assert run(target) == 0 and browser.poll() is None, log.read_text('utf-8-sig')[-3000:]
            assert (target / 'fp.ps1').read_bytes() == (ROOT / 'fp.ps1').read_bytes() and '已经是同一个，跳过' in log.read_text('utf-8-sig')
            small = engine / 'vk_swiftshader_icd.json'
            good = small.read_bytes()
            small.write_bytes(good + b'\n')
            (target / 'fp.ps1').write_text('# old', encoding='utf-8')
            code = run(target)
            assert code == 7 and (target / 'fp.ps1').read_text('utf-8') == '# old' and browser.poll() is None, (code, log.read_text('utf-8-sig')[-2000:])
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(browser.pid)], capture_output=True, **QUIET)
            browser.wait(timeout=30)
            time.sleep(1)
            assert run(target) == 0 and small.read_bytes() == good and (target / 'fp.ps1').read_bytes() == (ROOT / 'fp.ps1').read_bytes()
            assert (profile / 'fingerprint.json').read_text('utf-8').startswith('{"seed": 4242')
            print('PASS: an upgrade skips the same engine while a browser is using it, refuses (exit 7, nothing changed) to replace a different engine in '
                  'use, and repairs it once the browser is closed')

            # ---------- a copy that fails half way, a damaged manifest, a manager window without its service ----------
            small.write_bytes(good + b'\n')
            (target / 'fp.ps1').write_text((ROOT / 'fp.ps1').read_text('utf-8-sig') + '# old\n', encoding='utf-8-sig')
            old = (target / 'fp.ps1').read_bytes()
            held = Locked(engine / 'resources.pak')
            try:
                code = run(target)
            finally:
                held.close()
            assert code == 5 and (target / 'fp.ps1').read_bytes() == old, (code, log.read_text('utf-8-sig')[-2000:])
            for rel in app_files():
                assert (target / rel).is_file(), f'{rel} is missing after a failed upgrade'
            assert engine_check(target) == 'mismatch', 'a half replaced engine must not be launched'
            assert run(target) == 0 and engine_check(target) == 'ok' and (target / 'fp.ps1').read_bytes() == (ROOT / 'fp.ps1').read_bytes()
            (engine / 'fp-engine.json').write_bytes(b'')
            assert engine_check(target) == 'mismatch' and run(target) == 0 and engine_check(target) == 'ok'
            assert '已经是同一个，跳过' in log.read_text('utf-8-sig')
            browser = subprocess.Popen([str(engine / 'chrome.exe'), '--headless', '--no-first-run', f'--user-data-dir={target / "ui-data"}',
                                        '--proxy-server=127.0.0.1:9', '--disable-background-networking', 'about:blank'],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **QUIET)
            time.sleep(3)
            (target / 'fp.ps1').write_text('# old', encoding='utf-8')
            assert run(target) == 7 and (target / 'fp.ps1').read_text('utf-8') == '# old' and browser.poll() is None, log.read_text('utf-8-sig')[-2000:]
            subprocess.run(['taskkill', '/F', '/T', '/PID', str(browser.pid)], capture_output=True, **QUIET)
            browser.wait(timeout=30)
            time.sleep(1)
            assert run(target) == 0
            print('PASS: when copying the engine fails half way (exit 5) the old program files all stay in place and the launcher refuses the half replaced '
                  'engine until setup runs again; a damaged manifest is repaired; a manager window that does not close stops the upgrade (exit 7)')

            # ---------- uninstall ----------
            shutil.rmtree(target / 'ui-data', ignore_errors=True)
            # What the program itself leaves in its folders: the browser's ruleset cache, its log, an interrupted engine build
            for rel in ('extensions/claude-privacy/_metadata/generated_indexed_rulesets/_ruleset1', f'{ENGINE}/debug.log', f'{ENGINE}.partial-77/chrome.dll'):
                (target / rel).parent.mkdir(parents=True, exist_ok=True)
                (target / rel).write_bytes(b'left by the program')
            assert uninstall() == 0 and uninstall_entry() is None and not start_menu.exists()
            assert [p.name for p in target.iterdir()] == ['profiles'], [p.name for p in target.iterdir()]
            assert jar.read_bytes() == b'stands for the browser data' and Path('\\\\?\\' + str(deep / 'file')).exists(), 'the profile data was touched'
            assert run(target) == 0 and (profile / 'fingerprint.json').is_file()
            assert uninstall('/DELETEDATA=1') == 0
            for _ in range(150):  # the data goes last, after the uninstaller has reported success
                if not target.exists():
                    break
                time.sleep(.1)
            assert not target.exists(), [p.name for p in target.iterdir()]
            assert (desktop.read_bytes() if desktop.exists() else None) == desktop_before
            print('PASS: uninstalling keeps the profiles (a new install in the same directory finds them); /DELETEDATA=1 removes everything; no '
                  'registry entry or shortcut is left')
        finally:
            if browser and browser.poll() is None:
                subprocess.run(['taskkill', '/F', '/T', '/PID', str(browser.pid)], capture_output=True, **QUIET)
            if uninstall_entry() is not None and (target / 'unins000.exe').exists():
                uninstall('/DELETEDATA=1')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--setup', type=Path, help='the compiled installer')
    args = parser.parse_args()
    static_checks()
    if args.setup:
        install_checks(args.setup.resolve(strict=True))
    print('All installer checks passed.')
