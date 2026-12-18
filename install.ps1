[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'FingerprintBrowserForClaude'),
    [string]$ShortcutPath = '',
    [switch]$NoShortcut
)

$ErrorActionPreference = 'Stop'
$target = [IO.Path]::GetFullPath($InstallDir).TrimEnd('\')
$source = [IO.Path]::GetFullPath($PSScriptRoot).TrimEnd('\')
if ($target -eq $source) { throw '安装目录不能是源码目录。' }
if (-not (Test-Path -LiteralPath (Join-Path $target 'chromium\chrome.exe'))) {
    throw '请先将 fingerprint-chromium Windows ZIP 解压到安装目录的 chromium 子目录，使 chromium\chrome.exe 存在；已有安装直接指定原目录。详见 README.md。'
}

# 只安装此白名单。绝不复制或覆盖 profiles、浏览器内核、Cookie 或旧扩展。
# 图形界面：fp-ui.ps1 和 ui\ 里的页面（ui\js\mock-api.js 只供浏览器预览，不安装）。
# data\：内核认识的时区名单和按种子的显卡档案（启动器校验时区、算 WebGL 档案用）。
# check\：离线体检页（界面「体检」用 file:// 打开，样式引用 ui\css\tokens.css）。
$files = @('fp.ps1', 'fp-ui.ps1', 'extensions\claude-privacy\manifest.json', 'extensions\claude-privacy\rules.json',
    'data\timezones.txt', 'data\gpu_profiles_150.json',
    'check\index.html', 'check\check.js', 'check\check.css',
    'ui\index.html', 'ui\css\tokens.css', 'ui\css\app.css', 'ui\js\theme-boot.js', 'ui\js\icons.js', 'ui\js\rules.js',
    'ui\js\api.js', 'ui\js\util.js', 'ui\js\app.js', 'ui\js\editor.js', 'ui\js\pages.js', 'ui\js\main.js')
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
    $iconPath = Join-Path $target 'chromium\chrome.exe'
    [FingerprintBrowser.ShellLinkHelper]::EnsureShortcut($lnkTarget, $exe, $arguments, $target, '指纹浏览器 for Claude', $iconPath, 0)
}

Write-Host "已安装：$target。已有环境未改动；网络跟随系统代理 / TUN。桌面快捷方式打开图形界面，命令行菜单仍可直接运行 fp.ps1。"
Write-Host '不会关闭或重启浏览器。正在运行的环境请在方便时正常关闭，再从原桌面入口启动生效。'
