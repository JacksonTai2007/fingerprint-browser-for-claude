<#
指纹浏览器 for Claude
选择已有环境直接启动；N 新建。所有环境用同一套隐私设置。
网络默认跟随 Windows 系统代理 / TUN；环境可用 remoteProxy 指定自己的代理（可带账号密码），或用 localProxy 指定本机代理端口
（都是失效即断网）。不改系统代理、DNS、路由或时区。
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

fingerprint.json 还可以设（缺失时启动参数与以前逐字节相同）：gpu（real 真实显卡 / seed 按种子档案）、
fullVersion（engine 完整版本号与内核一致 / seed 按种子）、remoteProxy 加 remoteProxyUser 和 remoteProxyPassword（HTTP / HTTPS / SOCKS5
代理和它的账号密码；密码只存加密后的值，在界面里填写）、localProxy、requireProxy（没有也管 HTTPS 的系统代理（设了 PAC 时不算）、
也没有接管外网路由的 TUN 就不打开，见 Get-FpDirectRisk）、
engine（固定使用的内核，不存在时不回退）。时区和语言必须是内核认识的值（data\timezones.txt、内核 locales\），
否则拒绝启动：内核遇到不认识的值会悄悄回落到本机时区 / 区域。每次启动后写 profiles\<名称>\state.json。
#>
[CmdletBinding()]
param(
    [string]$Name,
    [string]$Timezone,
    [string]$Lang,
    [ValidateSet('windows', 'macos', 'linux')]
    [string]$Platform,
    # 只接受内核认识的品牌（区分大小写）；none 表示不指定
    [ValidateScript({ if ($_ -cin 'none', 'Chrome', 'Edge') { $true } else { throw "只能是 none、Chrome 或 Edge（区分大小写）：$_" } })]
    [string]$Brand,
    [long]$Seed = 0,
    [string[]]$Url,
    # 图形界面（fp-ui.ps1）；-NoBrowser 只启动本机服务并打印界面地址，供调试和测试
    [switch]$Ui,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
# 版本号只写在这里：界面的「关于」、启动程序和安装器都从这一行取（packaging\build.ps1）
$FpVersion = '1.0.0'
$Interactive = -not $Name -and -not $Ui
trap {
    Write-Host "出错：$_" -ForegroundColor Red
    # 图形界面从隐藏的控制台启动：启动失败时弹窗说明，否则什么也看不到
    if ($Ui -and -not $NoBrowser) {
        # 退出码 3：已经弹窗说明过，启动程序 FingerprintBrowser.exe 不再弹第二次
        try { Add-Type -AssemblyName System.Windows.Forms; [void][System.Windows.Forms.MessageBox]::Show("$_", '指纹浏览器'); exit 3 } catch {}
    }
    if ($Interactive) { Read-Host '按回车关闭' | Out-Null }
    exit 1
}

$Root        = $PSScriptRoot
$ProfilesDir = Join-Path $Root 'profiles'
$DataDir     = Join-Path $Root 'data'
$CanvasChrome = Join-Path $Root 'chromium-canvas-fixed-150\chrome.exe'
$FullFixedChrome = Join-Path $Root 'chromium-canvas-font-fixed-150\chrome.exe'
$PrivacyChrome = Join-Path $Root 'chromium-privacy-150\chrome.exe'
$RelayExe    = Join-Path $Root 'FingerprintProxy.exe'

function New-FpError([string]$Code, [string]$Message) {
    # 带类别的异常：命令行照常打印 $Message；图形界面的本机服务按类别回报
    # （INVALID_CONFIG、INVALID_URL、RUNNING、NOT_FOUND、PROXY_DOWN、NO_PROXY、ENGINE_MISSING、ENGINE_MISMATCH）。
    $e = New-Object System.Exception $Message
    $e.Data['FpCode'] = $Code
    return $e
}

# ---------- 内核 ----------
# 只有安装了独立修复内核才启用 Canvas；原版 150 仍保持禁用。
# 隐私内核额外隐藏系统 UI 字体名、非 --lang 语言的语音、语言包 CJK 字体，不再随机隐藏 Windows 自带字体，
# 并启用“自然模式”：Canvas / 音频 / ClientRects 不加噪，改用每个环境固定的文字渲染 contrast/gamma 产生真实的渲染差异。
# 没有固定内核（engine 字段）的环境按下面的顺序自动选择（与以前相同）：第一个就是最新内核，安装程序自带它；
# 从源码安装时 install.ps1 用原版内核在本机构建（fp-engine.ps1）。
# Recipe：构建清单 fp-engine.json 里应有的配方（tools\repair_canvas.py），原版内核没有清单。
$FpEngineTable = @(
    [pscustomobject]@{ Id = 'chromium-privacy-150'; NaturalMode = $true; CanvasRepaired = $true; BaseSpoofing = ''; Recipe = 'privacy'
                       Label = '150 隐私内核（自然模式 + 字体 / 系统字体 / 语音隐藏）' }
    [pscustomobject]@{ Id = 'chromium-canvas-font-fixed-150'; NaturalMode = $false; CanvasRepaired = $true; BaseSpoofing = ''; Recipe = 'canvas-font'
                       Label = '150 修复内核（Canvas + CJK 字体隐藏）' }
    [pscustomobject]@{ Id = 'chromium-canvas-fixed-150'; NaturalMode = $false; CanvasRepaired = $true; BaseSpoofing = ''; Recipe = 'canvas'
                       Label = '150 修复内核（Canvas）' }
    [pscustomobject]@{ Id = 'chromium'; NaturalMode = $false; CanvasRepaired = $false; BaseSpoofing = 'canvas'; Recipe = $null
                       Label = '原版内核（Canvas 已禁用）' }
)
$FpEngineIds = [string[]]@($FpEngineTable | ForEach-Object { $_.Id })

function Get-FpEngineInfo([string]$Id) {
    foreach ($e in $FpEngineTable) { if ($e.Id -ceq $Id) { return $e } }
    return $null
}

function Test-FpEngineId($Value) {
    # engine 字段：缺失、null 或 '' 表示自动，否则必须是四个内核 id 之一（区分大小写）
    return ($null -eq $Value -or ($Value -is [string] -and ($Value -eq '' -or $FpEngineIds -ccontains $Value)))
}

function Resolve-FpEngine($cfg) {
    # 环境实际用的内核 { Id, Dir, Chrome, Label, NaturalMode, CanvasRepaired, BaseSpoofing }：engine 字段固定的内核，
    # 没有固定就按上面的顺序自动选。固定的内核没有 chrome.exe 时抛 ENGINE_MISSING，不会改用别的内核。
    $pinned = $null
    if ($null -ne $cfg) { $pinned = $cfg.engine }
    if (-not (Test-FpEngineId $pinned)) {
        throw (New-FpError 'INVALID_CONFIG' "engine 无效：$pinned。只能留空（自动）或是 $($FpEngineIds -join '、') 之一。")
    }
    foreach ($info in $FpEngineTable) {
        $dir = Join-Path $Root $info.Id
        $engine = [pscustomobject]@{
            Id = $info.Id; Dir = $dir; Chrome = (Join-Path $dir 'chrome.exe'); Label = $info.Label
            NaturalMode = $info.NaturalMode; CanvasRepaired = $info.CanvasRepaired; BaseSpoofing = $info.BaseSpoofing
        }
        if ($pinned) {
            if ($info.Id -cne $pinned) { continue }
            if (-not (Test-Path -LiteralPath $engine.Chrome)) {
                throw (New-FpError 'ENGINE_MISSING' "固定使用的内核 $pinned 不存在（找不到 $($engine.Chrome)）。不会改用其他内核：请安装这个内核，或把内核改回自动。")
            }
            return $engine
        }
        if ($info.Id -ceq 'chromium' -or (Test-Path -LiteralPath $engine.Chrome)) { return $engine }
    }
}

function Get-FpEngineVersion([string]$EngineDir) {
    # 内核版本：目录里唯一的 <版本>.manifest 文件名，否则 chrome.exe 的 ProductVersion；都取不到返回 $null。
    if (-not $EngineDir) { return $null }
    try {
        $found = @(Get-ChildItem -LiteralPath $EngineDir -File -ErrorAction Stop | Where-Object { $_.Name -match '^[0-9]+(\.[0-9]+){3}\.manifest\z' })
        if ($found.Count -eq 1) { return $found[0].Name.Substring(0, $found[0].Name.Length - '.manifest'.Length) }
        $version = [string](Get-Item -LiteralPath (Join-Path $EngineDir 'chrome.exe') -ErrorAction Stop).VersionInfo.ProductVersion
        if ($version -cmatch '^[0-9]+(\.[0-9]+){3}\z') { return $version }
    } catch {}
    return $null
}

function Get-FpEngineCheck($Engine) {
    # 内核目录里的构建清单 fp-engine.json（tools\repair_canvas.py 写）：'ok' = 清单相符（id 与目录名、配方 recipe 与目录、
    # chrome.dll 大小都对得上）；'unverified' = 没有清单（旧构建，照常启动）；'mismatch' = 有清单但对不上或读不了（拒绝启动）。
    # 只核对这三项，不核对文件内容：同一版本各配方的 chrome.dll 大小相同。参数是 Resolve-FpEngine 的结果，也可以直接给内核 id。
    if ($Engine -is [string]) {
        if (-not (Get-FpEngineInfo $Engine)) { throw (New-FpError 'INVALID_CONFIG' "没有内核 $Engine") }
        $Engine = [pscustomobject]@{ Id = $Engine; Dir = (Join-Path $Root $Engine) }
    }
    $file = Join-Path $Engine.Dir 'fp-engine.json'
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { return 'unverified' }
    try {
        $recipe = (Get-FpEngineInfo $Engine.Id).Recipe
        $manifest = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
        $size = (Get-Item -LiteralPath (Join-Path $Engine.Dir 'chrome.dll') -ErrorAction Stop).Length
        if ($manifest -is [System.Management.Automation.PSCustomObject] -and $manifest.id -is [string] -and $manifest.id -eq $Engine.Id -and
            $recipe -and $manifest.recipe -is [string] -and $manifest.recipe -ceq $recipe -and
            ($manifest.chromeDllSize -is [int] -or $manifest.chromeDllSize -is [long]) -and [long]$manifest.chromeDllSize -eq $size) { return 'ok' }
    } catch {}
    return 'mismatch'
}

# 自动选出的内核：命令行菜单显示它，图形界面窗口也用它
$AutoEngine      = Resolve-FpEngine $null
$Chrome          = $AutoEngine.Chrome
$DisableSpoofing = $AutoEngine.BaseSpoofing
$CanvasRepaired  = $AutoEngine.CanvasRepaired
$NaturalMode     = $AutoEngine.NaturalMode
$EngineLabel     = $AutoEngine.Label

if (-not (Test-Path -LiteralPath $Chrome)) { throw "没有找到可用的内核（$Root 下没有 $($FpEngineIds -join '、') 中的任何一个）。请重新运行安装程序。" }
# 时区名单（随安装程序一起安装）：缺了就无法校验时区。显卡档案 data\gpu_profiles_150.json 只用来给自检页算 WebGL 预期值，
# 缺了或读不了时照常启动，只提醒（见 Get-FpGpuProfile）。
foreach ($file in @('timezones.txt')) {
    if (-not (Test-Path -LiteralPath (Join-Path $DataDir $file) -PathType Leaf)) {
        throw "缺少数据文件 data\$file，请重新运行安装程序；未启动浏览器。"
    }
}
New-Item -ItemType Directory -Path $ProfilesDir -Force | Out-Null

function Read-Config([string]$dir) {
    # -LiteralPath：环境名可以含 [ ]，按通配符解析会读到别的环境。读文件出错照常抛出（消息里只有路径）；
    # JSON 语法错误抛 INVALID_CONFIG：解析器的报错会附上整段原文（可能含旧 proxy 的账号密码），这里只保留位置。
    $f = Join-Path $dir 'fingerprint.json'
    if (-not (Test-Path -LiteralPath $f)) { return $null }
    $text = Get-Content -LiteralPath $f -Raw -Encoding UTF8
    try { return ($text | ConvertFrom-Json) }
    catch {
        # 结构错误的消息是“说明 (位置): 原文”：只有末尾正好是原文时才取位置，取不到就不写
        $message = [string]$_.Exception.Message
        $suffix = '): ' + $text
        $at = ''
        if ($null -ne $text -and $message.EndsWith($suffix, [StringComparison]::Ordinal) -and
            $message.Substring(0, $message.Length - $suffix.Length) -match '\((\d+)\z') { $at = "（第 $($Matches[1]) 个字符附近）" }
        throw (New-FpError 'INVALID_CONFIG' "fingerprint.json 不是有效的 JSON$at，请手动修复")
    }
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

# 判断 TUN 是否接管外网路由时查的公网地址：分布在不同网段；不用 1.1.1.1 这类常被单独分流进隧道的 DNS 地址，也不用中国大陆地址
$FpRouteProbeAddresses = @('104.16.0.1', '151.101.0.1', '52.84.0.1', '172.217.0.1')

function Test-FpProxyHttps([string]$Server) {
    # 系统代理（ProxyServer）是否也管 HTTPS：不含 '=' 是一个代理管所有协议；按协议写时要有键为 https 或 socks 的条目
    # （键去空白、不分大小写）。Chromium 对没有条目的协议直连，socks= 是回落。
    if ($Server -notmatch '=') { return $true }
    foreach ($entry in $Server.Split(';')) {
        $eq = $entry.IndexOf('=')
        if ($eq -gt 0 -and $entry.Substring(0, $eq).Trim() -in 'https', 'socks') { return $true }
    }
    return $false
}

function Test-FpProxyBypassAll([string]$Override) {
    # 系统代理的例外列表（ProxyOverride）按 ';' 拆开、去空白后有一项正好是 *：所有网站都不走代理
    foreach ($item in $Override.Split(';')) { if ($item.Trim() -ceq '*') { return $true } }
    return $false
}

function Get-FpAutoDetect($Settings) {
    # Windows「自动检测设置」（WPAD）：Connections\DefaultConnectionSettings 第 8 字节的 0x08 位；读不了为 $null。只用于显示。
    if ($Settings -is [byte[]] -and $Settings.Length -gt 8) { return [bool]($Settings[8] -band 0x08) }
    return $null
}

function Get-FpTunRoute($Tuns) {
    # TUN 网卡是否接管了访问外网的路由（只读：Find-NetRoute 只查路由表，不发包）：$FpRouteProbeAddresses 查到的出口网卡
    # 全都在 TUN 列表里才算。Tailscale、ZeroTier 这类组网 VPN 常驻却只接管组网流量；分流 VPN 常把个别地址单独路由进隧道。
    # 返回 { Routed; Error }：Find-NetRoute 不可用或出错时 Routed 为假，Error 写原因。测试可以先定义同名函数替换 Find-NetRoute。
    $list = @($Tuns | Where-Object { $_ })
    if ($list.Count -eq 0) { return [pscustomobject]@{ Routed = $false; Error = '' } }
    try {
        foreach ($ip in $FpRouteProbeAddresses) {
            $hop = @(Find-NetRoute -RemoteIPAddress $ip -ErrorAction Stop | Where-Object { $_.InterfaceAlias }) | Select-Object -First 1
            if (-not $hop -or $list -notcontains $hop.InterfaceAlias) { return [pscustomobject]@{ Routed = $false; Error = '' } }
        }
    } catch [System.Management.Automation.CommandNotFoundException] {
        return [pscustomobject]@{ Routed = $false; Error = 'Find-NetRoute 不可用' }
    } catch {
        $why = @("$($_.Exception.Message)" -split '\r?\n' | Where-Object { $_.Trim() }) | Select-Object -First 1
        if (-not $why) { $why = $_.Exception.GetType().Name }
        return [pscustomobject]@{ Routed = $false; Error = "查询路由表出错：$($why.Trim())" }
    }
    return [pscustomobject]@{ Routed = $true; Error = '' }
}

function Get-FpNetworkSummary {
    # 本机网络（只读）：系统代理（是否也管 HTTPS、例外列表是不是 *）、PAC、自动检测设置、常见 TUN 网卡和它是否接管外网路由、
    # IPv6 是否绕过 TUN、系统代理里的 socks=。只读注册表镜像值 ProxyEnable / ProxyServer / AutoConfigURL / ProxyOverride。
    $hasSysProxy = $false
    $proxyServer = ''
    $proxyOverride = ''
    $hasPac = $false
    $pacUrl = ''
    $autoDetect = $null
    $tuns = @()
    try {
        $regKey = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software\Microsoft\Windows\CurrentVersion\Internet Settings')
        if ($regKey) {
            try {
                $pe = $regKey.GetValue('ProxyEnable', 0)
                $ps = [string]$regKey.GetValue('ProxyServer', '')
                $pac = [string]$regKey.GetValue('AutoConfigURL', '')
                $proxyOverride = [string]$regKey.GetValue('ProxyOverride', '')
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
        $connKey = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software\Microsoft\Windows\CurrentVersion\Internet Settings\Connections')
        if ($connKey) {
            try { $autoDetect = Get-FpAutoDetect $connKey.GetValue('DefaultConnectionSettings', $null) } finally { $connKey.Close() }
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
    # 只读：访问外网的 IPv4 流量是不是经过 TUN（见 Get-FpTunRoute）。查不到时当作没有接管，并记下原因。
    $route = Get-FpTunRoute $tuns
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
        SystemProxy    = $hasSysProxy
        ProxyServer    = $proxyServer
        ProxyHttps     = ($hasSysProxy -and (Test-FpProxyHttps $proxyServer))
        ProxyBypassAll = ($hasSysProxy -and (Test-FpProxyBypassAll $proxyOverride))
        Pac            = $hasPac
        PacUrl         = $pacUrl
        AutoDetect     = $autoDetect
        TunAdapters    = $tuns
        TunRoute       = [bool]$route.Routed
        TunRouteError  = [string]$route.Error
        HasProxyOrTun  = ($hasSysProxy -or $hasPac -or $tuns.Count -gt 0)
        Ipv6Bypass     = ($ipv6Nics.Count -gt 0)
        Ipv6Nics       = $ipv6Nics
        Socks          = $socks
        SocksHttps     = $socksHttps
    }
}

# 测试包装可以先定义 Get-NetworkProxySummary 注入合成的网络状态；没有定义时读本机实际状态。
if (-not (Get-Command Get-NetworkProxySummary -ErrorAction SilentlyContinue)) {
    function Get-NetworkProxySummary { return Get-FpNetworkSummary }
}

# Get-FpDirectRisk 的原因（与 ui\js\util.js 的 FP.directRisk 逐字相同；{0}、{1} 是占位）
$FpRiskText = @{
    R1  = '设置了 PAC 自动代理（{0}）：Chromium 优先按 PAC 脚本决定，脚本可能对网站返回 DIRECT，手动代理只在取不到脚本时才用'
    R2  = '只有 PAC 自动代理（{0}）：脚本可能对网站返回 DIRECT，代理软件没开、取不到脚本时 Chromium 也会直连'
    R3  = '系统代理（{0}）只有按协议的条目，没有 https= 或 socks=：HTTPS 网站会直连'
    R4  = '系统代理的例外列表里有 *：所有网站都不走代理'
    R5  = 'TUN 网卡 {0} 没有接管访问外网的路由（例如 Tailscale、ZeroTier 只接管组网流量）'
    R5b = '无法确认 TUN 网卡 {0} 是否接管访问外网的路由（{1}）'
    R6  = 'IPv6 默认路由走网卡 {0}，没有经过 TUN：支持 IPv6 的网站会看到真实 IPv6。请在代理软件开启 IPv6 接管，或在该网卡关闭 IPv6'
    R7  = '没有检测到系统代理、PAC 或 TUN'
    R8  = '网络摘要不完整，无法确认有没有代理'
}

function Get-FpDirectRisk($Net) {
    # 按网络摘要判断流量会不会直连：返回原因（字符串数组），空数组表示有保护。系统代理要也管 HTTPS、没有 PAC
    # （Chromium 优先按 PAC 脚本决定）、例外列表不是 *；TUN 要接管访问外网的路由、IPv6 也不绕过它。两者有一个成立就算有保护。
    # 摘要缺 ProxyHttps / ProxyBypassAll / TunRoute（旧格式）时只返回“不完整”。
    if ($null -eq $Net -or -not ($Net.PSObject.Properties['ProxyHttps'] -and $Net.PSObject.Properties['ProxyBypassAll'] -and
                                 $Net.PSObject.Properties['TunRoute'])) {
        return [string[]]@($FpRiskText.R8)
    }
    $pac = "$($Net.PacUrl)".Trim()
    $tuns = @($Net.TunAdapters | Where-Object { $_ })
    $routeError = "$($Net.TunRouteError)"
    $proxyOk = $Net.SystemProxy -eq $true -and $Net.ProxyHttps -eq $true -and -not $pac -and $Net.ProxyBypassAll -ne $true
    $tunOk = $tuns.Count -gt 0 -and $Net.TunRoute -eq $true -and $Net.Ipv6Bypass -ne $true -and -not $routeError
    if ($proxyOk -or $tunOk) { return [string[]]@() }
    $reasons = New-Object 'System.Collections.Generic.List[string]'
    if ($Net.SystemProxy -eq $true) {
        if ($pac) { $reasons.Add(($FpRiskText.R1 -f $pac)) }
        elseif ($Net.ProxyHttps -ne $true) { $reasons.Add(($FpRiskText.R3 -f $Net.ProxyServer)) }
        elseif ($Net.ProxyBypassAll -eq $true) { $reasons.Add($FpRiskText.R4) }
    }
    if ($tuns.Count -gt 0) {
        $names = $tuns -join ', '
        if ($routeError) { $reasons.Add(($FpRiskText.R5b -f $names, $routeError)) }
        elseif ($Net.TunRoute -ne $true) { $reasons.Add(($FpRiskText.R5 -f $names)) }
        elseif ($Net.Ipv6Bypass -eq $true) { $reasons.Add(($FpRiskText.R6 -f (@($Net.Ipv6Nics) -join ', '))) }
    }
    if ($Net.SystemProxy -ne $true -and $pac) { $reasons.Add(($FpRiskText.R2 -f $pac)) }
    if ($reasons.Count -eq 0) { $reasons.Add($FpRiskText.R7) }
    return [string[]]$reasons.ToArray()
}

function Get-ConsistencyWarnings($cfg, $net) {
    $warnings = @()
    if ($cfg.platform -and $cfg.platform -ne 'windows') {
        $warnings += "当前在 Windows 上伪装 platform=$($cfg.platform)，底层 GPU/字体回退可能存在跨系统差异，建议优先使用 windows。"
    }
    if ($net) {
        # 可能直连的原因（Get-FpDirectRisk）；IPv6 绕过 TUN 下面单独提醒，这里不重复
        $ipv6Reason = $FpRiskText.R6 -f (@($net.Ipv6Nics) -join ', ')
        $direct = @(Get-FpDirectRisk $net | Where-Object { $_ -cne $ipv6Reason })
        if ($direct.Count -gt 0) { $warnings += '当前流量可能直连：' + ($direct -join '；') + '。' }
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

function Get-FpRequireProxyBlock($Net) {
    # requireProxy（没有本机代理时）按网络摘要能不能打开：返回拒绝原因，能打开时返回 ''。规则见 Get-FpDirectRisk。
    $risk = @(Get-FpDirectRisk $Net)
    if ($risk.Count -eq 0) { return '' }
    return '按设置不打开：' + ($risk -join '；')
}

# ---------- 内核名单：时区、语言包、显卡档案 ----------
function Get-FpTimezones {
    # 内核 --timezone 认可的时区名（data\timezones.txt，由 tools\zones_150.py 在无头内核里逐个核对后生成），区分大小写
    if ($null -eq $script:FpTimezoneSet) {
        $names = [string[]]@([IO.File]::ReadAllLines((Join-Path $DataDir 'timezones.txt'), [Text.Encoding]::UTF8) |
            ForEach-Object { $_.Trim() } | Where-Object { $_ })
        $set = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::Ordinal)
        $fold = New-Object 'System.Collections.Generic.Dictionary[string,string]' ([StringComparer]::OrdinalIgnoreCase)
        foreach ($n in $names) { [void]$set.Add($n); $fold[$n] = $n }
        $script:FpTimezoneNames = $names
        $script:FpTimezoneFold = $fold
        $script:FpTimezoneSet = $set
    }
    return $script:FpTimezoneNames
}

function Test-FpTimezone($Value) {
    # 返回 '' 或错误提示。先过原来的字符集（防注入），再区分大小写精确命中内核名单：
    # 内核遇到不认识的名字不报错，而是悄悄回落到本机时区。
    $null = Get-FpTimezones
    $hint = $null
    if ($Value -is [string] -and $Value -cmatch '^[A-Za-z0-9_+/-]+\z') {
        if ($script:FpTimezoneSet.Contains($Value)) { return '' }
        [void]$script:FpTimezoneFold.TryGetValue($Value, [ref]$hint)
    }
    $message = "时区「$Value」内核不认识，会悄悄回落到本机时区"
    if ($hint) { $message += "（正确写法：$hint）" }
    return $message
}

function Get-FpLocales([string]$EngineDir) {
    # 内核 locales\ 下的语言包名（不含 .pak，按字母排序）；目录不存在时为空
    $names = New-Object 'System.Collections.Generic.List[string]'
    $dir = if ($EngineDir) { Join-Path $EngineDir 'locales' } else { $null }
    if ($dir -and (Test-Path -LiteralPath $dir -PathType Container)) {
        foreach ($f in @(Get-ChildItem -LiteralPath $dir -File -ErrorAction SilentlyContinue)) {
            if ($f.Name -match '^(.+)\.pak\z') { $names.Add($Matches[1]) }
        }
    }
    $names.Sort([StringComparer]::Ordinal)
    return [string[]]$names.ToArray()
}

function Test-FpLang($Value, [string]$EngineDir) {
    # 返回 '' 或错误提示（与 ui\js\rules.js 同一规则）。内核遇到不按主语言处理的写法、或没有语言包时，Intl 悄悄回落到本机区域：
    # 1) 先过格式（防注入）；2) 这个环境实际用的内核 locales\ 里有完全同名的 <lang>.pak（区分大小写，如 en-US、es-419、pt-BR）就通过；
    # 3) 带文字子标签（4 个字母）、三段，或第二段不是地区（2 个字母或 3 位数字）的写法拒绝；4) 大小写要规范（语言小写、地区大写），
    # 否则网页会原样看到这个写法；5) 只有语言：en、pt 通过（Chromium 映射到 en-US / pt-BR），zh 要写明地区，其余要有同名语言包；
    # 6) 语言-地区：有 <主语言>.pak，或主语言是 en / es / pt / zh 且有任一 <主语言>-*.pak（Chromium 会映射到地区包）。
    $missing = "语言「$Value」内核没有对应语言包，Intl 会回落到本机区域"
    if (-not ($Value -is [string] -and $Value -cmatch '^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2}\z')) { return $missing }
    $locales = @(Get-FpLocales $EngineDir)
    if ($locales -ccontains $Value) { return '' }
    $parts = $Value.Split('-')
    if ($parts.Count -gt 2 -or ($parts.Count -eq 2 -and $parts[1] -notmatch '^([A-Za-z]{2}|[0-9]{3})\z')) {
        # 弯引号在 PowerShell 里也是字符串定界符：这段用单引号
        return "语言「$Value」" + '内核不按主语言处理这种写法，会回落到本机区域，请写成“语言-地区”，例如 zh-TW'
    }
    $fixed = $parts[0].ToLowerInvariant()
    if ($parts.Count -eq 2) { $fixed += '-' + $parts[1].ToUpperInvariant() }
    if ($Value -cne $fixed) { return "语言「$Value」大小写不规范（正确写法：$fixed）" }
    $primary = $parts[0]
    if ($parts.Count -eq 1) {
        if ($primary -cin 'en', 'pt') { return '' }
        if ($primary -ceq 'zh') { return "语言「$Value」要写明地区：请写成 zh-CN 或 zh-TW" }
        return $missing
    }
    if ($locales -contains $primary) { return '' }
    if (($primary -in @('en', 'es', 'pt', 'zh')) -and @($locales | Where-Object { $_ -like "$primary-*" }).Count -gt 0) { return '' }
    return $missing
}

function Get-FpGpuProfile($Seed, [string]$Platform) {
    # gpu 为 seed 时内核按种子给的 WebGL 档案 { vendor, renderer }（data\gpu_profiles_150.json）：
    # windows 或不传平台取 uint64(seed) % 13，macos 取 % 6；linux 不伪装（真实显卡），返回 $null。
    # 这张表只用来给自检页算预期值、不影响启动参数：缺了、读不了或内容不对时也返回 $null（不抛异常，不挡启动）。
    if (-not (Test-Seed $Seed)) { return $null }
    $p = "$Platform".ToLowerInvariant()
    if ($p -eq '' -or $p -eq 'windows') { $key = 'windows' } elseif ($p -eq 'macos') { $key = 'macos' } else { return $null }
    if ($null -eq $script:FpGpuProfiles) {
        try { $script:FpGpuProfiles = Get-Content -LiteralPath (Join-Path $DataDir 'gpu_profiles_150.json') -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json }
        catch { return $null }
    }
    if ($script:FpGpuProfiles -isnot [System.Management.Automation.PSCustomObject]) { return $null }
    $table = @($script:FpGpuProfiles.$key)
    if ($table.Count -eq 0) { return $null }
    $entry = $table[[int]([long]"$Seed" % $table.Count)]
    if (-not ($entry.vendor -is [string] -and $entry.vendor -and $entry.renderer -is [string] -and $entry.renderer)) { return $null }
    return [pscustomobject]@{ vendor = $entry.vendor; renderer = $entry.renderer }
}

# ---------- 本机代理与启动状态 ----------
function Get-FpLocalProxyPort($Value) {
    # localProxy 的端口：只接受 http:// 或 socks5:// 加 127.0.0.1:端口（1–65535），否则返回 0。
    # 只指向本机端口：凭据和远程主机留在代理客户端里，不会出现在进程命令行上。
    if ($Value -is [string] -and $Value -cmatch '^(http|socks5)://127\.0\.0\.1:([1-9][0-9]{0,4})\z') {
        $port = [int]$Matches[2]
        if ($port -le 65535) { return $port }
    }
    return 0
}

# 测试包装可以先定义同名函数替换它（只在未定义时定义）。
if (-not (Get-Command Test-FpLocalPort -ErrorAction SilentlyContinue)) {
    function Test-FpLocalPort([int]$Port) {
        # 本机代理端口是否在监听：只连 127.0.0.1，700 ms 内连不上就算没有，不联网。
        $client = New-Object System.Net.Sockets.TcpClient
        try { return [bool]($client.ConnectAsync([Net.IPAddress]::Loopback, $Port).Wait(700) -and $client.Connected) }
        catch { return $false }
        finally { $client.Close() }
    }
}

function Get-FpSharedExitProfiles($Processes, [string]$Proxy, [string]$ExceptDir) {
    # 命令行里 --proxy-server 指向同一个 127.0.0.1:端口 的其他正在运行的环境（本安装 profiles 下的）：出口相同，网站可以据此关联。
    # 按端口比较、不分 http / socks5：代理客户端的混合端口两种协议都收。
    $names = New-Object 'System.Collections.Generic.List[string]'
    $port = Get-FpLocalProxyPort $Proxy
    if (-not $port) { return [string[]]@() }
    $token = '(^|\s)--proxy-server=([A-Za-z][A-Za-z0-9+.-]*://)?127\.0\.0\.1:' + $port + '(\s|$)'
    $root = [IO.Path]::GetFullPath($ProfilesDir).TrimEnd('\')
    $self = [IO.Path]::GetFullPath($ExceptDir).TrimEnd('\')
    foreach ($p in @($Processes)) {
        $line = [string]$p.CommandLine
        if ($line -notmatch $token) { continue }
        $m = [regex]::Match($line, '--user-data-dir="([^"]+)"')
        if (-not $m.Success) { continue }
        try { $data = [IO.Path]::GetFullPath($m.Groups[1].Value).TrimEnd('\') } catch { continue }
        $dir = [IO.Path]::GetDirectoryName($data)
        if ([IO.Path]::GetFileName($data) -ne 'data' -or [IO.Path]::GetDirectoryName($dir) -ne $root -or $dir -eq $self) { continue }
        $name = [IO.Path]::GetFileName($dir)
        if (-not $names.Contains($name)) { $names.Add($name) }
    }
    return [string[]]$names.ToArray()
}

# ---------- 自己的代理（remoteProxy）：由 FingerprintProxy.exe 登录并转发（packaging\launcher\Relay.cs） ----------
# Chromium 的 --proxy-server 不能带账号密码，也不会登录 SOCKS5：打开环境前先启动转发程序，它登录成功后在 127.0.0.1 的随机端口上
# 接这个环境的浏览器，浏览器退出后它也退出。登录不上就不打开；中途断了，网页打不开，不会改走别的路。
# 计划里的占位：端口要等转发程序启动后才知道，由 Start-FingerprintProfile 换成真的
$FpRelaySwitch = '--proxy-server=socks5://127.0.0.1:0'
# 登录时请代理连一下的地址（只接通，不发数据）；「检测代理」经代理取这两个网址，看出口 IP 和时区
$FpProbeTarget = 'www.cloudflare.com:443'
$FpExitUrls = @('https://ipinfo.io/json', 'https://www.cloudflare.com/cdn-cgi/trace')
$FpRelayLimitMs = 60000
# 代理密码只存 Windows 用当前用户加密（DPAPI）后的值，前面加 dpapi:；换电脑或换 Windows 账户后解不开。界面的本机服务用同一个附加值加密
$FpSecretEntropy = [Text.Encoding]::UTF8.GetBytes('FingerprintBrowser.RemoteProxy.v1')

function Get-FpRemoteProxy($Value) {
    # remoteProxy 拆成 { Url, Scheme, Host, Port }，不合规则返回 $null（与 ui\js\rules.js 的 parseRemoteProxy 同一规则）：
    # http / https / socks5 加域名、IPv4 或 [IPv6]，再加端口。里面不能有账号密码：它们单独存，不会跟着地址出现在提醒和导出文件里
    if ($Value -isnot [string] -or $Value -cnotmatch '^(http|https|socks5)://([^\s/@]+):([1-9][0-9]{0,4})\z') { return $null }
    $scheme = $Matches[1]
    $name = $Matches[2]
    $port = [int]$Matches[3]
    $ip = $null
    if ($port -gt 65535) { return $null }
    if ($name -cmatch '^\[([0-9A-Fa-f:.]+)\]\z') {
        if (-not [Net.IPAddress]::TryParse($Matches[1], [ref]$ip) -or $ip.AddressFamily -ne 'InterNetworkV6') { return $null }
    } elseif ($name -match '^[0-9.]+\z') {
        if ($name -notmatch '^(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])){3}\z') { return $null }
    } elseif ($name.Length -gt 253 -or $name -cnotmatch '^[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?(\.[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?)*\z') { return $null }
    return [pscustomobject]@{ Url = $Value; Scheme = $scheme; Host = $name; Port = $port }
}

function Test-FpProxyUser($Value) {
    # 代理账号：返回 '' 或错误提示。SOCKS5 最长 255 个字节；HTTP 的登录格式是“账号:密码”，账号里不能有冒号
    if ($Value -isnot [string] -or $Value -eq '') { return '代理账号必须是文字' }
    if ($Value -match '\p{Cc}') { return '代理账号不能包含控制字符' }
    if ($Value.Contains(':')) { return '代理账号不能包含冒号' }
    if ([Text.Encoding]::UTF8.GetByteCount($Value) -gt 255) { return '代理账号最多 255 个字节' }
    return ''
}

function Test-FpProxySecret($Value) {
    # 存下来的代理密码：dpapi: 加 Base64（界面的本机服务加密后写入，见 fp-ui.ps1）
    return ($Value -is [string] -and $Value.Length -le 4096 -and $Value -cmatch '^dpapi:[A-Za-z0-9+/]{16,}={0,2}\z')
}

function Get-FpProxyLogin($Config) {
    # 配置里的代理 { Url, Scheme, Host, Port, User, Secret, Key }，没有设时返回 $null；值不对抛 INVALID_CONFIG（不带环境名）。
    # Key 用来判断两个环境是不是同一个代理的同一个账号
    if ($null -eq $Config.remoteProxy -or ($Config.remoteProxy -is [string] -and $Config.remoteProxy -eq '')) { return $null }
    $proxy = Get-FpRemoteProxy $Config.remoteProxy
    if (-not $proxy) {
        # 手改进去的地址里可能有账号密码：不把原值写进提示
        throw (New-FpError 'INVALID_CONFIG' 'remoteProxy 无效。只能是 http://、https:// 或 socks5:// 加“主机:端口”（端口 1–65535），账号密码要单独填写；请在界面的编辑页重新填写代理。')
    }
    $user = [string]$Config.remoteProxyUser
    $secret = [string]$Config.remoteProxyPassword
    if ($null -ne $Config.remoteProxyUser -and -not ($Config.remoteProxyUser -is [string] -and $user -eq '')) {
        $why = Test-FpProxyUser $Config.remoteProxyUser
        if ($why) { throw (New-FpError 'INVALID_CONFIG' "remoteProxyUser 无效：$why。") }
    }
    if ($null -ne $Config.remoteProxyPassword -and -not ($Config.remoteProxyPassword -is [string] -and $secret -eq '')) {
        if (-not (Test-FpProxySecret $Config.remoteProxyPassword)) { throw (New-FpError 'INVALID_CONFIG' 'remoteProxyPassword 无效：这里只能是加密后的值，请在界面的编辑页填写代理密码。') }
        if (-not $user) { throw (New-FpError 'INVALID_CONFIG' '有代理密码但没有账号，请在界面的编辑页重新填写代理。') }
    }
    $proxy | Add-Member -NotePropertyMembers @{ User = $user; Secret = $secret; Key = "$($proxy.Url.ToLowerInvariant())|$user" }
    return $proxy
}

function Get-FpFrontProxy($Net, $Proxy) {
    # 去连上游代理时先经过的系统代理（http://主机:端口），没有时为 ''。很多网络直接连不到境外的代理服务器；网站看到的始终是上游代理的出口。
    # 只用手动设置的 HTTP 代理（按协议写时取 https=，其次 http=；不用 socks= 和 PAC）；上游代理在本机或局域网时不经过它。
    # 经过它连不通时，转发程序会改试直接连
    if ($null -eq $Net -or $Net.SystemProxy -ne $true) { return '' }
    $name = $Proxy.Host.ToLowerInvariant()
    if ($name -match '^(127\.|10\.|192\.168\.|169\.254\.|172\.(1[6-9]|2[0-9]|3[01])\.)' -or $name -match '^\[(::1|f[cd]|fe80)' -or $name -notmatch '[.:]') { return '' }
    $server = "$($Net.ProxyServer)".Trim()
    if ($server.Contains('=')) {
        $byName = @{}
        foreach ($entry in $server.Split(';')) { $k, $v = $entry.Split('=', 2); if ($v) { $byName[$k.Trim().ToLowerInvariant()] = $v.Trim() } }
        $server = if ($byName['https']) { $byName['https'] } else { [string]$byName['http'] }
    }
    $server = $server -replace '^http://', '' -replace '/$', ''
    $front = Get-FpRemoteProxy "http://$server"
    if (-not $front -or ($front.Host -eq $Proxy.Host -and $front.Port -eq $Proxy.Port)) { return '' }
    return $front.Url
}

# 测试包装可以先定义同名的 Start-FpRelay、Receive-FpRelay、Stop-FpRelay 替换这三个（只在未定义时定义）。
if (-not (Get-Command Start-FpRelay -ErrorAction SilentlyContinue)) {
    function Start-FpRelay($Proxy, [string]$Via, [string]$Data, [string[]]$Urls) {
        # 启动转发程序，返回 { Process, Map, Done, Clock }，结果用 Receive-FpRelay 取。给 -Data 时登录代理并接这个环境的浏览器；
        # 给 -Urls 时只经代理取这些网址。账号密码放在只有当前用户打得开的共享内存里交给它（它读完就清掉），不在命令行上
        if (-not (Test-Path -LiteralPath $RelayExe -PathType Leaf)) { throw (New-FpError 'PROXY_DOWN' '缺少代理转发程序 FingerprintProxy.exe，请重新运行安装程序。') }
        $encode = { param([string]$Text) [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Text)) }
        $lines = New-Object 'System.Collections.Generic.List[string]'
        $lines.Add('server=' + (& $encode $Proxy.Url))
        $lines.Add('probe=' + (& $encode $FpProbeTarget))
        if ($Via) { $lines.Add('via=' + (& $encode $Via)) }
        if ($Proxy.User) { $lines.Add('user=' + (& $encode $Proxy.User)) }
        if ($Proxy.Secret) {
            Add-Type -AssemblyName System.Security
            $secret = $null
            try { $secret = [Security.Cryptography.ProtectedData]::Unprotect([Convert]::FromBase64String($Proxy.Secret.Substring(6)), $FpSecretEntropy, 'CurrentUser') }
            catch { throw (New-FpError 'INVALID_CONFIG' '保存的代理密码解不开（换过电脑或 Windows 账户就会这样），请在编辑页重新填写代理密码。') }
            $lines.Add('password=' + [Convert]::ToBase64String($secret))
        }
        foreach ($u in $Urls) { $lines.Add('url=' + (& $encode $u)) }
        $bytes = [Text.Encoding]::ASCII.GetBytes(($lines -join "`n") + "`n")
        $name = 'FingerprintProxy.' + [guid]::NewGuid().ToString('N')
        $map = [IO.MemoryMappedFiles.MemoryMappedFile]::CreateNew($name, 65536)
        $done = New-Object Threading.EventWaitHandle $false, ([Threading.EventResetMode]::ManualReset), "$name.done"
        try {
            $stream = $map.CreateViewStream()
            try {
                $stream.Write([BitConverter]::GetBytes([int]$bytes.Length), 0, 4)
                $stream.Write($bytes, 0, $bytes.Length)
            } finally { $stream.Dispose() }
            $what = if ($Urls) { "check $name" } else { "serve $name `"$Data`"" }
            $process = Start-Process -FilePath $RelayExe -ArgumentList $what -WorkingDirectory $Root -PassThru
        } catch { $map.Dispose(); $done.Dispose(); throw }
        return [pscustomobject]@{ Process = $process; Map = $map; Done = $done; Clock = [Diagnostics.Stopwatch]::StartNew() }
    }
    function Receive-FpRelay($Relay, [int]$WaitMs = 0) {
        # 转发程序的回答（键值表：ok、port、via、warn、detail…，或 error、detail）；还没有回答时返回 $null。它意外退出或超过时限按出错算
        if (-not $Relay.Done.WaitOne($WaitMs)) {
            if (-not $Relay.Process.HasExited -and $Relay.Clock.ElapsedMilliseconds -lt $FpRelayLimitMs) { return $null }
            if (-not $Relay.Done.WaitOne(0)) { Stop-FpRelay $Relay; return @{ error = 'INTERNAL'; detail = '没有回应' } }
        }
        $reply = @{}
        $stream = $Relay.Map.CreateViewStream()
        try {
            $size = New-Object byte[] 4
            [void]$stream.Read($size, 0, 4)
            $bytes = New-Object byte[] ([BitConverter]::ToInt32($size, 0))
            [void]$stream.Read($bytes, 0, $bytes.Length)
        } finally { $stream.Dispose(); $Relay.Map.Dispose(); $Relay.Done.Dispose() }
        foreach ($line in [Text.Encoding]::ASCII.GetString($bytes).Split("`n")) {
            $k = $line.IndexOf('=')
            if ($k -gt 0) { $reply[$line.Substring(0, $k)] = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($line.Substring($k + 1))) }
        }
        return $reply
    }
    function Stop-FpRelay($Relay) {
        # 不要它了（没能打开浏览器，或检测被取消）
        try { $Relay.Process.Kill() } catch {}
        $Relay.Map.Dispose()
        $Relay.Done.Dispose()
    }
}

function Get-FpRelayMessage($Reply, $Proxy) {
    # 转发程序回答的原因换成给人看的说明；warn 和 error 用同一套代号（Relay.cs 的 RelayException）
    $code = if ($Reply['error']) { $Reply['error'] } else { $Reply['warn'] }
    $label = @{ http = 'HTTP'; https = 'HTTPS'; socks5 = 'SOCKS5' }
    $at = "$($Proxy.Host):$($Proxy.Port)"
    $more = if ($Reply['detail']) { "（$($Reply['detail'])）" } else { '' }
    switch -CaseSensitive ($code) {
        'DNS' { return "找不到代理服务器 $($Proxy.Host)：域名解析不到，请检查地址" }
        'CONNECT' { return "连不上代理 ${at}：对方拒绝了连接，或网络不通，请检查地址和端口" }
        'TIMEOUT' { return "连不上代理 ${at}：一直没有回应，请检查地址和端口，以及现在的网络能不能连到它" }
        'SILENT' { return "代理 $at 连上了，但一直没有回应：类型可能选错了，或代理服务有问题" }
        'CLOSED' { return "代理 $at 连上后马上断开了：端口或类型可能不对，或它只放行白名单里的 IP" }
        'PROTOCOL' { return "$at 的回应不像 $($label[$Proxy.Scheme]) 代理$($more)：请检查端口、代理类型和账号的写法" }
        'TYPE' { return "$at 是 $($label[$Reply['detail']]) 代理，不是 $($label[$Proxy.Scheme])：请把类型改成 $($label[$Reply['detail']])" }
        'TLS' { return "HTTPS 代理 $at 的证书不受信任，没有登录" }
        'AUTH' { return "代理 $at 拒绝了账号或密码$more" }
        'AUTH_REQUIRED' { return "代理 $at 要账号密码，还没有填$more" }
        'NO_LOGIN' { return "代理 $at 不收账号密码，多半是按 IP 白名单放行：去掉账号密码再试" }
        'PAYMENT' { return "代理 $at 说要付费$($more)：流量或套餐可能已经用完" }
        'TARGET' { return "代理 $at 能登录，但没能连到测试网站$($more)：这个节点可能暂时不可用" }
        'DENIED' { return "代理 $at 能登录，但不允许访问测试网站$more" }
        'MITM' { return "代理 $at 在拦截 HTTPS（网站的证书被换掉了）：不要用它登录账号" }
    }
    return "代理转发程序出错（$code $($Reply['detail'])）"
}

function Start-FpProfileRelay($Plan, $Net) {
    # 给环境启动转发程序（计划来自 Get-FpLaunchPlan）。Key 记下用的是哪个代理：真正打开浏览器前再核对一次配置没有变
    $n = if ($null -ne $Net) { $Net } else { Get-NetworkProxySummary }
    $relay = Start-FpRelay $Plan.RemoteProxy (Get-FpFrontProxy $n $Plan.RemoteProxy) $Plan.Data
    $relay | Add-Member -NotePropertyMembers @{ Key = "$($Plan.RemoteProxy.Key)|$($Plan.RemoteProxy.Secret)"; Reply = $null } -Force
    return $relay
}

function Get-FpSharedProxyProfiles($Processes, [string]$Key, [string]$ExceptDir) {
    # 正在运行、用同一个代理同一个账号的其他环境（按它们的配置比较；命令行里只有各自转发程序的端口）
    $names = New-Object 'System.Collections.Generic.List[string]'
    $root = [IO.Path]::GetFullPath($ProfilesDir).TrimEnd('\')
    $self = [IO.Path]::GetFullPath($ExceptDir).TrimEnd('\')
    foreach ($p in @($Processes)) {
        $line = [string]$p.CommandLine
        $m = [regex]::Match($line, '--user-data-dir="([^"]+)"')
        if (-not $m.Success -or $line -match '\s--type=') { continue }
        try { $dir = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($m.Groups[1].Value).TrimEnd('\')) } catch { continue }
        if ([IO.Path]::GetDirectoryName($dir) -ne $root -or $dir -eq $self -or $names.Contains([IO.Path]::GetFileName($dir))) { continue }
        try { $other = Get-FpProxyLogin (Read-Config $dir) } catch { continue }
        if ($other -and $other.Key -ceq $Key) { $names.Add([IO.Path]::GetFileName($dir)) }
    }
    return [string[]]$names.ToArray()
}

function Read-FpLaunchState([string]$Dir) {
    # profiles\<名称>\state.json → { lastLaunched, engine, engineVersion }；读不了或格式不对返回 $null（当作没有）
    try {
        $file = Join-Path $Dir 'state.json'
        if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { return $null }
        $s = Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($s -is [System.Management.Automation.PSCustomObject] -and ($s.lastLaunched -is [int] -or $s.lastLaunched -is [long]) -and
            $s.engine -is [string] -and $s.engine -and ($null -eq $s.engineVersion -or $s.engineVersion -is [string])) {
            return [pscustomobject]@{ lastLaunched = [long]$s.lastLaunched; engine = $s.engine; engineVersion = $s.engineVersion }
        }
    } catch {}
    return $null
}

function Write-FpLaunchState([string]$Dir, $Engine, $Version) {
    # 成功启动后记下时间（毫秒）和内核（UTF-8 无 BOM）：下次换了内核时提醒，界面显示“最近打开”。
    $state = [ordered]@{ lastLaunched = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); engine = $Engine.Id; engineVersion = $Version }
    [IO.File]::WriteAllText((Join-Path $Dir 'state.json'), (ConvertTo-Json -InputObject $state -Compress), (New-Object Text.UTF8Encoding $false))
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

function Get-EffectiveTextParams($cfg, $natural = $NaturalMode) {
    # 实际传给内核的文字参数：noise 环境一律不传（保留旧的像素噪声表现）；保存过就用保存值；
    # 否则只有隐私内核的环境才按种子派生。$natural：这个环境实际用的内核是否自然模式（默认看自动选出的内核）。
    if ($cfg.canvas -eq 'noise') { return $null }
    if (Test-StoredTextParams $cfg) { return Get-TextParams $cfg }
    if ($natural) { return Get-TextParams $cfg }
    return $null
}

function Test-FpEngineNatural($cfg, [bool]$auto) {
    # 环境实际用的内核是否自然模式：看 engine 字段（不检查是否存在），没有固定或值无效时用自动选出的内核
    if ($cfg.engine -is [string] -and $cfg.engine) {
        $info = Get-FpEngineInfo $cfg.engine
        if ($info) { return [bool]$info.NaturalMode }
    }
    return $auto
}

function Get-OtherTextParams([string]$exceptDir) {
    # 其他环境实际使用的组合（按各自的内核判断是否自然模式）；读不了、种子不是正整数的配置跳过，不影响启动。
    $used = @{}
    $self = [IO.Path]::GetFullPath($exceptDir).TrimEnd('\')
    $auto = [bool](Resolve-FpEngine $null).NaturalMode
    foreach ($d in @(Get-ChildItem -LiteralPath $ProfilesDir -Directory -ErrorAction SilentlyContinue)) {
        if ([IO.Path]::GetFullPath($d.FullName).TrimEnd('\') -eq $self) { continue }
        try {
            $other = Read-Config $d.FullName
            if (-not $other -or -not (Test-Seed $other.seed)) { continue }
            $p = Get-EffectiveTextParams $other (Test-FpEngineNatural $other $auto)
            if ($p) { $used["$(Format-Number $p.Contrast)/$(Format-Number $p.Gamma)"] = $d.Name }
        } catch { continue }
    }
    return $used
}

function New-TextParams([long]$seed, [string]$exceptDir, [hashtable]$Used = $null) {
    # 新环境挑一组未被其他环境使用的 contrast/gamma，避免 Canvas 文字渲染相同。
    # -Used：调用方已读好的 Get-OtherTextParams 结果。批量新建时只读一次，每建一个由调用方把新组合加进去，
    # 免得每个新环境都把 profiles 下的配置全部重读一遍。
    $used = if ($null -ne $Used) { $Used } else { Get-OtherTextParams $exceptDir }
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

# ---------- 读取 / 校验环境配置并组装启动参数（命令行、图形界面和自检页共用） ----------
function Get-FpLaunchPlan {
    # 返回 { Config, Dir, Data, Engine, Args, Expected, IsNew }，另带 Save、Identity、Warnings、LocalProxy、ProxyPort、RemoteProxy、
    # RequireProxy 给 Start-FingerprintProfile。只做读取和校验：不写文件、不连端口、不启动进程；
    # 任何检查不通过都抛出带类别的异常。Expected 是给自检页的预期值，不含种子和环境名。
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
    catch {
        # JSON 语法错误（Read-Config 已去掉原文）；其他是读文件出错，消息里只有路径
        if ($_.Exception.Data['FpCode']) { throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 $($_.Exception.Message)") }
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 无法读取：$($_.Exception.Message)")
    }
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
            gpu          = 'real'
            fullVersion  = 'engine'
            created  = (Get-Date).ToString('yyyy-MM-dd HH:mm:ss')
        }
        # macOS 伪装由内核按 Apple 机型表给 CPU 数，不写 Windows 取值。
        if ($Platform -eq 'macos') { $cfg.PSObject.Properties.Remove('hardwareConcurrency') }
        # 真实显卡只配 Windows：macOS / Linux 伪装不写 gpu（内核按种子档案）。
        if ($Platform -eq 'macos' -or $Platform -eq 'linux') { $cfg.PSObject.Properties.Remove('gpu') }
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

    # ---------- 新字段（缺失时启动参数与以前逐字节相同） ----------
    if (-not (Test-FpEngineId $cfg.engine)) {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 engine 无效：$($cfg.engine)。只能留空（自动）或是 $($FpEngineIds -join '、') 之一。")
    }
    # 命令行用 -Platform 改成 macOS / Linux 时，真实显卡改为按种子档案，和平台一起保存（与界面编辑页切换平台相同）
    $gpuNotice = ''
    if ($Platform -and $cfg.platform -cin 'macos', 'linux' -and $cfg.gpu -ceq 'real') {
        $cfg.gpu = 'seed'
        $gpuNotice = '显卡改为按种子档案：macOS / Linux 不能用真实显卡'
    }
    $gpu = $cfg.gpu
    if ($null -ne $gpu -and -not ($gpu -is [string] -and $gpu -cmatch '^(real|seed)\z')) {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 gpu 无效：$gpu。只能是 real（真实显卡）或 seed（按种子档案）。")
    }
    if ($gpu -ceq 'real' -and $cfg.platform -in 'macos', 'linux') {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」伪装 $($cfg.platform) 时 gpu 只能是 seed：真实显卡配 $($cfg.platform) 的 UA 更容易被识破。")
    }
    $fullVersion = $cfg.fullVersion
    if ($null -ne $fullVersion -and -not ($fullVersion -is [string] -and $fullVersion -cmatch '^(engine|seed)\z')) {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 fullVersion 无效：$fullVersion。只能是 engine（与内核一致）或 seed（按种子）。")
    }
    $localProxy = ''
    $proxyPort = 0
    if ($null -ne $cfg.localProxy -and -not ($cfg.localProxy -is [string] -and $cfg.localProxy -eq '')) {
        $proxyPort = Get-FpLocalProxyPort $cfg.localProxy
        if (-not $proxyPort) {
            throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 localProxy 无效：$($cfg.localProxy)。只能是 http://127.0.0.1:端口 或 socks5://127.0.0.1:端口（端口 1–65535），留空表示跟随系统代理。")
        }
        $localProxy = $cfg.localProxy
    }
    $remote = $null
    try { $remote = Get-FpProxyLogin $cfg } catch { throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 $($_.Exception.Message)") }
    if ($remote -and $localProxy) {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中同时有 remoteProxy 和 localProxy：只能用一个，请在界面的编辑页重新选择出口。")
    }
    if ($null -ne $cfg.requireProxy -and $cfg.requireProxy -isnot [bool]) {
        throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的 fingerprint.json 中 requireProxy 无效：$($cfg.requireProxy)。只能是 true 或 false。")
    }
    # 时区、语言必须是内核认识的值：不认识的值内核不报错，而是悄悄回落到本机时区 / 区域。
    $tzError = Test-FpTimezone $cfg.timezone
    if ($tzError) { throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的$tzError。") }
    $engine = Resolve-FpEngine $cfg
    if ((Get-FpEngineCheck $engine) -eq 'mismatch') {
        throw (New-FpError 'ENGINE_MISMATCH' "内核 $($engine.Id) 的构建清单 fp-engine.json 与目录不符（id、配方或 chrome.dll 大小不同），已拒绝启动：可能是安装中断了，或目录里是别的内核。请重新运行安装程序。")
    }
    $langError = Test-FpLang $cfg.lang $engine.Dir
    if ($langError) { throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的$langError。") }
    $engineVersion = Get-FpEngineVersion $engine.Dir

    # ---------- 组装启动参数 ----------
    $data = Join-Path $dir 'data'
    $warnings = New-Object 'System.Collections.Generic.List[string]'
    if ($gpuNotice) { $warnings.Add($gpuNotice) }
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
    $spoofing = $engine.BaseSpoofing
    if ($engine.NaturalMode -and $cfg.canvas -ne 'noise') { $spoofing = 'canvas,audio,clientrects' }
    # gpu=real：WebGL 报真实显卡，与内核从不伪装的 WebGPU 一致；加在唯一的 --disable-spoofing 值末尾。
    if ($gpu -ceq 'real') { $spoofing = $(if ($spoofing) { "$spoofing,gpu" } else { 'gpu' }) }
    if ($spoofing) { $a += "--disable-spoofing=$spoofing" }
    $identity = @()
    $hardware = $null
    # macos 环境一律交给内核的 Apple 机型表，不传 Windows 取值（包括以前保存的）。
    if ($cfg.platform -eq 'macos') { $hardware = $null }
    elseif (Test-NumberInRange $cfg.hardwareConcurrency 1 1024) { $hardware = [int]$cfg.hardwareConcurrency }
    elseif ($engine.NaturalMode) { $hardware = Get-DerivedConcurrency ([long]$cfg.seed) }
    if ($hardware) {
        $a += "--fingerprint-hardware-concurrency=$hardware"
        $identity += "CPU $hardware"
    }
    # noise 环境不传文字参数：像素噪声与旧修复内核相同（用系统 UI 字体或被隐藏的中文字体画的文字仍会变）。
    $text = Get-EffectiveTextParams $cfg $engine.NaturalMode
    if ($text) {
        $a += "--text-contrast=$(Format-Number $text.Contrast)"
        $a += "--text-gamma=$(Format-Number $text.Gamma)"
        $identity += "文字 contrast $(Format-Number $text.Contrast) / gamma $(Format-Number $text.Gamma)"
        $twin = (Get-OtherTextParams $dir)["$(Format-Number $text.Contrast)/$(Format-Number $text.Gamma)"]
        if ($twin) {
            $warnings.Add("环境「$Name」与「$twin」的文字渲染参数相同，两者含文字的 Canvas 输出会一样。可给其中一个换种子（命令行菜单 [E] 里输入 R），或改用不同的 textContrast / textGamma。")
        }
    }
    $memory = $null
    if (Test-NumberInRange $cfg.deviceMemory 0.25 32) { $memory = [double]$cfg.deviceMemory }
    elseif ($engine.NaturalMode) { $memory = Get-RealDeviceMemory }
    if ($memory) {
        # 与请求头 Device-Memory 保持一致：内核只伪装 JS 值，请求头始终是本机真实档位。
        $a += "--fingerprint-memory=$(Format-Number $memory)"
        $identity += "内存 $(Format-Number $memory)GB"
    }
    if ($cfg.platform) { $a += "--fingerprint-platform=$($cfg.platform)" }
    if ($cfg.brand)    { $a += "--fingerprint-brand=$($cfg.brand)" }
    # 完整版本号与内核一致：只有 Chrome 品牌传（Edge 会把它写进 UA，不传品牌时内核忽略它）；取不到版本就不启动。
    $brandVersion = $null
    if ($fullVersion -ceq 'engine' -and $cfg.brand -ceq 'Chrome') {
        if (-not $engineVersion) {
            throw (New-FpError 'INVALID_CONFIG' "环境「$Name」的完整版本号设为与内核一致，但读不到内核 $($engine.Id) 的版本（没有唯一的 <版本>.manifest，chrome.exe 也没有版本信息），已拒绝启动。")
        }
        $brandVersion = $engineVersion
        $a += "--fingerprint-brand-version=$brandVersion"
    }
    if ($cfg.timezone) { $a += "--timezone=$($cfg.timezone)" }
    $accept = ''
    if ($cfg.lang) {
        $primary = $cfg.lang.Split('-')[0]
        $accept  = if ($primary -ne $cfg.lang) { "$($cfg.lang),$primary" } else { $cfg.lang }
        $a += "--lang=$($cfg.lang)"
        $a += "--accept-lang=$accept"
    }
    # 本机代理：失效即断网（连不上时 Chromium 直接报错，不会改走系统代理）；不加 bypass 列表，回环地址本来就直连。
    if ($localProxy) { $a += "--proxy-server=$localProxy" }
    # 自己的代理：浏览器连本机的转发程序，端口在启动时才知道
    if ($remote) { $a += $FpRelaySwitch }
    if ($Url) { $a += '--'; $a += $Url }

    if (-not $engine.CanvasRepaired) {
        $warnings.Add($(if ($cfg.engine) { '这个环境固定使用原版内核：Canvas 伪装已禁用。' }
                        else { '尚未安装最新内核：这次用原版内核打开，并禁用有缺陷的 Canvas 伪装。请在界面的「内核」页安装最新内核，或重新运行安装程序。' }))
    }
    # 有自己的代理或本机代理的环境不出系统代理 / TUN 提醒：网站看到的不是系统代理的出口
    foreach ($warn in (Get-ConsistencyWarnings $cfg $(if ($localProxy -or $remote) { $null } else { $Net }))) {
        $warnings.Add($warn)
    }
    if ($cfg.brand -and $cfg.brand -cnotin 'Chrome', 'Edge') {
        $warnings.Add("内核不识别品牌 $($cfg.brand)，效果等同不指定（Opera / Vivaldi 也是）")
    }
    if ($hardware -and $hardware -gt [Environment]::ProcessorCount) {
        $warnings.Add("环境「$Name」的 CPU 线程数 $hardware 超过本机的 $([Environment]::ProcessorCount) 个，与实际并行能力不符，可能被识破。")
    }
    $last = Read-FpLaunchState $dir
    if ($last -and $last.engine -cne $engine.Id) {
        $warnings.Add("上次用 $($last.engine) 打开，这次用 $($engine.Id)：内核不同，指纹会变化")
    }

    # ---------- 给自检页的预期值（不含种子和环境名） ----------
    $webgl = $null
    if ($gpu -cne 'real') {
        $gpuProfile = Get-FpGpuProfile $cfg.seed $cfg.platform
        if ($gpuProfile) { $webgl = [ordered]@{ vendor = $gpuProfile.vendor; renderer = $gpuProfile.renderer } }
        elseif ($cfg.platform -ne 'linux') {
            $warnings.Add('显卡档案 data\gpu_profiles_150.json 缺失或读不了：照常启动，但体检页不比对 WebGL 档案。请重新运行安装程序。')
        }
    }
    $expected = [ordered]@{
        v                   = 1
        engine              = [ordered]@{ id = $engine.Id; version = $engineVersion; naturalMode = [bool]$engine.NaturalMode }
        platform            = [string]$cfg.platform
        brand               = [string]$cfg.brand
        fullVersion         = $brandVersion
        lang                = [string]$cfg.lang
        acceptLanguage      = [string[]]@($accept -split ',')
        timezone            = [string]$cfg.timezone
        hardwareConcurrency = $hardware
        deviceMemory        = $(if ($memory) { [double]::Parse((Format-Number $memory), $Invariant) } else { $null })
        canvas              = $(if ($cfg.canvas -eq 'noise') { 'noise' } else { 'natural' })
        text                = $(if ($text) { [ordered]@{ contrast = [double]::Parse((Format-Number $text.Contrast), $Invariant)
                                                         gamma = [double]::Parse((Format-Number $text.Gamma), $Invariant) } } else { $null })
        gpu                 = $(if ($gpu -ceq 'real') { 'real' } else { 'seed' })
        webgl               = $webgl
        localProxy          = $localProxy
    }

    # 兜底：除手工加了引号的 --user-data-dir 外，任何参数都不得含空白、引号或控制字符
    # （Start-Process 按空格拆开参数，NUL 会截断整条命令行）。全部通过后才写首选项、保存配置。
    foreach ($arg in $a) {
        if ($arg -cmatch '^--user-data-dir="[^"\p{Cc}]+"\z') { continue }
        if ($arg -match '[\s"\p{Cc}]') { throw (New-FpError 'INVALID_CONFIG' "启动参数含空白、引号或控制字符，已拒绝启动：$arg") }
    }
    return [pscustomobject]@{
        Config = $cfg; Dir = $dir; Data = $data; Engine = $engine; Args = [string[]]$a; Expected = $expected; IsNew = $isNew
        Save = [bool]($isNew -or $Seed -or $Timezone -or $Lang -or $Platform -or $Brand)
        Identity = [string[]]$identity; Warnings = [string[]]$warnings.ToArray()
        LocalProxy = $localProxy; ProxyPort = $proxyPort; RemoteProxy = $remote; RequireProxy = ($cfg.requireProxy -eq $true)
    }
}

# ---------- 检查运行状态和网络后启动（命令行与图形界面共用） ----------
function Start-FingerprintProfile {
    # 返回 { IsNew, Seed, Identity, Engine, LocalProxy, RemoteProxy }。提醒用 Write-Warning 输出，图形界面用 -WarningVariable 收集；
    # 任何检查不通过都抛出带类别的异常，此时不启动、不写首选项、不改配置。
    # -Relay：图形界面先启动好、已经收到回答的转发程序（Start-FpProfileRelay）；没有给而环境需要时在这里启动并等它登录代理。
    [CmdletBinding()]
    param(
        [string]$Name,
        [string]$Timezone,
        [string]$Lang,
        [string]$Platform,
        [string]$Brand,
        [long]$Seed = 0,
        [string[]]$Url,
        $Net,
        $Relay
    )
    $plan = Get-FpLaunchPlan -Name $Name -Timezone $Timezone -Lang $Lang -Platform $Platform -Brand $Brand -Seed $Seed -Url $Url -Net $Net
    $cfg = $plan.Config
    $procs = @(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'")
    $running = $procs | Where-Object { $_.CommandLine -match [regex]::Escape($plan.Data) }
    if ($running) { throw (New-FpError 'RUNNING' "请先关闭环境「$Name」的浏览器窗口，再重新启动以应用隐私设置。") }
    # 界面登录代理的时候配置改过（换了代理、改成别的出口）：那次登录不算数
    if ($Relay -and (-not $plan.RemoteProxy -or $Relay.Key -cne "$($plan.RemoteProxy.Key)|$($plan.RemoteProxy.Secret)")) {
        throw (New-FpError 'PROXY_DOWN' "环境「$Name」的代理刚刚改过，请重新打开。")
    }
    if ($plan.RemoteProxy) {
        # 失效即断网：登录不上代理就不启动
        if (-not $Relay) {
            Write-Host "正在登录代理 $($plan.RemoteProxy.Url) …" -ForegroundColor DarkGray
            $Relay = Start-FpProfileRelay $plan $Net
            while ($null -eq $Relay.Reply) { $Relay.Reply = Receive-FpRelay $Relay 200 }
        }
        if (-not $Relay.Reply['ok']) {
            throw (New-FpError 'PROXY_DOWN' "$(Get-FpRelayMessage $Relay.Reply $plan.RemoteProxy)。没有打开：失效即断网，不会改走系统代理")
        }
        $placed = @($plan.Args | Where-Object { $_ -ceq $FpRelaySwitch }).Count
        if ($placed -ne 1 -or "$($Relay.Reply['port'])" -notmatch '^[1-9][0-9]{0,4}\z') { throw '代理转发程序没有给出端口，没有打开' }
        $plan.Args = [string[]]@($plan.Args | ForEach-Object { if ($_ -ceq $FpRelaySwitch) { "--proxy-server=socks5://127.0.0.1:$($Relay.Reply['port'])" } else { $_ } })
    }
    elseif ($plan.ProxyPort) {
        # 失效即断网：端口没有在监听就不启动
        if (-not (Test-FpLocalPort $plan.ProxyPort)) {
            throw (New-FpError 'PROXY_DOWN' "本机代理端口 $($plan.ProxyPort) 没有在监听：失效即断网，不会改走系统代理")
        }
    }
    elseif ($plan.RequireProxy) {
        # 系统代理，或接管了外网路由且 IPv6 不绕过的 TUN，才算有代理（只有 PAC 不算）
        $n = if ($null -ne $Net) { $Net } else { Get-NetworkProxySummary }
        $why = Get-FpRequireProxyBlock $n
        if ($why) { throw (New-FpError 'NO_PROXY' $why) }
    }
    $warnings = New-Object 'System.Collections.Generic.List[string]'
    foreach ($w in $plan.Warnings) { $warnings.Add($w) }
    if ($plan.ProxyPort) {
        foreach ($other in (Get-FpSharedExitProfiles $procs $plan.LocalProxy $plan.Dir)) { $warnings.Add("与正在运行的「$other」共用出口") }
    }
    if ($plan.RemoteProxy) {
        if ($Relay.Reply['warn']) { $warnings.Add("$(Get-FpRelayMessage $Relay.Reply $plan.RemoteProxy)。环境已打开，网页可能暂时打不开") }
        foreach ($other in (Get-FpSharedProxyProfiles $procs $plan.RemoteProxy.Key $plan.Dir)) { $warnings.Add("与正在运行的「$other」用同一个代理账号，出口可能相同") }
    }
    foreach ($w in $warnings) { Write-Warning $w }
    if ($plan.Engine.NaturalMode) {
        $primaryLang = $cfg.lang.Split('-')[0].ToLowerInvariant()
        if ((Get-VoiceLanguages) -notcontains $primaryLang) {
            Write-Host ("  提示：Windows 里没有 {0} 语音，网页看到的语音列表为空（不再暴露其他语言的语音）。如需更像真实系统，可在 设置 > 时间和语言 > 语音 中添加 {0} 语音。" -f $cfg.lang) -ForegroundColor DarkGray
        }
    }
    # 转发程序等不到浏览器，一分钟后自己退出（例如界面一直忙着别的事）；也可能被结束了：打开也上不了网
    if ($plan.RemoteProxy -and $Relay.Process.HasExited) { throw (New-FpError 'PROXY_DOWN' "代理转发程序已经退出，没有打开环境「$Name」，请再打开一次。") }
    if ($plan.IsNew) { [void][IO.Directory]::CreateDirectory($plan.Dir) }
    Protect-Profile $plan.Data
    if ($plan.Save) {
        Save-Config $plan.Dir $cfg
    }
    Start-Process -FilePath $plan.Engine.Chrome -ArgumentList $plan.Args -WorkingDirectory (Split-Path $plan.Engine.Chrome)
    try { Write-FpLaunchState $plan.Dir $plan.Engine $plan.Expected.engine.version }
    catch { Write-Warning "已启动，但没能写入 state.json：$($_.Exception.Message)" }
    return [pscustomobject]@{ IsNew = $plan.IsNew; Seed = $cfg.seed; Identity = $plan.Identity; Engine = $plan.Engine.Id; LocalProxy = $plan.LocalProxy
                              RemoteProxy = $(if ($plan.RemoteProxy) { $plan.RemoteProxy.Url } else { '' }) }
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
    # 可能直连时（Get-FpDirectRisk）用提醒颜色显示第一条原因；有保护时显示起作用的 TUN 或系统代理
    $netRisk = @(Get-FpDirectRisk $NetSummary)
    if ($netRisk.Count -gt 0) {
        Write-Host ("  网络：跟随系统代理 / TUN（⚠ {0}）" -f $netRisk[0]) -ForegroundColor Yellow
    } elseif (@($NetSummary.TunAdapters).Count -gt 0 -and $NetSummary.TunRoute -eq $true -and $NetSummary.Ipv6Bypass -ne $true) {
        Write-Host ("  网络：跟随系统代理 / TUN（已检测到 TUN：{0}）" -f ($NetSummary.TunAdapters -join ', ')) -ForegroundColor DarkGray
    } else {
        Write-Host ("  网络：跟随系统代理 / TUN（已检测到系统代理：{0}）" -f $NetSummary.ProxyServer) -ForegroundColor DarkGray
    }
    Write-Host ''
    for ($i = 0; $i -lt $list.Count; $i++) {
        # 配置损坏时报出是哪个环境（Read-Config 的消息里不带原文）
        try { $c = Read-Config $list[$i].FullName }
        catch { throw "环境「$($list[$i].Name)」的 $($_.Exception.Message)" }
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
        # 区分大小写比较：只改大小写（如 asia/tokyo 改成 Asia/Tokyo）也要重新核对并保存
        if ($newTz -and $newTz -cne $editCfg.timezone) {
            if ($newTz -notmatch '^[A-Za-z0-9_+/-]+$') { throw "时区格式无效：$newTz" }
            $tzError = Test-FpTimezone $newTz
            if ($tzError) { throw $tzError }
            $editCfg.timezone = $newTz
            $changed = $true
        }
        if ($newLang -and $newLang -cne $editCfg.lang) {
            if ($newLang -notmatch '^[A-Za-z0-9-]+$') { throw "语言格式无效：$newLang" }
            # 语言包按环境实际用的内核核对；固定的内核不存在（或 engine 写错）时没法核对，这次不改语言
            $langEngine = $null
            try { $langEngine = Resolve-FpEngine $editCfg }
            catch { Write-Host "语言没有修改：$($_.Exception.Message)[E] 里不能改内核：可以在图形界面修改内核，或装好这个内核后再改语言。" -ForegroundColor Yellow }
            if ($langEngine) {
                $langError = Test-FpLang $newLang $langEngine.Dir
                if ($langError) { throw $langError }
                $editCfg.lang = $newLang
                $changed = $true
            }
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
    # 用户停在菜单时代理或 TUN 可能已经变了：真正启动前重新取一次网络状态（requireProxy 按它判定）
    $NetSummary = Get-NetworkProxySummary
}
$launched = Start-FingerprintProfile -Name $Name -Timezone $Timezone -Lang $Lang -Platform $Platform -Brand $Brand -Seed $Seed -Url $Url -Net $NetSummary
$state = if ($launched.IsNew) { '新建并启动' } else { '启动' }
$tail = if ($launched.Identity) { '，' + ($launched.Identity -join '，') } else { '' }
$route = if ($launched.RemoteProxy) { "网络走代理 $($launched.RemoteProxy)（失效即断网）" }
         elseif ($launched.LocalProxy) { "网络走本机代理 $($launched.LocalProxy)（失效即断网）" } else { '网络跟随系统代理 / TUN' }
Write-Host "$state 环境「$Name」：种子 $($launched.Seed)$tail，$route"
