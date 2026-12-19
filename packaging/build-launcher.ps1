<#
编译启动程序 FingerprintBrowser.exe。用 .NET Framework 4 自带的 csc.exe，不需要另装工具。

  powershell -NoProfile -ExecutionPolicy Bypass -File packaging\build-launcher.ps1 -OutFile dist\FingerprintBrowser.exe

版本号取自 fp.ps1 的 $FpVersion。packaging\build.ps1 会调用它；也可以单独运行。
#>
[CmdletBinding()]
param([Parameter(Mandatory = $true)][string]$OutFile)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$repo = Split-Path $here
$csc = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc -PathType Leaf)) { throw "找不到 $csc（Windows 自带的 .NET Framework 4 编译器）。" }

$line = @(Get-Content -LiteralPath (Join-Path $repo 'fp.ps1') -Encoding UTF8 | Where-Object { $_ -match '^\$FpVersion\s*=' })
if ($line.Count -ne 1 -or $line[0] -notmatch "^\`$FpVersion\s*=\s*'(\d+\.\d+\.\d+)'\s*`$") { throw 'fp.ps1 里没有唯一的一行 $FpVersion = ''x.y.z''。' }
$version = $Matches[1]

$out = [IO.Path]::GetFullPath($OutFile)
[void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($out))
$info = [IO.Path]::ChangeExtension($out, '.AssemblyInfo.cs')
$text = @"
using System.Reflection;
[assembly: AssemblyTitle("指纹浏览器")]
[assembly: AssemblyDescription("指纹浏览器启动程序")]
[assembly: AssemblyProduct("指纹浏览器")]
[assembly: AssemblyCompany("JacksonTai2007")]
[assembly: AssemblyCopyright("Copyright (c) 2026 JacksonTai2007. MIT License.")]
[assembly: AssemblyVersion("$version.0")]
[assembly: AssemblyFileVersion("$version.0")]
[assembly: AssemblyInformationalVersion("$version")]
"@
[IO.File]::WriteAllText($info, $text, (New-Object Text.UTF8Encoding $true))
try {
    $output = & $csc /nologo /target:winexe /platform:x64 /optimize+ /warn:4 /warnaserror+ /codepage:65001 `
        "/win32icon:$(Join-Path $here 'assets\app.ico')" "/win32manifest:$(Join-Path $here 'launcher\app.manifest')" `
        /reference:System.dll /reference:System.Windows.Forms.dll "/out:$out" $info (Join-Path $here 'launcher\Launcher.cs')
    if ($LASTEXITCODE -ne 0) { throw "编译启动程序失败：`n$($output -join "`n")" }
} finally { Remove-Item -LiteralPath $info -Force -ErrorAction SilentlyContinue }
Write-Host "启动程序 $version：$out"
