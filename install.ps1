[CmdletBinding()]
param(
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'FingerprintBrowserForClaude'),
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
$files = @('fp.ps1', 'extensions\claude-privacy\manifest.json', 'extensions\claude-privacy\rules.json')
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
    $shortcutPath = Join-Path ([Environment]::GetFolderPath('Desktop')) '指纹浏览器.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($shortcutPath)
    $exe = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments = '-NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $target 'fp.ps1') + '"'
    if ($shortcut.TargetPath -ne $exe -or $shortcut.Arguments -ne $arguments) {
        $shortcut.TargetPath = $exe
        $shortcut.Arguments = $arguments
        $shortcut.WorkingDirectory = $target
        $shortcut.Description = '指纹浏览器 for Claude'
        $shortcut.IconLocation = (Join-Path $target 'chromium\chrome.exe') + ',0'
        $shortcut.Save()
    }
}

Write-Host "已安装：$target。已有环境未改动；网络跟随系统代理 / TUN。"
Write-Host '不会关闭或重启浏览器。正在运行的环境请在方便时正常关闭，再从原桌面入口启动生效。'
