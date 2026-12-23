/*
 * 模拟数据层。界面只通过 FP.api 读数据、触发动作。接入真实启动器时，保持下面的函数名、参数、返回结构和出错方式，
 * 只替换实现；界面代码不用改。数据规则以 fp.ps1 为准，下文的“fp.ps1 xxx”指其中的同名函数；字段规则在 rules.js。
 *
 * ── Profile（listProfiles / createProfile / updateProfile / renameProfile 等的返回值）──
 * profiles/<名称>/fingerprint.json 的原始字段，启动器不做规范化，原样返回；另加 name 和几个运行态字段。
 *   name                 环境目录名（不在 JSON 里）
 *   seed                 字符串，纯数字 1 – 9223372036854775807（[long]）。JSON 数字超过 2^53 会在 JS 里丢精度，
 *                        所以接口两个方向都用字符串；启动器写回 fingerprint.json 时转成 [long]，与 fp.ps1 写的格式一致
 *   platform             'windows' | 'macos' | 'linux' | ''，大小写不限（fp.ps1 启动时转小写）；'' 或缺失 = 不传 --fingerprint-platform
 *   brand                新建和修改只接受 'Chrome' | 'Edge' | ''（区分大小写）；'' 或缺失 = 不传 --fingerprint-brand。
 *                        已有配置里的其他值（如 Opera）启动器照常传，但会提醒“内核不识别”
 *   timezone, lang       例如 'America/New_York'、'en-US'。时区必须区分大小写地在内核名单里（getChoices().timezones）；
 *                        语言形如 en-US，且内核有对应语言包（getChoices().locales，规则见 rules.js hasLocale）
 *   hardwareConcurrency  可缺失（旧环境按种子派生）；macOS 环境不保存
 *   textContrast         可缺失（同上）；有效范围 0 – 1
 *   textGamma            可缺失（同上）；有效范围 1 – 2.2
 *   deviceMemory         可缺失；有效范围 0.25 – 32，缺失时隐私内核用本机档位
 *   canvas               'noise' = 噪声模式；缺失 = 自然模式
 *   gpu                  'real' = 真实显卡（--disable-spoofing 末尾加 gpu）| 'seed' = 按种子档案；缺失 = seed。
 *                        macOS / Linux 平台只能缺失或 seed。新建时 windows / 本机平台默认 real，macOS / Linux 不写
 *   fullVersion          'engine' = 完整版本号与内核一致（品牌为 Chrome 时传 --fingerprint-brand-version）| 'seed'；缺失 = seed。新建默认 engine
 *   localProxy           'http://127.0.0.1:端口' 或 'socks5://127.0.0.1:端口'（1 – 65535）；缺失 = 跟随系统代理 / TUN。
 *                        有它时启动前先检查端口，没在监听就拒绝打开（PROXY_DOWN，失效即断网），通过后传 --proxy-server
 *   remoteProxy          自己的代理：'http://主机:端口'、'https://…' 或 'socks5://…'（主机是域名、IPv4 或 [IPv6]，不能带账号密码）；缺失 = 不用。
 *                        不能和 localProxy 同时设。打开时先由本机的转发程序登录它，登录不上就拒绝打开（PROXY_DOWN，失效即断网）；
 *                        浏览器的 --proxy-server 是转发程序在 127.0.0.1 上临时分配的端口
 *   remoteProxyUser      代理账号，可缺失；最多 255 个字节，不能有冒号
 *   remoteProxyPassword  代理密码，只写不读：createProfile / updateProfile / checkProxy 传明文，存下来的是 Windows 为当前用户加密的值，
 *                        任何函数都不返回它，也不导出。去掉账号时一起删掉，去掉 remoteProxy 时账号密码一起删掉
 *   hasRemoteProxyPassword  有没有存代理密码（不在 JSON 里）
 *   exit                 上次「检测代理」看到的出口 { ip, country, region, city, org, timezone, checkedAt }（profiles\<名称>\exit.json）；
 *                        没检测过、或那以后换了代理时为 null。country 是两个大写字母的代码，其余文字没有时为 ''
 *   requireProxy         布尔，缺失 = false；只在没有 localProxy、remoteProxy 时生效：既没有能挡住直连的系统代理（覆盖 HTTPS、没有 PAC、例外列表
 *                        没有单独的 *），也没有接管外网路由、IPv6 不绕过的 TUN 时拒绝打开（NO_PROXY）。PAC 不算（脚本可能返回 DIRECT）；
 *                        规则见 util.js FP.directRisk / FP.requireProxyBlock（fp.ps1 Get-FpDirectRisk）
 *   engine               固定使用的内核目录名（rules.js ENGINE_IDS 之一）；缺失或 '' = 自动（与 fp.ps1 的选择顺序相同）。
 *                        固定的内核不存在时拒绝打开（ENGINE_MISSING），不会换用别的内核
 *   group                分组：去首尾空白后 1 – 32 个字符，不含控制字符；启动器不读
 *   note                 备注：最多 500 个字符，控制字符只允许换行（\r\n 存成 \n）；启动器不读
 *   created              可缺失（旧环境）；'yyyy-MM-dd HH:mm:ss'
 *   其他键               例如旧版的 proxy（常带账号密码）、未知键：不返回，原样留在文件里，启动器永远不读（README“保留但不再应用”）
 *   running              该环境是否有浏览器进程（启动器按进程命令行里的 --user-data-dir 判断）
 *   lastLaunched         上次成功打开的毫秒时间戳（profiles\<名称>\state.json）；没有记录（从没用新版打开过）为 null
 *   lastEngine           上次打开用的内核 id（同一个 state.json）；没有记录为 null
 *   derived              { hardwareConcurrency, textContrast, textGamma }：对应字段缺失时启动器按种子派生的值
 *                        （fp.ps1 Get-DerivedConcurrency / Get-DerivedTextParams，按本机线程数，与平台无关）；种子无效时都为 null
 *   configError          只在 fingerprint.json 读不了（不是合法 JSON 或不是对象）时出现：读取错误的说明；此时没有配置字段
 *
 * ── Overview（getOverview）──
 *   { version,                                     启动器的版本号（fp.ps1 $FpVersion）
 *     installDir, profilesDir,
 *     machine: { cpuThreads, memoryBucket,
 *                uiLanguage,                       Windows 界面语言，例如 'zh-CN'（InstalledUICulture）
 *                gpus: [{ name, pnpDeviceId }] },  本机显卡（Win32_VideoController，只读），读不到时为 []
 *     engine: { id, label, naturalMode, version? }（按 fp.ps1 的顺序取第一个存在的内核，即“自动”时用的内核；没有内核时为 null）,
 *     network }
 * ── Network（getOverview().network / runNetworkCheck，对应 fp.ps1 Get-NetworkProxySummary，只读）──
 *   { checkedAt,                                   毫秒时间戳
 *     systemProxy: { enabled, server, socks, pac,  enabled = ProxyEnable 且 ProxyServer 非空；server 为 ProxyServer 原文；
 *                    coversHttps, bypassAll,       socks = 开着系统代理且含 socks= 条目；pac = AutoConfigURL 原文，没有为 ''；
 *                    autoDetect },                 coversHttps = 开着系统代理，且 ProxyServer 不含 =（一个代理管所有协议）或有 https= / socks=
 *                                                  条目；bypassAll = 开着系统代理，且例外列表 ProxyOverride 里有单独的 *（这两项摘要缺字段时
 *                                                  为 null）；autoDetect = Windows「自动检测设置」（WPAD）开着没有，读不了为 null，只用于说明
 *     tun: { detected, adapter, routed,            按名称识别的常见 TUN / VPN 网卡，多张时 adapter 用“, ”连接；routed = 104.16.0.1、
 *            routeError },                         151.101.0.1、52.84.0.1、172.217.0.1 的出口网卡都是 TUN（Tailscale、ZeroTier 这类组网 VPN
 *                                                  常驻却不接管，为 false；摘要缺字段时为 null）；routeError = 查不了路由的原因（例如 Find-NetRoute
 *                                                  不可用），没有为 ''。coversHttps、bypassAll、routed 有一个为 null 时 FP.directRisk 只给“摘要不完整”
 *     ipv6: { bypassesTun, adapter } }             只在有 TUN 时检查：IPv6 默认路由走有公网地址的物理网卡、没有经过 TUN
 *   可能直连的原因见 util.js 的 FP.directRisk（fp.ps1 Get-FpDirectRisk），提醒见 FP.networkWarnings（Get-ConsistencyWarnings）；
 *   设了 localProxy 的环境不出这类提醒。
 * ── Engines（listEngines）──
 *   { engines: [{ id, label, exists, naturalMode, features: string[],
 *                 version,                          内核版本（<版本>.manifest 文件名或 chrome.exe 的 ProductVersion），取不到为 null
 *                 check,                            'ok'（清单相符：只核对内核名称、配方和 chrome.dll 大小，不核对文件内容）|
 *                                                   'unverified'（旧构建，没有 fp-engine.json）| 'mismatch'（清单与目录不符，拒绝启动）；不存在时为 null。
 *                                                   原版内核（chromium）不是 repair_canvas.py 构建的，本来就没有清单：'unverified'，界面显示“原版内核”
 *                 pinned }],                        固定到这个内核的环境数
 *     version?,                                     当前（自动）内核的版本；engines 按启动器的选择顺序排列，第一个是最新内核
 *     build,                                        在本机构建最新内核（buildEngine）的进度：null（这次运行没有构建过）或
 *                                                   { state: 'running' | 'done' | 'failed', percent: 0 – 100, message }；message 只在失败时有内容
 *     buildBlock }                                  现在不能在本机构建最新内核的原因（没有原版内核、版本不对等）；能构建、正在构建或已经装好时为 ''
 * ── Choices（getChoices）──
 *   { timezones: string[],   内核认识的时区（data/timezones.txt，区分大小写）
 *     locales: string[],     自动选出的内核 locales 目录里的语言包名（不含 .pak）
 *     brands: ['Chrome', 'Edge', ''] }
 *
 * ── 函数（全部返回 Promise）──
 *   getOverview()                    → Overview
 *   listProfiles()                   → Profile[]
 *   listRunning()                    → string[]：正在运行的环境名（开销小，供轮询）
 *   getChoices()                     → Choices
 *   createProfile(fields)            → Profile。fields：{ name, seed, platform, brand, timezone, lang, canvas?: 'noise',
 *                                      hardwareConcurrency?, textContrast?, textGamma?, deviceMemory?, gpu?, fullVersion?, engine?,
 *                                      localProxy?, remoteProxy?, remoteProxyUser?, remoteProxyPassword?, requireProxy?, group?, note? }。没给的 CPU / 文字参数由启动器按种子生成
 *                                      （fp.ps1 New-Concurrency / New-TextParams，避开其他环境在用的文字参数）；没给 gpu 时
 *                                      windows / 本机平台写 real，没给 fullVersion 时写 engine；platform 缺失按 windows、brand 缺失按 Chrome
 *   updateProfile(name, patch)       → Profile。局部修改：patch 里出现的键覆盖，值为 null 的键删除（canvas 设为 null 即自然模式），
 *                                      undefined 视为没出现；其他键（包括 proxy 等未知键）原样保留。不能改名（用 renameProfile）。
 *                                      数字字段、canvas、group、note、localProxy、remoteProxy 三项、engine 传 '' 等同 null。
 *                                      环境正在运行时拒绝（RUNNING），只有 group / note 的补丁例外（启动器不读这两个键）。
 *                                      换种子时不会自动重算 CPU / 文字参数：需要的话由调用方把 suggestIdentity 的结果一起放进 patch
 *                                      （fp.ps1 Reset-IdentityFields 只重算已保存的字段，没保存的继续按新种子派生）
 *   renameProfile(name, newName)     → Profile（新名字）。运行中拒绝（RUNNING）；新名过名称规则、不能与其他环境重名（不分大小写），
 *                                      错误以 ValidationError({ name }) 给出；只改大小写允许。浏览器数据随目录一起移动
 *   updateProfiles(names, patch)     → { updated: Profile[], failed: [{ name, code, message }] }：批量改分组 / 备注，patch 只允许 group、note；
 *                                      运行中的环境也能改
 *   createProfiles(template, opts)   → { created: Profile[], failed: [{ name, code, message }] }：批量新建。opts = { count（1 – 50）, namePrefix,
 *                                      startIndex（默认 1）}，名称为 <前缀><序号>（按 count 的位数补零）；template 只允许 platform、brand、
 *                                      timezone、lang、canvas、gpu、fullVersion、deviceMemory、group、note、engine、localProxy、requireProxy。
 *                                      先整体检查（名字不重、字段合法），有任何问题以 ValidationError 拒绝、一个都不建；
 *                                      全部通过才逐个创建，每个用随机种子、按种子生成并去重 CPU / 文字参数
 *   recycleProfiles(names)           → { recycled: string[], failed: [{ name, code, message }] }：移到 Windows 回收站（可还原，不提供彻底删除）；
 *                                      运行中的拒绝（RUNNING），不存在的为 NOT_FOUND；放不进回收站的（比回收站容量大、这个盘设成不进回收站）
 *                                      失败，什么都不删
 *   closeProfiles(names, opts?)      → { closed: string[], stillRunning: string[], notRunning: string[] }：给浏览器窗口发关闭消息
 *                                      （像点窗口的 ×，不强杀），等待退出。opts.timeoutMs 默认 8000、上限 30000；
 *                                      超时还在运行的（常见原因是网页弹出了离开确认框）列在 stillRunning；没在运行或不存在的列在 notRunning
 *   pinProfiles(names, engineId)     → { updated: Profile[], failed: [{ name, code, message }] }：把环境固定到某个内核，engineId 为 null 时改回自动；
 *                                      运行中的拒绝（RUNNING）
 *   exportProfiles(names)            → { fileName: 'fp-profiles-<yyyyMMdd-HHmmss>.json', content: JSON 文本 }：只含配置，界面负责下载。
 *                                      content = { format: 'fingerprint-browser.profiles', version: 1, exportedAt: 毫秒, engine: { id, version },
 *                                      profiles: [{ name, config }] }，config 只含白名单键（seed、platform、brand、timezone、lang、canvas、
 *                                      hardwareConcurrency、textContrast、textGamma、deviceMemory、gpu、fullVersion、engine、localProxy、
 *                                      requireProxy、remoteProxy、group、note、created），seed 写成 JSON 数字；没有代理的账号密码、旧 proxy、
 *                                      未知键和浏览器数据。
 *                                      值按导入的同一套规则检查，有无效的值（例如 localProxy 里写了账号密码）时整体失败（INVALID_CONFIG），不带出那个值
 *   importProfiles(text, opts)       → { created: Profile[], skipped: string[], failed: [{ name, message }] }。text 为导出文件的文本（≤ 60 KB）；
 *                                      opts = { onConflict: 'skip' | 'rename'（默认 skip）, identity: 'keep' | 'regenerate'（默认 regenerate：
 *                                      别人给的文件沿用种子就会与别人共用指纹，keep 只用于自己导出的备份）}。先检查 format / version /
 *                                      条目数（≤ 100）和全部字段，有错误以 ValidationError 拒绝、一个都不建（fields 的键形如 profiles[2].timezone）；
 *                                      重名按 onConflict 跳过或改成「名称 (2)」；identity = keep 时种子与现有环境相同的条目失败
 *                                      （同一个种子就是同一个指纹），regenerate 时换新种子并重新生成 CPU / 文字参数
 *   launchProfile(name, opts?)       → { name, warnings: string[] }。一次打开一个环境（fp.ps1 每次运行只启动一个）。opts 只允许
 *                                      url（http / https 网址，字符串或数组）或 check: true（打开离线体检页 check/index.html），二者互斥。
 *                                      warnings 对应 fp.ps1 的 Write-Warning。正在运行、配置无效、网址无效、固定的内核不在或清单不符、
 *                                      本机代理端口没在监听、按设置没检测到代理时拒绝，不会启动；成功后记录 lastLaunched / lastEngine
 *   checkLocalProxy(url)             → { listening, port, owner: { pid, name } | null }：只连 127.0.0.1 检查端口有没有程序在监听，
 *                                      owner 为监听它的进程（查不到时为 null）。url 先按 localProxy 规则检查，不合规时 ValidationError({ localProxy })
 *   checkProxy(target)               → { ip, country, region, city, org, timezone, checkedAt, ms, via, rotating, previous }：经代理看一次出口
 *                                      （只经代理查询 ipinfo.io 和 Cloudflare，网站看到的是代理的出口）。target 是 { name }（用这个环境保存的代理），
 *                                      或还没保存的 { name?, remoteProxy, remoteProxyUser?, remoteProxyPassword? } / { localProxy }；给了 name 和账号、
 *                                      没给密码时用保存的密码。ms 为登录代理的耗时；via 为先经过的系统代理（没有为 ''）；rotating = 两条连接看到的
 *                                      出口 IP 不同（每次连接都换出口的轮换代理），比不了时为 null；previous 为上次检测的出口（没有为 null）。
 *                                      检测的正是环境保存着的代理时记进 exit。连不上、登录不了时 PROXY_DOWN，message 说明原因
 *   openProfileFolder(name) / openProfilesFolder() / openInstallFolder() → { path }：在资源管理器中打开
 *   randomSeed()                     → 字符串，1 – 2147483646（与 fp.ps1 的 Get-Random 范围相同）
 *   suggestIdentity(seed, excludeName?) → { hardwareConcurrency, textContrast, textGamma }：新种子对应的值
 *                                      （New-Concurrency / New-TextParams；excludeName 为正在编辑的环境，不计入“在用”）。
 *                                      只有异步版本；种子无效时以 FP.ValidationError({ seed }) 拒绝
 *   runNetworkCheck()                → Network
 *   listEngines()                    → Engines
 *   buildEngine()                    → Engines：用安装目录里的原版内核在本机构建最新内核（fp-engine.ps1；只复制和打补丁，不联网），开始后立即
 *                                      返回，进度轮询 listEngines().build。正在构建时再调用只返回当前进度；已经装好时拒绝（INVALID_CONFIG），
 *                                      没有能用的原版内核时拒绝（ENGINE_MISSING）
 *   openReleasePage()                → { url }：用系统默认浏览器打开发布页。启动器自己不联网、不检查更新
 *   getSettings() / saveSettings(patch) → 界面设置（只存本机）
 *
 * ── 出错方式 ──
 *   字段校验失败：FP.ValidationError，fields 为 { 字段名: 提示 }，code 为 'INVALID_CONFIG'。
 *   其他失败：Error(message)，另带 code：'NOT_FOUND' | 'RUNNING' | 'INVALID_CONFIG' | 'INVALID_URL' |
 *   'PROXY_DOWN'（本机代理端口没在监听，或自己的代理登录不上）| 'NO_PROXY'（按设置没检测到代理不打开）| 'ENGINE_MISSING'（固定的内核不在）|
 *   'ENGINE_MISMATCH'（内核构建清单与目录不符）（真实数据层在成功的响应读不出来时
 *   抛 'BAD_RESPONSE'）。message 可直接给用户看。
 *
 * ── 接入真实启动器时的传输要求（已由 fp-ui.ps1 与 api.js 实现；这里只是说明，模拟层不涉及）──
 *   首选不开端口的进程内桥（例如 WebView2 的 chrome.webview.postMessage / host object）。若用本机 HTTP 接口：
 *   1. 只绑定 127.0.0.1（不要 localhost、0.0.0.0 或 +），端口随机。
 *   2. 每次启动生成 32 字节随机令牌，只通过启动界面的 URL 片段（#token=…）交给界面（片段不会发给服务器），不写日志、不落盘；
 *      界面读到后立即用 history.replaceState 把它从地址里去掉。每个请求必须在自定义请求头（例如 X-FP-Token）里带上，
 *      缺失或不符一律 401。自定义头会触发 CORS 预检，服务端从不批准预检，也从不返回任何 Access-Control-Allow-* 头。
 *   3. Host 必须正好是 127.0.0.1:<端口>（挡住 DNS 重绑定）；Origin 必须存在且等于界面自己的源 http://127.0.0.1:<端口>；否则 403。
 *   4. 只接受 Content-Type: application/json 的 POST，其他类型（text/plain、表单）一律 415：普通网页能发的“简单请求”都进不来。
 *   5. 响应加 Cache-Control: no-store、X-Content-Type-Options: nosniff。
 *   6. 服务端重新校验所有输入，不信任界面：环境名用 Test-ProfileName，且 GetFullPath(Join-Path $ProfilesDir $name)
 *      必须仍在 $ProfilesDir 下；网址用 fp.ps1 -Url 的同一条正则；种子、时区、语言、平台、品牌等沿用 fp.ps1 的校验。
 *   7. 出错统一返回 { error: { code, message, fields? } }，界面侧的请求函数据此抛出 FP.ValidationError 或带 code 的 Error。
 */
(function () {
  'use strict';
  const FP = (window.FP = window.FP || {});
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const clone = (v) => JSON.parse(JSON.stringify(v));
  const MIN = 60e3, HOUR = 60 * MIN, DAY = 24 * HOUR;

  const { ValidationError } = FP; // 字段规则和校验错误在 rules.js
  const R = FP.rules;
  const fail = (code, message) => Object.assign(new Error(message), { code });
  const isStr = (v) => typeof v === 'string';
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

  // ---- 本机、内核与网络（虚构的示例数据） ----
  const INSTALL_DIR = 'D:\\fingerprint-chromium';
  const PROFILES_DIR = `${INSTALL_DIR}\\profiles`;
  // 双显卡笔记本：核显 + 独显
  const machine = {
    cpuThreads: 32, memoryBucket: 32, uiLanguage: 'zh-CN',
    gpus: [
      { name: 'Intel(R) UHD Graphics', pnpDeviceId: 'PCI\\VEN_8086&DEV_A788&SUBSYS_3C6417AA&REV_04\\3&11583659&0&10' },
      { name: 'NVIDIA GeForce RTX 4060 Laptop GPU', pnpDeviceId: 'PCI\\VEN_10DE&DEV_28E0&SUBSYS_3C6417AA&REV_A1\\4&2E3A8C59&0&0008' },
    ],
  };
  const engineVersion = '150.0.7871.186';
  const engines = [
    { id: 'chromium-privacy-150', label: '150 隐私内核', exists: true, naturalMode: true, version: engineVersion, check: 'ok',
      features: ['Canvas 修复', 'CJK 字体过滤', '自带字体不随机隐藏', '系统界面字体', '语音按语言过滤'] },
    { id: 'chromium-canvas-font-fixed-150', label: '150 修复内核（Canvas + CJK 字体）', exists: false, naturalMode: false, version: null, check: null,
      features: ['Canvas 修复', 'CJK 字体过滤'] },
    // 旧版构建，没有 fp-engine.json：照常启动，内核页显示“未验证”
    { id: 'chromium-canvas-fixed-150', label: '150 修复内核（Canvas）', exists: true, naturalMode: false, version: engineVersion, check: 'unverified',
      features: ['Canvas 修复'] },
    // 原版内核不是 repair_canvas.py 构建的，没有 fp-engine.json（真实启动器同样报 unverified）
    { id: 'chromium', label: '原版内核（Canvas 伪装禁用）', exists: true, naturalMode: false, version: engineVersion, check: 'unverified', features: [] },
  ];
  // 在本机构建最新内核：{ started, ms, error }；进度按时间算，跑完才出现目录
  let build = null;
  function buildData() {
    const e = engines[0];
    if (!build) return null;
    if (build.error) return { state: 'failed', percent: 60, message: build.error };
    const percent = Math.floor(((Date.now() - build.started) / build.ms) * 100);
    if (percent < 100) return { state: 'running', percent: Math.min(99, percent), message: '' };
    if (!build.done) { build.done = true; Object.assign(e, { exists: true, version: engineVersion, check: 'ok' }); }
    return { state: 'done', percent: 100, message: '' };
  }

  // 系统代理开着（HTTP / 混合端口，一个地址管所有协议），TUN 也开着，IPv6 走物理网卡没经过 TUN：
  // 系统代理能挡住直连（FP.directRisk 为空），开着系统代理时 IPv6 不需要提醒，所以这里没有网络提醒。
  // Windows 默认开着「自动检测设置」：网络页只作说明，不算风险。
  const NETWORKS = {
    default: {
      systemProxy: { enabled: true, server: '127.0.0.1:7890', socks: false, pac: '', coversHttps: true, bypassAll: false, autoDetect: true },
      tun: { detected: true, adapter: 'Mihomo', routed: true, routeError: '' },
      ipv6: { bypassesTun: true, adapter: 'WLAN' },
    },
    // 只开着 Tailscale：组网 VPN 不接管访问外网的路由，跟随系统的环境会直连
    tailscale: {
      systemProxy: { enabled: false, server: '', socks: false, pac: '', coversHttps: false, bypassAll: false, autoDetect: true },
      tun: { detected: true, adapter: 'Tailscale', routed: false, routeError: '' },
      ipv6: { bypassesTun: false, adapter: '' },
    },
    // 只有 PAC：脚本可能对网站返回 DIRECT
    pac: {
      systemProxy: { enabled: false, server: '', socks: false, pac: 'http://127.0.0.1:7890/pac', coversHttps: false, bypassAll: false, autoDetect: true },
      tun: { detected: false, adapter: '', routed: false, routeError: '' },
      ipv6: { bypassesTun: false, adapter: '' },
    },
    // 系统代理加 PAC：Chromium 先按 PAC 走
    'proxy-pac': {
      systemProxy: { enabled: true, server: '127.0.0.1:7890', socks: false, pac: 'http://192.168.1.1/proxy.pac', coversHttps: true, bypassAll: false, autoDetect: false },
      tun: { detected: false, adapter: '', routed: false, routeError: '' },
      ipv6: { bypassesTun: false, adapter: '' },
    },
    // 按协议的系统代理只有 http=：HTTPS 网站直连
    'http-only': {
      systemProxy: { enabled: true, server: 'http=127.0.0.1:7890', socks: false, pac: '', coversHttps: false, bypassAll: false, autoDetect: false },
      tun: { detected: false, adapter: '', routed: false, routeError: '' },
      ipv6: { bypassesTun: false, adapter: '' },
    },
    // TUN 开着但查不了路由表
    'route-error': {
      systemProxy: { enabled: false, server: '', socks: false, pac: '', coversHttps: false, bypassAll: false, autoDetect: null },
      tun: { detected: true, adapter: 'Clash', routed: false, routeError: 'Find-NetRoute 不可用' },
      ipv6: { bypassesTun: false, adapter: '' },
    },
    // 什么都没有
    none: {
      systemProxy: { enabled: false, server: '', socks: false, pac: '', coversHttps: false, bypassAll: false, autoDetect: false },
      tun: { detected: false, adapter: '', routed: false, routeError: '' },
      ipv6: { bypassesTun: false, adapter: '' },
    },
  };
  let network = { checkedAt: Date.now() - 4 * MIN, ...clone(NETWORKS.default) };
  // 本机正在监听的端口：端口 → 进程（null 表示在监听但查不到进程）
  const listening = new Map([
    [7890, { pid: 10464, name: 'verge-mihomo.exe' }],
    [7891, { pid: 10464, name: 'verge-mihomo.exe' }],
    [10808, null],
  ]);

  // 内核认识的时区（data/timezones.txt）：Intl.supportedValuesOf('timeZone') 的 418 个，加上在内核里逐个验证过的 UTC 和常见别名
  const TZ_KERNEL = {
    Africa: 'Abidjan Accra Addis_Ababa Algiers Asmera Bamako Bangui Banjul Bissau Blantyre Brazzaville Bujumbura Cairo Casablanca Ceuta Conakry Dakar ' +
      'Dar_es_Salaam Djibouti Douala El_Aaiun Freetown Gaborone Harare Johannesburg Juba Kampala Khartoum Kigali Kinshasa Lagos Libreville Lome ' +
      'Luanda Lubumbashi Lusaka Malabo Maputo Maseru Mbabane Mogadishu Monrovia Nairobi Ndjamena Niamey Nouakchott Ouagadougou Porto-Novo Sao_Tome ' +
      'Tripoli Tunis Windhoek',
    America: 'Adak Anchorage Anguilla Antigua Araguaina Argentina/La_Rioja Argentina/Rio_Gallegos Argentina/Salta Argentina/San_Juan Argentina/San_Luis ' +
      'Argentina/Tucuman Argentina/Ushuaia Aruba Asuncion Bahia Bahia_Banderas Barbados Belem Belize Blanc-Sablon Boa_Vista Bogota Boise ' +
      'Buenos_Aires Cambridge_Bay Campo_Grande Cancun Caracas Catamarca Cayenne Cayman Chicago Chihuahua Ciudad_Juarez Coral_Harbour Cordoba ' +
      'Costa_Rica Coyhaique Creston Cuiaba Curacao Danmarkshavn Dawson Dawson_Creek Denver Detroit Dominica Edmonton Eirunepe El_Salvador ' +
      'Fort_Nelson Fortaleza Glace_Bay Godthab Goose_Bay Grand_Turk Grenada Guadeloupe Guatemala Guayaquil Guyana Halifax Havana Hermosillo ' +
      'Indiana/Knox Indiana/Marengo Indiana/Petersburg Indiana/Tell_City Indiana/Vevay Indiana/Vincennes Indiana/Winamac Indianapolis Inuvik ' +
      'Iqaluit Jamaica Jujuy Juneau Kentucky/Monticello Kralendijk La_Paz Lima Los_Angeles Louisville Lower_Princes Maceio Managua Manaus Marigot ' +
      'Martinique Matamoros Mazatlan Mendoza Menominee Merida Metlakatla Mexico_City Miquelon Moncton Monterrey Montevideo Montserrat Nassau ' +
      'New_York Nome Noronha North_Dakota/Beulah North_Dakota/Center North_Dakota/New_Salem Ojinaga Panama Paramaribo Phoenix Port-au-Prince ' +
      'Port_of_Spain Porto_Velho Puerto_Rico Punta_Arenas Rankin_Inlet Recife Regina Resolute Rio_Branco Santarem Santiago Santo_Domingo Sao_Paulo ' +
      'Scoresbysund Sitka St_Barthelemy St_Johns St_Kitts St_Lucia St_Thomas St_Vincent Swift_Current Tegucigalpa Thule Tijuana Toronto Tortola ' +
      'Vancouver Whitehorse Winnipeg Yakutat',
    Antarctica: 'Casey Davis DumontDUrville Macquarie Mawson McMurdo Palmer Rothera Syowa Troll Vostok',
    Arctic: 'Longyearbyen',
    Asia: 'Aden Almaty Amman Anadyr Aqtau Aqtobe Ashgabat Atyrau Baghdad Bahrain Baku Bangkok Barnaul Beirut Bishkek Brunei Calcutta Chita Colombo ' +
      'Damascus Dhaka Dili Dubai Dushanbe Famagusta Gaza Hebron Hong_Kong Hovd Irkutsk Jakarta Jayapura Jerusalem Kabul Kamchatka Karachi Katmandu ' +
      'Khandyga Krasnoyarsk Kuala_Lumpur Kuching Kuwait Macau Magadan Makassar Manila Muscat Nicosia Novokuznetsk Novosibirsk Omsk Oral Phnom_Penh ' +
      'Pontianak Pyongyang Qatar Qostanay Qyzylorda Rangoon Riyadh Saigon Sakhalin Samarkand Seoul Shanghai Singapore Srednekolymsk Taipei Tashkent ' +
      'Tbilisi Tehran Thimphu Tokyo Tomsk Ulaanbaatar Urumqi Ust-Nera Vientiane Vladivostok Yakutsk Yekaterinburg Yerevan',
    Atlantic: 'Azores Bermuda Canary Cape_Verde Faeroe Madeira Reykjavik South_Georgia St_Helena Stanley',
    Australia: 'Adelaide Brisbane Broken_Hill Darwin Eucla Hobart Lindeman Lord_Howe Melbourne Perth Sydney',
    Europe: 'Amsterdam Andorra Astrakhan Athens Belgrade Berlin Bratislava Brussels Bucharest Budapest Busingen Chisinau Copenhagen Dublin Gibraltar ' +
      'Guernsey Helsinki Isle_of_Man Istanbul Jersey Kaliningrad Kiev Kirov Lisbon Ljubljana London Luxembourg Madrid Malta Mariehamn Minsk Monaco ' +
      'Moscow Oslo Paris Podgorica Prague Riga Rome Samara San_Marino Sarajevo Saratov Simferopol Skopje Sofia Stockholm Tallinn Tirane Ulyanovsk ' +
      'Vaduz Vatican Vienna Vilnius Volgograd Warsaw Zagreb Zurich',
    Indian: 'Antananarivo Chagos Christmas Cocos Comoro Kerguelen Mahe Maldives Mauritius Mayotte Reunion',
    Pacific: 'Apia Auckland Bougainville Chatham Easter Efate Enderbury Fakaofo Fiji Funafuti Galapagos Gambier Guadalcanal Guam Honolulu Kiritimati ' +
      'Kosrae Kwajalein Majuro Marquesas Midway Nauru Niue Norfolk Noumea Pago_Pago Palau Pitcairn Ponape Port_Moresby Rarotonga Saipan Tahiti ' +
      'Tarawa Tongatapu Truk Wake Wallis',
  };
  const TZ_EXTRA = ('Africa/Asmara America/Argentina/Buenos_Aires America/Argentina/Catamarca America/Argentina/Cordoba America/Argentina/Jujuy ' +
    'America/Argentina/Mendoza America/Atikokan America/Atka America/Ensenada America/Fort_Wayne America/Indiana/Indianapolis ' +
    'America/Kentucky/Louisville America/Knox_IN America/Montreal America/Nuuk America/Virgin Asia/Ashkhabad Asia/Chongqing ' +
    'Asia/Chungking Asia/Dacca Asia/Harbin Asia/Ho_Chi_Minh Asia/Istanbul Asia/Kathmandu Asia/Kolkata Asia/Macao Asia/Tel_Aviv ' +
    'Asia/Thimbu Asia/Ujung_Pandang Asia/Ulan_Bator Asia/Yangon Atlantic/Faroe Australia/ACT Australia/Canberra Australia/LHI ' +
    'Australia/NSW Australia/North Australia/Queensland Australia/South Australia/Tasmania Australia/Victoria Australia/West ' +
    'Brazil/Acre Brazil/DeNoronha Brazil/East Brazil/West Canada/Atlantic Canada/Central Canada/Eastern Canada/Mountain ' +
    'Canada/Newfoundland Canada/Pacific Canada/Saskatchewan Canada/Yukon Chile/Continental Chile/EasterIsland Cuba Egypt Eire ' +
    'Etc/GMT+1 Etc/GMT+10 Etc/GMT+11 Etc/GMT+12 Etc/GMT+2 Etc/GMT+3 Etc/GMT+4 Etc/GMT+5 Etc/GMT+6 Etc/GMT+7 Etc/GMT+8 Etc/GMT+9 ' +
    'Etc/GMT-1 Etc/GMT-10 Etc/GMT-11 Etc/GMT-12 Etc/GMT-13 Etc/GMT-14 Etc/GMT-2 Etc/GMT-3 Etc/GMT-4 Etc/GMT-5 Etc/GMT-6 Etc/GMT-7 ' +
    'Etc/GMT-8 Etc/GMT-9 Etc/UTC Europe/Belfast Europe/Kyiv Europe/Nicosia GB GB-Eire Hongkong Iceland Iran Israel Jamaica Japan ' +
    'Libya Mexico/BajaNorte Mexico/BajaSur Mexico/General NZ NZ-CHAT Navajo PRC Pacific/Chuuk Pacific/Kanton Pacific/Pohnpei ' +
    'Pacific/Samoa Pacific/Yap Poland Portugal ROC ROK Turkey US/Alaska US/Aleutian US/Arizona US/Central US/East-Indiana US/Eastern ' +
    'US/Hawaii US/Indiana-Starke US/Michigan US/Mountain US/Pacific US/Samoa UTC W-SU').split(' ');
  const TIMEZONES = Object.entries(TZ_KERNEL).flatMap(([region, names]) => names.split(' ').map((n) => `${region}/${n}`))
    .concat(TZ_EXTRA).sort();
  // 内核 locales 目录里的语言包（150.0.7871.186）
  const LOCALES = ('ar bg bn ca cs da de el en-GB en-US es-419 es et fi fil fr gu he hi hr hu id it ja kn ko lt lv ml mr ms nb nl pl ' +
    'pt-BR pt-PT ro ru sk sl sr sv ta te th tr uk vi zh-CN zh-TW').split(' ');

  // ---- 示例环境：cfg 是 fingerprint.json 的原文，state 是 state.json（没打开过就没有），stubborn = 关窗口时网页弹出离开确认框 ----
  const now = Date.now();
  const stateOf = (ago, engine = 'chromium-privacy-150') => ({ lastLaunched: now - ago, engine, engineVersion });
  let store = [
    { name: '美区-日常', running: true, state: stateOf(2 * HOUR), cfg: { seed: '48213907', platform: 'windows', brand: 'Chrome',
      timezone: 'America/New_York', lang: 'en-US', hardwareConcurrency: 8, textContrast: 0.66, textGamma: 1.6, gpu: 'real', fullVersion: 'engine',
      localProxy: 'socks5://127.0.0.1:7891', group: '美国店铺', note: '主账号：每天上午登录一次，只处理订单。', created: '2026-11-02 09:14:22' } },
    // 与「美区-日常」用同一个本机代理端口（共用出口）
    { name: '美西-工作', running: false, state: stateOf(26 * HOUR), cfg: { seed: '73120458', platform: 'windows', brand: 'Chrome',
      timezone: 'America/Los_Angeles', lang: 'en-US', hardwareConcurrency: 12, textContrast: 0.81, textGamma: 1.85, gpu: 'real', fullVersion: 'engine',
      localProxy: 'socks5://127.0.0.1:7891', group: '美国店铺', created: '2026-11-05 20:41:03' } },
    // 按种子的显卡档案（与本机独显同厂商）；没检测到代理就不打开
    { name: '日区-测试', running: false, state: stateOf(5 * DAY), cfg: { seed: '20931177', platform: 'windows', brand: 'Chrome',
      timezone: 'Asia/Tokyo', lang: 'ja-JP', hardwareConcurrency: 16, textContrast: 0.52, textGamma: 1.35, gpu: 'seed', fullVersion: 'seed',
      requireProxy: true, group: '测试', created: '2026-11-09 11:02:47' } },
    { name: '英区-备用', running: true, stubborn: true, state: stateOf(3 * DAY), cfg: { seed: '66410293', platform: 'macos', brand: 'Chrome',
      timezone: 'Europe/London', lang: 'en-GB', textContrast: 0.74, textGamma: 2.05, fullVersion: 'engine', group: '欧洲', created: '2026-11-12 16:30:10' } },
    // 与「美区-日常」的文字参数相同（文字参数重复）；旧环境，没有新字段
    { name: '新加坡-日常', running: false, cfg: { seed: '39582014', platform: 'windows', brand: 'Chrome', timezone: 'Asia/Singapore', lang: 'en-US',
      hardwareConcurrency: 8, textContrast: 0.66, textGamma: 1.6, created: '2026-11-20 08:55:31' } },
    // 手改过的配置：平台首字母大写（fp.ps1 启动时转小写，照常可用）；固定在 Canvas 修复内核上
    { name: '德区-研究', running: false, state: stateOf(9 * DAY, 'chromium-canvas-fixed-150'), cfg: { seed: '58101736', platform: 'Windows', brand: 'Chrome',
      timezone: 'Europe/Berlin', lang: 'de-DE', hardwareConcurrency: 16, textContrast: 0.9, textGamma: 1.55, engine: 'chromium-canvas-fixed-150',
      group: '研究', note: '固定在 Canvas 修复内核上，用来对比字体差异。\n不要换种子。', created: '2026-11-24 13:12:09' } },
    { name: '加区-备用', running: false, cfg: { seed: '11829460', platform: 'linux', brand: 'Chrome', timezone: 'America/Toronto', lang: 'en-CA',
      hardwareConcurrency: 8, textContrast: 0.47, textGamma: 1.9, created: '2026-12-01 10:20:00' } },
    { name: '芝加哥-旧环境', running: false, cfg: { seed: '90412236', platform: 'windows', brand: 'Chrome', timezone: 'America/Chicago', lang: 'en-US',
      hardwareConcurrency: 12, textContrast: 0.58, textGamma: 1.7, canvas: 'noise', created: '2026-10-18 19:44:51' } },
    // Edge 品牌；本机代理用 HTTP 混合端口
    { name: '澳区-日常', running: false, state: stateOf(50 * MIN), cfg: { seed: '31770925', platform: 'windows', brand: 'Edge',
      timezone: 'Australia/Sydney', lang: 'en-AU', hardwareConcurrency: 6, textContrast: 0.95, textGamma: 1.25, gpu: 'real', fullVersion: 'engine',
      localProxy: 'http://127.0.0.1:7890', group: '澳洲', created: '2026-12-10 07:03:18' } },
    // 自己的代理：带账号密码的住宅代理；检测过，出口在纽约，时区却是洛杉矶
    { name: '美西-住宅代理', running: false, state: stateOf(4 * HOUR), cfg: { seed: '55120934', platform: 'windows', brand: 'Chrome',
      timezone: 'America/Los_Angeles', lang: 'en-US', hardwareConcurrency: 8, textContrast: 0.83, textGamma: 1.3, gpu: 'real', fullVersion: 'engine',
      remoteProxy: 'http://gate.example-proxy.com:7000', remoteProxyUser: 'customer-shop01-cc-us-session-a81f', remoteProxyPassword: 'dpapi:mock',
      group: '美国店铺', created: '2026-12-20 10:11:12' },
    exitKey: 'http://gate.example-proxy.com:7000|customer-shop01-cc-us-session-a81f', exit: { ip: '203.0.113.24', country: 'US', region: 'New York', city: 'New York', org: 'AS7018 AT&T Enterprises, LLC', timezone: 'America/New_York', checkedAt: now - 3 * HOUR } },
    // 静态住宅 IP，SOCKS5；密码不对（打开和检测都会失败）
    { name: '日区-住宅代理', running: false, cfg: { seed: '77401266', platform: 'windows', brand: 'Chrome', timezone: 'Asia/Tokyo', lang: 'ja-JP',
      hardwareConcurrency: 12, textContrast: 0.49, textGamma: 1.75, gpu: 'real', fullVersion: 'engine', remoteProxy: 'socks5://198.51.100.40:1080',
      remoteProxyUser: 'expired', remoteProxyPassword: 'dpapi:mock', created: '2026-12-21 18:30:00' } },
    // 不指定平台和品牌（不传 --fingerprint-platform / --fingerprint-brand）；语言与本机界面同为中文
    { name: '港区-临时', running: false, cfg: { seed: '7305518', platform: '', brand: '', timezone: 'Asia/Hong_Kong', lang: 'zh-HK',
      hardwareConcurrency: 12, textContrast: 0.71, textGamma: 1.45, created: '2026-09-28 22:10:05' } },
    // 旧环境：没有 CPU、文字参数和创建时间（启动器按种子派生），还留着旧版的 proxy 字段
    { name: '店铺A', running: true, state: stateOf(40 * MIN), cfg: { seed: '424242', platform: 'windows', brand: 'Chrome', timezone: 'America/New_York',
      lang: 'en-US', proxy: 'http://127.0.0.1:7890' } },
    // 固定到没有安装的内核（打开时 ENGINE_MISSING）
    { name: '店铺B', running: false, cfg: { seed: '61205871', platform: 'windows', brand: 'Chrome', timezone: 'America/New_York', lang: 'en-US',
      hardwareConcurrency: 8, textContrast: 0.44, textGamma: 2.15, gpu: 'real', fullVersion: 'engine', engine: 'chromium-canvas-font-fixed-150',
      group: '美国店铺', created: '2026-12-12 15:40:02' } },
    // 旧环境：用 fp.ps1 -Seed 写入的大种子（超过 2^53）；手改成了内核不识别的品牌
    { name: 'Account A', running: false, cfg: { seed: '9007199254740993', platform: 'windows', brand: 'Opera', timezone: 'Europe/Paris', lang: 'fr-FR' } },
    // 手改配置时拼错了时区：内核不认识，启动器拒绝打开
    { name: '测试-拼错时区', running: false, cfg: { seed: '83306127', platform: 'windows', brand: 'Chrome', timezone: 'America/NewYork', lang: 'en-US',
      hardwareConcurrency: 8, textContrast: 0.62, textGamma: 1.95, gpu: 'real', fullVersion: 'engine', created: '2026-12-15 21:08:44' } },
  ];

  const find = (name) => store.find((e) => e.name === name);
  const z2 = (n) => String(n).padStart(2, '0');
  const stamp = (d = new Date()) => `${d.getFullYear()}-${z2(d.getMonth() + 1)}-${z2(d.getDate())} ${z2(d.getHours())}:${z2(d.getMinutes())}:${z2(d.getSeconds())}`;
  const fileStamp = (d = new Date()) => `${d.getFullYear()}${z2(d.getMonth() + 1)}${z2(d.getDate())}-${z2(d.getHours())}${z2(d.getMinutes())}${z2(d.getSeconds())}`;
  const isNoise = (v) => isStr(v) && v.toLowerCase() === 'noise';
  const randomSeed = () => String(1 + Math.floor(Math.random() * 2147483646));

  // ---- 按种子派生：与 fp.ps1 相同的算法（Get-SeedHash = SHA-256("$seed|$salt") 前 4 字节按小端读） ----
  const SHA_K = Uint32Array.from([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2]);
  const SHA_H = [0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
  const rotr = (x, n) => (x >>> n) | (x << (32 - n));
  function sha256(text) {
    const bytes = new TextEncoder().encode(text);
    const size = Math.ceil((bytes.length + 9) / 64) * 64;
    const buf = new Uint8Array(size);
    buf.set(bytes);
    buf[bytes.length] = 0x80;
    const view = new DataView(buf.buffer);
    view.setUint32(size - 4, bytes.length * 8); // 输入只有几十字节，长度的高 32 位为 0
    const hash = Uint32Array.from(SHA_H);
    const w = new Uint32Array(64); // Uint32Array 赋值时自动按 2^32 取模
    for (let off = 0; off < size; off += 64) {
      for (let i = 0; i < 64; i++) {
        if (i < 16) { w[i] = view.getUint32(off + i * 4); continue; }
        const x = w[i - 15], y = w[i - 2];
        w[i] = (rotr(x, 7) ^ rotr(x, 18) ^ (x >>> 3)) + (rotr(y, 17) ^ rotr(y, 19) ^ (y >>> 10)) + w[i - 16] + w[i - 7];
      }
      let [a, b, c, d, e, f, g, h] = hash;
      for (let i = 0; i < 64; i++) {
        const t1 = (h + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + SHA_K[i] + w[i]) | 0;
        const t2 = ((rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) | 0;
        h = g; g = f; f = e; e = (d + t1) | 0; d = c; c = b; b = a; a = (t1 + t2) | 0;
      }
      hash[0] += a; hash[1] += b; hash[2] += c; hash[3] += d; hash[4] += e; hash[5] += f; hash[6] += g; hash[7] += h;
    }
    return hash;
  }
  function seedHash(seed, salt) {
    const x = sha256(`${seed}|${salt}`)[0];
    return ((x & 0xff) << 24 | (x >>> 8 & 0xff) << 16 | (x >>> 16 & 0xff) << 8 | x >>> 24) >>> 0;
  }

  const CONTRAST = Array.from({ length: 61 }, (_, i) => Math.round((0.4 + 0.01 * i) * 100) / 100);
  const GAMMA = Array.from({ length: 21 }, (_, i) => Math.round((1.2 + 0.05 * i) * 100) / 100);
  const CPU_VALUES = [4, 6, 8, 12, 16, 20, 24, 32];
  const CPU_WEIGHTS = [12, 5, 30, 18, 22, 5, 4, 4];
  const fmt = (v) => String(Math.round(v * 100) / 100); // Format-Number（'0.##'）

  function cpuChoices() {
    const c = CPU_VALUES.filter((v) => v <= machine.cpuThreads);
    return c.length ? c : [machine.cpuThreads];
  }
  /** Get-DerivedConcurrency：内核按种子给的值，少见值就近改为常见值 */
  function derivedConcurrency(seed) {
    const choices = cpuChoices();
    const upstream = (Number(BigInt(seed) % 13n) + 4) * 2;
    if (choices.includes(upstream)) return upstream;
    return choices.reduce((best, c) => (Math.abs(c - upstream) < Math.abs(best - upstream) ? c : best), choices[0]);
  }
  /** New-Concurrency：新种子按常见值的权重抽取 */
  function newConcurrency(seed) {
    const total = CPU_VALUES.reduce((s, v, i) => (v <= machine.cpuThreads ? s + CPU_WEIGHTS[i] : s), 0);
    if (total <= 0) return cpuChoices()[0];
    let pick = seedHash(seed, 'hardwareConcurrency') % total;
    for (let i = 0; i < CPU_VALUES.length; i++) {
      if (CPU_VALUES[i] > machine.cpuThreads) continue;
      pick -= CPU_WEIGHTS[i];
      if (pick < 0) return CPU_VALUES[i];
    }
    return cpuChoices()[cpuChoices().length - 1];
  }
  /** Get-DerivedTextParams */
  const derivedText = (seed) => ({
    textContrast: CONTRAST[seedHash(seed, 'textContrast') % CONTRAST.length],
    textGamma: GAMMA[seedHash(seed, 'textGamma') % GAMMA.length],
  });
  /** New-TextParams：从种子决定的位置起，挑第一组没被其他环境使用的 contrast / gamma */
  function newText(seed, exceptName) {
    const used = new Set();
    const o = overviewData();
    const list = enginesData();
    const except = isStr(exceptName) ? exceptName.toLowerCase() : null;
    for (const p of store.map(view)) {
      if (p.name.toLowerCase() === except || R.seed(p.seed)) continue;
      const t = FP.textParams(p, o, list);
      if (t) used.add(`${fmt(t.contrast)}/${fmt(t.gamma)}`);
    }
    const total = CONTRAST.length * GAMMA.length;
    const start = seedHash(seed, 'textParams') % total;
    for (let i = 0; i < total; i++) {
      const k = (start + i) % total;
      const c = CONTRAST[k % CONTRAST.length], g = GAMMA[Math.floor(k / CONTRAST.length)];
      if (!used.has(`${fmt(c)}/${fmt(g)}`)) return { textContrast: c, textGamma: g };
    }
    return derivedText(seed);
  }
  const derive = (seed) => (R.seed(seed)
    ? { hardwareConcurrency: null, textContrast: null, textGamma: null }
    : { hardwareConcurrency: derivedConcurrency(seed), ...derivedText(seed) });

  // 返回给界面的环境：配置里启动器认识的字段（原样）+ 运行态字段。其他键（旧版的 proxy 常带账号密码、未知键）不返回
  const PROFILE_KEYS = new Set(['seed', 'platform', 'brand', 'timezone', 'lang', 'canvas', 'hardwareConcurrency', 'textContrast', 'textGamma',
    'deviceMemory', 'gpu', 'fullVersion', 'localProxy', 'requireProxy', 'remoteProxy', 'remoteProxyUser', 'engine', 'group', 'note', 'created']);
  /** 环境现在用的代理：检测结果（exit）记的是哪个代理的出口（fp-ui.ps1 Get-UiExitKey） */
  const exitKey = (cfg) => FP.remoteOf?.(cfg)?.key || (R.parseLocalProxy(cfg?.localProxy) ? cfg.localProxy : '');
  const view = (e) => ({ ...Object.fromEntries(Object.entries(clone(e.cfg)).filter(([k]) => PROFILE_KEYS.has(k))), name: e.name, running: e.running,
    hasRemoteProxyPassword: !!e.cfg.remoteProxyPassword, exit: e.exit && (e.exitKey ?? exitKey(e.cfg)) === exitKey(e.cfg) ? clone(e.exit) : null,
    lastLaunched: e.state?.lastLaunched ?? null, lastEngine: e.state?.engine ?? null, derived: derive(e.cfg.seed) });

  const autoEngine = () => engines.find((e) => e.exists) || null;
  function overviewData() {
    buildData();
    const current = autoEngine();
    return {
      version: '1.1.0', installDir: INSTALL_DIR, profilesDir: PROFILES_DIR, machine: clone(machine),
      engine: current ? { id: current.id, label: current.label, naturalMode: current.naturalMode, version: current.version } : null,
      network: clone(network),
    };
  }
  function enginesData() {
    const now = buildData();
    const list = engines.map((e) => ({ ...clone(e), pinned: store.filter((s) => s.cfg.engine === e.id).length }));
    const base = engines.find((e) => e.id === 'chromium');
    const block = engines[0].exists || now?.state === 'running' || base.exists ? ''
      : '安装目录里没有原版内核（chromium 子目录），不能在本机构建：请运行安装程序，它自带最新内核';
    return { engines: list, version: autoEngine()?.version ?? null, build: now, buildBlock: block };
  }

  // ---- 写入前的字段检查 ----
  const RUNTIME_KEYS = new Set(['name', 'running', 'lastLaunched', 'lastEngine', 'derived', 'configError', 'hasRemoteProxyPassword', 'exit']);
  const REQUIRED = { seed: '种子不能为空', timezone: '时区不能为空', lang: '语言不能为空' };
  const NUMERIC = new Set(['hardwareConcurrency', 'textContrast', 'textGamma', 'deviceMemory']);
  /** 传 '' 时按 null 处理（新建时不写，修改时删除）的键 */
  const EMPTY_IS_NULL = new Set([...NUMERIC, 'canvas', 'group', 'note', 'localProxy', 'remoteProxy', 'remoteProxyUser', 'remoteProxyPassword', 'engine']);
  const META_KEYS = new Set(['group', 'note']);
  const TEMPLATE_KEYS = new Set(['platform', 'brand', 'timezone', 'lang', 'canvas', 'gpu', 'fullVersion', 'deviceMemory', 'group', 'note',
    'engine', 'localProxy', 'requireProxy']);
  const EXPORT_KEYS = ['seed', 'platform', 'brand', 'timezone', 'lang', 'canvas', 'hardwareConcurrency', 'textContrast', 'textGamma', 'deviceMemory',
    'gpu', 'fullVersion', 'engine', 'localProxy', 'requireProxy', 'remoteProxy', 'group', 'note', 'created'];
  const FORMAT = 'fingerprint-browser.profiles';
  const FIELD_RULES = {
    seed: R.seed, platform: R.platform, brand: R.brand,
    timezone: (v) => R.timezone(v, TIMEZONES), lang: (v) => R.lang(v, LOCALES),
    // 数字字段在 rules.js：NaN、Infinity 一律无效
    hardwareConcurrency: R.hardwareConcurrency, textContrast: R.textContrast, textGamma: R.textGamma, deviceMemory: R.deviceMemory,
    gpu: (v) => R.gpu(v), fullVersion: R.fullVersion, localProxy: R.localProxy, requireProxy: R.requireProxy,
    remoteProxy: R.remoteProxy, remoteProxyUser: R.remoteProxyUser, remoteProxyPassword: R.remoteProxyPassword,
    engine: R.engine, group: R.group, note: R.note,
  };
  function normalizeEmpty(fields) {
    const out = { ...(fields || {}) };
    for (const k of EMPTY_IS_NULL) if (out[k] === '') out[k] = null;
    return out;
  }
  function checkFields(fields) {
    const errors = {};
    for (const [k, v] of Object.entries(fields)) {
      if (v === undefined || RUNTIME_KEYS.has(k)) continue;
      if (v === null) { if (REQUIRED[k]) errors[k] = REQUIRED[k]; continue; }
      const msg = FIELD_RULES[k] ? FIELD_RULES[k](v) : '';
      if (msg) errors[k] = msg;
    }
    return errors;
  }
  /** macOS / Linux 只能用按种子档案：按合并后的平台和 gpu 检查 */
  function checkGpu(errors, platform, gpu) {
    if (!errors.gpu && !errors.platform) { const msg = R.gpu(gpu, isStr(platform) ? platform : ''); if (msg) errors.gpu = msg; }
  }
  /** 代理的跨字段规则（fp-ui.ps1 Test-UiCombination）：两种代理只能用一个；账号密码不能没有地址，密码不能没有账号 */
  function checkProxyFields(errors, cfg) {
    if (['remoteProxy', 'remoteProxyUser', 'remoteProxyPassword', 'localProxy'].some((k) => errors[k])) return;
    if (cfg.remoteProxy && cfg.localProxy) errors.remoteProxy = '自己的代理和本机代理端口只能用一个';
    else if (!cfg.remoteProxy && (cfg.remoteProxyUser || cfg.remoteProxyPassword)) errors.remoteProxy = '请填写代理地址';
    else if (cfg.remoteProxyPassword && !cfg.remoteProxyUser) errors.remoteProxyUser = '填了代理密码也要填账号';
  }
  /** 写进 fingerprint.json 的值：种子存字符串（真实启动器写 [long]），平台转小写，数字字段转数字，分组去首尾空白，备注换行归一 */
  function storedValue(k, v) {
    if (k === 'seed') return String(v);
    if (k === 'platform') return String(v).toLowerCase();
    if (NUMERIC.has(k)) return Number(v);
    if (k === 'group') return String(v).trim();
    if (k === 'note') return R.normalizeNote(v);
    if (k === 'canvas') return 'noise';
    if (k === 'remoteProxyPassword') return `dpapi:mock-${sha256(v)[0].toString(16)}`; // 真实启动器存 Windows 加密后的值
    return clone(v);
  }
  const pick = (o, keys) => { const out = {}; for (const k of keys) if (o && has(o, k) && o[k] !== undefined) out[k] = o[k]; return out; };
  /** 导出 / 导入的一个配置（只含白名单键）里不合法的值：{ 字段: 提示 }（fp-ui.ps1 Get-UiConfigProblems）；regenerate 导入时种子可以没有 */
  function configProblems(cfg, needSeed = true) {
    const fe = checkFields(cfg);
    for (const k of ['timezone', 'lang', ...(needSeed ? ['seed'] : [])]) if (cfg[k] == null && !fe[k]) fe[k] = REQUIRED[k];
    if (cfg.created != null && !(isStr(cfg.created) && cfg.created.length <= 64 && !/\p{Cc}/u.test(cfg.created))) {
      fe.created = '创建时间必须是不超过 64 个字符的文字，例如 2026-12-01 08:00:00';
    }
    checkGpu(fe, cfg.platform == null ? '' : cfg.platform, cfg.gpu);
    checkProxyFields(fe, cfg);
    return fe;
  }
  /** 环境名数组：去重，只收字符串 */
  function nameList(names) {
    if (!Array.isArray(names) || names.some((n) => !isStr(n))) throw fail('INVALID_CONFIG', '环境名必须是字符串数组');
    return [...new Set(names)];
  }
  /** 与现有环境（不分大小写）和本次已占用的名字都不冲突的名字：「名称 (2)」「名称 (3)」… */
  function freeName(name, taken) {
    for (let i = 2; ; i++) {
      const tail = ` (${i})`;
      const n = name.slice(0, 64 - tail.length) + tail;
      if (!taken.has(n.toLowerCase())) return n;
    }
  }

  /** 新建一个环境（createProfile / createProfiles / 导入时重新生成身份共用）；f 已检查过 */
  function createEntry(f) {
    const seed = String(f.seed);
    const platform = f.platform == null ? 'windows' : String(f.platform).toLowerCase();
    const cfg = { seed, platform, brand: f.brand == null ? 'Chrome' : f.brand, timezone: f.timezone, lang: f.lang };
    if (platform !== 'macos') cfg.hardwareConcurrency = f.hardwareConcurrency != null ? Number(f.hardwareConcurrency) : newConcurrency(seed);
    const text = f.textContrast == null || f.textGamma == null ? newText(seed, f.name) : null;
    cfg.textContrast = f.textContrast != null ? Number(f.textContrast) : text.textContrast;
    cfg.textGamma = f.textGamma != null ? Number(f.textGamma) : text.textGamma;
    if (f.deviceMemory != null) cfg.deviceMemory = Number(f.deviceMemory);
    if (isNoise(f.canvas)) cfg.canvas = 'noise';
    if (f.gpu != null) cfg.gpu = f.gpu;
    else if (platform === 'windows' || platform === '') cfg.gpu = 'real';
    cfg.fullVersion = f.fullVersion != null ? f.fullVersion : 'engine';
    if (f.engine) cfg.engine = f.engine;
    if (f.localProxy) cfg.localProxy = f.localProxy;
    for (const k of ['remoteProxy', 'remoteProxyUser', 'remoteProxyPassword']) if (f[k]) cfg[k] = storedValue(k, f[k]);
    if (f.requireProxy === true) cfg.requireProxy = true;
    if (f.group != null && String(f.group).trim()) cfg.group = String(f.group).trim();
    if (f.note != null && f.note !== '') cfg.note = R.normalizeNote(f.note);
    cfg.created = stamp();
    const entry = { name: f.name, running: false, cfg };
    store.push(entry);
    return entry;
  }

  /** 打开前的检查（顺序与 fp.ps1 相同）；任何一项不通过都抛出带类别的错误，不启动、不改写文件。返回所用内核 */
  function launchChecks(entry, urls) {
    const { name, cfg } = entry;
    if (R.timezone(cfg.timezone) || R.lang(cfg.lang)) {
      throw fail('INVALID_CONFIG', `环境「${name}」的时区或语言无效（timezone=${cfg.timezone}，lang=${cfg.lang}）：必须是固定的值，例如 America/New_York、en-US。`);
    }
    if (R.timezone(cfg.timezone, TIMEZONES)) {
      const fix = R.timezoneFix(cfg.timezone, TIMEZONES);
      throw fail('INVALID_CONFIG', `环境「${name}」的时区「${cfg.timezone}」内核不认识，会悄悄回落到本机时区${fix ? `（正确写法：${fix}）` : ''}。`);
    }
    const langErr = R.lang(cfg.lang, LOCALES);
    if (langErr) throw fail('INVALID_CONFIG', `环境「${name}」的语言「${cfg.lang}」：${langErr}。`);
    if (R.seed(cfg.seed)) throw fail('INVALID_CONFIG', `环境「${name}」的 fingerprint.json 中 seed 不是正整数：${cfg.seed}。请在编辑页换一个种子。`);
    if (R.platform(cfg.platform)) throw fail('INVALID_CONFIG', `环境「${name}」的 fingerprint.json 中 platform 无效：${cfg.platform}。只能是 windows、macos 或 linux。`);
    if (R.brandChars(cfg.brand)) throw fail('INVALID_CONFIG', `环境「${name}」的 fingerprint.json 中 brand 无效：${cfg.brand}。只能由字母、数字和 . _ - 组成（例如 Chrome）。`);
    for (const k of ['gpu', 'fullVersion', 'localProxy', 'remoteProxy', 'remoteProxyUser', 'requireProxy', 'engine']) {
      if (cfg[k] != null && FIELD_RULES[k](cfg[k]) && !(k === 'remoteProxyUser' && !cfg.remoteProxy)) throw fail('INVALID_CONFIG', `环境「${name}」的 fingerprint.json 中 ${k} 无效：${JSON.stringify(cfg[k])}。`);
    }
    if (cfg.remoteProxy && cfg.localProxy) throw fail('INVALID_CONFIG', `环境「${name}」的 fingerprint.json 中同时有 remoteProxy 和 localProxy：只能用一个，请在界面的编辑页重新选择出口。`);
    if (cfg.remoteProxy && cfg.remoteProxyPassword && !cfg.remoteProxyUser) throw fail('INVALID_CONFIG', `环境「${name}」的 fingerprint.json 中有代理密码但没有账号，请在界面的编辑页重新填写代理。`);
    if (R.gpu(cfg.gpu, isStr(cfg.platform) ? cfg.platform : '')) {
      throw fail('INVALID_CONFIG', `环境「${name}」是 ${cfg.platform} 平台，gpu 只能缺失或 seed（真实显卡配 ${cfg.platform} 的 UA 更容易被识破）。`);
    }
    for (const u of urls) {
      if (!isStr(u) || !/^https?:\/\//i.test(u) || !/^[^-/\s"\p{Cc}][^\s"\p{Cc}]*$/u.test(u)) {
        throw fail('INVALID_URL', `网址无效（只能是 http / https 网址，不能含空白、引号或控制字符）：${u}`);
      }
    }
    const engine = FP.resolveEngine(cfg, overviewData(), enginesData());
    if (!engine || engine.exists === false) {
      throw fail('ENGINE_MISSING', engine ? `固定使用的内核 ${engine.id} 不存在（找不到 ${INSTALL_DIR}\\${engine.id}\\chrome.exe）。不会改用其他内核：请安装这个内核，或把内核改回自动。` : '没有可用的内核。');
    }
    if (engine.check === 'mismatch') throw fail('ENGINE_MISMATCH', `内核 ${engine.id} 的构建清单 fp-engine.json 与目录不符（id、配方或 chrome.dll 大小不同），已拒绝启动：可能是安装中断了，或目录里是别的内核。请重新运行安装程序。`);
    if (cfg.fullVersion === 'engine' && cfg.brand === 'Chrome' && !engine.version) {
      throw fail('INVALID_CONFIG', `环境「${name}」的完整版本号设为与内核一致，但读不到内核 ${engine.id} 的版本，已拒绝启动。`);
    }
    return engine;
  }

  /** 模拟登录代理：账号是 expired 时密码不对，主机名里有 timeout 时连不上 */
  function proxyProblem(remote) {
    const at = `${remote.host}:${remote.port}`;
    if (remote.user === 'expired') return `代理 ${at} 拒绝了账号或密码（HTTP 407）`;
    return remote.host.includes('timeout') ? `连不上代理 ${at}：一直没有回应，请检查地址和端口，以及现在的网络能不能连到它` : '';
  }
  /** 模拟的出口：同一个代理账号每次都一样 */
  const EXITS = [
    ['US', 'California', 'Los Angeles', 'AS7922 Comcast Cable Communications, LLC', 'America/Los_Angeles'], ['US', 'New York', 'New York', 'AS7018 AT&T Enterprises, LLC', 'America/New_York'],
    ['JP', 'Tokyo', 'Tokyo', 'AS2516 KDDI CORPORATION', 'Asia/Tokyo'], ['GB', 'England', 'London', 'AS2856 British Telecommunications PLC', 'Europe/London'],
    ['DE', 'Hesse', 'Frankfurt am Main', 'AS3320 Deutsche Telekom AG', 'Europe/Berlin'],
  ];
  function mockExit(key) {
    const h = sha256(key)[1];
    const [country, region, city, org, timezone] = EXITS[h % EXITS.length];
    return { ip: `203.0.113.${1 + (h >>> 8) % 254}`, country, region, city, org, timezone, checkedAt: Date.now() };
  }

  FP.api = {
    async getOverview() {
      await wait(180);
      return overviewData();
    },

    async listProfiles() {
      await wait(520);
      return store.map(view);
    },

    async listRunning() {
      await wait(60);
      return store.filter((e) => e.running).map((e) => e.name);
    },

    async getChoices() {
      await wait(120);
      return { timezones: TIMEZONES.slice(), locales: LOCALES.slice(), brands: ['Chrome', 'Edge', ''] };
    },

    async createProfile(fields) {
      await wait(380);
      const f = normalizeEmpty(fields);
      const errors = checkFields(f);
      const nameErr = R.name(f.name, store.map((e) => e.name));
      if (nameErr) errors.name = nameErr;
      for (const k of Object.keys(REQUIRED)) if (f[k] == null && !errors[k]) errors[k] = REQUIRED[k];
      checkGpu(errors, f.platform == null ? 'windows' : f.platform, f.gpu);
      checkProxyFields(errors, f);
      if (Object.keys(errors).length) throw new ValidationError(errors);
      return view(createEntry(f));
    },

    async updateProfile(name, patch) {
      await wait(320);
      const entry = find(name);
      if (!entry) throw fail('NOT_FOUND', `没有环境「${name}」`);
      const p = normalizeEmpty(patch);
      const keys = Object.keys(p).filter((k) => p[k] !== undefined && !RUNTIME_KEYS.has(k));
      const metaOnly = keys.length > 0 && keys.every((k) => META_KEYS.has(k));
      if (entry.running && !metaOnly) throw fail('RUNNING', `环境「${name}」正在运行，请先关闭该浏览器窗口再修改配置（分组和备注随时可以改）。`);
      const errors = checkFields(p);
      if (p.name != null && p.name !== name) errors.name = '改名请用「重命名」';
      // 跨字段规则只在这次改了 gpu 或平台时按合并后的配置查（fp-ui.ps1 Test-UiCombination）：配置里原有的无效值
      // 不挡只改分组 / 备注等其他字段的补丁（值本身由 checkFields 只查补丁里出现的键）
      if (keys.includes('gpu') || keys.includes('platform')) {
        const gpu = p.gpu !== undefined ? p.gpu : entry.cfg.gpu, pl = p.platform !== undefined ? p.platform : entry.cfg.platform;
        if (!errors.gpu && !errors.platform && gpu === 'real') { const msg = R.gpu('real', isStr(pl) ? pl : ''); if (msg) errors.gpu = msg; }
      }
      // 去掉代理时账号密码跟着去掉，去掉账号时密码跟着去掉
      if (p.remoteProxy === null && p.remoteProxyUser === undefined) p.remoteProxyUser = null;
      if (p.remoteProxyUser === null && p.remoteProxyPassword === undefined) p.remoteProxyPassword = null;
      if (['remoteProxy', 'remoteProxyUser', 'remoteProxyPassword', 'localProxy'].some((k) => p[k] !== undefined)) checkProxyFields(errors, { ...entry.cfg, ...p });
      if (Object.keys(errors).length) throw new ValidationError(errors);
      for (const k of Object.keys(p).filter((x) => p[x] !== undefined && !RUNTIME_KEYS.has(x))) {
        const v = p[k];
        if (v === null || (k === 'canvas' && !isNoise(v))) delete entry.cfg[k];
        else entry.cfg[k] = storedValue(k, v);
      }
      return view(entry);
    },

    async renameProfile(name, newName) {
      await wait(260);
      const entry = find(name);
      if (!entry) throw fail('NOT_FOUND', `没有环境「${name}」`);
      if (entry.running) throw fail('RUNNING', `环境「${name}」正在运行，请先关闭它的浏览器窗口再改名。`);
      const err = R.name(newName, store.filter((e) => e !== entry).map((e) => e.name));
      if (err) throw new ValidationError({ name: err });
      entry.name = newName;
      return view(entry);
    },

    async updateProfiles(names, patch) {
      await wait(300);
      const list = nameList(names);
      const p = normalizeEmpty(patch);
      const keys = Object.keys(p).filter((k) => p[k] !== undefined);
      const extra = keys.find((k) => !META_KEYS.has(k));
      if (!keys.length || extra) throw new ValidationError({ [extra || 'group']: '批量修改只能改分组和备注' });
      const errors = checkFields(p);
      if (Object.keys(errors).length) throw new ValidationError(errors);
      const updated = [], failed = [];
      for (const n of list) {
        const entry = find(n);
        if (!entry) { failed.push({ name: n, code: 'NOT_FOUND', message: `没有环境「${n}」` }); continue; }
        for (const k of keys) { if (p[k] === null) delete entry.cfg[k]; else entry.cfg[k] = storedValue(k, p[k]); }
        updated.push(view(entry));
      }
      return { updated, failed };
    },

    async createProfiles(template, opts) {
      await wait(600);
      const t = normalizeEmpty(template);
      const o = opts || {};
      const errors = {};
      for (const k of Object.keys(t)) if (t[k] !== undefined && !TEMPLATE_KEYS.has(k)) errors[k] = '批量新建不能指定这个字段';
      Object.assign(errors, checkFields(pick(t, TEMPLATE_KEYS)));
      for (const k of ['timezone', 'lang']) if (t[k] == null && !errors[k]) errors[k] = REQUIRED[k];
      checkGpu(errors, t.platform == null ? 'windows' : t.platform, t.gpu);
      const count = o.count;
      const start = o.startIndex == null ? 1 : o.startIndex;
      if (!Number.isInteger(count) || count < 1 || count > 50) errors.count = '数量取 1 – 50 的整数';
      if (!Number.isInteger(start) || start < 0 || start > 99999) errors.startIndex = '起始序号取 0 – 99999 的整数';
      if (!isStr(o.namePrefix)) errors.namePrefix = '请输入名称前缀';
      const names = [];
      if (!errors.count && !errors.startIndex && !errors.namePrefix) {
        const taken = store.map((e) => e.name);
        const width = String(count).length;
        for (let i = 0; i < count; i++) {
          const n = `${o.namePrefix}${String(start + i).padStart(width, '0')}`;
          const err = R.name(n, taken);
          if (err) { errors.namePrefix = `「${n}」：${err}`; break; }
          taken.push(n);
          names.push(n);
        }
      }
      if (Object.keys(errors).length) throw new ValidationError(errors);
      const created = names.map((name) => view(createEntry({ ...pick(t, TEMPLATE_KEYS), name, seed: randomSeed() })));
      return { created, failed: [] };
    },

    async recycleProfiles(names) {
      await wait(420);
      const list = nameList(names);
      const recycled = [], failed = [];
      for (const n of list) {
        const entry = find(n);
        if (!entry) { failed.push({ name: n, code: 'NOT_FOUND', message: `没有环境「${n}」` }); continue; }
        if (entry.running) { failed.push({ name: n, code: 'RUNNING', message: `「${n}」正在运行，请先关闭它的浏览器窗口` }); continue; }
        store = store.filter((e) => e !== entry);
        recycled.push(n);
      }
      return { recycled, failed };
    },

    async closeProfiles(names, opts) {
      const list = nameList(names);
      let timeout = opts?.timeoutMs == null ? 8000 : opts.timeoutMs;
      if (typeof timeout !== 'number' || !Number.isFinite(timeout) || timeout < 0) throw fail('INVALID_CONFIG', 'timeoutMs 必须是 0 – 30000 的毫秒数');
      timeout = Math.min(timeout, 30000);
      const closed = [], stillRunning = [], notRunning = [];
      const targets = [];
      for (const n of list) { const e = find(n); if (e && e.running) targets.push(e); else notRunning.push(n); }
      await wait(targets.length ? Math.min(900, timeout) : 60);
      for (const e of targets) {
        if (e.stubborn) stillRunning.push(e.name);
        else { e.running = false; closed.push(e.name); }
      }
      // 网页弹出了离开确认框：一直等到超时
      if (stillRunning.length) await wait(Math.min(Math.max(timeout - 900, 0), 1500));
      return { closed, stillRunning, notRunning };
    },

    async pinProfiles(names, engineId) {
      await wait(300);
      const list = nameList(names);
      const id = engineId === '' ? null : engineId;
      if (id != null && R.engine(id)) throw new ValidationError({ engine: R.engine(id) });
      const updated = [], failed = [];
      for (const n of list) {
        const entry = find(n);
        if (!entry) { failed.push({ name: n, code: 'NOT_FOUND', message: `没有环境「${n}」` }); continue; }
        if (entry.running) { failed.push({ name: n, code: 'RUNNING', message: `「${n}」正在运行，请先关闭它的浏览器窗口` }); continue; }
        if (id == null) delete entry.cfg.engine; else entry.cfg.engine = id;
        updated.push(view(entry));
      }
      return { updated, failed };
    },

    async exportProfiles(names) {
      await wait(260);
      const list = nameList(names);
      if (!list.length) throw fail('INVALID_CONFIG', '没有选择要导出的环境');
      const profiles = list.map((n) => {
        const entry = find(n);
        if (!entry) throw fail('NOT_FOUND', `没有环境「${n}」`);
        const config = pick(entry.cfg, EXPORT_KEYS);
        // 值也按导入的规则检查：手改进白名单键的凭据、对象不会被带出去，导出的文件一定能导入
        const problems = Object.entries(configProblems(config));
        if (problems.length) {
          throw fail('INVALID_CONFIG', `环境「${entry.name}」的配置里有无效的值，没有导出（请先在编辑页修正）：${problems.map(([k, v]) => `${k}：${v}`).join('；')}`);
        }
        return { name: entry.name, config };
      });
      const auto = autoEngine();
      const doc = { format: FORMAT, version: 1, exportedAt: Date.now(), engine: { id: auto?.id ?? null, version: auto?.version ?? null }, profiles };
      // 种子写成 JSON 数字（与 fingerprint.json 相同）；JS 的数字装不下大种子，所以在文本上替换
      const content = JSON.stringify(doc, null, 2).replace(/("seed": )"(\d+)"/g, '$1$2');
      return { fileName: `fp-profiles-${fileStamp()}.json`, content };
    },

    async importProfiles(text, opts) {
      await wait(500);
      if (!isStr(text)) throw fail('INVALID_CONFIG', '导入的内容必须是文本');
      if (text.length > 60 * 1024) throw fail('INVALID_CONFIG', '文件太大：导入文件不能超过 60 KB');
      // 默认重新生成种子：别人给的文件沿用种子，就和发文件的人、其他导入者共用同一个指纹
      const onConflict = opts?.onConflict ?? 'skip', identity = opts?.identity ?? 'regenerate';
      if (onConflict !== 'skip' && onConflict !== 'rename') throw new ValidationError({ onConflict: '重名时只能跳过或改名' });
      if (identity !== 'keep' && identity !== 'regenerate') throw new ValidationError({ identity: '身份只能保留或重新生成' });
      let doc;
      // 大种子按文本读出来，避免 JSON 数字丢精度
      try { doc = JSON.parse(text.replace(/("seed"\s*:\s*)(\d+)/g, '$1"$2"')); } catch { throw fail('INVALID_CONFIG', '不是有效的 JSON 文件'); }
      if (!doc || typeof doc !== 'object' || doc.format !== FORMAT) throw fail('INVALID_CONFIG', '不是指纹浏览器导出的配置文件（format 不对）');
      if (doc.version !== 1) throw fail('INVALID_CONFIG', `不支持这个版本的配置文件：${JSON.stringify(doc.version)}`);
      if (!Array.isArray(doc.profiles) || !doc.profiles.length) throw fail('INVALID_CONFIG', '文件里没有环境');
      if (doc.profiles.length > 100) throw fail('INVALID_CONFIG', `一次最多导入 100 个环境，文件里有 ${doc.profiles.length} 个`);

      // 先查全部条目的全部字段：有任何错误都不创建
      const errors = {};
      const items = doc.profiles.map((it, i) => {
        const at = `第 ${i + 1} 条`;
        if (!it || typeof it !== 'object' || Array.isArray(it)) { errors[`profiles[${i}]`] = `${at}不是对象`; return null; }
        const nameErr = R.name(it.name);
        if (nameErr) errors[`profiles[${i}].name`] = `${at}：${nameErr}`;
        if (!it.config || typeof it.config !== 'object' || Array.isArray(it.config)) { errors[`profiles[${i}].config`] = `${at}：没有配置`; return null; }
        const cfg = pick(it.config, EXPORT_KEYS); // 其他键（旧 proxy、未知键）不导入
        const fe = configProblems(cfg, identity === 'keep');
        const who = isStr(it.name) ? `（${it.name}）` : '';
        for (const [k, v] of Object.entries(fe)) errors[`profiles[${i}].${k}`] = `${at}${who}：${v}`;
        return { name: it.name, cfg };
      });
      if (Object.keys(errors).length) throw new ValidationError(errors);

      const created = [], skipped = [], failed = [];
      for (const it of items) {
        const taken = new Set(store.map((e) => e.name.toLowerCase()));
        let name = it.name;
        if (taken.has(name.toLowerCase())) {
          if (onConflict === 'skip') { skipped.push(name); continue; }
          name = freeName(name, taken);
        }
        if (identity === 'keep') {
          const same = store.find((e) => String(e.cfg.seed) === String(it.cfg.seed));
          if (same) { failed.push({ name: it.name, message: `种子与「${same.name}」相同：同一个种子就是同一个指纹` }); continue; }
          const cfg = {};
          for (const [k, v] of Object.entries(it.cfg)) {
            if (v === null || (k === 'canvas' && !isNoise(v))) continue;
            cfg[k] = k === 'created' ? v : storedValue(k, v);
          }
          const entry = { name, running: false, cfg };
          store.push(entry);
          created.push(view(entry));
        } else {
          const f = pick(it.cfg, EXPORT_KEYS.filter((k) => !['seed', 'hardwareConcurrency', 'textContrast', 'textGamma', 'created'].includes(k)));
          created.push(view(createEntry({ ...f, name, seed: randomSeed() })));
        }
      }
      return { created, skipped, failed };
    },

    async launchProfile(name, opts) {
      await wait(700);
      const entry = find(name);
      if (!entry) throw fail('NOT_FOUND', `没有环境「${name}」`);
      const o = opts == null ? {} : opts;
      if (typeof o !== 'object' || Array.isArray(o)) throw fail('INVALID_URL', '打开选项无效');
      const extra = Object.keys(o).filter((k) => k !== 'url' && k !== 'check');
      if (extra.length) throw fail('INVALID_URL', `不认识的打开选项：${extra.join('、')}`);
      if (o.check != null && o.check !== true) throw fail('INVALID_URL', 'check 只能是 true');
      if (o.url != null && o.check) throw fail('INVALID_URL', '网址和体检不能同时使用');
      const cfg = entry.cfg;
      const engine = launchChecks(entry, [].concat(o.url ?? []));
      if (entry.running) throw fail('RUNNING', `请先关闭环境「${name}」的浏览器窗口，再重新打开以应用隐私设置。`);
      const remote = FP.remoteOf(cfg);
      if (remote) {
        await wait(900); // 先登录代理
        const problem = proxyProblem(remote);
        if (problem) throw fail('PROXY_DOWN', `${problem}。没有打开：失效即断网，不会改走系统代理`);
      }
      const proxy = R.parseLocalProxy(cfg.localProxy);
      if (proxy && !listening.has(proxy.port)) throw fail('PROXY_DOWN', `本机代理端口 ${proxy.port} 没有在监听：失效即断网，不会改走系统代理`);
      // 没有本机代理且 requireProxy：只有系统代理、或接管外网路由且 IPv6 不绕过的 TUN 才算有代理（fp.ps1 Get-FpRequireProxyBlock）
      const block = !remote && !proxy && cfg.requireProxy === true ? FP.requireProxyBlock(network) : '';
      if (block) throw fail('NO_PROXY', block);

      // 提醒的内容对应 fp.ps1 的 Write-Warning（语音提示在 fp.ps1 里不是警告，这里不返回）
      const ov = overviewData();
      const p = view(entry);
      const notes = FP.notices(p, store.map(view), ov, { timezones: TIMEZONES, locales: LOCALES });
      const warnings = [];
      const twin = notes.find((n) => n.kind === 'twin');
      if (twin) warnings.push(`环境「${name}」与「${twin.with}」的文字渲染参数相同，两者含文字的 Canvas 输出会一样。可给其中一个换种子，或改用不同的文字渲染参数。`);
      if (engine.id === 'chromium') {
        warnings.push(cfg.engine ? '这个环境固定使用原版内核：Canvas 伪装已禁用。' : '尚未安装最新内核：这次用原版内核打开，并禁用有缺陷的 Canvas 伪装。请在界面的「内核」页安装最新内核，或重新运行安装程序。');
      }
      const platform = isStr(cfg.platform) ? cfg.platform.toLowerCase() : '';
      if (platform === 'macos' || platform === 'linux') {
        warnings.push(`在 Windows 上伪装 ${FP.PLATFORM[platform].label}：WebGPU、触控、系统字体、字体集合和语音都会露出 Windows 的特征，建议优先使用 Windows。`);
      }
      if (!remote && !proxy) for (const w of FP.networkWarnings(ov.network)) warnings.push(w.text);
      if (cfg.brand && R.brand(cfg.brand)) warnings.push(`内核不识别品牌 ${cfg.brand}，效果等同不指定（Opera / Vivaldi 也是）`);
      const cpu = Number(cfg.hardwareConcurrency);
      if (platform !== 'macos' && Number.isFinite(cpu) && cpu > machine.cpuThreads) {
        warnings.push(`环境「${name}」的 CPU 线程数 ${cpu} 超过本机的 ${machine.cpuThreads} 个，与实际并行能力不符，可能被识破。`);
      }
      if (entry.state?.engine && entry.state.engine !== engine.id) warnings.push(`上次用 ${entry.state.engine} 打开，这次用 ${engine.id}：内核不同，指纹会变化`);
      if (remote) for (const other of store.filter((e) => e !== entry && e.running && FP.remoteOf(e.cfg)?.key === remote.key)) warnings.push(`与正在运行的「${other.name}」用同一个代理账号，出口可能相同`);
      if (proxy) for (const other of store.filter((e) => e !== entry && e.running && e.cfg.localProxy === cfg.localProxy)) warnings.push(`与正在运行的「${other.name}」共用出口`);
      entry.running = true;
      entry.state = { lastLaunched: Date.now(), engine: engine.id, engineVersion: engine.version };
      return { name: entry.name, warnings };
    },

    async checkLocalProxy(url) {
      await wait(240);
      const err = isStr(url) && url ? R.localProxy(url) : '请填写本机代理地址';
      if (err) throw new ValidationError({ localProxy: err });
      const { port } = R.parseLocalProxy(url);
      const owner = listening.has(port) ? listening.get(port) : null;
      return { listening: listening.has(port), port, owner: owner ? { ...owner } : null };
    },

    async checkProxy(target) {
      await wait(700);
      const t = target && typeof target === 'object' && !Array.isArray(target) ? target : null;
      if (!t) throw new ValidationError({ remoteProxy: '参数无效' });
      const errors = {};
      for (const k of Object.keys(t)) if (!['name', 'remoteProxy', 'remoteProxyUser', 'remoteProxyPassword', 'localProxy'].includes(k)) errors[k] = '不支持的字段';
      Object.assign(errors, checkFields(pick(t, ['remoteProxy', 'remoteProxyUser', 'remoteProxyPassword', 'localProxy'])));
      if (Object.keys(errors).length) throw new ValidationError(errors);
      const entry = t.name == null ? null : find(t.name);
      if (t.name != null && !entry) throw fail('NOT_FOUND', `没有环境「${t.name}」`);
      const given = t.remoteProxy || t.localProxy;
      if (!given && !entry) throw new ValidationError({ remoteProxy: '请填写代理地址' });
      const cfg = given ? t : entry.cfg;
      const remote = FP.remoteOf(cfg), key = exitKey(cfg);
      if (!key) throw fail('INVALID_CONFIG', `环境「${entry.name}」没有设代理`);
      const problem = remote ? proxyProblem(remote) : listening.has(R.parseLocalProxy(cfg.localProxy).port) ? '' : `连不上代理 127.0.0.1:${R.parseLocalProxy(cfg.localProxy).port}：对方拒绝了连接，或网络不通，请检查地址和端口`;
      if (problem) throw fail('PROXY_DOWN', problem);
      const exit = mockExit(key);
      const same = entry && exitKey(entry.cfg) === key;
      const previous = same ? view(entry).exit : null;
      if (same) { entry.exit = clone(exit); entry.exitKey = key; }
      return { ...exit, ms: 180 + (sha256(key)[2] % 900), via: remote && network.systemProxy.enabled ? 'http://127.0.0.1:7890' : '', rotating: /rotat/.test(remote?.user || ''), previous };
    },

    async openProfileFolder(name) {
      await wait(120);
      if (!find(name)) throw fail('NOT_FOUND', `没有环境「${name}」`);
      return { path: `${PROFILES_DIR}\\${name}` };
    },
    async openProfilesFolder() { await wait(120); return { path: PROFILES_DIR }; },
    async openInstallFolder() { await wait(120); return { path: INSTALL_DIR }; },

    async randomSeed() { await wait(60); return randomSeed(); },

    async suggestIdentity(seed, excludeName) {
      await wait(40);
      const s = typeof seed === 'number' ? String(seed) : seed;
      const err = R.seed(s);
      if (err) throw new ValidationError({ seed: err });
      return { hardwareConcurrency: newConcurrency(s), ...newText(s, excludeName) };
    },

    async runNetworkCheck() {
      await wait(1400);
      network = { ...network, checkedAt: Date.now() };
      return clone(network);
    },

    async listEngines() { await wait(200); return enginesData(); },
    async buildEngine() {
      await wait(120);
      const d = enginesData();
      if (d.build?.state === 'running') return d;
      if (engines[0].exists) throw fail('INVALID_CONFIG', '最新内核已经装好了');
      if (d.buildBlock) throw fail('ENGINE_MISSING', d.buildBlock);
      build = { started: Date.now(), ms: 3200 };
      return enginesData();
    },
    async openReleasePage() { await wait(120); return { url: 'https://github.com/JacksonTai2007/fingerprint-browser-for-claude/releases' }; },

    /** 界面设置（只存本机） */
    async getSettings() {
      await wait(60);
      try { return JSON.parse(localStorage.getItem('fp.settings') || '{}'); } catch { return {}; }
    },
    async saveSettings(patch) {
      const next = { ...(await FP.api.getSettings()), ...patch };
      try { localStorage.setItem('fp.settings', JSON.stringify(next)); } catch { /* 预览环境可能禁用存储 */ }
      return next;
    },
  };

  // 只供手动测试模拟层（控制台里调用），不属于接口：模拟用户关掉浏览器窗口、切换网络状态、代理端口和内核状态、手改配置
  FP.mock = {
    closeWindow(name) { const e = find(name); if (e) e.running = false; return !!e; },
    setNetwork(patch = {}) {
      network = { ...network, ...patch,
        systemProxy: { ...network.systemProxy, ...patch.systemProxy },
        tun: { ...network.tun, ...patch.tun }, ipv6: { ...network.ipv6, ...patch.ipv6 } };
      return clone(network);
    },
    /** 换成一种预设的网络状态（之后点网络页的「重新检测」才会显示）：default、tailscale、pac、proxy-pac、http-only、route-error、none */
    useNetwork(name) {
      if (!has(NETWORKS, name)) throw new Error(`没有网络预设 ${name}：${Object.keys(NETWORKS).join('、')}`);
      network = { checkedAt: network.checkedAt, ...clone(NETWORKS[name]) };
      return clone(network);
    },
    /** 像手改 fingerprint.json 一样直接改配置原文（不检查）：值为 null 的键写成 null，键不存在用 FP.mock.setConfig(name, { k: undefined }) 删除 */
    setConfig(name, patch = {}) {
      const e = find(name);
      if (!e) return null;
      for (const [k, v] of Object.entries(patch)) { if (v === undefined) delete e.cfg[k]; else e.cfg[k] = clone(v); }
      return clone(e.cfg);
    },
    /** owner 为 { pid, name } 或 null（在监听但查不到进程）；false 表示不再监听 */
    setListening(port, owner = null) { if (owner === false) listening.delete(port); else listening.set(port, owner); return [...listening.keys()]; },
    /** 改内核的 exists / check / version，例如 FP.mock.setEngine('chromium-privacy-150', { check: 'mismatch' }) */
    setEngine(id, patch = {}) { const e = engines.find((x) => x.id === id); if (e) Object.assign(e, patch); return clone(e || null); },
    /** 没装最新内核的状态（内核页出现「安装」）；failBuild 模拟装到一半失败 */
    removeNewest() { build = null; return FP.mock.setEngine(engines[0].id, { exists: false, version: null, check: null }); },
    failBuild(message = '磁盘空间不够') { build = { error: message }; return buildData(); },
  };
})();
