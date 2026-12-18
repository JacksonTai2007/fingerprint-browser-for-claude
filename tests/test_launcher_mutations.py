"""Mutation check for tests/test_launcher.py: each deliberately broken copy of fp.ps1 must make it fail.

Copies fp.ps1, fp-ui.ps1, install.ps1, data/, check/, tools/, ui/, extensions/ and tests/ into a temporary directory per mutant,
applies one edit, and runs the launcher test there. No real browser or user profile is used.
未改动的副本先跑一遍且必须通过：否则环境问题会让每个变异都算“被杀死”，结果没有意义。

  python tests/test_launcher_mutations.py                          全部变异
  python tests/test_launcher_mutations.py "drop gpu token" ...      只跑列出的变异
"""
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MUTANTS = {
    'drop [E] regeneration': ('if ("$($editCfg.seed)" -ne "$seedBefore") { Reset-IdentityFields $editCfg $editDir }', ''),
    'drop -Seed regeneration': ('        $cfg.seed = $Seed\n        Reset-IdentityFields $cfg $dir', '        $cfg.seed = $Seed'),
    'break dedup': ('if (-not $used.ContainsKey("$(Format-Number $c)/$(Format-Number $g)")) {', 'if ($true) {'),
    'wrong CPU derivation': ('    if ($choices -contains $upstream) { return $upstream }', '    return $choices[0]'),
    'noise passes stored text': ("    if ($cfg.canvas -eq 'noise') { return $null }", ''),
    'macos passes stored CPU': ("if ($cfg.platform -eq 'macos') { $hardware = $null }\n    elseif", 'if ($false) {}\n    elseif'),
    'no twin warning': ('    if ($twin) {', '    if ($false) {'),
    'no LNA denial': ("        Set-Preference $prefs \"profile.default_content_setting_values.$setting\" 2\n", ''),
    'natural mode keeps audio/ClientRects noise': ("$spoofing = 'canvas,audio,clientrects'", "$spoofing = 'canvas'"),
    'natural flags on every repaired engine': ("if ($engine.NaturalMode -and $cfg.canvas -ne 'noise')",
                                               "if ($engine.CanvasRepaired -and $cfg.canvas -ne 'noise')"),
    'no brand check': ("$cfg.brand -isnot [string]) -or \"$($cfg.brand)\" -cnotmatch '^[A-Za-z0-9._-]{0,32}\\z') {",
                       '$false) -or $false) {'),
    'no platform check': ("\"$($cfg.platform)\" -cnotmatch '^(windows|macos|linux)?\\z') {", '$false) {'),
    'no -Url check': ('    if ("$u" -notmatch \'^[^-/\\s"\\p{Cc}][^\\s"\\p{Cc}]*\\z\') {', '    if ($false) {'),
    'seed checked by TryParse only': ("\"$value\" -cmatch '^[1-9][0-9]{0,18}\\z' -and ", ''),
    'timezone / lang arrays allowed': ("-not ($cfg.lang -is [string] -and ", '-not ($true -and '),
    'URLs before the switch terminator': ("if ($Url) { $a += '--'; $a += $Url }", 'if ($Url) { $a += $Url }'),
    'empty config treated as new': ("if (-not $isNew -and $cfg -isnot [System.Management.Automation.PSCustomObject]) {", 'if ($false) {'),
    # 契约第 8 节要求的新变异
    'drop gpu token': ("if ($gpu -ceq 'real') { $spoofing =", 'if ($false) { $spoofing ='),
    'drop brand-version': ('        $a += "--fingerprint-brand-version=$brandVersion"\n', ''),
    'skip port precheck': ('if (-not (Test-FpLocalPort $plan.ProxyPort)) {', 'if ($false) {'),
    'timezone checked by charset only': ("if ($script:FpTimezoneSet.Contains($Value)) { return '' }", "return ''"),
    'ignore engine field': ('        if ($pinned) {', '        if ($false) {'),
    'manifest not checked': ("if ((Get-FpEngineCheck $engine) -eq 'mismatch') {", 'if ($false) {'),
    # 第 3 节其他行
    'timezone case-insensitive': ("New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)",
                                  "New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)"),
    'lang checked by pattern only': ("if ($locales -contains $Value -or $locales -contains $primary) { return '' }", "return ''"),
    'lang checked against the auto engine': ('$langError = Test-FpLang $cfg.lang $engine.Dir',
                                             '$langError = Test-FpLang $cfg.lang (Resolve-FpEngine $null).Dir'),
    'localProxy any host': ("'^(http|socks5)://127\\.0\\.0\\.1:([1-9][0-9]{0,4})\\z'", "'^(http|socks5)://[^:/]+:([1-9][0-9]{0,4})\\z'"),
    'proxy bypass list added': ('if ($localProxy) { $a += "--proxy-server=$localProxy" }',
                                'if ($localProxy) { $a += "--proxy-server=$localProxy"; $a += \'--proxy-bypass-list=<-loopback>\' }'),
    'requireProxy ignored': ("        if ($why) { throw (New-FpError 'NO_PROXY' $why) }\n", ''),
    # requireProxy 的判定（安全审查）：只有 PAC、不接管外网路由的 TUN、IPv6 绕过 TUN 都不算有代理
    'PAC counts for requireProxy': ("if ($Net.SystemProxy -eq $true) { return '' }", "if ($Net.SystemProxy -eq $true -or $Net.Pac -eq $true) { return '' }"),
    'TUN counts without the route': ('if ($tuns.Count -gt 0 -and $Net.TunRoute -eq $true) {', 'if ($tuns.Count -gt 0) {'),
    'IPv6 bypass allowed': ('        if ($Net.Ipv6Bypass -eq $true) {', '        if ($false) {'),
    # 显卡档案只给自检页用：读不了时不挡启动
    'unreadable GPU table blocks launches': ("Get-Content -LiteralPath (Join-Path $DataDir 'gpu_profiles_150.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json }\n        catch { return $null }",
                                             "Get-Content -LiteralPath (Join-Path $DataDir 'gpu_profiles_150.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json }\n        catch { throw }"),
    'gpu real allowed on macOS / Linux': ("if ($gpu -ceq 'real' -and $cfg.platform -in 'macos', 'linux') {", 'if ($false) {'),
    'no shared-exit warning': ('$warnings.Add("与正在运行的「$other」共用出口")', '$null = $other'),
    'no engine-change warning': ('if ($last -and $last.engine -cne $engine.Id) {', 'if ($false) {'),
    'non-whitelist brand silent': ("if ($cfg.brand -and $cfg.brand -cnotin 'Chrome', 'Edge') {", 'if ($false) {'),
    'CPU above host silent': ('if ($hardware -and $hardware -gt [Environment]::ProcessorCount) {', 'if ($false) {'),
    'no state.json': ('    try { Write-FpLaunchState $plan.Dir $plan.Engine $plan.Expected.engine.version }', '    try { }'),
    'new environments without gpu': ("            gpu          = 'real'\n", ''),
    # 已有环境的参数逐字节不变（与改动前的启动器对照）：两位小数改成银行家舍入，0.285 就从 0.29 变成 0.28
    'Format-Number rounds half to even': ("function Format-Number([double]$value) { return $value.ToString('0.##', $Invariant) }",
                                          "function Format-Number([double]$value) { return ([math]::Round($value, 2)).ToString($Invariant) }"),
}


def run_copy(edit=None):
    """在临时副本里跑 tests/test_launcher.py；edit = (原文, 替换) 只改 fp.ps1 的一处。"""
    with tempfile.TemporaryDirectory(prefix='fp-mutant-') as tmp:
        root = Path(tmp)
        for item in ('fp.ps1', 'fp-ui.ps1', 'install.ps1'):
            if (REPO / item).exists():
                shutil.copy2(REPO / item, root / item)
        for folder in ('ui', 'data', 'check', 'tools'):
            if (REPO / folder).exists():
                shutil.copytree(REPO / folder, root / folder, ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(REPO / 'extensions', root / 'extensions', ignore=shutil.ignore_patterns('_metadata'))
        shutil.copytree(REPO / 'tests', root / 'tests', ignore=shutil.ignore_patterns('__pycache__'))
        if edit:
            old, new = edit
            text = (root / 'fp.ps1').read_bytes().decode('utf-8-sig').replace('\r\n', '\n')
            assert text.count(old) == 1, f'mutation target not found exactly once: {old[:80]!r}'
            (root / 'fp.ps1').write_bytes(b'\xef\xbb\xbf' + text.replace(old, new).replace('\n', '\r\n').encode('utf-8'))
        return subprocess.run([sys.executable, str(root / 'tests/test_launcher.py')], capture_output=True,
                              timeout=1800, creationflags=subprocess.CREATE_NO_WINDOW)


def main(names):
    names = names or list(MUTANTS)
    unknown = [name for name in names if name not in MUTANTS]
    assert not unknown, f'unknown mutants: {unknown}'
    baseline = run_copy()
    assert baseline.returncode == 0, 'the unmutated copy fails, so kills would mean nothing:\n' + \
        (baseline.stdout + baseline.stderr).decode('utf-8', 'replace')[-3000:]
    print('baseline: unmutated copy passes', flush=True)
    survivors = []
    for name in names:
        killed = run_copy(MUTANTS[name]).returncode != 0
        print(f'{"killed" if killed else "SURVIVED"}: {name}', flush=True)
        if not killed:
            survivors.append(name)
    assert not survivors, f'test_launcher.py did not detect: {survivors}'
    print(f'PASS: all {len(names)} launcher mutants make tests/test_launcher.py fail')


if __name__ == '__main__':
    main(sys.argv[1:])
