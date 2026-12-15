"""Windows PowerShell 5.1 integration tests using synthetic profiles and a mocked launch."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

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
}
function Start-Process {
    param([string]$FilePath, [string[]]$ArgumentList, [string]$WorkingDirectory)
    $expected = if (Test-Path -LiteralPath (Join-Path $env:TEST_ROOT 'chromium-canvas-font-fixed-150\chrome.exe')) {
        Join-Path $env:TEST_ROOT 'chromium-canvas-font-fixed-150\chrome.exe'
    } elseif (Test-Path -LiteralPath (Join-Path $env:TEST_ROOT 'chromium-canvas-fixed-150\chrome.exe')) {
        Join-Path $env:TEST_ROOT 'chromium-canvas-fixed-150\chrome.exe'
    } else { Join-Path $env:TEST_ROOT 'chromium\chrome.exe' }
    if ($FilePath -ne $expected) { throw 'Unexpected executable' }
    if (Test-Path -LiteralPath $env:TEST_RESULT) { throw 'Duplicate launch' }
    [IO.File]::WriteAllText($env:TEST_RESULT, (@{
        Arguments = $ArgumentList; FilePath = $FilePath; AnswersUsed = $global:answerIndex
    } | ConvertTo-Json -Depth 8))
}
function Invoke-Item { throw 'UI_ACTION_REFUSED' }
function Stop-Process { throw 'PROCESS_STOP_REFUSED' }
function Set-ItemProperty { throw 'SYSTEM_CHANGE_REFUSED' }
function Set-TimeZone { throw 'TIMEZONE_CHANGE_REFUSED' }
$global:LASTEXITCODE = 0
if ($env:TEST_NAME) { & (Join-Path $env:TEST_ROOT 'fp.ps1') -Name $env:TEST_NAME }
else { & (Join-Path $env:TEST_ROOT 'fp.ps1') }
exit $LASTEXITCODE
'''


def powershell(file, *args, env=None):
    return subprocess.run(
        [PS, '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', str(file), *args],
        capture_output=True, timeout=30, env=env,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )


def main():
    with tempfile.TemporaryDirectory(prefix='fp-source-test-') as directory:
        root = Path(directory).resolve()
        (root / 'chromium').mkdir()
        (root / 'chromium/chrome.exe').write_bytes(b'fixture, not executable')
        shutil.copy2(SOURCE / 'fp.ps1', root / 'fp.ps1')
        shutil.copytree(SOURCE / 'extensions', root / 'extensions')
        wrapper = root / 'wrapper.ps1'
        wrapper.write_text(WRAPPER, encoding='utf-8-sig')
        configurations = {
            'Account A': dict(seed=10101, platform='windows', brand='Chrome',
                              proxy='http://legacy.invalid:9000', timezone='America/New_York', lang='en-US'),
            'Account B': dict(seed=20202, platform='windows', brand='Chrome',
                              timezone='Asia/Tokyo', lang='ja-JP'),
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

        def run(answers, selected, *, name='', running=False, success=True):
            result_file = root / 'result.json'
            if result_file.exists():
                result_file.unlink()
            answers_file = root / 'answers.json'
            answers_file.write_text(json.dumps(answers), encoding='utf-8')
            env = os.environ | {'TEST_ROOT': str(root), 'TEST_RESULT': str(result_file),
                                'TEST_ANSWERS': str(answers_file), 'TEST_NAME': name,
                                'TEST_RUNNING': '1' if running else '0'}
            result = powershell(wrapper, env=env)
            if not success:
                assert result.returncode != 0 and not result_file.exists(), result.stdout
                return
            assert result.returncode == 0, (result.stdout, result.stderr)
            assert result_file.exists(), result.stdout.decode('utf-8', errors='replace')
            launch = json.loads(result_file.read_text('utf-8-sig'))
            args = launch['Arguments']
            cfg = json.loads((root / 'profiles' / selected / 'fingerprint.json').read_text('utf-8-sig'))
            assert launch['AnswersUsed'] == len(answers)
            assert f'--fingerprint={cfg["seed"]}' in args
            assert f'--timezone={cfg["timezone"]}' in args
            assert f'--lang={cfg["lang"]}' in args
            assert f'--user-data-dir="{root / "profiles" / selected / "data"}"' in args
            assert [a for a in args if a.startswith('--load-extension=')] == [
                f'--load-extension="{root / "extensions/claude-privacy"}"']
            assert not any(a.startswith(('--proxy-', '--no-proxy-', '--host-resolver-',
                                         '--host-rules', '--test-type', '--disable-infobars')) for a in args)
            assert '--disable-quic' in args
            repaired = ((root / 'chromium-canvas-font-fixed-150/chrome.exe').exists() or
                        (root / 'chromium-canvas-fixed-150/chrome.exe').exists())
            assert ('--disable-spoofing=canvas' in args) != repaired
            prefs = json.loads((root / 'profiles' / selected / 'data/Default/Preferences').read_text('utf-8'))
            assert prefs['profile']['default_content_setting_values']['geolocation'] == 2
            assert prefs['profile']['content_settings']['exceptions']['geolocation'] == {}
            assert prefs['profile']['default_content_setting_values']['local_fonts'] == 2
            assert prefs['profile']['content_settings']['exceptions']['local_fonts'] == {}
            assert prefs['webrtc']['ip_handling_policy'] == 'disable_non_proxied_udp'
            assert prefs['net']['network_prediction_options'] == 2
            for file, before in original.items():
                assert file.read_bytes() == before, 'Existing configuration changed'
                default = file.parent / 'data/Default'
                assert (default / 'Cookies').read_bytes() == b'cookie fixture; never parsed'
                assert json.loads((default / 'Preferences').read_text('utf-8'))['test_sentinel']['unchanged']

        run(['1'], 'Account A')
        run(['2'], 'Account B')
        run(['N', 'Account C', '', ''], 'Account C')
        assert 'proxy' not in json.loads((root / 'profiles/Account C/fingerprint.json').read_text('utf-8'))
        run(['N', 'Account D', '2', 'zh-CN'], 'Account D')
        cfg_d = json.loads((root / 'profiles/Account D/fingerprint.json').read_text('utf-8'))
        assert cfg_d['timezone'] == 'America/Los_Angeles' and cfg_d['lang'] == 'zh-CN', cfg_d
        print('PASS: existing/new menu flow, timezone presets, user-chosen lang, stable identity, shared rules, no forced proxy/DNS or warning suppression')
        (root / 'chromium-canvas-fixed-150').mkdir()
        (root / 'chromium-canvas-fixed-150/chrome.exe').write_bytes(b'fixed engine fixture')
        run(['1'], 'Account A')
        run(['2'], 'Account B')
        (root / 'chromium-canvas-font-fixed-150').mkdir()
        (root / 'chromium-canvas-font-fixed-150/chrome.exe').write_bytes(b'canvas+font fixed engine fixture')
        run(['1'], 'Account A')
        run(['2'], 'Account B')
        print('PASS: existing environments select repaired engine with Canvas + CJK font filter enabled')
        before = (root / 'profiles/Account A/data/Default/Preferences').read_bytes()
        run([], 'Account A', name='Account A', running=True, success=False)
        assert (root / 'profiles/Account A/data/Default/Preferences').read_bytes() == before
        manifest = root / 'extensions/claude-privacy/manifest.json'
        content = manifest.read_bytes()
        manifest.unlink()
        run([], 'Account A', name='Account A', success=False)
        manifest.write_bytes(content)
        print('PASS: original-engine running profile and missing protection refuse launch without changing live preferences')

        # Test interactive [E] edit flow on Account C (without touching Account A/B)
        edit_answers = root / 'edit_answers.json'
        edit_answers.write_text(json.dumps(['E', '3', '3', 'zh-CN', '']), encoding='utf-8')
        edit_result = root / 'edit_result.json'
        edit_env = os.environ | {'TEST_ROOT': str(root), 'TEST_RESULT': str(edit_result),
                                 'TEST_ANSWERS': str(edit_answers), 'TEST_NAME': '', 'TEST_RUNNING': '0'}
        res_edit = powershell(wrapper, env=edit_env)
        assert res_edit.returncode == 0 and not edit_result.exists(), (res_edit.stdout, res_edit.stderr)
        cfg_c = json.loads((root / 'profiles/Account C/fingerprint.json').read_text('utf-8'))
        assert cfg_c['timezone'] == 'Asia/Tokyo' and cfg_c['lang'] == 'zh-CN', cfg_c
        print('PASS: interactive [E] edit updates timezone and language cleanly without launching')

        # The actual installer, testing both -NoShortcut and Unicode shortcut path (without touching real Desktop).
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
            for file in ['fp.ps1', 'extensions/claude-privacy/manifest.json', 'extensions/claude-privacy/rules.json']:
                assert (root / file).read_bytes() == (SOURCE / file).read_bytes()
        assert tmp_lnk.is_file() and tmp_lnk.stat().st_size > 0, 'Unicode shortcut was not created'
        print('PASS: install, reinstall, and Unicode shortcut creation preserve all profile files and browser binary')
    print('All launcher/installer checks passed. No real browser or user profile was used.')


if __name__ == '__main__':
    main()
