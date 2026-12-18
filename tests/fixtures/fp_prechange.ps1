<#
指纹浏览器 for Claude
选择已有环境直接启动；N 新建。所有环境自动加载同一套隐私保护。
网络跟随 Windows 系统代理 / TUN，不指定代理，不改系统代理、DNS、路由或时区。
旧 fingerprint.json 中的 proxy 字段仅作历史数据保留，不再读取或应用。

  .\fp.ps1 -Name 环境01
  .\fp.ps1 -Name 环境01 -Url https://claude.ai/
  .\fp.ps1 -Ui                      打开图形界面（见 fp-ui.ps1）

定位权限被拒绝；WebRTC 禁止非代理 UDP，部分通话可能不可用。
DNS 和公网出口由系统 / TUN 决定，本工具不保证匿名或自动防止系统直连。

存在 chromium-privacy-150 隐私内核时启用自然模式：Canvas 读回、音频、ClientRects 都不加噪
（配置写 "canvas": "noise" 可恢复），改由每个环境固定的 --text-contrast / --text-gamma
产生真实渲染差异；navigator.deviceMemory 取本机真实档位以便与
Device-Memory 请求头一致；CPU 线程数取常见值。新环境把这些值写进 fingerprint.json，
已有环境按种子派生、不改写配置文件。
#>
[CmdletBinding()]
param(
    [string]$Name,
    [string]$Timezone,
    [string]$Lang,
    [ValidateSet('windows', 'macos', 'linux')]
    [string]$Platform,
    [ValidatePattern('^(none|[A-Za-z0-9._-]{0,32})\z')]
    [string]$Brand,
    [long]$Seed = 0,
    [string[]]$Url,
    # 图形界面（fp-ui.ps1）；-NoBrowser 只启动本机服务并打印界面地址，供调试和测试
    [switch]$Ui,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$Interactive = -not $Name -and -not $Ui
trap {
    Write-Host "出错：$_" -ForegroundColor Red
    # 图形界面从隐藏的控制台启动：启动失败时弹窗说明，否则什么也看不到
    if ($Ui -and -not $NoBrowser) {
        try { Add-Type -AssemblyName System.Windows.Forms; [void][System.Windows.Forms.MessageBox]::Show("$_", '指纹浏览器') } catch {}
    }
    if ($Interactive) { Read-Host '按回车关闭' | Out-Null }
    exit 1
}

$Root        = $PSScriptRoot
$Chrome      = Join-Path $Root 'chromium\chrome.exe'
$ProfilesDir = Join-Path $Root 'profiles'
$PrivacyExtension = Join-Path $Root 'extensions\claude-privacy'
$CanvasChrome = Join-Path $Root 'chromium-canvas-fixed-150\chrome.exe'
$FullFixedChrome = Join-Path $Root 'chromium-canvas-font-fixed-150\chrome.exe'
$PrivacyChrome = Join-Path $Root 'chromium-privacy-150\chrome.exe'

# 只有安装了独立修复内核才启用 Canvas；原版 150 仍保持禁用。
# 隐私内核额外隐藏系统 UI 字体名、非 --lang 语言的语音、语言包 CJK 字体，不再随机隐藏 Windows 自带字体，
# 并启用“自然模式”：Canvas / 音频 / ClientRects 不加噪，改用每个环境固定的文字渲染 contrast/gamma 产生真实的渲染差异。
$DisableSpoofing = 'canvas'
$CanvasRepaired = $false
$NaturalMode = $false
$EngineLabel = '原版内核（Canvas 已禁用）'
if (Test-Path -LiteralPath $PrivacyChrome) {
    $Chrome = $PrivacyChrome
    $DisableSpoofing = ''
    $CanvasRepaired = $true
    $NaturalMode = $true
    $EngineLabel = '150 隐私内核（自然模式 + 字体 / 系统字体 / 语音隐藏）'
}
elseif (Test-Path -LiteralPath $FullFixedChrome) {
    $Chrome = $FullFixedChrome
    $DisableSpoofing = ''
    $CanvasRepaired = $true
    $EngineLabel = '150 修复内核（Canvas + CJK 字体隐藏）'
}
elseif (Test-Path -LiteralPath $CanvasChrome) {
    $CanvasRepaired = $true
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

function New-FpError([string]$Code, [string]$Message) {
    # 带类别的异常：命令行照常打印 $Message；图形界面的本机服务按类别回报
    # （INVALID_CONFIG、INVALID_URL、RUNNING、NOT_FOUND）。
    $e = New-Object System.Exception $Message
    $e.Data['FpCode'] = $Code
    return $e
}

function Read-Config([string]$dir) {
    # -LiteralPath：环境名可以含 [ ]，按通配符解析会读到别的环境
    $f = Join-Path $dir 'fingerprint.json'
    if (Test-Path -LiteralPath $f) { return (Get-Content -LiteralPath $f -Raw -Encoding UTF8 | ConvertFrom-Json) }
    return $null
}

function Save-Config([string]$dir, $cfg) {
    # 只写 JSON 对象（[pscustomobject] 在 5.1 里其实是 PSObject，什么都能过，所以写全名）；
    # 深度给足，旧配置里嵌套的字段原样保留，不被压成字符串。
    if ($cfg -isnot [System.Management.Automation.PSCustomObject]) { throw (New-FpError 'INVALID_CONFIG' "拒绝写入 $dir\fingerprint.json：配置不是 JSON 对象。") }
    $json = $cfg | ConvertTo-Json -Depth 100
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
    # 网页访问本机 / 局域网服务（如代理客户端的控制端口）默认询问；这里直接拒绝并清除以前的授权。
    foreach ($setting in 'local_network_access', 'local_network', 'loopback_network') {
        Set-Preference $prefs "profile.default_content_setting_values.$setting" 2
        Set-Preference $prefs "profile.content_settings.exceptions.$setting" ([pscustomobject]@{})
    }
    Set-Preference $prefs 'webrtc.ip_handling_policy' 'disable_non_proxied_udp'
    Set-Preference $prefs 'webrtc.ip_handling_url' @()
    Set-Preference $prefs 'net.network_prediction_options' 2
    [IO.File]::WriteAllText($file, ($prefs | ConvertTo-Json -Depth 100), (New-Object Text.UTF8Encoding $false))
}

function Get-NetworkProxySummary {
    $hasSysProxy = $false
    $proxyServer = ''
    $hasPac = $false
    $pacUrl = ''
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
                    $pacUrl = $pac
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
    # 只读：看 IPv6 流量实际从哪张网卡出去（路由表），不发包、不改设置。
    # TUN 持有 ::/1 + 8000::/1，或持有度量最低的 ::/0，才算接管了 IPv6。
    $ipv6Nics = @()
    if ($tuns.Count -gt 0) {
        try {
            $metrics = @{}
            foreach ($i in @(Get-NetIPInterface -AddressFamily IPv6 -ErrorAction Stop)) { $metrics[[int]$i.ifIndex] = [int]$i.InterfaceMetric }
            $tunSplit = $false
            $best = $null
            foreach ($r in @(Get-NetRoute -AddressFamily IPv6 -ErrorAction Stop)) {
                if ($r.DestinationPrefix -notin '::/0', '::/1', '8000::/1') { continue }
                $isTun = $tuns -contains $r.InterfaceAlias
                if ($r.DestinationPrefix -ne '::/0') {
                    if ($isTun) { $tunSplit = $true }
                    continue
                }
                $metric = [int]$r.RouteMetric + [int]$metrics[[int]$r.ifIndex]
                if ($null -eq $best -or $metric -lt $best.Metric) {
                    $best = [pscustomobject]@{ Alias = $r.InterfaceAlias; Metric = $metric; Tun = $isTun }
                }
            }
            if (-not $tunSplit -and $best -and -not $best.Tun) {
                $global = @(Get-NetIPAddress -AddressFamily IPv6 -InterfaceAlias $best.Alias -ErrorAction Stop |
                    Where-Object { $_.IPAddress -notmatch '^(fe80|fc|fd|::1$)' -and "$($_.AddressState)" -eq 'Preferred' })
                if ($global.Count -gt 0) { $ipv6Nics += $best.Alias }
            }
        } catch {}
    }
    # WinINet 的 "socks=" 在 Chromium 中按 SOCKS4 处理：域名在本机解析，DNS 不经代理。
    # 有 socks= 时 WebSocket 优先走它；没有 https= 时 HTTPS 也会回退到它。
    $socks = $hasSysProxy -and ($proxyServer -match '(^|;)\s*socks=')
    $socksHttps = $socks -and ($proxyServer -notmatch '(^|;)\s*https=')
    return [pscustomobject]@{
        SystemProxy   = $hasSysProxy
        ProxyServer   = $proxyServer
        Pac           = $hasPac
        PacUrl        = $pacUrl
        TunAdapters   = $tuns
        HasProxyOrTun = ($hasSysProxy -or $hasPac -or $tuns.Count -gt 0)
        Ipv6Bypass    = ($ipv6Nics.Count -gt 0)
        Ipv6Nics      = $ipv6Nics
        Socks         = $socks
        SocksHttps    = $socksHttps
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
    if ($net -and $net.Ipv6Bypass -and -not $net.SystemProxy) {
        $warnings += ("IPv6 默认路由走网卡 {0}（有公网 IPv6），没有经过 TUN：未开系统代理时，支持 IPv6 的网站（含 claude.ai）可能绕过 TUN 直连并看到真实 IPv6。请在代理软件开启 IPv6 接管，或在该网卡关闭 IPv6。" -f ($net.Ipv6Nics -join ', '))
    }
    if ($net -and $net.Socks) {
        $scope = if ($net.SocksHttps) { 'HTTPS 和 WebSocket' } else { 'WebSocket' }
        $warnings += "系统代理含 socks=（$($net.ProxyServer)）：Chromium 按 SOCKS4 使用，$scope 连接的域名会在本机解析，DNS 可能不经代理。建议只用代理软件的 HTTP / 混合端口。"
    }
    return $warnings
}

# ---------- 自然模式身份参数（隐私内核） ----------
$Invariant = [Globalization.CultureInfo]::InvariantCulture
# contrast 与真实 Chrome 一致限制在 [0, 1]（Skia 按 1/255 量化，超过 1 会回绕）；gamma 用 ClearType 的 1.2-2.2，
# 步长 0.05（更细的 gamma 差异不一定改变渲染）。共 61 x 21 = 1281 种组合。
$ContrastGrid = @(0..60 | ForEach-Object { [math]::Round(0.40 + 0.01 * $_, 2) })
$GammaGrid = @(0..20 | ForEach-Object { [math]::Round(1.20 + 0.05 * $_, 2) })
# 常见的逻辑处理器数量及大致权重（Windows 桌面 Chrome）；只取不超过本机真实数量的值。
$ConcurrencyValues = @(4, 6, 8, 12, 16, 20, 24, 32)
$ConcurrencyWeights = @(12, 5, 30, 18, 22, 5, 4, 4)

function Get-SeedHash([long]$seed, [string]$salt) {
    # 只用于从种子稳定派生参数（相邻种子也充分打散），取 SHA-256 前 4 字节，不用于校验。
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $digest = $sha.ComputeHash([Text.Encoding]::UTF8.GetBytes("$seed|$salt")) } finally { $sha.Dispose() }
    return [long][BitConverter]::ToUInt32($digest, 0)
}

function Format-Number([double]$value) { return $value.ToString('0.##', $Invariant) }

function Get-RealDeviceMemory {
    # 与 Chromium ApproximatedDeviceMemory 相同：物理内存取最近的 2 的幂（GB），范围 0.25-32。
    Add-Type -AssemblyName Microsoft.VisualBasic
    $mb = [long]([Microsoft.VisualBasic.Devices.ComputerInfo]::new().TotalPhysicalMemory / 1MB)
    $lower = [long]1
    while ($lower * 2 -le $mb) { $lower *= 2 }
    $upper = $lower * 2
    $approx = if (($mb - $lower) -le ($upper - $mb)) { $lower } else { $upper }
    return [math]::Min(32.0, [math]::Max(0.25, $approx / 1024.0))
}

function Get-ConcurrencyChoices {
    $cpu = [Environment]::ProcessorCount
    $choices = @($ConcurrencyValues | Where-Object { $_ -le $cpu })
    if ($choices.Count -eq 0) { $choices = @($cpu) }
    return $choices
}

function Get-DerivedConcurrency([long]$seed) {
    # 已有环境：保留内核按种子给出的值（常见值不变），少见值（10/14/18/22/26/28/30）就近改成常见值。
    $choices = Get-ConcurrencyChoices
    $upstream = (($seed % 13) + 4) * 2
    if ($choices -contains $upstream) { return $upstream }
    $best = $choices[0]
    foreach ($c in $choices) { if ([math]::Abs($c - $upstream) -lt [math]::Abs($best - $upstream)) { $best = $c } }
    return $best
}

function New-Concurrency([long]$seed) {
    $cpu = [Environment]::ProcessorCount
    $total = 0
    for ($i = 0; $i -lt $ConcurrencyValues.Count; $i++) {
        if ($ConcurrencyValues[$i] -le $cpu) { $total += $ConcurrencyWeights[$i] }
    }
    if ($total -le 0) { return (Get-ConcurrencyChoices)[0] }
    $pick = (Get-SeedHash $seed 'hardwareConcurrency') % $total
    for ($i = 0; $i -lt $ConcurrencyValues.Count; $i++) {
        if ($ConcurrencyValues[$i] -gt $cpu) { continue }
        $pick -= $ConcurrencyWeights[$i]
        if ($pick -lt 0) { return $ConcurrencyValues[$i] }
    }
    return (Get-ConcurrencyChoices)[-1]
}

function Get-DerivedTextParams([long]$seed) {
    return [pscustomobject]@{
        Contrast = $ContrastGrid[(Get-SeedHash $seed 'textContrast') % $ContrastGrid.Count]
        Gamma    = $GammaGrid[(Get-SeedHash $seed 'textGamma') % $GammaGrid.Count]
    }
}

function Test-NumberInRange($value, [double]$min, [double]$max) {
    $n = 0.0
    if ($null -eq $value -or -not [double]::TryParse([string]$value, [Globalization.NumberStyles]::Float, $Invariant, [ref]$n)) { return $false }
    return ($n -ge $min -and $n -le $max)
}

function Get-TextParams($cfg) {
    $derived = Get-DerivedTextParams ([long]$cfg.seed)
    $contrast = if (Test-NumberInRange $cfg.textContrast 0 1) { [double]$cfg.textContrast } else { $derived.Contrast }
    $gamma = if (Test-NumberInRange $cfg.textGamma 1 2.2) { [double]$cfg.textGamma } else { $derived.Gamma }
    return [pscustomobject]@{ Contrast = $contrast; Gamma = $gamma }
}

function Test-StoredTextParams($cfg) {
    return (Test-NumberInRange $cfg.textContrast 0 1) -and (Test-NumberInRange $cfg.textGamma 1 2.2)
}

function Test-Seed($value) {
    # 只接受纯数字文本：TryParse 还会放过首尾空白、正号和末尾的 NUL（NUL 会截断整条启动命令行）。
    $n = 0L
    return ($null -ne $value -and ($value -is [string] -or $value -is [ValueType]) -and
            "$value" -cmatch '^[1-9][0-9]{0,18}\z' -and [long]::TryParse("$value", [ref]$n))
}

function Get-EffectiveTextParams($cfg) {
    # 实际传给内核的文字参数：noise 环境一律不传（保留旧的像素噪声表现）；保存过就用保存值；
    # 否则只有隐私内核的环境才按种子派生。
    if ($cfg.canvas -eq 'noise') { return $null }
    if (Test-StoredTextParams $cfg) { return Get-TextParams $cfg }
    if ($NaturalMode) { return Get-TextParams $cfg }
    return $null
}

function Get-OtherTextParams([string]$exceptDir) {
    # 其他环境实际使用的组合；读不了、种子不是正整数的配置跳过，不影响启动。
    $used = @{}
    $self = [IO.Path]::GetFullPath($exceptDir).TrimEnd('\')
    foreach ($d in @(Get-ChildItem -LiteralPath $ProfilesDir -Directory -ErrorAction SilentlyContinue)) {
        if ([IO.Path]::GetFullPath($d.FullName).TrimEnd('\') -eq $self) { continue }
        try {
            $other = Read-Config $d.FullName
            if (-not $other -or -not (Test-Seed $other.seed)) { continue }
            $p = Get-EffectiveTextParams $other
            if ($p) { $used["$(Format-Number $p.Contrast)/$(Format-Number $p.Gamma)"] = $d.Name }
        } catch { continue }
    }
    return $used
}

function New-TextParams([long]$seed, [string]$exceptDir) {
    # 新环境挑一组未被其他环境使用的 contrast/gamma，避免 Canvas 文字渲染相同。
    $used = Get-OtherTextParams $exceptDir
    $total = $ContrastGrid.Count * $GammaGrid.Count
    $start = (Get-SeedHash $seed 'textParams') % $total
    for ($i = 0; $i -lt $total; $i++) {
        $k = ($start + $i) % $total
        $c = $ContrastGrid[[int]($k % $ContrastGrid.Count)]
        $g = $GammaGrid[[int][math]::Floor($k / $ContrastGrid.Count)]
        if (-not $used.ContainsKey("$(Format-Number $c)/$(Format-Number $g)")) {
            return [pscustomobject]@{ Contrast = $c; Gamma = $g }
        }
    }
    return Get-DerivedTextParams $seed
}

function Reset-IdentityFields($cfg, [string]$dir) {
    # 换种子即换身份：已保存的 CPU / 文字渲染参数一起重新生成，没保存的会随新种子派生。
    # macos 环境的 CPU 由内核按 Apple 机型表给出，不再保存 Windows 取值。
    if ($cfg.PSObject.Properties['hardwareConcurrency']) {
        if ($cfg.platform -eq 'macos') { $cfg.PSObject.Properties.Remove('hardwareConcurrency') }
        else { $cfg.hardwareConcurrency = New-Concurrency ([long]$cfg.seed) }
    }
    if ($cfg.PSObject.Properties['textContrast'] -or $cfg.PSObject.Properties['textGamma']) {
        $text = New-TextParams ([long]$cfg.seed) $dir
        $cfg | Add-Member -NotePropertyName textContrast -NotePropertyValue $text.Contrast -Force
        $cfg | Add-Member -NotePropertyName textGamma -NotePropertyValue $text.Gamma -Force
    }
}

function Get-VoiceLanguages {
    # 只读注册表：Chromium 能打开 OneCore 语音类别就只用它（即使为空），打不开才退回 SAPI。
    $root = 'HKLM:\SOFTWARE\Microsoft\Speech_OneCore\Voices'
    if (-not (Test-Path -LiteralPath $root)) { $root = 'HKLM:\SOFTWARE\Microsoft\Speech\Voices' }
    $langs = @()
    foreach ($token in @(Get-ChildItem -LiteralPath (Join-Path $root 'Tokens') -ErrorAction SilentlyContinue)) {
        try {
            $value = (Get-ItemProperty -LiteralPath (Join-Path $token.PSPath 'Attributes') -Name Language -ErrorAction Stop).Language
            $lcid = [Convert]::ToInt32((([string]$value) -split ';')[0], 16)
            $langs += [Globalization.CultureInfo]::GetCultureInfo($lcid).TwoLetterISOLanguageName
        } catch {}
    }
    return @($langs | Select-Object -Unique)
}

$TimezonePresets = @{
    '1' = 'America/New_York'
    '2' = 'America/Los_Angeles'
    '3' = 'Asia/Tokyo'
    '4' = 'Europe/London'
    '5' = 'Asia/Singapore'
}

# ---------- 读取 / 创建环境配置并启动（命令行与图形界面共用） ----------
function Start-FingerprintProfile {
    # 返回 { IsNew, Seed, Identity }。提醒用 Write-Warning 输出，图形界面用 -WarningVariable 收集；
    # 任何检查不通过都抛出带类别的异常，此时不启动、不写首选项、不改配置。
    [CmdletBinding()]
    param(
        [string]$Name,
        [string]$Timezone,
        [string]$Lang,
        [string]$Platform,
        [string]$Brand,
        [long]$Seed = 0,
        [string[]]$Url,
        $Net
    )
    if (-not (Test-ProfileName $Name)) { throw (New-FpError 'INVALID_CONFIG' "环境名称不合法：$Name") }
    $dir   = Join-Path $ProfilesDir $Name
    try { $cfg = Read-Config $dir }
    catch { throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 无法读取：$($_.Exception.Message)") }
    # 文件在但不是 JSON 对象（空文件、null、0、[] 等）：不能当成新环境，否则会用新身份覆盖原配置、带着原来的 Cookie 启动
    $isNew = -not (Test-Path -LiteralPath (Join-Path $dir 'fingerprint.json') -PathType Leaf)
    if (-not $isNew -and $cfg -isnot [System.Management.Automation.PSCustomObject]) {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 不是 JSON 对象（可能是空文件）。请手动修复；没有修复前不会启动，也不会覆盖它。")
    }
    if ($isNew) {
        $newSeed = $(if ($Seed) { $Seed } else { Get-Random -Minimum 1 -Maximum 2147483647 })
        $newText = New-TextParams ([long]$newSeed) $dir
        $cfg = [pscustomobject]@{
            seed     = $newSeed
            platform = 'windows'
            brand    = 'Chrome'
            timezone = 'America/New_York'
            lang     = 'en-US'
            hardwareConcurrency = New-Concurrency ([long]$newSeed)
            textContrast = $newText.Contrast
            textGamma    = $newText.Gamma
            created  = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        }
        # macOS 伪装由内核按 Apple 机型表给 CPU 数，不写 Windows 取值。
        if ($Platform -eq 'macos') { $cfg.PSObject.Properties.Remove('hardwareConcurrency') }
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
    elseif ($Seed -and "$Seed" -ne "$($cfg.seed)") {
        $cfg.seed = $Seed
        Reset-IdentityFields $cfg $dir
    }

    # 旧 proxy 字段不应用、不自动迁移；已有配置文件保持原样。
    # 传进来的值会覆盖并保存；隐私相关字段在保存前验证。
    $overrides = @{ timezone = $Timezone; lang = $Lang; platform = $Platform; brand = $Brand }
    foreach ($k in $overrides.Keys) {
        $v = $overrides[$k]
        if ($v) { $cfg.$k = $(if ($v -eq 'none') { '' } else { $v }) }
    }
    # 这些值都会拼进启动参数：只接受字符串（数组、数字、对象一律拒绝），并且整串匹配。
    if (-not ($cfg.timezone -is [string] -and $cfg.timezone -cmatch '^[A-Za-z0-9_+/-]+\z') -or
        -not ($cfg.lang -is [string] -and $cfg.lang -cmatch '^[A-Za-z0-9-]+\z')) {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的时区或语言无效（timezone=$($cfg.timezone)，lang=$($cfg.lang)）：必须是固定的值，例如 America/New_York、en-US，不能使用 none 或跟随本机。")
    }
    if (-not (Test-Seed $cfg.seed)) {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 seed 不是正整数：$($cfg.seed)。请改成数字，或用 [E] 输入 R 重新生成。")
    }
    # platform / brand 会原样拼进内核开关，而 Start-Process 按空格拼接参数、不加引号：
    # 带空格的值（如 brand 写成 "Chrome --remote-debugging-port=9222"）会变成额外开关，所以只放行已知平台和简单品牌名。
    if ($cfg.platform -is [string]) { $cfg.platform = $cfg.platform.ToLowerInvariant() }
    if (($null -ne $cfg.platform -and $cfg.platform -isnot [string]) -or
        "$($cfg.platform)" -cnotmatch '^(windows|macos|linux)?\z') {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 platform 无效：$($cfg.platform)。只能是 windows、macos 或 linux。")
    }
    if (($null -ne $cfg.brand -and $cfg.brand -isnot [string]) -or "$($cfg.brand)" -cnotmatch '^[A-Za-z0-9._-]{0,32}\z') {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 brand 无效：$($cfg.brand)。只能由字母、数字和 . _ - 组成（例如 Chrome）。")
    }
    # -Url 放在 -- 之后，Chromium 不会再把它当开关；仍拒绝空白、引号和开关前缀，避免一个值变成几个参数。
    foreach ($u in $Url) {
        if ("$u" -notmatch '^[^-/\s"\p{Cc}][^\s"\p{Cc}]*\z') { throw (New-FpError 'INVALID_URL' "网址无效（不能为空、含空白、引号或控制字符，或以 - / 开头）：$u") }
    }

    # ---------- 组装启动参数 ----------
    $data = Join-Path $dir 'data'
    $running = Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object {
        $_.CommandLine -match [regex]::Escape($data)
    }
    if ($running) { throw (New-FpError 'RUNNING' "请先关闭环境「$Name」的浏览器窗口，再重新启动以应用隐私设置。") }
    $a = @(
        "--fingerprint=$([long]$cfg.seed)"
        "--user-data-dir=`"$data`""
        '--no-first-run'
        '--no-default-browser-check'
        '--profile-directory=Default'
        '--disable-quic'
    )
    # 自然模式：关闭可被检测的噪声——Canvas 读回、音频（原样穿过音频图的已知信号会被改）、
    # ClientRects（坐标偏离 1/64 像素网格，Range 与元素量出的矩形不一致）；每环境差异改由文字渲染参数产生。
    # 配置里写 "canvas": "noise" 可改回旧修复内核的全套噪声。
    if ($NaturalMode -and $cfg.canvas -ne 'noise') { $DisableSpoofing = 'canvas,audio,clientrects' }
    if ($DisableSpoofing) { $a += "--disable-spoofing=$DisableSpoofing" }
    $identity = @()
    $hardware = $null
    # macos 环境一律交给内核的 Apple 机型表，不传 Windows 取值（包括以前保存的）。
    if ($cfg.platform -eq 'macos') { $hardware = $null }
    elseif (Test-NumberInRange $cfg.hardwareConcurrency 1 1024) { $hardware = [int]$cfg.hardwareConcurrency }
    elseif ($NaturalMode) { $hardware = Get-DerivedConcurrency ([long]$cfg.seed) }
    if ($hardware) {
        $a += "--fingerprint-hardware-concurrency=$hardware"
        $identity += "CPU $hardware"
    }
    # noise 环境不传文字参数：像素噪声与旧修复内核相同（用系统 UI 字体或被隐藏的中文字体画的文字仍会变）。
    $text = Get-EffectiveTextParams $cfg
    if ($text) {
        $a += "--text-contrast=$(Format-Number $text.Contrast)"
        $a += "--text-gamma=$(Format-Number $text.Gamma)"
        $identity += "文字 contrast $(Format-Number $text.Contrast) / gamma $(Format-Number $text.Gamma)"
        $twin = (Get-OtherTextParams $dir)["$(Format-Number $text.Contrast)/$(Format-Number $text.Gamma)"]
        if ($twin) {
            Write-Warning "环境「$Name」与「$twin」的文字渲染参数相同，两者含文字的 Canvas 输出会一样。可给其中一个换种子（命令行菜单 [E] 里输入 R），或改用不同的 textContrast / textGamma。"
        }
    }
    $memory = $null
    if (Test-NumberInRange $cfg.deviceMemory 0.25 32) { $memory = [double]$cfg.deviceMemory }
    elseif ($NaturalMode) { $memory = Get-RealDeviceMemory }
    if ($memory) {
        # 与请求头 Device-Memory 保持一致：内核只伪装 JS 值，请求头始终是本机真实档位。
        $a += "--fingerprint-memory=$(Format-Number $memory)"
        $identity += "内存 $(Format-Number $memory)GB"
    }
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
    if ($Url) { $a += '--'; $a += $Url }

    if (-not $CanvasRepaired) {
        Write-Warning '尚未安装 Canvas 修复内核：保留原版内核并禁用 Canvas 伪装。请按 README 的修复步骤安装。'
    }
    foreach ($warn in (Get-ConsistencyWarnings $cfg $Net)) {
        Write-Warning $warn
    }
    if ($NaturalMode) {
        $primaryLang = $cfg.lang.Split('-')[0].ToLowerInvariant()
        if ((Get-VoiceLanguages) -notcontains $primaryLang) {
            Write-Host ("  提示：Windows 里没有 {0} 语音，网页看到的语音列表为空（不再暴露其他语言的语音）。如需更像真实系统，可在 设置 > 时间和语言 > 语音 中添加 {0} 语音。" -f $cfg.lang) -ForegroundColor DarkGray
        }
    }
    # 兜底：除两个手工加了引号的路径参数外，任何参数都不得含空白、引号或控制字符
    # （Start-Process 按空格拆开参数，NUL 会截断整条命令行）。全部通过后才写首选项、保存配置。
    foreach ($arg in $a) {
        if ($arg -cmatch '^--(user-data-dir|load-extension)="[^"\p{Cc}]+"\z') { continue }
        if ($arg -match '[\s"\p{Cc}]') { throw (New-FpError 'INVALID_CONFIG' "启动参数含空白、引号或控制字符，已拒绝启动：$arg") }
    }
    Protect-Profile $data
    if ($isNew -or $Seed -or $Timezone -or $Lang -or $Platform -or $Brand) {
        Save-Config $dir $cfg
    }
    Start-Process -FilePath $Chrome -ArgumentList $a -WorkingDirectory (Split-Path $Chrome)
    return [pscustomobject]@{ IsNew = $isNew; Seed = $cfg.seed; Identity = $identity }
}

if ($Ui) {
    # 图形界面：在这个脚本的作用域里运行本机服务，直接用上面的函数和规则
    . (Join-Path $Root 'fp-ui.ps1')
    return
}

$NetSummary = Get-NetworkProxySummary

# ---------- 交互菜单（没有传 -Name 时） ----------
if ($Interactive) {
    $list = @(Get-ChildItem -LiteralPath $ProfilesDir -Directory |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.FullName 'fingerprint.json') } |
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
    if ($choice -match '^[oO]$') { Invoke-Item -LiteralPath $ProfilesDir; return }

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
        $seedBefore = $editCfg.seed
        if ($newSeed -match '^[rR]$') {
            $editCfg.seed = Get-Random -Minimum 1 -Maximum 2147483647
            $changed = $true
        } elseif ($newSeed -match '^\d+$' -and [long]$newSeed -gt 0) {
            $editCfg.seed = [long]$newSeed
            $changed = $true
        }
        if ("$($editCfg.seed)" -ne "$seedBefore") { Reset-IdentityFields $editCfg $editDir }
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
$launched = Start-FingerprintProfile -Name $Name -Timezone $Timezone -Lang $Lang -Platform $Platform -Brand $Brand -Seed $Seed -Url $Url -Net $NetSummary
$state = if ($launched.IsNew) { '新建并启动' } else { '启动' }
$tail = if ($launched.Identity) { '，' + ($launched.Identity -join '，') } else { '' }
Write-Host "$state 环境「$Name」：种子 $($launched.Seed)$tail，网络跟随系统代理 / TUN"
