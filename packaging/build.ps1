<#
制作安装程序 dist\FingerprintBrowser-<版本>-x64-Setup.exe（自带最新内核）和 SHA256SUMS.txt。

  powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build.ps1 -Original D:\fingerprint-chromium\chromium

-Original  原版内核目录：上游 fingerprint-chromium 150.0.7871.186 的 Windows ZIP 解压后的内容。只读，不会改动；
           chrome.dll 按 SHA-256 核对，其余文件按 packaging\engine-files.json（上游 ZIP 目录里的大小和 CRC32）逐个核对。
-Iscc      Inno Setup 7 的 ISCC.exe；省略时在常见位置找。
-OutDir    产物目录，默认是仓库的 dist。
-Fast      不压缩，只用来试装（产物很大，不要发布）。
-TestIdentity  换一个 AppId 和名称（文件名带 -Test）：装着正式版的电脑上也能跑 tests\test_installer.py --setup，两边互不影响。不要发布。

步骤：核对原版内核 → 打补丁构建最新内核（fp-engine.ps1）→ 按 packaging\app-files.txt 收集程序文件 → 编译启动程序和代理转发程序
→ 编译安装程序 → 算 SHA-256。需要 Windows 自带的 .NET Framework 4，不需要 Python。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Original,
    [string]$Iscc = '',
    [string]$OutDir = '',
    [switch]$Fast,
    [switch]$TestIdentity
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repo = Split-Path $here
$utf8 = New-Object Text.UTF8Encoding $false
$utf8Bom = New-Object Text.UTF8Encoding $true

if (-not $Iscc) {
    $candidates = @('Inno Setup 7\ISCC.exe' | ForEach-Object { Join-Path $env:ProgramFiles $_; Join-Path ${env:ProgramFiles(x86)} $_; Join-Path $env:LOCALAPPDATA "Programs\$_" })
    $Iscc = @($candidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })[0]
    if (-not $Iscc) { throw '没有找到 Inno Setup 7（ISCC.exe）。请从 https://github.com/jrsoftware/issrc/releases 安装，或用 -Iscc 指定位置。' }
}
$Original = (Resolve-Path -LiteralPath $Original).Path.TrimEnd('\')
# 默认值不能写在 param 里：Windows PowerShell 5.1 用 -File 运行时，那里的 $PSScriptRoot 还是空的
if (-not $OutDir) { $OutDir = Join-Path $repo 'dist' }
$OutDir = [IO.Path]::GetFullPath($OutDir)
$stage = Join-Path $OutDir 'stage'
$app = Join-Path $stage 'app'
$engineRoot = Join-Path $stage 'engine'
if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
foreach ($d in $app, $engineRoot) { [void][IO.Directory]::CreateDirectory($d) }

# ---------- 原版内核：每个文件都与上游 ZIP 相同，没有多余的（运行时的 debug.log 除外） ----------
Add-Type -TypeDefinition @'
public static class Crc {
    static readonly uint[] T = Make();
    static uint[] Make() { var t = new uint[256]; for (uint i = 0; i < 256; i++) { uint c = i; for (int k = 0; k < 8; k++) c = (c & 1) != 0 ? 0xEDB88320u ^ (c >> 1) : c >> 1; t[i] = c; } return t; }
    public static uint File(string path) {
        uint c = 0xFFFFFFFFu; var b = new byte[1 << 20];
        using (var s = System.IO.File.OpenRead(path)) { int n; while ((n = s.Read(b, 0, b.Length)) > 0) for (int i = 0; i < n; i++) c = T[(c ^ b[i]) & 0xFF] ^ (c >> 8); }
        return c ^ 0xFFFFFFFFu;
    }
}
'@
$listing = Get-Content -LiteralPath (Join-Path $here 'engine-files.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$expected = @{}
foreach ($f in $listing.files) { $expected[$f.path] = $f }
$seen = 0
foreach ($file in [IO.Directory]::GetFiles($Original, '*', [IO.SearchOption]::AllDirectories)) {
    $rel = $file.Substring($Original.Length + 1).Replace('\', '/')
    if ($rel -eq 'debug.log') { continue }
    $want = $expected[$rel]
    if (-not $want) { throw "原版内核目录里有上游没有的文件：$rel" }
    if ((Get-Item -LiteralPath $file).Length -ne $want.size -or [Crc]::File($file).ToString('x8') -ne $want.crc32) { throw "原版内核的文件与上游不同：$rel" }
    $seen++
}
if ($seen -ne $expected.Count) { throw "原版内核不完整：应有 $($expected.Count) 个文件，只有 $seen 个。" }
Write-Host "原版内核与上游 $($listing.archive) 一致（$seen 个文件）"

# ---------- 程序文件 ----------
$files = [string[]]@([IO.File]::ReadAllLines((Join-Path $here 'app-files.txt'), [Text.Encoding]::UTF8) |
    ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
foreach ($rel in $files) {
    $to = Join-Path $app $rel.Replace('/', '\')
    [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($to))
    [IO.File]::Copy((Join-Path $repo $rel.Replace('/', '\')), $to)
}
& (Join-Path $here 'build-launcher.ps1') -OutDir $app
$version = (Get-Item -LiteralPath (Join-Path $app 'FingerprintBrowser.exe')).VersionInfo.ProductVersion

# ---------- 最新内核 ----------
. (Join-Path $repo 'fp-engine.ps1')
[void][IO.Directory]::CreateDirectory((Join-Path $engineRoot 'data'))
[IO.File]::Copy((Join-Path $repo 'data\engine_privacy_150.json'), (Join-Path $engineRoot 'data\engine_privacy_150.json'))
$patch = Read-FpEnginePatch (Join-Path $engineRoot 'data\engine_privacy_150.json')
$build = New-FpEngineBuild $engineRoot $Original
$build.Run()
if ($build.State -ne 'done') { throw "构建最新内核失败：$($build.Message)" }
$engine = Join-Path $engineRoot $patch.Id
Write-Host "最新内核 $($patch.Id)（$($patch.SourceVersion)），chrome.dll SHA-256 $($patch.ResultSha256)"

# 安装程序用它判断已有内核是不是同一个：每个文件的大小（fp-engine.json 带构建时间，不比较）
$checks = New-Object System.Collections.Generic.List[string]
foreach ($file in [IO.Directory]::GetFiles($engine, '*', [IO.SearchOption]::AllDirectories)) {
    $rel = $file.Substring($engine.Length + 1)
    if ($rel -ne 'fp-engine.json') { $checks.Add("SameSize(Dir, '$($rel.Replace("'", "''"))', $((Get-Item -LiteralPath $file).Length))") }
}
$engineBytes = ([IO.Directory]::GetFiles($engine, '*', [IO.SearchOption]::AllDirectories) | ForEach-Object { (Get-Item -LiteralPath $_).Length } | Measure-Object -Sum).Sum
$inc = Join-Path $stage 'engine-files.inc'
[IO.File]::WriteAllText($inc, "function EngineFilesMatch(Dir: String): Boolean;`r`nbegin`r`n  Result :=`r`n    " +
    ($checks -join " and`r`n    ") + ";`r`nend;`r`n", $utf8Bom)

# 换内核期间占位的清单：配方对不上，启动器按“清单不符”拒绝，全部文件就位后才换成真的（见 FingerprintBrowser.iss 开头）
[IO.File]::WriteAllText((Join-Path $stage 'engine-installing.json'), "{`"schema`": 1, `"id`": `"$($patch.Id)`", `"recipe`": `"installing`", `"chromeDllSize`": 0}`n", $utf8)

# ---------- 许可页 ----------
$license = [IO.File]::ReadAllText((Join-Path $here 'license-page.txt'), [Text.Encoding]::UTF8).Trim() + "`r`n`r`n" +
    [IO.File]::ReadAllText((Join-Path $repo 'LICENSE.txt'), [Text.Encoding]::UTF8)
[IO.File]::WriteAllText((Join-Path $stage 'license-page.txt'), ($license -replace '\r?\n', "`r`n"), $utf8Bom)

# ---------- 安装程序 ----------
$suffix = if ($TestIdentity) { '-Test' } else { '' }
$identity = if ($TestIdentity) { @('/DAppName=指纹浏览器（安装测试）', '/DAppGuid=0C0A7E57-0000-4000-8000-000000000001', "/DSetupSuffix=$suffix") } else { @() }
$setup = Join-Path $OutDir "FingerprintBrowser-$version-x64-Setup$suffix.exe"
if (Test-Path -LiteralPath $setup) { Remove-Item -LiteralPath $setup -Force }
$compression = if ($Fast) { 'none' } else { 'lzma2/ultra64' }
Write-Host "正在编译安装程序（$compression）…"
& $Iscc '/Qp' @identity "/DAppVersion=$version" "/DStageDir=$stage" "/DOutputDir=$OutDir" "/DEngineFilesInc=$inc" `
    "/DEngineSha256=$($patch.ResultSha256)" "/DEngineVersion=$($patch.SourceVersion)" "/DEngineBytes=$engineBytes" "/DAppCompression=$compression" (Join-Path $here 'FingerprintBrowser.iss')
if ($LASTEXITCODE -ne 0) { throw "Inno Setup 编译失败（退出码 $LASTEXITCODE）。" }

$hash = (Get-FileHash -LiteralPath $setup -Algorithm SHA256).Hash.ToLowerInvariant()
[IO.File]::WriteAllText((Join-Path $OutDir "SHA256SUMS$suffix.txt"), "$hash  $([IO.Path]::GetFileName($setup))`n", $utf8)
Write-Host ("完成：{0}（{1:N1} MB）`nSHA-256 {2}" -f $setup, ((Get-Item -LiteralPath $setup).Length / 1MB), $hash)
