# 指纹浏览器 for Claude

Windows 上的多环境指纹浏览器启动器与内置隐私扩展。使用 [fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium) 内核，选择环境即可启动，不需要另开控制台服务或为每个环境安装扩展。

独立社区项目，与 Anthropic / Claude 无隶属关系。**减少部分采集与泄露，不保证匿名、无法定位、账号安全或规避检测成功。**

## 做了什么

- 所有已有环境和以后新建的环境，从同一启动路径加载 `extensions/claude-privacy`。
- **网络跟随 Windows 现有系统代理 / TUN。** 不指定代理服务器，不改系统代理、PAC、DNS、TUN 或路由。
- 移除 `--host-resolver-rules`，不再重写域名解析。这是删除警告的原因，不是隐藏安全提示。
- 拒绝网页精确定位和本地字体枚举（Local Font Access API），清除以前授予网页的定位/本地字体许可；限制 WebRTC 非代理 UDP；关闭网络预测和 QUIC。
- 菜单支持查看运行状态、常用时区快捷预设（语言始终由用户自行填写）、`[E]` 修改已有环境参数，以及启动前只读本地代理 / TUN 提醒（不联网、不改系统设置）。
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

将路径换成自己的原安装目录。安装器只复制启动器及两个扩展文件；**不覆盖 `profiles`，不替换内核，不迁移 Cookie，不关闭或重启应用。** 沿用桌面「指纹浏览器」入口。若不需要创建/调整快捷方式，加 `-NoShortcut`。

正在运行的环境继续使用原进程参数。方便时手动正常关闭该环境，再通过原入口启动；已打开的进程不会被悄悄改成新设置。

### 新安装

1. 从 [上游 Releases](https://github.com/adryfish/fingerprint-chromium/releases) 下载 Windows ZIP。
2. 解压到目标安装目录的 `chromium` 子目录，确保存在 `<安装目录>\chromium\chrome.exe`。
3. 执行上述安装命令，指定目标目录。
4. 打开桌面「指纹浏览器」，输入 `N` 创建环境。网络不再询问代理；语言、时区仍由你设置，新环境沿用原启动器的默认值 `en-US`、`America/New_York`。

不要直接双击 `chromium\chrome.exe`：直接启动内核不会经过本项目的环境选择与保护配置。

```powershell
# 也可从安装目录按名称启动
.\fp.ps1 -Name 'Account A' -Url https://claude.ai/
```

## 网络和隐私边界

- 跟随系统代理 / TUN 不等于自动阻止直连。系统代理关闭、TUN 绕过或代理软件的 DIRECT 规则仍可能产生直连；DNS 出口同样由系统和 TUN 决定。本工具不会擅自改这些设置。
- 不指定新节点，不改变系统时区；已有环境继续使用各自保存的时区。公网出口应以你的代理/TUN 配置及实际网络测量为准。
- 指纹处理无法隐藏服务端看到的连接 IP、登录历史、支付资料或你主动提供的信息；时区与网络出口不一致也不会被本项目偷偷纠正。
- 定位权限限制不阻止网站用 IP 推测位置。WebRTC 限制可能影响通话，关闭 QUIC 会使用其他受支持传输。
- 已有扩展、企业策略等仍可影响浏览器网络行为，本工具不强行移除它们。

## 内核与源码范围

本仓库开放的是启动器、安装器、隐私扩展和测试代码，**不是重新编译的 Chromium 内核**。

截至 2026-11-15，[上游说明](https://github.com/adryfish/fingerprint-chromium#build-from-source)显示 150 版对应补丁采用延迟公开策略。当前本机适配版本为 `150.0.7871.186`；没有用旧版本源码替代后声称已重编 150。

现在提供该 Windows x64 构建的**可复现原生 Canvas 热修复**。它在独立副本中应用经反汇编定位的补丁，不是网页注入脚本，也不是把 `--disable-spoofing=canvas` 删掉就宣称修好。只有存在 `chromium-canvas-fixed-150` 修复副本时，启动器才选择它并启用 Canvas；否则仍用原内核、禁用有缺陷的 Canvas 伪装并明确提示。

### 修复内容与范围

- `measureText` 恢复 `1 + noise` 的比例，不再返回接近零的尺寸；DOM、OffscreenCanvas、Worker 使用相同的种子计算。测量变化限定在约 ±0.0005%，空文本宽度保持 0。
- 替换有问题的邻像素扫描。对 RGBA8888 / BGRA8888 的不透明像素，用种子和规范化 RGB 计算幂等的最低位扰动；单通道最多变化 1，不改 alpha。整图、子区域和单像素读取一致，同种子跨进程稳定。
- 把主线程 Blob 的渐进编码切换到 Chromium 已有的异步编码线程路径，使 `getImageData`、PNG `toDataURL`、`toBlob`、`convertToBlob` 采用一致的像素处理。仍异步返回，不同步阻塞主线程编码。
- 移除不安全的 WebGL `readPixels` 额外加噪调用，保留原生 GL 读回及校验。**这不是 WebGL 指纹伪装修复**；不把打包格式、行跨度或跳过行的缓冲区误当成紧凑 RGBA。
- 半透明像素和非 RGBA/BGRA 8-bit 格式保留原值；不宣称所有像素格式、GPU 指纹或所有浏览器绘图 API 都已隐藏。
- **简繁中文字体探测隐藏（`FontCache::GetFontPlatformData` 原生补丁）**：在 `--fingerprint` 启用且未设置 `--disable-spoofing=font` 时，按名称显式查找简繁中文字体（包括含 CJK 字符的中文别名如 `微软雅黑`、`微軟正黑體`、`苹方`、`宋体`、`黑体`、`標楷體`，以及 `Microsoft YaHei`、`Microsoft JhengHei`、`PingFang SC/TC/HK`、`SimSun`、`SimHei`、`FangSong`、`KaiTi`、`PMingLiU`、`MingLiU`、`DFKai-SB`、`Hiragino Sans GB`、`Heiti/Songti/Kaiti/Yuanti`、`Noto Sans/Serif SC/TC/HK/CJK`、`Source Han`、`WenQuanYi` 等）直接返回 `nullptr` 回退到通用字体族。同时覆盖主线程 Canvas `measureText`、`OffscreenCanvas`、`Web Worker`、DOM `offsetWidth` 及 `@font-face src: local(...)`，且保留系统字符回退渲染（页面中文正常显示）与常规西文字体。若仅需 Canvas 修复可加 `--no-cjk-font-filter`。

依据包括本机 150 x64 反汇编与实际回归，以及上游 [文字测量问题 #96](https://github.com/adryfish/fingerprint-chromium/issues/96)、[子区域不一致 #98](https://github.com/adryfish/fingerprint-chromium/issues/98)、[WebGL 格式问题 #102](https://github.com/adryfish/fingerprint-chromium/issues/102)。版本和补丁前字节必须匹配；未知构建、已修改内核或带签名 DLL 会被拒绝，不关闭签名验证、沙箱或浏览器安全检查。

### 构建并验证独立修复副本

Python 3.10+。从仓库目录执行，路径换成自己的安装目录：

```powershell
python -m pip install pefile keystone-engine websocket-client Pillow
python .\tools\repair_canvas.py --source 'D:\fingerprint-chromium\chromium' --destination 'D:\fingerprint-chromium\chromium-canvas-font-fixed-150'
python .\tests\test_canvas.py --original 'D:\fingerprint-chromium\chromium\chrome.exe' --candidate 'D:\fingerprint-chromium\chromium-canvas-font-fixed-150\chrome.exe'
python .\tests\test_font_cjk.py --original 'D:\fingerprint-chromium\chromium\chrome.exe' --candidate 'D:\fingerprint-chromium\chromium-canvas-font-fixed-150\chrome.exe'
powershell -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -InstallDir 'D:\fingerprint-chromium'
```

**回归通过后再安装启动器、使用新副本。** 构建器拒绝覆盖已有目标，不修改原内核或用户环境。原内核可保留用于对照。补丁不会自动重启运行中的环境；切换内核后仍使用原来的各个 `profiles/<名称>/data`，不要同时用两个内核打开同一环境。

原生算法源码在 `tools/canvas_noise_x64.asm` 和 `tools/font_cjk_filter_x64.asm`；精确版本补丁在 `tools/canvas_150_patch.json` 和 `tools/font_150_patch.json`；`tools/repair_canvas.py` 组装算法并生成独立内核。没有把整个浏览器二进制放进 Git。其他指纹能力仍取决于上游，升级内核需重新定位与验证，不能把这些偏移用于其他版本。

本仓库不分发浏览器二进制、Claude 脚本或用户环境。项目代码使用 MIT；上游 fingerprint-chromium 使用 [BSD-3-Clause](https://github.com/adryfish/fingerprint-chromium/blob/main/LICENSE)，Chromium 及其组件保留各自许可证。

## 验证

```powershell
python .\tests\test_launcher.py
python -m pip install websocket-client
python .\tests\test_extension.py --chrome 'D:\fingerprint-chromium\chromium\chrome.exe'
```

- 启动器/安装器测试：临时合成配置、模拟启动，检查旧/新环境的共享防护、无强制代理或 DNS 参数、原配置逐字节保留、运行中环境拒绝覆盖偏好，以及重复安装不修改内核或用户数据。
- 扩展测试：临时空环境、真正的 headless Chromium DNR 引擎；CDP 生成离线页面和响应。无扩展与有扩展对照，检查 5 个采集请求、6 个非匹配请求、跨站发起范围、定位拒绝和既定时区。
- Canvas 测试：真实原版/修复内核对照，含同种子重启、不同种子、DOM/Offscreen/Worker、一像素/奇数尺寸、PNG 各输出路径、局部读取、重复读取、12 个文字指标，以及 WebGL 行跨度/打包读回的边界哨兵。只使用合成图案和临时空环境。
- 简繁中文字体隐藏测试（`tests/test_font_cjk.py`）：真实原版/修复内核对照，覆盖 `windows` / `macos` / `linux` 平台伪装下的 Canvas、OffscreenCanvas、Web Worker、DOM 宽度探测与 `@font-face local()`，同时检查西文字体保留、正常中文回退渲染与 `--disable-spoofing=font` 退出机制。
- 测试不会使用真实账户，不向 Claude 发出业务请求，不显示浏览器窗口。测试进程的不可达回环代理只用于防止测试联网，不是产品代理设置。
- 上述测试不等于登录聊天、真实出口一致或“无法追溯所在地”验证。不要把静态规则命中或进程成功退出当成这些结论。
