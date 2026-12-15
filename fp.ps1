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
$EngineLabel = '原版内核（Canvas 已禁用）'
if (Test-Path -LiteralPath $FullFixedChrome) {
    $Chrome = $FullFixedChrome
    $DisableSpoofing = ''
    $EngineLabel = '150 修复内核（Canvas + CJK 字体隐藏）'
}
elseif (Test-Path -LiteralPath $CanvasChrome) {
    $Chrome = $CanvasChrome
    $DisableSpoofing = ''
    $EngineLabel = '150 修复内核（Canvas）'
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
    Set-Preference $prefs 'profile.default_content_setting_values.local_fonts' 2
    Set-Preference $prefs 'profile.content_settings.exceptions.local_fonts' ([pscustomobject]@{})
    Set-Preference $prefs 'webrtc.ip_handling_policy' 'disable_non_proxied_udp'
    Set-Preference $prefs 'webrtc.ip_handling_url' @()
    Set-Preference $prefs 'net.network_prediction_options' 2
    [IO.File]::WriteAllText($file, ($prefs | ConvertTo-Json -Depth 100), (New-Object Text.UTF8Encoding $false))
}

function Get-NetworkProxySummary {
    $hasSysProxy = $false
    $proxyServer = ''
    $hasPac = $false
    $tuns = @()
    try {
        $regKey = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software\Microsoft\Windows\CurrentVersion\Internet Settings')
        if ($regKey) {
            try {
                $pe = $regKey.GetValue('ProxyEnable', 0)
                $ps = [string]$regKey.GetValue('ProxyServer', '')
                $pac = [string]$regKey.GetValue('AutoConfigURL', '')
                if ($pe -eq 1 -and -not [string]::IsNullOrWhiteSpace($ps)) {
                    $hasSysProxy = $true
                    $proxyServer = $ps
                }
                if (-not [string]::IsNullOrWhiteSpace($pac)) {
                    $hasPac = $true
                }
            } finally { $regKey.Close() }
        }
    } catch {}
    try {
        $pattern = 'wintun|clash|mihomo|sing-box|singbox|flclash|v2ray|nekoray|wireguard|tailscale|zerotier|tap-windows|openvpn|mullvad|proton|warp|cloudflare|\btun\b|\btun\d'
        foreach ($nic in [System.Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) {
            if ($nic.OperationalStatus -eq [System.Net.NetworkInformation.OperationalStatus]::Up) {
                $label = "$($nic.Name) $($nic.Description)"
                if ($label -match $pattern) {
                    $tuns += $nic.Name
                }
            }
        }
    } catch {}
    return [pscustomobject]@{
        SystemProxy   = $hasSysProxy
        ProxyServer   = $proxyServer
        Pac           = $hasPac
        TunAdapters   = $tuns
        HasProxyOrTun = ($hasSysProxy -or $hasPac -or $tuns.Count -gt 0)
    }
}

function Get-ConsistencyWarnings($cfg, $net) {
    $warnings = @()
    if ($cfg.platform -and $cfg.platform -ne 'windows') {
        $warnings += "当前在 Windows 上伪装 platform=$($cfg.platform)，底层 GPU/字体回退可能存在跨系统差异，建议优先使用 windows。"
    }
    if ($net -and -not $net.HasProxyOrTun) {
        $warnings += '未检测到开启的 Windows 系统代理或常见 TUN 虚拟网卡，当前流量可能直连。'
    }
    return $warnings
}

$TimezonePresets = @{
    '1' = 'America/New_York'
    '2' = 'America/Los_Angeles'
    '3' = 'Asia/Tokyo'
    '4' = 'Europe/London'
    '5' = 'Asia/Singapore'
}

$NetSummary = Get-NetworkProxySummary

# ---------- 交互菜单（没有传 -Name 时） ----------
if ($Interactive) {
    $list = @(Get-ChildItem $ProfilesDir -Directory |
        Where-Object { Test-Path (Join-Path $_.FullName 'fingerprint.json') } |
        Sort-Object Name)
    $chromeProcs = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'")

    Write-Host ''
    Write-Host '========== 指纹浏览器 for Claude ==========' -ForegroundColor Cyan
    Write-Host "  内核：$EngineLabel" -ForegroundColor DarkGray
    if ($NetSummary.TunAdapters.Count -gt 0) {
        Write-Host ("  网络：跟随系统代理 / TUN（已检测到 TUN：{0}）" -f ($NetSummary.TunAdapters -join ', ')) -ForegroundColor DarkGray
    } elseif ($NetSummary.SystemProxy) {
        Write-Host ("  网络：跟随系统代理 / TUN（已检测到系统代理：{0}）" -f $NetSummary.ProxyServer) -ForegroundColor DarkGray
    } elseif ($NetSummary.Pac) {
        Write-Host '  网络：跟随系统代理 / TUN（已检测到 PAC 自动代理）' -ForegroundColor DarkGray
    } else {
        Write-Host '  网络：跟随系统代理 / TUN（⚠ 未检测到系统代理或常见 TUN，可能直连）' -ForegroundColor Yellow
    }
    Write-Host ''
    for ($i = 0; $i -lt $list.Count; $i++) {
        $c = Read-Config $list[$i].FullName
        $pdata = Join-Path $list[$i].FullName 'data'
        $isRun = $chromeProcs | Where-Object { $_.CommandLine -match [regex]::Escape($pdata) }
        $extra = @()
        if ($isRun)      { $extra += '● 运行中' }
        if ($c.timezone) { $extra += "时区 $($c.timezone)" }
        if ($c.lang)     { $extra += "语言 $($c.lang)" }
        $tail = if ($extra) { '  | ' + ($extra -join '  ') } else { '' }
        Write-Host ("  [{0}] {1}  (种子 {2}){3}" -f ($i + 1), $list[$i].Name, $c.seed, $tail)
    }
    if ($list.Count -eq 0) { Write-Host '  （还没有环境）' }
    Write-Host '  [N] 新建环境'
    if ($list.Count -gt 0) { Write-Host '  [E] 修改已有环境' }
    Write-Host '  [O] 打开环境文件夹'
    Write-Host ''

    $choice = ([string](Read-Host '输入编号启动，N 新建，E 修改，直接回车退出')).Trim()
    if (-not $choice) { return }
    if ($choice -match '^[oO]$') { Invoke-Item $ProfilesDir; return }

    if ($choice -match '^\d+$' -and [int]$choice -ge 1 -and [int]$choice -le $list.Count) {
        $Name = $list[[int]$choice - 1].Name
    }
    elseif ($choice -match '^[eE]$' -and $list.Count -gt 0) {
        $idxInput = ([string](Read-Host "输入要修改的环境编号 (1-$($list.Count))")).Trim()
        if ($idxInput -notmatch '^\d+$' -or [int]$idxInput -lt 1 -or [int]$idxInput -gt $list.Count) {
            Write-Host '编号无效。'
            Start-Sleep -Seconds 2
            return
        }
        $editDir = $list[[int]$idxInput - 1].FullName
        $editName = $list[[int]$idxInput - 1].Name
        $editData = Join-Path $editDir 'data'
        if ($chromeProcs | Where-Object { $_.CommandLine -match [regex]::Escape($editData) }) {
            throw "环境「$editName」正在运行，请先关闭该浏览器窗口再修改配置。"
        }
        $editCfg = Read-Config $editDir
        Write-Host "修改环境「$editName」（直接回车保持当前值）：" -ForegroundColor Cyan
        Write-Host '  常用时区预设：1=美东(America/New_York) 2=美西(America/Los_Angeles) 3=东京(Asia/Tokyo) 4=伦敦(Europe/London) 5=新加坡(Asia/Singapore)' -ForegroundColor DarkGray
        $newTz = ([string](Read-Host "时区或预设编号 [$($editCfg.timezone)]")).Trim()
        if ($TimezonePresets.ContainsKey($newTz)) { $newTz = $TimezonePresets[$newTz] }
        $newLang = ([string](Read-Host "语言 [$($editCfg.lang)]（例如 zh-CN、en-US）")).Trim()
        $newSeed = ([string](Read-Host "种子 [$($editCfg.seed)]（输入 R 随机重置，回车保留）")).Trim()
        $changed = $false
        if ($newTz -and $newTz -ne $editCfg.timezone) {
            if ($newTz -notmatch '^[A-Za-z0-9_+/-]+$') { throw "时区格式无效：$newTz" }
            $editCfg.timezone = $newTz
            $changed = $true
        }
        if ($newLang -and $newLang -ne $editCfg.lang) {
            if ($newLang -notmatch '^[A-Za-z0-9-]+$') { throw "语言格式无效：$newLang" }
            $editCfg.lang = $newLang
            $changed = $true
        }
        if ($newSeed -match '^[rR]$') {
            $editCfg.seed = Get-Random -Minimum 1 -Maximum 2147483647
            $changed = $true
        } elseif ($newSeed -match '^\d+$' -and [long]$newSeed -gt 0) {
            $editCfg.seed = [long]$newSeed
            $changed = $true
        }
        if ($changed) {
            Save-Config $editDir $editCfg
            Write-Host "已更新环境「$editName」：时区 $($editCfg.timezone)，语言 $($editCfg.lang)，种子 $($editCfg.seed)" -ForegroundColor Green
        } else {
            Write-Host '未作任何修改。'
        }
        Read-Host '按回车关闭' | Out-Null
        return
    }
    elseif ($choice -match '^[nN]$') {
        do { $Name = ([string](Read-Host '环境名称（例如 店铺A）')).Trim() } until (Test-ProfileName $Name)
        if (Read-Config (Join-Path $ProfilesDir $Name)) {
            Write-Host "环境「$Name」已经存在，直接启动。"
        }
        else {
            Write-Host '网络跟随现有系统代理 / TUN。时区可填预设编号或 IANA 名称，语言自由填写（如 zh-CN、en-US）：'
            Write-Host '  1=美东(America/New_York)  2=美西(America/Los_Angeles)  3=东京(Asia/Tokyo)  4=伦敦(Europe/London)  5=新加坡(Asia/Singapore)' -ForegroundColor DarkGray
            $tzInput = ([string](Read-Host '时区或预设编号 [America/New_York]')).Trim()
            $Timezone = if ($TimezonePresets.ContainsKey($tzInput)) { $TimezonePresets[$tzInput] } else { $tzInput }
            $Lang     = ([string](Read-Host '语言 [en-US]（例如 zh-CN、en-US）')).Trim()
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
    Write-Warning '尚未安装 Canvas 修复内核：保留原版内核并禁用 Canvas 伪装。请按 README 的修复步骤安装。'
}
foreach ($warn in (Get-ConsistencyWarnings $cfg $NetSummary)) {
    Write-Warning $warn
}
Start-Process -FilePath $Chrome -ArgumentList $a -WorkingDirectory (Split-Path $Chrome)

$state = if ($isNew) { '新建并启动' } else { '启动' }
Write-Host "$state 环境「$Name」：种子 $($cfg.seed)，网络跟随系统代理 / TUN"
