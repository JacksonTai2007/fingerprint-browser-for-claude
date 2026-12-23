<#
编译两个小程序：启动程序 FingerprintBrowser.exe 和代理转发程序 FingerprintProxy.exe。用 .NET Framework 4 自带的 csc.exe，
不需要另装工具。

  powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build-launcher.ps1 -OutDir dist

-Only 只编译其中一个（不带 .exe 的名字）。版本号取自 fp.ps1 的 $FpVersion。packaging\build.ps1 和 install.ps1 会调用它；也可以单独运行。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$OutDir,
    [ValidateSet('', 'FingerprintBrowser', 'FingerprintProxy')][string]$Only = '',
    # 额外的编译符号，只给测试用（见 launcher\Relay.cs 的 RELAY_TEST）
    [string]$Define = ''
)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repo = Split-Path $here
$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc -PathType Leaf)) { throw "找不到 $csc（Windows 自带的 .NET Framework 4 编译器）。" }

$line = @(Get-Content -LiteralPath (Join-Path $repo 'fp.ps1') -Encoding UTF8 | Where-Object { $_ -match '^\$FpVersion\s*=' })
if ($line.Count -ne 1 -or $line[0] -notmatch "^\`$FpVersion\s*=\s*'(\d+\.\d+\.\d+)'\s*`$") { throw 'fp.ps1 里没有唯一的一行 $FpVersion = ''x.y.z''。' }
$version = $Matches[1]

$programs = @(
    @{ Name = 'FingerprintBrowser'; Title = '指纹浏览器'; About = '指纹浏览器启动程序'; Source = 'Launcher.cs'; References = @('System.dll', 'System.Windows.Forms.dll') }
    @{ Name = 'FingerprintProxy'; Title = '指纹浏览器代理转发'; About = '替一个环境登录代理并转发它的流量'; Source = 'Relay.cs'; References = @('System.dll', 'System.Core.dll') }
)
$dir = [IO.Path]::GetFullPath($OutDir)
[void][IO.Directory]::CreateDirectory($dir)
foreach ($p in $programs) {
    if ($Only -and $p.Name -ne $Only) { continue }
    $out = Join-Path $dir "$($p.Name).exe"
    $info = Join-Path $dir "$($p.Name).AssemblyInfo.cs"
    # TargetFramework：没有它时运行库按 .NET 4.0 的旧规则办，TLS 会停在 1.0
    $text = @"
using System.Reflection;
[assembly: AssemblyTitle("$($p.Title)")]
[assembly: AssemblyDescription("$($p.About)")]
[assembly: AssemblyProduct("指纹浏览器")]
[assembly: AssemblyCompany("JacksonTai2007")]
[assembly: AssemblyCopyright("Copyright (c) 2026 JacksonTai2007. MIT License.")]
[assembly: AssemblyVersion("$version.0")]
[assembly: AssemblyFileVersion("$version.0")]
[assembly: AssemblyInformationalVersion("$version")]
[assembly: System.Runtime.Versioning.TargetFramework(".NETFramework,Version=v4.7.2")]
"@
    [IO.File]::WriteAllText($info, $text, (New-Object Text.UTF8Encoding $true))
    $arguments = @('/nologo', '/target:winexe', '/platform:x64', '/optimize+', '/warn:4', '/warnaserror+', '/codepage:65001',
        "/win32icon:$(Join-Path $here 'assets\app.ico')", "/win32manifest:$(Join-Path $here 'launcher\app.manifest')", "/out:$out") +
        @($p.References | ForEach-Object { "/reference:$_" }) + @($(if ($Define) { "/define:$Define" })) + @($info, (Join-Path $here "launcher\$($p.Source)"))
    try {
        $output = & $csc @arguments
        if ($LASTEXITCODE -ne 0) { throw "编译 $($p.Name).exe 失败：`n$($output -join "`n")" }
    } finally { Remove-Item -LiteralPath $info -Force -ErrorAction SilentlyContinue }
    Write-Host "$($p.About) $version：$out"
}
