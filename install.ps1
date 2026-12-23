<#
从源码安装或原位更新（一般用户请用 Releases 里的安装程序，它自带最新内核）。

  powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -InstallDir 'D:\fingerprint-chromium'

只复制 packaging\app-files.txt 列出的程序文件，并编译代理转发程序 FingerprintProxy.exe；不碰 profiles、ui-data 和已有内核。安装目录里有原版内核（chromium 子目录，
fingerprint-chromium 150.0.7871.186 的 Windows ZIP 解压而来）而没有最新内核时，用它在本机构建一份（fp-engine.ps1，约 430 MB，
不联网、不需要 Python）：没有固定内核的环境下次打开时会换用最新内核，指纹变化一次。-NoEngine 跳过这一步。
#>
[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'FingerprintBrowserForClaude'),
    [string]$ShortcutPath = '',
    [switch]$NoShortcut,
    [switch]$NoEngine
)

$ErrorActionPreference = 'Stop'
$target = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
$source = [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')
if ($target -eq $source) { throw '安装目录不能是源码目录。' }
$engines = @('chromium-privacy-150', 'chromium-canvas-font-fixed-150', 'chromium-canvas-fixed-150', 'chromium')
if (@($engines | Where-Object { Test-Path -LiteralPath (Join-Path $target "$_\chrome.exe") -PathType Leaf }).Count -eq 0) {
    throw '安装目录里没有内核。请改用 Releases 里的安装程序（自带最新内核）；或先把 fingerprint-chromium 150.0.7871.186 的 Windows ZIP 解压到安装目录的 chromium 子目录，使 chromium\chrome.exe 存在。详见 README.md。'
}

# 只安装清单里的文件。绝不复制或覆盖 profiles、浏览器内核或 Cookie。
$files = [string[]]@([IO.File]::ReadAllLines((Join-Path $source 'packaging\app-files.txt'), [Text.Encoding]::UTF8) |
    ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') } | ForEach-Object { $_.Replace('/', '\') })
foreach ($file in $files) {
    if (-not (Test-Path -LiteralPath (Join-Path $source $file) -PathType Leaf)) {
        throw "源码不完整，缺少 $file；未开始安装。"
    }
}
foreach ($file in $files) {
    $destination = Join-Path $target $file
    New-Item -ItemType Directory -Path (Split-Path $destination) -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $source $file) -Destination $destination -Force
}

# 1.0 的内置扩展（拦截 claude.ai 的部分请求）已经去掉：启动参数不再加载它，留下的文件一起删掉
$retired = Join-Path $target 'extensions\claude-privacy'
if (Test-Path -LiteralPath $retired) {
    Remove-Item -LiteralPath $retired -Recurse -Force -ErrorAction SilentlyContinue
    $parent = Split-Path $retired
    if (@(Get-ChildItem -LiteralPath $parent -Force -ErrorAction SilentlyContinue).Count -eq 0) { Remove-Item -LiteralPath $parent -Force -ErrorAction SilentlyContinue }
}

# 代理转发程序 FingerprintProxy.exe（环境用自己的代理时替它登录并转发）：在本机用 Windows 自带的 .NET Framework 编译器编译。
# 有环境正在用旧的时不能覆盖，但可以改名：让开位置，等它退出后由下次安装删掉。新的先完整放进安装目录再换上，中途失败时旧的还在
Get-ChildItem -LiteralPath $target -Filter 'FingerprintProxy.old-*.exe' -File | Remove-Item -Force -ErrorAction SilentlyContinue
$relay = Join-Path $target 'FingerprintProxy.exe'
$work = Join-Path ([IO.Path]::GetTempPath()) ('fp-relay-' + [guid]::NewGuid().ToString('N'))
$relayNote = ''
try {
    & (Join-Path $source 'packaging\build-launcher.ps1') -OutDir $work -Only FingerprintProxy 6>$null
    $fresh = "$relay.new"
    [IO.File]::Copy((Join-Path $work 'FingerprintProxy.exe'), $fresh, $true)
    $aside = Join-Path $target ('FingerprintProxy.old-' + (Get-Date).ToString('yyyyMMddHHmmss') + '.exe')
    $had = Test-Path -LiteralPath $relay
    if ($had) { [IO.File]::Move($relay, $aside) }
    try { [IO.File]::Move($fresh, $relay) } catch { if ($had) { [IO.File]::Move($aside, $relay) }; throw }
    if ($had) { try { [IO.File]::Delete($aside) } catch {} }
} catch {
    $relayNote = $(if (Test-Path -LiteralPath $relay) { '代理转发程序没有更新，还是原来的' } else { '没有装上代理转发程序（用自己的代理的环境打不开，其他环境不受影响）' }) + "：$($_.Exception.Message)"
    Write-Warning $relayNote
} finally { foreach ($x in $work, "$relay.new") { if (Test-Path -LiteralPath $x) { Remove-Item -LiteralPath $x -Recurse -Force -ErrorAction SilentlyContinue } } }

# 最新内核：已经装好就不动；没装而安装目录里有原版内核时在本机构建。构建失败不影响启动器（会用已有的内核），只说明原因
$newest = Join-Path $target "$($engines[0])\chrome.exe"
$engineNote = '最新内核已经装好。'
if (-not (Test-Path -LiteralPath $newest -PathType Leaf)) {
    if ($NoEngine) { $engineNote = '没有安装最新内核（-NoEngine）：可以在界面的「内核」页安装。' }
    else {
        . (Join-Path $target 'fp-engine.ps1')
        $why = Get-FpEngineBuildBlock $target
        if (-not $why) {
            Write-Host '正在用原版内核在本机构建最新内核（约 430 MB，不联网）…'
            $build = New-FpEngineBuild $target
            $build.Run()
            if ($build.State -ne 'done') { $why = $build.Message }
        }
        $engineNote = if ($why) { "没有装上最新内核：$why" } else { '已装好最新内核：没有固定内核的环境下次打开时会换用它，指纹变化一次。' }
        if ($why) { Write-Warning $engineNote }
    }
}

if (-not $NoShortcut) {
    if (-not ('FingerprintBrowser.ShellLinkHelper' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;

namespace FingerprintBrowser {
    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    internal class ShellLink {}

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    internal interface IShellLinkW {
        void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszFile, int cchMaxPath, IntPtr pfd, int fFlags);
        void GetIDList(out IntPtr ppidl);
        void SetIDList(IntPtr pidl);
        void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszName, int cchMaxName);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
        void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszDir, int cchMaxPath);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
        void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszArgs, int cchMaxPath);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
        void GetHotkey(out short pwHotkey);
        void SetHotkey(short wHotkey);
        void GetShowCmd(out int piShowCmd);
        void SetShowCmd(int iShowCmd);
        void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszIconPath, int cchIconPath, out int piIcon);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, int dwReserved);
        void Resolve(IntPtr hwnd, int fFlags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
    }

    public static class ShellLinkHelper {
        public static void EnsureShortcut(string lnkPath, string targetPath, string arguments, string workingDir, string description, string iconPath, int iconIndex) {
            var link = (IShellLinkW)new ShellLink();
            if (File.Exists(lnkPath)) {
                try {
                    ((IPersistFile)link).Load(lnkPath, 0);
                    var existingTarget = new StringBuilder(1024);
                    var existingArgs = new StringBuilder(2048);
                    link.GetPath(existingTarget, existingTarget.Capacity, IntPtr.Zero, 0);
                    link.GetArguments(existingArgs, existingArgs.Capacity);
                    if (string.Equals(existingTarget.ToString(), targetPath, StringComparison.OrdinalIgnoreCase) &&
                        string.Equals(existingArgs.ToString(), arguments, StringComparison.Ordinal)) {
                        return;
                    }
                } catch {}
                link = (IShellLinkW)new ShellLink();
            }
            link.SetPath(targetPath);
            link.SetArguments(arguments);
            link.SetWorkingDirectory(workingDir);
            link.SetDescription(description);
            link.SetIconLocation(iconPath, iconIndex);
            ((IPersistFile)link).Save(lnkPath, false);
        }
    }
}
'@
    }
    $lnkTarget = if ($ShortcutPath) { $ShortcutPath } else { Join-Path ([Environment]::GetFolderPath('Desktop')) '指纹浏览器.lnk' }
    $exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    # 快捷方式打开图形界面；控制台隐藏，出错时 fp.ps1 会弹窗说明。命令行菜单仍可直接运行 fp.ps1。
    $arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "' + (Join-Path $target 'fp.ps1') + '" -Ui'
    $iconPath = @($engines | ForEach-Object { Join-Path $target "$_\chrome.exe" } | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf })[0]
    [FingerprintBrowser.ShellLinkHelper]::EnsureShortcut($lnkTarget, $exe, $arguments, $target, '指纹浏览器 for Claude', $iconPath, 0)
}

Write-Host "已安装：$target。已有环境未改动；网络跟随系统代理 / TUN。桌面快捷方式打开图形界面，命令行菜单仍可直接运行 fp.ps1。"
Write-Host $engineNote
if ($relayNote) { Write-Host $relayNote }
Write-Host '不会关闭或重启浏览器。正在运行的环境请在方便时正常关闭，再从原桌面入口启动生效。'
