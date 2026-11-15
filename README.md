# 指纹浏览器 for Claude

Windows 上的多环境指纹浏览器启动器与内置隐私扩展。使用 [fingerprint-chromium](https://github.com/adryfish/fingerprint-chromium) 内核，选择环境即可启动，不需要另开控制台服务或为每个环境安装扩展。

独立社区项目，与 Anthropic / Claude 无隶属关系。**减少部分采集与泄露，不保证匿名、无法定位、账号安全或规避检测成功。**

## 做了什么

- 所有已有环境和以后新建的环境，从同一启动路径加载 `extensions/claude-privacy`。
- **网络跟随 Windows 现有系统代理 / TUN。** 不指定代理服务器，不改系统代理、PAC、DNS、TUN 或路由。
- 移除 `--host-resolver-rules`，不再重写域名解析。这是删除警告的原因，不是隐藏安全提示。
- 拒绝网页精确定位，清除以前授予网页的定位许可；限制 WebRTC 非代理 UDP；关闭网络预测和 QUIC。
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

该版本的 Canvas 伪装存在测量异常，因此继续使用 `--disable-spoofing=canvas`，不把禁用伪装说成 Canvas 防护已完成。其他指纹能力取决于上游内核；升级后应重新验证，不能保证任意上游版本兼容。

本仓库不分发浏览器二进制、Claude 脚本或用户环境。项目代码使用 MIT；上游 fingerprint-chromium 使用 [BSD-3-Clause](https://github.com/adryfish/fingerprint-chromium/blob/main/LICENSE)，Chromium 及其组件保留各自许可证。

## 验证

```powershell
python .\tests\test_launcher.py
python -m pip install websocket-client
python .\tests\test_extension.py --chrome 'D:\fingerprint-chromium\chromium\chrome.exe'
```

- 启动器/安装器测试：临时合成配置、模拟启动，检查旧/新环境的共享防护、无强制代理或 DNS 参数、原配置逐字节保留、运行中环境拒绝覆盖偏好，以及重复安装不修改内核或用户数据。
- 扩展测试：临时空环境、真正的 headless Chromium DNR 引擎；CDP 生成离线页面和响应。无扩展与有扩展对照，检查 5 个采集请求、6 个非匹配请求、跨站发起范围、定位拒绝和既定时区。
- 测试不会使用真实账户，不向 Claude 发出业务请求，不显示浏览器窗口。测试进程的不可达回环代理只用于防止测试联网，不是产品代理设置。
- 上述测试不等于登录聊天、真实出口一致或“无法追溯所在地”验证。不要把静态规则命中或进程成功退出当成这些结论。
