<#
指纹浏览器 for Claude
选择已有环境直接启动；N 新建。所有环境自动加载同一套隐私保护。
网络跟随 Windows 系统代理 / TUN，不指定代理，不改系统代理、DNS、路由或时区。
旧 fingerprint.json 中的 proxy 字段仅作历史数据保留，不再读取或应用。

  .\fp.ps1 -Name 环境01
  .\fp.ps1 -Name 环境01 -Url https://claude.ai/

定位权限被拒绝；WebRTC 禁止非代理 UDP，部分通话可能不可用。
DNS 和公网出口由系统 / TUN 决定，本工具不保证匿名或自动防止系统直连。
#>
[CmdletBinding()]
param(
    [string]$Name,
    [string]$Timezone,
    [string]$Lang,
    [ValidateSet('windows', 'macos', 'linux')]
    [string]$Platform,
    [string]$Brand,
    [long]$Seed = 0,
    [string[]]$Url
)

$ErrorActionPreference = 'Stop'
$Interactive = -not $Name
trap {
    Write-Host "出错：$_" -ForegroundColor Red
    if ($Interactive) { Read-Host '按回车关闭' | Out-Null }
    exit 1
}

$Root        = $PSScriptRoot
$Chrome      = Join-Path $Root 'chromium\chrome.exe'
$ProfilesDir = Join-Path $Root 'profiles'
$PrivacyExtension = Join-Path $Root 'extensions\claude-privacy'
$CanvasChrome = Join-Path $Root 'chromium-canvas-fixed-150\chrome.exe'
$FullFixedChrome = Join-Path $Root 'chromium-canvas-font-fixed-150\chrome.exe'

# 只有安装了独立修复内核才启用 Canvas；原版 150 仍保持禁用。
$DisableSpoofing = 'canvas'
if (Test-Path -LiteralPath $FullFixedChrome) {
    $Chrome = $FullFixedChrome
    $DisableSpoofing = ''
}
elseif (Test-Path -LiteralPath $CanvasChrome) {
    $Chrome = $CanvasChrome
    $DisableSpoofing = ''
}

if (-not (Test-Path -LiteralPath $Chrome)) { throw "找不到 $Chrome" }
foreach ($file in @('manifest.json', 'rules.json')) {
    if (-not (Test-Path -LiteralPath (Join-Path $PrivacyExtension $file))) {
        throw "缺少内置防护文件 $file，请重新运行 install.ps1；未启动浏览器。"
    }
}
New-Item -ItemType Directory -Path $ProfilesDir -Force | Out-Null

function Read-Config([string]$dir) {
    $f = Join-Path $dir 'fingerprint.json'
    if (Test-Path $f) { return (Get-Content $f -Raw -Encoding UTF8 | ConvertFrom-Json) }
    return $null
}

function Save-Config([string]$dir, $cfg) {
    $json = $cfg | ConvertTo-Json
    [IO.File]::WriteAllText((Join-Path $dir 'fingerprint.json'), $json, (New-Object Text.UTF8Encoding $false))
}

function Test-ProfileName([string]$n) {
    if ([string]::IsNullOrWhiteSpace($n)) { return $false }
    return ($n.IndexOfAny([IO.Path]::GetInvalidFileNameChars()) -lt 0) -and ($n -notmatch '^\.+$')
}

function Set-Preference($prefs, [string]$path, $value) {
    $parts = $path.Split('.')
    $node = $prefs
    for ($i = 0; $i -lt $parts.Length - 1; $i++) {
        $key = $parts[$i]
        if (-not $node.PSObject.Properties[$key]) {
            $node | Add-Member -MemberType NoteProperty -Name $key -Value ([pscustomobject]@{})
        }
        $node = $node.$key
    }
    $node | Add-Member -MemberType NoteProperty -Name $parts[-1] -Value $value -Force
}

function Protect-Profile([string]$data) {
    $default = Join-Path $data 'Default'
    New-Item -ItemType Directory -Path $default -Force | Out-Null
    $file = Join-Path $default 'Preferences'
    $prefs = if (Test-Path -LiteralPath $file) {
        Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
    } else { [pscustomobject]@{} }

    Set-Preference $prefs 'profile.default_content_setting_values.geolocation' 2
    Set-Preference $prefs 'profile.content_settings.exceptions.geolocation' ([pscustomobject]@{})
    Set-Preference $prefs 'webrtc.ip_handling_policy' 'disable_non_proxied_udp'
    Set-Preference $prefs 'webrtc.ip_handling_url' @()
    Set-Preference $prefs 'net.network_prediction_options' 2
    [IO.File]::WriteAllText($file, ($prefs | ConvertTo-Json -Depth 100), (New-Object Text.UTF8Encoding $false))
}

# ---------- 交互菜单（没有传 -Name 时） ----------
if ($Interactive) {
    $list = @(Get-ChildItem $ProfilesDir -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName 'fingerprint.json') } |
        Sort-Object Name)

    Write-Host ''
    Write-Host '========== 指纹浏览器 for Claude ==========' -ForegroundColor Cyan
    for ($i = 0; $i -lt $list.Count; $i++) {
        $c = Read-Config $list[$i].FullName
        $extra = @()
        $extra += "网络：系统代理 / TUN"
        if ($c.timezone) { $extra += "时区 $($c.timezone)" }
        if ($c.lang)     { $extra += "语言 $($c.lang)" }
        $tail = if ($extra) { '  | ' + ($extra -join '  ') } else { '' }
        Write-Host ("  [{0}] {1}  (种子 {2}){3}" -f ($i + 1), $list[$i].Name, $c.seed, $tail)
    }
    if ($list.Count -eq 0) { Write-Host '  （还没有环境）' }
    Write-Host '  [N] 新建环境'
    Write-Host '  [O] 打开环境文件夹'
    Write-Host ''

    $choice = ([string](Read-Host '输入编号启动，N 新建，直接回车退出')).Trim()
    if (-not $choice) { return }
    if ($choice -match '^[oO]$') { Invoke-Item $ProfilesDir; return }

    if ($choice -match '^\d+$' -and [int]$choice -ge 1 -and [int]$choice -le $list.Count) {
        $Name = $list[[int]$choice - 1].Name
    }
    elseif ($choice -match '^[nN]$') {
        do { $Name = ([string](Read-Host '环境名称（例如 店铺A）')).Trim() } until (Test-ProfileName $Name)
        if (Read-Config (Join-Path $ProfilesDir $Name)) {
            Write-Host "环境「$Name」已经存在，直接启动。"
        }
        else {
            Write-Host '网络跟随现有系统代理 / TUN。时区和语言回车保持默认值。'
            $Timezone = ([string](Read-Host '时区 [America/New_York]')).Trim()
            $Lang     = ([string](Read-Host '语言 [en-US]')).Trim()
        }
    }
    else {
        Write-Host '没有这个选项。'
        Start-Sleep -Seconds 2
        return
    }
}

if (-not (Test-ProfileName $Name)) { throw "环境名称不合法：$Name" }
# ---------- 读取 / 创建环境配置 ----------
$dir   = Join-Path $ProfilesDir $Name
$cfg   = Read-Config $dir
$isNew = -not $cfg
if ($isNew) {
    New-Item -ItemType Directory -Path $dir -Force | Out-Null
    $cfg = [pscustomobject]@{
        seed     = $(if ($Seed) { $Seed } else { Get-Random -Minimum 1 -Maximum 2147483647 })
        platform = 'windows'
        brand    = 'Chrome'
        timezone = 'America/New_York'
        lang     = 'en-US'
        created  = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
    }
}
elseif ($Seed) {
    $cfg.seed = $Seed
}

# 旧 proxy 字段不应用、不自动迁移；已有配置文件保持原样。
# 传进来的值会覆盖并保存；隐私相关字段在保存前验证。
$overrides = @{ timezone = $Timezone; lang = $Lang; platform = $Platform; brand = $Brand }
foreach ($k in $overrides.Keys) {
    $v = $overrides[$k]
    if ($v) { $cfg.$k = $(if ($v -eq 'none') { '' } else { $v }) }
}
if (-not $cfg.timezone -or $cfg.timezone -notmatch '^[A-Za-z0-9_+/-]+$' -or
    -not $cfg.lang -or $cfg.lang -notmatch '^[A-Za-z0-9-]+$') {
    throw '必须指定固定的 -Timezone 和 -Lang，不能使用 none 或跟随本机。'
}

# ---------- 组装启动参数 ----------
$data = Join-Path $dir 'data'
$running = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object {
    $_.CommandLine -match [regex]::Escape($data)
}
if ($running) { throw "请先关闭环境「$Name」的浏览器窗口，再重新启动以应用隐私设置。" }
Protect-Profile $data
if ($isNew -or $Seed -or $Timezone -or $Lang -or $Platform -or $Brand) {
    Save-Config $dir $cfg
}
$a = @(
    "--fingerprint=$($cfg.seed)"
    "--user-data-dir=`"$data`""
    '--no-first-run'
    '--no-default-browser-check'
    '--profile-directory=Default'
    '--disable-quic'
)
if ($DisableSpoofing) { $a += "--disable-spoofing=$DisableSpoofing" }
if ($cfg.platform) { $a += "--fingerprint-platform=$($cfg.platform)" }
if ($cfg.brand)    { $a += "--fingerprint-brand=$($cfg.brand)" }
if ($cfg.timezone) { $a += "--timezone=$($cfg.timezone)" }
if ($cfg.lang) {
    $primary = $cfg.lang.Split('-')[0]
    $accept  = if ($primary -ne $cfg.lang) { "$($cfg.lang),$primary" } else { $cfg.lang }
    $a += "--lang=$($cfg.lang)"
    $a += "--accept-lang=$accept"
}
# 公共启动路径使已有和新增环境都加载防护，不依赖环境名称。
$a += "--load-extension=`"$PrivacyExtension`""
if ($Url) { $a += $Url }

if ($DisableSpoofing) {
    Write-Warning '尚未安装 Canvas 修复内核：保留原版内核并禁用 Canvas 伪装。请按 README 的 Canvas 修复步骤安装。'
}
Start-Process -FilePath $Chrome -ArgumentList $a -WorkingDirectory (Split-Path $Chrome)

$state = if ($isNew) { '新建并启动' } else { '启动' }
Write-Host "$state 环境「$Name」：种子 $($cfg.seed)，网络跟随系统代理 / TUN"
