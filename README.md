# 指纹浏览器 for Claude

Windows 上的多环境指纹浏览器启动器与内置隐私扩展。使用 [fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium) 内核，选择环境即可启动，不需要为每个环境安装扩展。有 Windows 11 风格的图形界面，也保留命令行菜单。

独立社区项目，与 Anthropic / Claude 无隶属关系。**减少部分采集与泄露，不保证匿名、无法定位、账号安全或规避检测成功。**

## 做了什么

- 所有已有环境和以后新建的环境，从同一启动路径加载 `extensions/claude-privacy`。
- **网络默认跟随 Windows 现有系统代理 / TUN。** 不改系统代理、PAC、DNS、TUN 或路由。单个环境可以改走本机代理端口（只能是 `127.0.0.1`，例如代理客户端的混合端口）：端口没在监听就不打开，打开后代理一断就断网，不会改走系统代理；也可以设成“没检测到代理就不打开”（要有系统代理，或接管了外网路由的 TUN）。
- 移除 `--host-resolver-rules`，不再重写域名解析。这是删除警告的原因，不是隐藏安全提示。
- 拒绝网页精确定位、本地字体枚举（Local Font Access API）和本机 / 局域网访问（Local Network Access），清除以前授予网页的这些许可；限制 WebRTC 非代理 UDP；关闭网络预测和 QUIC。
- 图形界面（见下文）和命令行菜单都能查看运行状态、新建和修改环境、打开环境；菜单支持常用时区快捷预设（语言始终由用户自行填写）、`[E]` 修改已有环境参数，以及启动前只读本地代理 / TUN 提醒（不联网、不改系统设置）。提醒包括：IPv6 默认路由没有经过 TUN（未开系统代理时可能绕过 TUN）、系统代理含 `socks=`（Chromium 按 SOCKS4 用，域名在本机解析）、两个环境的 Canvas 文字参数相同。
- 安装了 `chromium-privacy-150` 隐私内核时启用**自然模式**（见下文）：隐藏系统 UI 字体名、非本环境语言的系统语音、语言包与第三方 CJK 字体；每台 Windows 都有的字体不再被内核随机隐藏；Canvas 不在读回像素上加噪，改用每个环境固定的文字渲染参数让含文字的绘制产生真实差异；音频和 ClientRects 不再加可被检测的噪声；`deviceMemory` 与请求头一致。
- 时区和语言只接受内核真正认识的值（`data\timezones.txt` 里的 547 个时区，内核 `locales` 里有语言包的语言）。内核遇到不认识的值不报错，而是悄悄回落到本机时区 / 区域，所以启动器在打开前拒绝。
- WebGL 显卡可选“真实显卡”（Windows 新环境默认，与内核从不伪装的 WebGPU 一致）或“按种子档案”；新环境的完整版本号默认与内核一致（`--fingerprint-brand-version`），不再按种子报出不存在的小版本。已有环境不变，可在编辑页改。
- 离线体检页（`check\`）：在环境里逐项比对网页实际看到的值与这个环境的预期值，只在本机比对、不联网。
- 环境管理：改名、克隆、移到回收站、正常关闭 / 重启、分组与备注、批量新建、配置导入导出、按环境固定内核，每次打开记录时间和所用内核。
- 保留每个环境的种子、平台、语言、时区与浏览器数据。旧配置里的 `proxy` 字段保留但不再应用。新环境不生成代理字段。
- 不读取 Cookie、密码、对话或账号信息，不上传本地资料；扩展只有 `declarativeNetRequest` 权限，没有内容脚本、后台脚本、远程代码或代理权限。

### Claude 请求规则

规则只对 `claude.ai` 发起的匹配请求生效，不对整个互联网按域名一刀切：

| 范围 | 动作 |
| --- | --- |
| `s-cdn.anthropic.com/s.js`、`/images/` | 阻断对应采集脚本、信标 |
| `claude.ai/api/event_logging/v2/batch` 的 POST | 阻断该事件上报入口 |
| `claude.ai/api/v2/rum` 的 POST | 阻断对应 RUM |
| `browser-intake-us5-datadoghq.com/api/v2/rum` 的 POST | 阻断对应 RUM |

不拦截普通会话、认证、bootstrap、模型响应、账户删除接口。不修改认证请求，不伪造服务器成功响应。测试包含非匹配路径、GET 方法和其他站点发起的请求，防止范围扩大。

这些规则基于特定版本的实际观察，不是完整的 Claude 采集清单。端点用途可能变化，同一路径也可能承载新功能，遇到功能异常应检查并更新规则。没有宣称已经屏蔽 Portal、桌面客户端或所有第三方分析服务。

## 安装 / 升级

需要 Windows PowerShell 5.1 和已有 fingerprint-chromium Windows 内核。

### 已有安装：原位更新，保留全部环境

下载或克隆本仓库，在仓库目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -InstallDir 'D:\fingerprint-chromium'
```

将路径换成自己的原安装目录。安装器只复制启动器、图形界面文件（`fp-ui.ps1` 和 `ui\`）、数据文件（`data\` 里的时区名单和显卡档案）、离线体检页（`check\`）及两个扩展文件；**不覆盖 `profiles`，不替换内核，不迁移 Cookie，不关闭或重启应用。** 桌面「指纹浏览器」入口改为打开图形界面；命令行菜单仍可在安装目录直接运行 `fp.ps1`。若不需要创建/调整快捷方式，加 `-NoShortcut`。

正在运行的环境继续使用原进程参数。方便时手动正常关闭该环境，再通过原入口启动；已打开的进程不会被悄悄改成新设置。升级后已有环境会遇到的变化见下文“已有环境会遇到的变化”。

### 新安装

1. 从 [上游 Releases](https://github.com/adryfish/fingerprint-chromium/releases) 下载 Windows ZIP。
2. 解压到目标安装目录的 `chromium` 子目录，确保存在 `<安装目录>\chromium\chrome.exe`。
3. 执行上述安装命令，指定目标目录。
4. 打开桌面「指纹浏览器」，点「新建」创建环境（命令行菜单里输入 `N`）。网络不再询问代理；语言、时区仍由你设置，新环境沿用原启动器的默认值 `en-US`、`America/New_York`。

不要直接双击 `chromium\chrome.exe`：直接启动内核不会经过本项目的环境选择与保护配置。

```powershell
# 也可从安装目录按名称启动
.\fp.ps1 -Name 'Account A' -Url https://claude.ai/
# 图形界面（桌面入口就是这一条）
.\fp.ps1 -Ui
```

## 图形界面

`fp.ps1 -Ui` 打开 Windows 11 风格的管理界面：环境列表（单击选中，Ctrl / Shift 多选，双击或 Enter 打开，F2 编辑，右键菜单）、右侧详细信息窗格、新建与编辑表单、隐私防护、网络检查、内核和设置页。所有校验、按种子生成的参数、启动参数和提醒都走 `fp.ps1` 的同一套代码，与命令行一致。

- **窗口**：用当前内核以 `--app` 模式打开，浏览器数据放在安装目录的 `ui-data` 里，与环境分开；这个窗口带 `--disable-spoofing=font,canvas,audio,clientrects,gpu`（旧内核按种子随机藏字体，会让界面图标消失）、不加载扩展；它只连本机，其他网址都交给一个不存在的代理（`127.0.0.1:9`），直接失败，不会绕过系统代理直连。窗口全部关闭后，界面服务自动退出。界面设置保存在 `ui-data\settings.json`。
- **本机服务**（`fp-ui.ps1`）：只监听 `127.0.0.1` 的随机端口（局域网连不上，不需要管理员权限）；每次启动生成 32 字节随机令牌，只放在界面地址的 `#` 片段里交给界面。接口只接受同源、带令牌、`Content-Type: application/json` 的 POST，Host / Origin 必须正好是本服务的地址（挡住 DNS 重绑定和其他网页的请求），从不返回 CORS 允许头；静态文件只提供 `ui\` 里白名单上的文件。所有输入在服务端按启动器的规则重新校验，不信任界面。
- **与命令行的区别**：界面只打开已有环境（命令行遇到不存在的名称会新建）；环境名另外不能以空格开头或结尾、不能以点结尾、不能用 `CON` / `NUL` 等 Windows 保留名，不能含控制字符和零宽、方向控制等不可见字符（新建、改名、导入都查）；只认磁盘上真实的目录名（结尾带点或空格、8.3 短名这类会被 Windows 换成别的目录的写法一律当作不存在）；`fingerprint.json` 读不了或不是 JSON 对象（空文件、`null` 等）的环境在列表里标为“配置损坏”，不会被打开或改写（命令行同样拒绝，不再把它当成新环境、用新身份覆盖）。
- **限制**：令牌在本次服务运行期间有效；界面窗口的浏览器可能把地址（含令牌）和会话存储写进 `ui-data`，进程命令行里也看得到这个地址。能读到这些的人一般也能直接读写 `profiles`，所以不另作防护；安装目录的权限应只给自己。界面要打开网址时只接受 `http://` / `https://`（UNC、`file:` 等会让系统直接连别的主机）。服务一次只处理一个请求：关闭环境时最多等 30 秒（默认 8 秒），这期间其他操作排队。`fp.ps1 -Ui -NoBrowser` 只启动服务并在控制台打印界面地址，供调试和测试；`ui\js\mock-api.js` 是浏览器预览用的模拟数据，不会安装。

### 环境管理

- **改名 / 克隆 / 回收站**：没在运行的环境可以改名（只改大小写也行），浏览器数据和 `state.json` 随目录一起移动。克隆只复制配置（平台、品牌、时区、语言、Canvas、显卡、版本号、内存、分组、备注和“没有代理不打开”），种子、CPU、文字参数重新生成，不带本机代理和固定内核，也不复制浏览器数据；原环境用本机代理端口时，副本改为跟随系统代理、没检测到代理就不打开，不会悄悄直连。删除只移到 Windows 回收站（可以还原，还原后点「刷新」），运行中的环境跳过；放不进回收站的（目录比回收站容量大、这个盘设成删除时不移到回收站）报失败、什么都不删；不提供彻底删除。
- **关闭 / 重启**：给环境浏览器的窗口发关闭消息，等同点窗口的 ×，不强制结束进程；网页弹出“离开此网站？”这类确认框时等到超时，报“仍在运行”。重启 = 确实关掉后再打开。
- **分组与备注**：分组 1–32 个字符，备注最多 500 个字符；启动器不读这两项，所以运行中的环境也能改。列表可按分组筛选，搜索同时匹配分组和备注；可选列有分组、备注、网络、内核和最近打开。
- **批量新建**：一次 1–50 个，名称为“前缀 + 补零序号”；模板只含平台、品牌、时区、语言、Canvas、显卡、版本号、内存、分组、备注、内核、本机代理和“没有代理不打开”。先整体检查（重名、字段），有问题一个都不建；每个环境用新的随机种子，CPU 与文字参数按种子生成并互相避开。
- **导出 / 导入配置**：导出选中环境的配置（`fp-profiles-<时间>.json`），只有白名单字段：不含旧 `proxy`、未知字段和任何浏览器数据，但含种子，请按敏感文件保管。字段的值按导入的同一套规则检查，有无效的值（例如手改进 `localProxy` 的账号密码、对象、启动器不认的品牌）时整个导出失败并指出环境和字段，不会把那个值带出去。导入一次最多 60 KB、100 个环境，先检查全部字段，有错误一个都不建；重名时跳过或改成“名称 (2)”；默认“重新生成”：换新种子并重新生成 CPU 与文字参数（别人给的文件沿用种子，就会和发文件的人、其他导入者共用指纹）；“保留文件里的种子”只用于自己导出的备份，种子与现有环境相同的条目失败（同一个种子就是同一个指纹）。
- **体检**：行菜单「体检」用这个环境打开离线体检页（见下文）。
- **内核**：编辑页可以把环境固定到某个内核（默认自动）。内核页显示每个内核的版本、验证状态（原版内核不是这里构建的，显示“原版内核”）和固定到它的环境数，可以一次把未固定的环境固定到当前内核，以后安装别的内核时它们的指纹不会自动变化。
- **网络**：编辑页的“网络”卡片选跟随系统代理 / TUN、没检测到代理就不打开，或本机代理端口（HTTP / SOCKS5）；「检测端口」只连 `127.0.0.1`，显示是否在监听和监听的进程。网络检查页按环境列出出口，多个环境共用一个本机代理端口时标黄；TUN 网卡没有接管外网路由（如 Tailscale、ZeroTier）时标出，“没检测到代理就不打开”的环境现在会被拒绝时写明原因。

## 环境配置（`profiles\<名称>\fingerprint.json`）

原有字段（seed、platform、brand、timezone、lang、canvas、hardwareConcurrency、textContrast、textGamma、deviceMemory、created）规则不变，旧 `proxy` 永远不读、不导出。新增字段都可以缺失，缺失时启动参数与以前逐字节相同：

| 字段 | 取值 | 缺失时 | 新建时 |
| --- | --- | --- | --- |
| `gpu` | `real`（真实显卡）/ `seed`（按种子档案） | `seed` | Windows / 不指定平台写 `real`；macOS / Linux 不写，也只能是 `seed` |
| `fullVersion` | `engine`（与内核一致）/ `seed` | `seed` | `engine` |
| `localProxy` | `http://127.0.0.1:端口` 或 `socks5://127.0.0.1:端口`（1–65535） | 跟随系统代理 / TUN | 不写 |
| `requireProxy` | `true` / `false` | `false` | 不写 |
| `engine` | `chromium-privacy-150`、`chromium-canvas-font-fixed-150`、`chromium-canvas-fixed-150`、`chromium` 之一 | 自动选择 | 不写 |
| `group` | 去首尾空白后 1–32 个字符 | 无分组 | 不写 |
| `note` | 最多 500 个字符，只允许换行这一种控制字符 | 无 | 不写 |

- `gpu: real`：在唯一的 `--disable-spoofing` 值末尾加 `gpu`（自然模式 `canvas,audio,clientrects,gpu`，噪声模式和修复内核 `gpu`，原版内核 `canvas,gpu`）。WebGL 报本机真实显卡，与 WebGPU 一致；代价是同一台机器上这类环境的 WebGL 渲染器相同。`seed`：WebGL 报内核按种子选的档案，WebGPU 仍是本机真实显卡，厂商或架构不同就互相矛盾（见“内核实测”）。
- `fullVersion: engine`：品牌为 `Chrome` 时传 `--fingerprint-brand-version=<内核版本>`（取内核目录里唯一的 `<版本>.manifest`，没有时取 `chrome.exe` 的版本；都取不到就拒绝打开）。`Edge` 和不指定品牌不传。
- `localProxy`：打开前只连一次 `127.0.0.1:端口`（700 ms），没在监听就拒绝打开（失效即断网）；通过后传 `--proxy-server=<值>`，不加例外列表。账号密码和远程节点留在代理客户端里，不会出现在命令行上。这类环境不再提示系统代理 / TUN 状态；与正在运行的另一个环境用同一个端口时提醒“共用出口”。
- `requireProxy`：只在没有 `localProxy` 时生效。打开前要有系统代理，或者有 TUN 网卡、访问外网的 IPv4 路由确实经过它（`Find-NetRoute` 只查路由表，不发包），而且 IPv6 默认路由不绕过它，否则拒绝打开（NO_PROXY，并说明原因）。只有 PAC 不算：脚本可能对网站返回 `DIRECT`，代理软件没开、取不到脚本时 Chromium 也会直连；Tailscale、ZeroTier 这类常驻却只接管组网流量的 VPN 也不算。
- `engine`：固定的内核目录没有 `chrome.exe` 时拒绝打开，不会换用别的内核。补丁内核目录里有构建清单 `fp-engine.json`、但 `id` 与目录名或 `chrome.dll` 大小对不上时也拒绝；没有清单的旧构建照常使用，内核页显示“未验证”（原版内核本来就没有清单，显示“原版内核”）。
- 每次成功打开后写 `profiles\<名称>\state.json`（`lastLaunched` 毫秒时间、`engine`、`engineVersion`）；下次用别的内核打开时提醒“内核不同，指纹会变化”。读不了的 `state.json` 当作没有。
- 命令行新建环境（`fp.ps1 -Name 新名字`）同样写 `gpu`（macOS / Linux 不写）和 `"fullVersion": "engine"`。

### 已有环境会遇到的变化

没有新字段的已有环境，启动参数与以前逐字节相同。以下变化是有意的：

- **时区不在内核名单里（区分大小写：拼错、全小写、`GMT` 等）或语言没有对应语言包时拒绝打开**，命令行 `[E]` 也拒绝保存这类值；以前这些值会被内核悄悄换成本机时区 / 区域。大小写写错的时区会提示正确写法。
- `hardwareConcurrency` 超过本机线程数时提醒（不拒绝、不改值）。
- 品牌不是 `Chrome`、`Edge` 或不指定时提醒“内核不识别品牌 X，效果等同不指定”；照常传给内核。界面新建和修改只接受这三种，命令行 `-Brand` 只接受 `none`、`Chrome`、`Edge`。
- 每次成功打开后写 `state.json`。
- `requireProxy` 只认系统代理和接管了外网路由的 TUN（见上文），以前只设了 PAC、或只有 Tailscale 这类组网 VPN、或 IPv6 绕过 TUN 时照样打开，现在拒绝。
- 显卡档案 `data\gpu_profiles_150.json` 只用来给体检页算 WebGL 预期值：缺了或读不了时照常打开（参数不变），只提醒重新运行 `install.ps1`，不再挡住所有环境。
- 已有环境没有 `gpu` 字段，按 `seed` 处理，WebGL 仍报按种子的档案（与以前相同），可能与 WebGPU 矛盾；可以在编辑页改为“真实显卡”，像浏览器或驱动升级一样，指纹会变化一次。
- 命令行打开本机代理环境时，最后一行改为“网络走本机代理 X（失效即断网）”。

## 离线体检页（`check\`）

- 界面行菜单「体检」用这个环境打开 `file:///<安装目录>/check/index.html#e=<预期值>`。预期值由启动器按这次的配置和内核算出（内核与版本、平台、品牌、完整版本号、语言、时区、CPU、内存、Canvas 模式、文字参数、显卡模式与档案、本机代理；不含种子和环境名），放在 `#` 片段里，不会发给任何服务器。页面的 CSP 禁止一切网络请求，内容只用文本方式显示。
- 21 条规则：时区回落（按多个日期的偏移比对，认得 `Asia/Kolkata` ↔ `Asia/Calcutta` 这类别名）、Intl 区域、`navigator.languages`、CPU、内存、品牌、完整版本号、平台、WebGL 与 WebGPU 厂商、按种子的档案、Canvas 像素陷阱、`measureText`、音频直通、ClientRects 网格、WebRTC 私网地址、定位权限、触控、字体大小写、中日韩语言包字体、语音、窗口与屏幕。结果分为矛盾 / 提醒 / 正常 / 不适用，可以复制 JSON 报告。没有预期值（或解不开）时只显示采集结果，所有比对项都是“不适用”：不知道这个窗口是不是启动器按设置打开的，连 WebRTC、定位权限这类只看自身的项也不判定。
- 体检只说明这个浏览器自身是否自洽，不检查出口 IP、DNS、Cookie 或账号状态。

## 网络和隐私边界

- 跟随系统代理 / TUN 不等于自动阻止直连。系统代理关闭、TUN 绕过或代理软件的 DIRECT 规则仍可能产生直连；DNS 出口同样由系统和 TUN 决定。本工具不会擅自改这些设置。需要“没有代理就不出网”时，给环境设本机代理端口（`localProxy`，端口不通拒绝打开，代理中途退出时请求直接失败，不会改走系统代理或直连；HTTP / SOCKS5 两种代理下域名都在代理端解析），或设 `requireProxy`（只在打开时检查有没有系统代理、或接管外网路由且 IPv6 不绕过的 TUN，之后的变化管不了）。代理软件自己的 DIRECT 规则仍由它决定。
- 不指定新节点，不改变系统时区；已有环境继续使用各自保存的时区。公网出口应以你的代理/TUN 配置及实际网络测量为准。
- 指纹处理无法隐藏服务端看到的连接 IP、登录历史、支付资料或你主动提供的信息；时区与网络出口不一致也不会被本项目偷偷纠正。
- 定位权限限制不阻止网站用 IP 推测位置。WebRTC 限制可能影响通话，关闭 QUIC 会使用其他受支持传输。
- 已有扩展、企业策略等仍可影响浏览器网络行为，本工具不强行移除它们。
- **启动参数只由校验过的值组成：** `Start-Process` 按空格拼接参数、不加引号，带空格的值会变成额外开关（例如 brand 写成 `Chrome --remote-debugging-port=9222` 就会打开调试端口），值里的 NUL 还会截断整条命令行（后面的 `--user-data-dir`、隐私扩展等全部丢失）。所以拼进参数的值都先按格式校验，而且必须是字符串（数组、数字、布尔一律拒绝）：`platform` 只能是 `windows` / `macos` / `linux` 或留空（不分大小写，传给内核时转小写），`brand` 只能由字母、数字和 `. _ -` 组成（最长 32 个字符），时区、语言只能是字母数字和少数符号（并且必须在内核名单里，见上文），种子只能是纯数字（传给内核的是解析后的数），`localProxy` 只能指向 `127.0.0.1`。`-Url` 不能含空白、引号或控制字符、不能以 `-` 或 `/` 开头，并放在 `--` 之后，Chromium 不会再把它当开关。不论来自命令行还是 `fingerprint.json`，不合法就报错、不启动；参数全部组装并通过最后一道检查（除两个带引号的路径参数外，不许有空白、引号或控制字符）之后，才写首选项和保存配置，所以被拒绝的启动不会改写任何文件。注意：这防不住能改安装目录的人直接替换 `chrome.exe` 或 `fp.ps1`，安装目录的写权限应只给自己。
- **IPv6：** 启动器只读查看 IPv6 路由表：若 IPv6 默认路由走的是有公网 IPv6 的物理网卡、没有经过 TUN（TUN 只接管 IPv4），会提醒。此时在“系统代理关闭、只靠 TUN”的情况下，浏览器可能用 IPv6 直连支持 IPv6 的网站（claude.ai 等），对方会看到真实 IPv6；需要在代理软件开启 IPv6 接管或在该网卡关闭 IPv6。开着系统代理（HTTP / 混合端口）时，浏览器的 HTTP(S) 走代理，不受影响。
- **SOCKS 系统代理：** 系统代理里只要有 `socks=` 条目，Chromium 就按 SOCKS4 使用它：WebSocket 优先走它；没有 `https=` 条目时 HTTPS 也回退到它。SOCKS4 的域名在本机解析，DNS 不经代理。启动器会提醒；建议只用代理软件的 HTTP / 混合端口。
- **本机 / 局域网服务：** 公网页面访问 `127.0.0.1`、局域网地址（例如代理客户端的控制端口）在 150 内核里默认要弹窗授权。启动器把本地网络访问权限（`local_network_access`、`local_network`、`loopback_network`）默认设为拒绝并清除以前的授权，和定位、本地字体一样。实测拒绝后公网页面的 fetch / 图片 / WebSocket 都到不了本机服务，关闭的端口也立即失败。

## 隐私内核与自然模式（`chromium-privacy-150`）

以下问题都在本机 150 内核、临时空环境、离线条件下实测到（中文 Windows）：

| 泄露面 | 原 150 内核（含 Canvas 修复） | 隐私内核 |
| --- | --- | --- |
| CSS `font: menu / small-caption / status-bar`、`system-ui` | `"Microsoft YaHei UI"`（即使字体被隐藏，`getComputedStyle` 也直接给出名字） | `"Segoe UI"`，与英文 Windows 一致 |
| `speechSynthesis.getVoices()` | 只有 `Microsoft Huihui / Kangkang / Yaoyao (zh-CN)` | 只保留与 `--lang` 主语言相同的语音 |
| 语言包 CJK 字体（DengXian / FangSong / KaiTi / SimHei、华文、方正、隶书、幼圆等） | 可探测 | 隐藏（Canvas / Offscreen / Worker / DOM / `@font-face local()`） |
| Windows 自带 CJK 字体（Microsoft YaHei / JhengHei、SimSun / NSimSun、MingLiU-ExtB 系、Yu Gothic / MS Gothic 的本地化名） | 旧字体补丁一并隐藏，形成“没有雅黑的 Windows”这种真实 Windows 不存在的组合 | `windows` 平台下与原版一致（族名、全名、PostScript 名、带 ` Regular` / 字重 / 拉伸后缀的名字、各语言全名的大小写写法、`local()`）；`macos` / `linux` 平台仍隐藏 |
| 内核按种子随机隐藏字体（约 2%） | 每台 Windows 都有的字体也会被藏：种子 30303 藏 `Malgun Gothic`、`Segoe UI Semibold`，60606 藏 `Mongolian Baiti`，10101 藏 `Segoe UI Light`（按族名和 `local()` 都查不到） | Windows 11 基础字体文件在 DirectWrite 里的所有名字——各语言族名（含 `Franklin Gothic`、`맑은 고딕` 这类 DirectWrite 自己的族名）、英文全名、PostScript 名（含可变字体实例，如 `Bahnschrift-Light-SemiCondensed`）——与上面的 CJK 白名单永不隐藏，核心名加一个 Blink 字重 / 拉伸后缀的写法（如 `Arial Medium`）也一样；其他 Office / 自装字体仍按种子隐藏 |
| Canvas 纯色 / 1px 读回 | 纯白读回 `(255,254,254)`，64 个随机色像素被改 101 个通道 | 精确；`measureText` 与 DOM 宽度一致 |
| 音频 | 噪声会改动原样穿过音频图的已知采样（写入一段已知缓冲，经 `OfflineAudioContext` 播放后读回不相等） | 不加噪声，读回与写入逐个采样相同 |
| ClientRects | 文字矩形坐标加亚像素噪声：100% 缩放下离开 Blink 的 1/64 px 布局网格（实测 64 个值中 34–35 个，如 `13.296134` 而不是 `13.296875`），`Range` 与元素的 `getClientRects()` 不一致 | 与未改动的 Chromium 在同样缩放下逐值相同（实测 100% 和 125%；100% 时全部在 1/64 px 网格上、`Range` 与元素一致） |
| `Device-Memory` 请求头 | 始终是本机真实值（本机 32），JS 却按种子给 8/16/32，互相矛盾 | JS 与请求头都是本机真实档位 |

**原生补丁**（`tools/repair_canvas.py` 构建；补丁点逐字节核对，代码洞所在的原循环区按 SHA-256 核对）：

- 系统 UI 字体名：`gfx::SystemFonts::Initialize` 取到 `NONCLIENTMETRICS` 后，把 caption / small caption / menu / status / message 五个字体名换成 `Segoe UI`，字号与其他度量不变。仅在有 `fingerprint` 开关且 `disable-spoofing` 的值不含 `font` 时生效。
- 语音：Windows TTS 枚举（OneCore 类别能打开就只用它，否则 SAPI）在 `push_back` 前比较语音语言与 `lang` 开关的主语言，不同就走编译器原有的清理路径丢弃。没有 `lang` 开关（或值为空）时全部保留。英文环境若想看到真实英文系统那样的 David / Zira 等语音，可在 Windows“设置 > 时间和语言 > 语音”添加英语语音；否则语音列表为空（不再暴露中文语音），启动器会提示。
- CJK 字体：在原过滤前查“Windows 10/11 基础镜像自带 CJK 字体”白名单——这些字体文件 name 表里各语言的族名、全名、PostScript 名（共 138 个，`tools/font_allowlist.py` 生成；依据微软 Windows 10/11 字体列表基础表），比较时不分大小写（ASCII 和拉丁 / 希腊 / 西里尔字母；全角字母列出了全部大小写写法）；精确匹配失败时按 Blink 自己的后缀表（内核 `.rdata` 中 12 个字重后缀含 ` regular`、9 个拉伸后缀）去掉一个后缀再查一次。只在平台未指定、为空或为 `windows` 时放行；其余规则不变。
- 随机隐藏例外：内核在平台为 `windows`（或未指定）时按种子和字体名的哈希隐藏约 2% 的字体（`< 0.02` 判定后的 `jbe`）。第二个挂钩点在要隐藏时先查核心表和上面的 CJK 白名单（同样不分大小写，精确匹配失败时去掉一个 Blink 后缀再查），命中就保留，其余照旧隐藏，所以各环境的 Office / 自装字体仍然不同。`macos` / `linux` 平台走内核的平台字体列表路径，不经过这里。核心表由 `tools/font_allowlist.py` 生成：选出系统字体目录里含微软 Windows 11 字体列表基础表族名的字体文件（另加 24H2 镜像里的 `Sans Serif Collection`），从 DirectWrite（Chromium 查名字用的就是它：`font-family` 匹配各语言的 WWS 族名，`local()` 匹配 PostScript 名和全名）取这些文件每个字形和可变字体实例的各语言族名、英文全名和 PostScript 名，已被白名单或去后缀规则覆盖的不重复存（426 个）。仍未覆盖：其他语言的全名（如 `Arial Fett`）放不进代码洞，用 `local()` 按这些名字查时仍按内核规则随机隐藏。另外，核心名加一个 Blink 后缀的 Office 字体名（`Arial Narrow`、`Franklin Gothic Heavy`）也不再随机隐藏——Blink 对这种 `font-family` 本来就会去掉后缀解析成核心字体。
- 三个补丁按 Windows `CommandLineToArgvW` 和 Chromium 的规则读开关：引号与反斜杠转义、引号内 `""`、程序名后紧跟参数、参数首尾的 Unicode 空白、`--` / `-` / `/` 前缀、名称不分大小写、裸 `--` 之后不再是开关、同名开关以最后一个为准；引号里的环境路径（如名为 `x --lang=zh-CN` 的环境）不会被误当作开关。没有模拟的少见写法：`--single-argument`、开关名中间夹引号（`"--l"ang=`）、`lang` / `fingerprint-platform` 值中间夹引号或转义。启动器和 Chromium 自己生成的子进程命令行不会出现这些写法。
- 新补丁放在 Canvas 补丁替换后不再执行的原循环区（同一函数，已核对全 `.text` 无跳入），不改 PE 布局、不关闭签名或沙箱。

**自然模式**（启动器在检测到隐私内核时自动启用）：

- 传 `--disable-spoofing=canvas,audio,clientrects`（`gpu` 为 `real` 的环境再加 `,gpu`）：Canvas 读回像素不加噪，纯色、逐像素、`putImageData` 往返都与真实浏览器一致，检测脚本的“像素陷阱”找不到修改；`measureText` 与 DOM 宽度一致。每个环境改用固定的 `--text-contrast`（0.40–1.00，步长 0.01）和 `--text-gamma`（1.20–2.20，步长 0.05）。这两个值在真实 Chrome 的取值范围内（contrast 不超过 1，gamma 是 ClearType 可调范围），会真实改变文字抗锯齿，所以**含文字**的 Canvas 在不同环境输出不同。
- 音频和 ClientRects 也不加噪声。内核的音频噪声会改动原样穿过音频图的已知采样，ClientRects 噪声在 100% 缩放下让坐标离开 1/64 px 布局网格、`Range` 与元素矩形不一致，检测脚本几行就能发现。关闭后这两项是本机真实值：所有环境相同（和 WebGPU 适配器信息一样），也和软硬件相同的普通 Chrome 一样。
- **只有含文字的绘制按环境不同。** 不含文字的 2D / OffscreenCanvas 图形和 WebGL 渲染图像在本机所有环境完全相同（和 WebGPU 适配器信息、屏幕参数一样，可用来关联同一台机器上的环境；WebGL 图像与渲染器名无关，按种子的档案也一样）；噪声模式下这两项按种子不同，但会被像素陷阱检测到。需要时在某个环境的配置写 `"canvas": "noise"`：该环境改回像素噪声（音频和 ClientRects 噪声也一起恢复），并且不传文字参数（已保存的也不传），像素噪声与旧修复内核相同；但用系统 UI 字体（`system-ui`、`menu` 等）或被隐藏的中文字体画的文字，因为字体变了，仍会与旧内核不同。
- `--fingerprint-memory` 取本机按 Chromium 规则得到的真实档位（最近的 2 的幂，最高 32），JS 与 `Device-Memory` 请求头一致。
- `--fingerprint-hardware-concurrency`：内核按种子给出的值（8–32 的偶数）若是常见值（4/6/8/12/16/20/24/32 中不超过本机线程数的）就保留，少见值（10/14/18/22/26/28/30 等）就近改为常见值。`macos` 平台的环境一律不传（包括以前保存过的值），沿用内核按 Apple 机型给出的值；换种子时也不再保存 Windows 取值。
- 新环境把 `hardwareConcurrency`、`textContrast`、`textGamma` 写入 `fingerprint.json`，并避开其他环境正在使用的文字参数组合；已有环境按种子派生，**不改写**已有配置文件，因此两个已有环境有可能派生出同一组（1281 种组合，13 个环境约 6% 概率），启动器发现时会提醒，可用 `[E]` 给其中一个换种子。`[E]` 或 `-Seed` 换种子时，已保存的这些字段一起重新生成。

**切换到隐私内核会让已有环境的指纹一次性变化**：含文字的 Canvas、音频、ClientRects、字体列表、系统字体名、语音列表、`deviceMemory`，以及**多数**环境的 CPU 线程数（本机 32 线程时 13 个可能值中有 7 个会改，本机线程越少改得越多）。这和浏览器 / 驱动升级带来的变化同类，但已登录账号可能因此遇到额外验证。内核目录存在才会切换；想某个环境的 Canvas 尽量保持不变，可给它写 `"canvas": "noise"`（像素噪声与旧内核相同；用系统 UI 字体或被隐藏中文字体画的文字，以及字体列表、系统字体名、语音等仍按隐私内核）。想完全沿用旧表现，就先不要构建 `chromium-privacy-150`。

**仍未覆盖**（所有环境共享本机真实值，可被用来关联同一台机器上的不同环境）：WebGPU 适配器信息（永远是真实显卡）、`gpu` 为 `real` 的环境的 WebGL `UNMASKED_RENDERER`、不含文字的 Canvas / WebGL 图像、音频与 ClientRects（后两项指自然模式下）、屏幕分辨率 / DPR / 可用区域、`maxTouchPoints`、电池状态、存储配额、媒体设备数量等。`gpu` 为 `seed`（含所有没有这个字段的已有环境）时 WebGL 渲染器按种子不同，但会与 WebGPU 矛盾（见下文“内核实测”）。屏幕、设备、定位类开关在 150 内核里不生效，没有使用。`--force-high-performance-gpu` 不改变 WebGL 渲染器和图像；第三方 Cookie 相关偏好（`block_third_party_cookies`、`profile.cookie_controls_mode`、`tracking_protection.*`）和 `--test-third-party-cookie-phaseout` 在离线合成的跨站 iframe 测试里都看不出效果，这些都没有采用。

另一个已知不一致：品牌报 `Google Chrome`，但内核没有 Widevine（`requestMediaKeySystemAccess('com.widevine.alpha')` 失败，真 Chrome 在 Windows 上可用）；把本机 Chrome 的 `WidevineCdm` 目录放到内核目录下实测也不会加载。

## 内核实测（`150.0.7871.186`）

以下在本机（中文 Windows 11 24H2、RTX 4060 Laptop）用隐私内核离线、无头实测；启动器的规则据此制定。

- **WebGL 档案**：内核只按种子和平台选 WebGL 渲染器，与其他参数无关。Windows 或不指定平台取 `uint64(种子) % 13`，共 13 条：Intel Iris Xe ×3、AMD Radeon ×2、RTX 4060 Laptop ×2、RTX 3060 Laptop、RTX 3060、RTX 4060、RTX 3050 Laptop、RTX 5060 Ti、RTX 5060；macOS 取 `% 6`（Apple M1–M5、M4 Pro）；Linux 不伪装，报本机带 `Direct3D11` 的真实字符串。完整表在 `data\gpu_profiles_150.json`。每条档案的约 30 项 WebGL 参数与内核静态表一致，但扩展列表和渲染出的图像都是本机显卡的。
- **WebGPU 从不伪装**：适配器永远报本机真实显卡（本机 `nvidia` / `lovelace`），任何开关都改不了。所以按种子的档案在本机 13 条里有 10 条与 WebGPU 的厂商或架构矛盾，macOS 的 6 条全部矛盾；Intel / AMD 档案报的 `MAX_SAMPLES`、`MAX_VERTEX_UNIFORM_VECTORS` 比本机显卡实际支持的高，真去分配时会失败，可被主动探测。这是新环境默认“真实显卡”的原因。
- **`--disable-spoofing`**：只认 `canvas`、`audio`、`clientrects`、`font`、`gpu` 五项，按子串匹配、不分大小写（`webgpu`、`nogpu` 也会关掉 GPU 伪装），未知项忽略；有多个 `--disable-spoofing` 时只有最后一个生效。`hardwareConcurrency`、`deviceMemory` 和屏幕值不受它影响；不传 `--fingerprint` 时全部伪装关闭。所以启动器只传一个 `--disable-spoofing`，`gpu` 加在它的末尾。
- **不生效的开关**：`--fingerprint-screen-width` / `--fingerprint-screen-height`、`--fingerprint-device-scale-factor`、`--fingerprint-device`、`--fingerprint-location` 在内核里没有任何代码读取（只出现在转给渲染进程的开关列表里），实测屏幕、DPR、媒体查询、Client Hints、触控、UA、定位都没有变化。屏幕、DPR、可用区域、触控点数用本机真实值；定位权限由启动器默认拒绝。
- **时区回落**：内核遇到不认识的 `--timezone`（拼错、全小写、`Mars/Phobos`）不报错，网页、Worker、Service Worker 都悄悄变成本机时区，浏览器照常打开；`GMT` 得到异常的 `+00:00`。认识的别名会换成内核的规范名（`US/Eastern` → `America/New_York`，`Asia/Kolkata` → `Asia/Calcutta`，`Etc/UTC` → `UTC`）。`data\timezones.txt` 由 `tools/zones_150.py --chrome <内核>` 生成：内核 `Intl.supportedValuesOf('timeZone')` 的 418 个名字，加上 `UTC`、`Etc/UTC`、IANA 现行名（如 `Asia/Kolkata`、`Europe/Kyiv`）、`Etc/GMT±N` 和常见别名，每个都在无头内核里单独验证生效；不收 `GMT`。
- **语言回落**：界面语言和 Intl 默认区域取 `locales` 里最接近的语言包（`ja-JP` 得到 `ja`，`en-AU` 得到 `en-GB`，`zh-HK` 得到 `zh-TW`，`pt-AO` 得到 `pt-PT`）；没有对应语言包时悄悄回落到本机区域（`zz-ZZ` 得到本机的 `zh-CN`）。`navigator.languages` 和 `Accept-Language` 按 `--accept-lang` 原样给出。所以启动器要求语言包存在：`<语言>.pak`、`<主语言>.pak`，或 en / es / pt / zh 有任一地区包。
- **品牌与版本号**：内核只认 `Chrome` 和 `Edge`；`Opera`、`Vivaldi` 不起作用（等同不指定），其他值会在 UA 末尾多出 ` foo/foo` 这样的片段。不传 `--fingerprint-brand-version` 时，UA-CH 的完整版本按种子变成 `150.0.7871.47`、`.101`、`.187` 等，而内核实际是 `.186`；这个开关原样使用、不校验：改了主版本会让 `Sec-CH-UA` 与 UA 里的 `Chrome/150` 矛盾，用于 Edge 会把完整版本写进 UA。所以启动器只在 `Chrome` 品牌时传内核的真实版本。
- **一致的部分**：所有平台 × 品牌组合下，JS 的 UA、`userAgentData` 和高熵值与请求头逐项一致，Dedicated Worker / Service Worker 与主线程一致；Windows 的 `platformVersion` 是本机真实值。

## 已知限制

- **macOS / Linux 伪装在本机必然露馅**：WebGPU（真实显卡）、触控（本机 10 点）、系统字体（报 `Segoe UI`）、字体集合（Windows 字体可见、Mac 字体缺失）、语音（Windows 语音）；Linux 的 WebGL 还报 `Direct3D11`。界面把这两个平台标为“可被识破”。声明 macOS 时内核随机隐藏字体对 Canvas 和网页排版的判定不一致，体检页会报 `measureText` 矛盾。
- **中文 / 日文 / 韩文环境**：内核的 CJK 字体过滤不看 `--lang`，语言包字体（SimHei、DengXian、KaiTi、FangSong 等）始终隐藏、系统字体报 `Segoe UI`，与真实中文 Windows 不符；语音却按语言保留。根因在内核，界面和体检页只给提示。
- **字体大小写**：内核按种子随机隐藏字体时区分大小写（同一字体换大小写后可见性不同，40 个种子里 38 个出现），真实 Windows 不会这样；体检页给提示。
- **品牌**：内核没有 Widevine；`Chrome` 品牌缺真实 Chrome 都有的 19 个 “Google …” 在线语音；`Edge` 品牌没有 PlayReady 和 Edge 的在线语音。
- **名单与机器有关**：时区名单在生成它的机器上验证，规范化后等于本机时区的别名无法区分是否生效，没有收（本机只有 `Singapore`）；在别的时区重新生成可能略有不同，升级内核后必须重新生成。不带地区的 `zh` 能通过语言包检查，但在中文 Windows 上无法区分它是否回落到本机，建议写 `zh-CN` / `zh-TW`。
- **WebGL 档案表**从隐私内核的 `chrome.dll` 解出；补丁不碰这张表，推断另外三个内核相同，没有逐个实测。
- **构建器**的原子构建和构建清单只在合成目录里测过，没有对真实原版内核跑过。
- **回收站**：移到回收站时不弹确认框，不在本机固定磁盘上的目录直接拒绝。外壳放不进回收站时（目录比这个盘的回收站容量大、这个盘设成“不将文件移到回收站”）本来会不提示就彻底删除；现在用外壳的删除接口（IFileOperation）的进度回调，在它动手前取消整个操作并报失败，什么都不删（目录比回收站容量大的情况用稀疏文件实测过；“不移到回收站”的设置没有实测，按同一个回调判断）。
- **导入导出**：导出不限数量，导入一次最多 60 KB、100 个环境；环境多、备注长时分批导出。导出文件含种子，导入时选“保留文件里的种子”会得到与原环境相同的指纹，不要在两台机器上同时用；默认是重新生成。

## 内核与源码范围

本仓库开放的是启动器、安装器、隐私扩展和测试代码，**不是重新编译的 Chromium 内核**。

截至 2026-11-15，[上游说明](https://github.com/adryfish/fingerprint-chromium#build-from-source)显示 150 版对应补丁采用延迟公开策略。当前本机适配版本为 `150.0.7871.186`；没有用旧版本源码替代后声称已重编 150。

现在提供该 Windows x64 构建的**可复现原生热修复**（Canvas、CJK 字体、系统 UI 字体名、语音语言）。它在独立副本中应用经反汇编定位的补丁，不是网页注入脚本，也不是把 `--disable-spoofing=canvas` 删掉就宣称修好。没有固定内核的环境，启动器按 `chromium-privacy-150` → `chromium-canvas-font-fixed-150` → `chromium-canvas-fixed-150` 的顺序选择已存在的修复副本；都不存在时仍用原内核、禁用有缺陷的 Canvas 伪装并明确提示。固定了内核（`engine` 字段）的环境只用那个内核。

### 修复内容与范围

- `measureText` 恢复 `1 + noise` 的比例，不再返回接近零的尺寸；DOM、OffscreenCanvas、Worker 使用相同的种子计算。测量变化限定在约 ±0.0005%，空文本宽度保持 0。
- 替换有问题的邻像素扫描。对 RGBA8888 / BGRA8888 的不透明像素，用种子和规范化 RGB 计算幂等的最低位扰动；单通道最多变化 1，不改 alpha。整图、子区域和单像素读取一致，同种子跨进程稳定。
- 把主线程 Blob 的渐进编码切换到 Chromium 已有的异步编码线程路径，使 `getImageData`、PNG `toDataURL`、`toBlob`、`convertToBlob` 采用一致的像素处理。仍异步返回，不同步阻塞主线程编码。
- 移除不安全的 WebGL `readPixels` 额外加噪调用，保留原生 GL 读回及校验。**这不是 WebGL 指纹伪装修复**；不把打包格式、行跨度或跳过行的缓冲区误当成紧凑 RGBA。
- 半透明像素和非 RGBA/BGRA 8-bit 格式保留原值；不宣称所有像素格式、GPU 指纹或所有浏览器绘图 API 都已隐藏。
- **简繁中文字体探测隐藏（`FontCache::GetFontPlatformData` 原生补丁）**：在 `--fingerprint` 启用且未设置 `--disable-spoofing=font` 时，按名称查找语言包或第三方简繁中文字体（`SimHei`、`FangSong`、`KaiTi`、`DengXian`、`PMingLiU`、`MingLiU`、`DFKai-SB`、`PingFang SC/TC/HK`、`Hiragino Sans GB`、`Heiti/Songti/Kaiti/Yuanti`、华文 `ST*`、方正 `FZ*`、`Noto Sans/Serif SC/TC/HK/CJK`、`Source Han`、`WenQuanYi`，以及 `黑体`、`楷体`、`標楷體`、`苹方` 等含 CJK 字符的名称）直接返回 `nullptr` 回退到通用字体族。Windows 10/11 基础镜像自带的 `Microsoft YaHei`、`Microsoft JhengHei`、`SimSun`、`NSimSun`、`SimSun-ExtB`、`MingLiU-ExtB` 系及其本地化名（`微软雅黑`、`宋体`、`新宋体`、`微軟正黑體` 等）在 `windows` 平台下保持原样可见，`macos` / `linux` 平台下仍隐藏。同时覆盖主线程 Canvas `measureText`、`OffscreenCanvas`、`Web Worker`、DOM `offsetWidth` 及 `@font-face src: local(...)`，且保留系统字符回退渲染（页面中文正常显示）与常规西文字体。若不需要可加 `--no-cjk-font-filter`（随机隐藏例外不受影响，它用 `--no-core-font-exception` 单独关闭）。
- **系统 UI 字体名与语音语言**：见上文“隐私内核与自然模式”。构建时可分别用 `--no-system-font-names`、`--no-voice-filter` 关闭。

依据包括本机 150 x64 反汇编与实际回归，以及上游 [文字测量问题 #96](https://github.com/adryfish/fingerprint-chromium/issues/96)、[子区域不一致 #98](https://github.com/adryfish/fingerprint-chromium/issues/98)、[WebGL 格式问题 #102](https://github.com/adryfish/fingerprint-chromium/issues/102)。版本和补丁前字节必须匹配；未知构建、已修改内核或带签名 DLL 会被拒绝，不关闭签名验证、沙箱或浏览器安全检查。

### 构建并验证独立修复副本

Python 3.10+。从仓库目录执行，路径换成自己的安装目录：

```powershell
python -m pip install pefile keystone-engine websocket-client Pillow
python .\tools\repair_canvas.py --source 'D:\fingerprint-chromium\chromium' --destination 'D:\fingerprint-chromium\chromium-privacy-150'
python .\tests\test_canvas.py --original 'D:\fingerprint-chromium\chromium\chrome.exe' --candidate 'D:\fingerprint-chromium\chromium-privacy-150\chrome.exe'
python .\tests\test_font_cjk.py --original 'D:\fingerprint-chromium\chromium\chrome.exe' --candidate 'D:\fingerprint-chromium\chromium-privacy-150\chrome.exe'
python .\tests\test_privacy_engine.py --original 'D:\fingerprint-chromium\chromium\chrome.exe' --candidate 'D:\fingerprint-chromium\chromium-privacy-150\chrome.exe'
python -m pip install unicorn
python .\tests\test_hooks_emulation.py --source 'D:\fingerprint-chromium\chromium'
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -InstallDir 'D:\fingerprint-chromium'
```

**回归通过后再安装启动器、使用新副本。** 构建器拒绝覆盖已有目标，不修改原内核或用户环境；`--check-only` 只做全部检查、不生成目录。构建是原子的：先在 `<目标>.partial-<进程号>` 里复制、写入并逐字节回读核对，全部通过才改名为目标目录，最后写构建清单 `fp-engine.json`（`schema`、`id` = 目录名、配方、原内核版本、`chrome.dll` 大小、构建时间）；中途失败会删掉临时目录，目标目录不会出现。启动器用清单核对内核目录（只比 `id` 和 `chrome.dll` 大小，不算哈希）。目标目录名决定启动器的选择：`chromium-privacy-150` 会启用自然模式。已经构建好的旧副本保持不动就能维持旧表现；需要重新构建旧类型时：

- `chromium-canvas-font-fixed-150`：加 `--no-system-font-names --no-voice-filter --no-core-cjk-allowlist --no-core-font-exception`，字体表现与旧 Canvas + CJK 引擎相同（代码布局不同）。
- `chromium-canvas-fixed-150`：加 `--no-cjk-font-filter --no-core-font-exception --no-system-font-names --no-voice-filter`，与旧的仅 Canvas 引擎逐字节相同。原内核可保留用于对照。补丁不会自动重启运行中的环境；切换内核后仍使用原来的各个 `profiles/<名称>/data`，不要同时用两个内核打开同一环境。

原生算法源码在 `tools/canvas_noise_x64.asm`、`tools/font_cjk_filter_x64.asm`、`tools/sysfont_names_x64.asm`、`tools/voice_lang_filter_x64.asm`（共用 `tools/cmdline_find_x64.asm` 从 PEB 读取命令行开关，不调用系统 API）；精确版本补丁在 `tools/canvas_150_patch.json`、`tools/font_150_patch.json`、`tools/sysfont_150_patch.json`、`tools/voice_150_patch.json`；`tools/font_allowlist.py` 从字体文件生成 CJK 白名单和核心字体表；`tools/repair_canvas.py` 组装算法、检查各补丁互不重叠并生成独立内核。没有把整个浏览器二进制放进 Git。其他指纹能力仍取决于上游，升级内核需重新定位与验证，不能把这些偏移用于其他版本。

本仓库不分发浏览器二进制、Claude 脚本或用户环境。项目代码使用 MIT；上游 fingerprint-chromium 使用 [BSD-3-Clause](https://github.com/adryfish/fingerprint-chromium/blob/main/LICENSE)，Chromium 及其组件保留各自许可证。

## 验证

```powershell
python .\tests\test_launcher.py
python .\tests\test_launcher_mutations.py
python -m pip install websocket-client
python .\tests\test_ui_server.py
python .\tests\test_selfcheck.py --kernel 'D:\fingerprint-chromium\chromium-privacy-150'
python .\tests\test_extension.py --chrome 'D:\fingerprint-chromium\chromium\chrome.exe'
```

- 启动器/安装器测试：临时合成配置、模拟启动，检查旧/新环境的共享防护、无强制代理或 DNS 参数、原配置逐字节保留、运行中环境拒绝覆盖偏好，以及重复安装不修改内核或用户数据；隐私内核下的自然模式参数（用 Python 复刻文档算法逐项比对：派生的文字参数 / CPU / 内存档位、新环境字段及撞车时顺延、`[E]` 和 `-Seed` 换种子后的新值；同环境多次启动一致、两个已有环境撞车时提醒、以 `.` 结尾的环境名不误报、`"canvas": "noise"` 不传文字参数、自然模式关闭 Canvas / 音频 / ClientRects 噪声而 noise 环境不关、旧修复内核不传任何 `--disable-spoofing`、原内核只关 Canvas、`macos` 不传 CPU），命令行和 `fingerprint.json` 里注入开关的 brand / platform / 时区 / 语言 / 种子 / `-Url`（带空格、换行、NUL、数组、数字等）都被拒绝，且不改写配置、不写首选项，带不带命令行覆盖都一样（每次启动都核对参数里没有 `--remote-debugging-*`、`--no-sandbox`、空白或控制字符，网址都在 `--` 之后），其他环境配置损坏或种子不是数字时不影响启动、当前环境种子不是数字时明确报错、当前环境的 `fingerprint.json` 是空文件或不是 JSON 对象时拒绝启动且不覆盖、默认拒绝本地网络访问权限。新字段（假内核目录放 `150.0.7871.186.manifest` 和 `locales\*.pak`，在 `fp.ps1` 的作用域里成批运行）：75 次参数逐项精确比对的启动和 74 次拒绝（拒绝时不启动、不写首选项、不写 `state.json`、不改配置），覆盖时区名单（含大小写提示）、语言包、`gpu` 在各内核的写法、只对 `Chrome` 紧跟品牌传的版本号、本机代理（端口预检、`--proxy-server` 在扩展之前、不加例外列表、共用出口提醒）、`requireProxy`（只有 PAC、不接管外网路由的 TUN、IPv6 绕过都拒绝）、固定内核（ENGINE_MISSING、构建清单不符时 ENGINE_MISMATCH）、`state.json` 与换内核提醒、品牌和 CPU 提醒，以及 `Get-FpLaunchPlan` 给自检页的 Expected；显卡档案缺失或损坏时照常启动、参数不变；数据文件格式、构建器的原子构建与清单，安装器确实装上 `data\`、`check\` 和 `ui\` 的全部文件。已有环境的参数另与改动前的启动器（`tests/fixtures/fp_prechange.ps1`，只用作对照）直接对照：75 个没有新字段的配置（含 BOM、`-Url` 和会保存配置的命令行覆盖）在三种内核布局下，参数、内核和保存后的 `fingerprint.json` 逐字节相同。`tests/test_launcher_mutations.py` 逐个注入 41 种破坏（原有 17 种，加上去掉 gpu 写法、去掉版本号、跳过端口预检、时区只查字符集、忽略 `engine`、不核对构建清单、时区不分大小写、语言只查格式、按自动内核查语言包、本机代理允许别的主机、加例外列表、忽略 `requireProxy`、只有 PAC 也算有代理、不接管外网路由的 TUN 也算、IPv6 绕过也放行、显卡档案读不了就挡住启动、两位小数改用银行家舍入、macOS / Linux 允许真实显卡、各类提醒和 `state.json` 缺失、新环境不写 `gpu`），先确认未改动的副本通过，再确认启动器测试每次都会失败。
- 图形界面服务测试（`tests/test_ui_server.py`）：临时安装目录和合成环境，替换掉启动进程、打开文件夹和进程查询，不打开任何窗口。检查只绑定 `127.0.0.1`（局域网地址连不上）、静态文件白名单（路径穿越、大小写、`mock-api.js`、`fp.ps1` 都是 404）与 CSP / no-store / nosniff / CORP 头、Host 必须完全一致；接口缺令牌或令牌不对 401、Origin 不对 403、非 JSON 415、GET / OPTIONS 405 且从不带 CORS 头、坏请求体 400、超长 413；逐个接口用 Python 复刻的启动器算法核对（列表原样返回启动器认识的字段和派生值、不返回旧 `proxy`、大种子按文字、损坏的配置被标出；新建的字段与生成值；修改只动给出的键；打开走启动器同一函数的参数、首选项与撞车提醒，网址在 `--` 之后），各种注入值、改名、运行中、不存在的环境、空文件或不是 JSON 对象的配置、带控制字符或零宽 / 方向控制字符的名称、`http(s)` 以外的网址（UNC、`file:`、`data:` 等）都被拒绝且不留文件、不启动；字段名大小写写错时按启动器实际用的值显示，嵌套的旧字段修改后原样保留；一点一点送的请求 10 秒内被断开，超过 128 KB 的请求体被拒绝（60 KB 的导入文件放进请求后可能超过 64 KB）；文件夹只开安装目录内的；设置校验后保存并决定首帧主题。新接口逐个有正反例：时区 / 语言 / 品牌 / gpu / 版本号 / 本机代理 / 内核 / 分组 / 备注的校验，运行中的环境只能改分组和备注，`check: true` 打开的体检网址（安装目录名带空格、`#`、`%` 和中文）与解码后的 Expected，PROXY_DOWN / NO_PROXY（只有 PAC、Tailscale 这类不接管外网路由的 TUN、IPv6 绕过都拒绝）/ ENGINE_MISSING / ENGINE_MISMATCH 回 409 且不启动；改名（含只改大小写、越界名、别名、重名、被占用的目录）、回收站（包装函数只收到确切的目录，运行中和不存在的逐个失败）、关闭（替身进程的 `Chrome_WidgetWin_` 窗口收到 WM_CLOSE，不理会关闭的报“仍在运行”，名称里带“ --type=”的环境照样关掉，快照之后进程号被别的程序复用时不发消息，从不结束进程）、批量修改 / 新建（预检失败不留目录）、导出只含白名单键且值合法（`localProxy` 里的账号密码、对象、不认识的品牌整体拒绝、不带出值）、导入到另一个全新安装目录后逐键相等、种子冲突、默认重新生成种子。`mock-api.js`、`api.js` 与服务的接口表逐个函数、逐个参数对照，同一串 37 次调用在模拟数据层和真实服务上得到相同结构的结果、错误类别和出错字段。装了 Chrome 时再用无头 Chrome 加载真实界面，确认令牌从地址去掉、通过表单编辑和新建环境都写进了文件，并且界面预览的启动参数（`util.js` 的 `launchArgs`）与启动器真正传的参数逐项相同（旧环境、真实显卡 / 按种子、版本号、本机代理、固定内核、噪声模式、macOS、1.005、0.285 这类正好在两位小数舍入边界上的值）。最后用一个几秒后退出的替身进程检查 `-Ui` 只开一个 `--app` 窗口（当前内核、`ui-data`、关闭伪装、没有调试开关），窗口关闭后服务退出；再直接调用真正的 `Move-FpToRecycleBin`：网络路径和不存在的目录拒绝，比回收站容量还大的环境目录（稀疏文件，不占磁盘空间）拒绝且文件一个不少，回收站里没有多出任何东西。
- 自检页测试（`tests/test_selfcheck.py`）：静态检查 CSP、没有内联脚本和网络接口；在无头浏览器里只加载 `check.js`，用 61 组合成数据逐条核对 21 条规则（全部一致时没有矛盾），以及 `data\timezones.txt` 的全部时区按内核规范名回报时不误报回落。有隐私内核时，参数、Expected 和体检网址都取自启动器本身（临时安装目录里跑 `Get-FpLaunchPlan` 和服务的 `Get-UiCheckUrl`）：一致的自然模式环境没有矛盾、重载后只有本地请求；按种子且余数为 0 的 Intel 档案报 WebGL / WebGPU 厂商矛盾；拼错的时区启动器拒绝，直接传给内核时报时区回落；没有预期值时 21 项都是“不适用”（只看自身的项也不判定）。内核目录在测试前后不变。
- 扩展测试：临时空环境、真正的 headless Chromium DNR 引擎；CDP 生成离线页面和响应。无扩展与有扩展对照，检查 5 个采集请求、6 个非匹配请求、跨站发起范围、定位拒绝和既定时区。
- Canvas 测试：真实原版/修复内核对照，含同种子重启、不同种子、DOM/Offscreen/Worker、一像素/奇数尺寸、PNG 各输出路径、局部读取、重复读取、12 个文字指标，以及 WebGL 行跨度/打包读回的边界哨兵。只使用合成图案和临时空环境。
- 简繁中文字体隐藏测试（`tests/test_font_cjk.py`）：真实原版/修复内核对照，覆盖 `windows` / `macos` / `linux` 平台伪装下的 Canvas、OffscreenCanvas、Web Worker、DOM 宽度探测与 `@font-face local()`：语言包/第三方 CJK 字体在所有平台隐藏，Windows 自带 CJK 字体在 `windows` 平台与本机实际安装的一致（即原版关闭字体伪装时的结果，原版按种子随机隐藏的不再缺失）、其他平台隐藏；同时检查西文字体保留、正常中文回退渲染与 `--disable-spoofing=font` 退出机制。需要在装有中文语言包字体的机器上运行才有意义（测试会检查原版确实能探测到）。
- 隐私内核测试（`tests/test_privacy_engine.py`）：系统字体名（`font: menu` 等与 `system-ui`）与退出开关（含带引号的 `"--disable-spoofing=canvas, font"`）、按 `lang` 过滤语音（匹配语言保留、无匹配为空、无 `lang` 与原版相同、带引号的值生效、环境路径里的 `--lang=` 不被误读）、自然模式 Canvas（64 个 1px 随机色陷阱和纯色读回精确、`measureText` 等于 DOM 宽度、同参数重启稳定、不同参数结果不同）、自然模式音频（已知采样原样穿过 `OfflineAudioContext`）与 ClientRects（100% 缩放下文字矩形在 1/64 px 网格上、`Range` 与元素一致，并用噪声模式对照确认探测有效；100% 和 125% 缩放下与不带 `--fingerprint` 的原版逐值相同）、基础字体（名单取自 DirectWrite 而不是被测的表；5 个种子，选的是原版会藏掉 `Franklin Gothic`、`맑은 고딕`、`Nirmala Text`、`Sans Serif Collection`、`Malgun Gothic` 的种子 × Canvas 宽度与 `local()`：基础字体的任何名字都不缺，Office 等其他字体的隐藏与原版相同，`macos` 平台与原版相同），以及本机 127.0.0.1 服务器上 `navigator.deviceMemory` 与 `Device-Memory` 请求头一致。系统 UI 字体已是 Segoe UI、或没有任何系统语音的 Windows 上对应检查无法观察，会标为 SKIPPED 而不是通过。
- 补丁模拟测试（`tests/test_hooks_emulation.py`，需要 `unicorn`）：不启动浏览器，用 CPU 模拟器直接执行构建器生成的三个代码洞（需要 Windows 的 DirectWrite）。命令行以 Windows `CommandLineToArgvW` 加 Chromium 开关规则（参数空白裁剪、裸 `--`）为参照，覆盖引号、`""`、`"""`、反斜杠转义、程序名后紧跟参数、引号内前导空白（含全角空格、NBSP、换行）、前缀、大小写、重复开关、路径内伪开关、空引号值；字体以白名单、从原版内核读出的 Blink 后缀表和 Python Unicode 大小写表为参照，覆盖白名单全部名称及其大写形式、` Regular` 等后缀、各语言大小写写法和反例（如 `KALIN`）；字体代码洞的第二个入口（随机隐藏例外）在 `ucomisd` 可能留下的四种标志状态下逐一运行，核对只有低于 0.02 且不在核心表 / 白名单（含去掉一个后缀）时才隐藏、逐个名字的预期结果、全部寄存器不变，并且不依赖存储的表、直接用本机 DirectWrite 给基础字体文件的全部名字核对都被保留；构建配方：`--no-cjk-font-filter` 仍挂随机隐藏例外且判定相同，旧 Canvas + CJK 配方（`--no-core-cjk-allowlist --no-core-font-exception`）过滤规则不变、不挂第二个钩子；检查出口地址、被调用者保存的寄存器与栈指针。
- 测试不会使用真实账户，不向 Claude 发出业务请求，不显示浏览器窗口。测试进程的不可达回环代理只用于防止测试联网，不是产品代理设置。
- 上述测试不等于登录聊天、真实出口一致或“无法追溯所在地”验证。不要把静态规则命中或进程成功退出当成这些结论。
