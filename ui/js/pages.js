/*
 * 隐私防护、网络检查、内核、设置四个页面，按 Windows 设置页的样式：标题、信息栏、分组的设置卡片
 * （图标 + 标题 + 说明 + 右侧状态或控件）。状态用 .status（彩色圆点图标 + 文字）。
 * 环境相关的统计都按每个环境实际用的内核和字段算（FP.effective），内核目录来自 FP.loadEngines()（存在 FP.state.engines）。
 */
(function () {
  'use strict';
  const FP = window.FP;
  const { api, icon, esc } = FP;

  const local = { checking: false, enginesError: '', overviewLoading: false, ports: new Map(), exits: new Map(), pinning: false, polling: false };
  const rerender = (page) => { if (FP.state.page === page) FP.app.renderPage(); };

  // ---------- 标记（参数里的 HTML 都已转义） ----------
  const row = (ic, title, desc = '', side = '') => `<div class="scard">${!ic ? '' : ic[0] === '<' ? ic : icon(ic, 'scard__icon')}<div class="scard__body"><div class="scard__title">${title}</div>${
    desc ? `<div class="scard__desc">${desc}</div>` : ''}</div>${side ? `<div class="scard__side">${side}</div>` : ''}</div>`;
  /** tone：ok | warn | muted */
  const status = (tone, text) => `<span class="status status--${tone}">${tone === 'muted' ? '<span class="dot"></span>' : FP.sevIcon(tone)}${esc(text)}</span>`;
  const group = (title, rows, { id = '', sub = '' } = {}) => `<section class="sgroup"${id ? ` id="${id}"` : ''}>
      <h2 class="sgroup__title">${esc(title)}${sub ? `<small>${esc(sub)}</small>` : ''}</h2><div class="sgroup__cards">${rows.filter(Boolean).join('')}</div></section>`;
  /** tone：info | warn | ok */
  const alert = (tone, html) => `<div class="infobar infobar--${tone}">${FP.sevIcon(tone)}<div class="infobar__text">${html}</div></div>`;
  const head = (title, desc, actions = '') => `<div class="page-head"><div class="page-head__text"><h1 class="page-title">${esc(title)}</h1>
    <p class="page-desc">${esc(desc)}</p></div>${actions ? `<div class="page-head__actions">${actions}</div>` : ''}</div>`;
  const page = (html) => `<div class="page"><div class="page-inner">${html}</div></div>`;
  const skeleton = (title) => page(`${head(title, '正在读取…')}<div class="scard" aria-busy="true"><div class="scard__body">
      <span class="skeleton" style="width:40%"></span><br><span class="skeleton" style="width:70%;margin-top:10px"></span></div></div>`);
  /** 概览（内核、网络）还没读到时的骨架；读取失败时改为错误提示和「重试」，不能一直停在“正在读取…” */
  function loading(title) {
    const err = FP.state.overviewError;
    if (!err) return skeleton(title);
    const busy = local.overviewLoading;
    return page(`${head(title, '没有读到内核与网络状态。', `<button class="btn${busy ? ' is-busy' : ''}" data-action="reload-overview"${busy ? ' disabled' : ''}>${
      busy ? '<span class="ring" aria-hidden="true"></span>读取中' : icon('refresh') + '重试'}</button>`)}
      ${alert('warn', `<b>读取失败</b>${esc(err)}`)}`);
  }
  const toggle = (attr, checked, label) => `<label class="toggle"><input type="checkbox" ${attr}${checked ? ' checked' : ''} aria-label="${esc(label)}">
    <span class="toggle__text" aria-hidden="true"></span><span class="toggle__track" aria-hidden="true"></span></label>`;
  /** 环境名列表：少量直接列出，多了只列前几个 */
  const names = (list, max = 6) => list.slice(0, max).map((n) => `「${esc(n)}」`).join('、') + (list.length > max ? ` 等 ${list.length} 个` : '');
  const isNoise = (p) => typeof p.canvas === 'string' && p.canvas.toLowerCase() === 'noise';

  // 内核能力：隐私内核全部；Canvas + CJK 修复内核只有 CJK 字体过滤（连 Windows 自带中文字体一起藏）；Canvas 修复内核和原版都没有
  const ENGINE_LEVEL = { 'chromium-privacy-150': 3, 'chromium-canvas-font-fixed-150': 2, 'chromium-canvas-fixed-150': 1, chromium: 0 };
  const engineLevel = (e) => (e ? ENGINE_LEVEL[e.id] ?? (e.naturalMode ? 3 : 0) : 0);
  const engineName = (e) => (e ? `${esc(e.label)}${e.version ? ` ${esc(e.version)}` : ''}` : '未找到内核');
  /** 每个环境的生效值（读不了的配置跳过）：[[profile, effective]] */
  function effList(state) {
    const out = [];
    for (const p of state.profiles) {
      if (p.configError) continue;
      try { out.push([p, FP.effective(p, state.overview, state.engines)]); } catch { /* 异常配置在列表里另有提醒 */ }
    }
    return out;
  }

  // ---------- 隐私防护 ----------
  function protection(state) {
    const o = state.overview;
    if (!o) return loading('隐私防护');
    const level = engineLevel(o.engine);
    const privacy = level >= 3;
    const bucket = o.machine?.memoryBucket;
    const ready = !state.loading;
    const eff = ready ? effList(state) : [];
    const pick = (fn) => eff.filter(([p, e]) => fn(p, e)).map(([p]) => p.name);
    // 噪声模式按 canvas 字段算；固定在没有自然模式的内核上的另算（它们的 Canvas、音频、ClientRects 照样加噪）
    const noise = pick((p) => isNoise(p));
    const weak = pick((p, e) => !isNoise(p) && !!e.engine?.pinned && !e.engine.naturalMode);
    const customMem = pick((p, e) => p.deviceMemory != null && e.memory != null && e.memory !== bucket);
    // WebGL 显卡按 gpu 字段统计：真实显卡 / 按种子档案；按种子的再看和本机显卡是不是同一厂商（双显卡时可能不同）
    const gpuReal = pick((p, e) => e.gpu === 'real');
    const gpuSeed = pick((p, e) => e.gpu === 'seed');
    const gpuDiffer = pick((p, e) => e.gpu === 'seed' && !!e.webgl && FP.gpuMatch(e.webgl, o) === 'differ');
    const gpuMaybe = pick((p, e) => e.gpu === 'seed' && !!e.webgl && FP.gpuMatch(e.webgl, o) === 'maybe');
    const cjk = pick((p) => /^(zh|ja|ko)(-|$)/i.test(typeof p.lang === 'string' ? p.lang : ''));
    const badBrand = pick((p) => typeof p.brand === 'string' && p.brand !== '' && !FP.rules.BRANDS.includes(p.brand));
    const missed = new Set([...noise, ...weak, ...customMem, ...gpuSeed]).size;
    const needs = (lvl, ok = '已启用') => (level >= lvl ? status('ok', ok) : status('muted', '需要隐私内核'));

    // 少量环境直接列名字，多了只给数量
    const who = (list, what) => (list.length <= 3 ? `${names(list)}${what}` : `${list.length} 个环境${what}`);
    const current = `当前内核：${engineName(o.engine)}`;
    let banner;
    if (!o.engine) banner = alert('warn', '<b>没有找到可用的内核</b>启动器会拒绝打开环境，标着“需要隐私内核”的项目也都没有生效。请到「内核」页查看。');
    else if (!privacy) banner = alert('warn', `<b>部分防护需要隐私内核</b>当前内核是 ${engineName(o.engine)}，标着“需要隐私内核”的项目现在没有生效。`);
    else if (!ready) banner = alert('info', current);
    else if (missed) {
      const parts = [noise.length && who(noise, '用噪声模式'), weak.length && who(weak, '固定在非隐私内核'),
        customMem.length && who(customMem, '自定义了内存'), gpuSeed.length && who(gpuSeed, '的 WebGL 按种子档案')].filter(Boolean);
      banner = alert('warn', `<b>${missed} 个环境没有用上全部防护</b>${parts.join('；')}。${current}`);
    } else banner = alert('ok', `<b>全部防护已启用</b>${current}`);

    const cjkDesc = '语言包与第三方简繁中文字体对网页不可见，覆盖 Canvas、Worker、DOM 宽度和 @font-face local()；页面中文照常显示。'
      + (level === 2 ? '当前内核连 Windows 自带的微软雅黑、宋体也一起隐藏，真实的 Windows 不会这样。' : '');
    const noisy = noise.length + weak.length;
    const noisyText = () => [noise.length && `${noise.length} 个噪声模式`, weak.length && `${weak.length} 个固定在非隐私内核`].filter(Boolean).join(' · ');
    let gpuSide;
    if (!ready) gpuSide = status('muted', '正在读取…');
    else if (gpuDiffer.length || gpuMaybe.length) {
      gpuSide = status('warn', [gpuDiffer.length && `${gpuDiffer.length} 个与本机显卡厂商不同`,
        gpuMaybe.length && `${gpuMaybe.length} 个可能不同（双显卡）`].filter(Boolean).join(' · '));
    } else if (gpuSeed.length) gpuSide = status('muted', `${gpuReal.length} 个真实 · ${gpuSeed.length} 个按种子`);
    else gpuSide = status('ok', eff.length ? '全部用真实显卡' : '新建默认真实显卡');
    return page(`
      ${head('隐私防护', '所有环境共用这些防护，由内核补丁、启动参数和浏览器首选项共同完成。', `<button class="btn" data-action="nav" data-page="engine">${icon('chip')}查看内核</button>`)}
      ${banner}
      ${group('字体与语音', [
        row('font', '中文字体隐藏', cjkDesc, needs(2)),
        row('font', 'Windows 自带字体不随机隐藏', '内核会按种子随机藏约 2% 的字体；每台 Windows 都有的字体不再被藏，Office 和自装字体照旧随机。', needs(3)),
        row('monitor', '系统界面字体', 'CSS 的 menu、caption、status-bar 和 system-ui 报 Segoe UI，不再暴露 Microsoft YaHei UI。', needs(3)),
        row('speaker', '语音按语言过滤', '网页只能看到与环境语言相同的系统语音；没有对应语音时列表为空。', needs(3)),
      ])}
      ${group('渲染与硬件', [
        row('palette', 'Canvas 自然模式', '读回像素不加噪，像素陷阱找不到修改；每个环境用固定的文字渲染参数产生真实差异。',
          noisy ? status('warn', noisyText()) : needs(3)),
        row('speaker', '音频与 ClientRects 不加噪', '已知采样原样穿过音频图，文字矩形与未改动的 Chromium 逐值相同。',
          noisy ? status('warn', `${noisy} 个环境仍加噪`) : needs(3)),
        row('monitor', 'WebGL 显卡', '真实显卡：WebGL 渲染器和 WebGPU 适配器都报本机显卡，两者一致，新建环境默认用它。按种子档案：WebGL 报 13 款常见 Windows 显卡之一'
          + '（macOS 环境为 6 款 Apple 芯片，Linux 不伪装），WebGPU 仍报本机显卡，厂商不同时网页一比就能识破；双显卡的电脑上 WebGPU 只报浏览器正在用的那一块，'
          + '与档案可能相同也可能不同，以「体检」为准。', gpuSide),
        row('chip', '设备内存一致', `navigator.deviceMemory 与 Device-Memory 请求头都是本机档位（${esc(FP.num(bucket))} GB）；自定义内存的环境只改 JS 里的值，两者会不一致。`,
          customMem.length ? status('warn', `${customMem.length} 个环境自定义了内存`) : needs(3)),
        row('chip', 'CPU 线程取常见值', `没保存线程数的环境，内核按种子给出的少见值（如 10、14、18）就近改为常见值；macOS 环境交给内核的 Apple 机型表。本机 ${esc(FP.num(o.machine?.cpuThreads))} 线程。`, needs(3)),
      ])}
      ${group('网络与权限', [
        row('mic', 'WebRTC', '禁止不经代理的 UDP，WebRTC 不会绕过代理直连；部分通话功能可能不可用。', status('ok', '已限制')),
        row('world', '精确定位', '网页的定位请求默认拒绝，并清除以前的授权；网站仍可以用 IP 推测大致位置。', status('ok', '已拒绝')),
        row('font', '本地字体枚举', '网页不能用 Local Font Access 列出本机安装的字体，以前的授权一并清除。', status('ok', '已拒绝')),
        row('lock', '本机与局域网访问', '公网页面访问 127.0.0.1 和局域网地址（例如代理客户端的控制端口）默认拒绝，以前的授权一并清除。', status('ok', '已拒绝')),
        row('network', '网络预测与 QUIC', '关闭网络预测和 QUIC，浏览器改用其他受支持的传输。', status('ok', '已关闭')),
        row('terminal', '启动参数校验', '配置里的值先校验再拼进启动参数；被改坏的配置会拒绝启动，不会注入额外开关。', status('ok', '已启用')),
      ])}
      ${group('仍未覆盖', [
        row('monitor', 'WebGPU 与图形输出', 'WebGPU 适配器总是本机显卡，内核不伪装；WebGL 和不含文字的 Canvas 图像由本机显卡渲染，各环境相同（按种子档案只改 WebGL 报的名称和参数）。', status('muted', '未覆盖')),
        level >= 2 ? row('font', '中日韩语言包字体', '内核隐藏语言包字体（黑体、等线、楷体、仿宋等）时不看环境语言：中文、日文、韩文环境也看不到它们，系统界面字体报 Segoe UI；'
          + '真实的中文 Windows 能看到这些字体，界面字体是 Microsoft YaHei UI。根因在内核，启动参数补不上。',
          status('muted', cjk.length ? `${cjk.length} 个中日韩语言环境` : '未覆盖')) : '',
        row('world', '浏览器品牌', '内核只认 Chrome 和 Edge：Opera、Vivaldi 等效果等同不指定，其他名字还会让 UA 末尾多出一段。Edge 品牌复现不了真实 Edge 的 PlayReady 和在线语音；'
          + 'Chrome 品牌也没有真实 Chrome 自带的 Google 在线语音。', badBrand.length ? status('warn', `${badBrand.length} 个环境的品牌内核不识别`) : status('muted', '未覆盖')),
        privacy ? row('speaker', '音频与 ClientRects', '自然模式下是本机真实值，各环境相同。', status('muted', '未覆盖')) : '',
        row('monitor', '屏幕与输入设备', '屏幕分辨率、DPR、可用区域和触点数（maxTouchPoints）与本机一致。', status('muted', '未覆盖')),
        row('chip', '电池、存储与媒体设备', '电池状态、存储配额和摄像头 / 麦克风数量都是本机真实值。', status('muted', '未覆盖')),
      ], { sub: '所有环境共享本机真实值，可用来关联同一台电脑上的环境' })}`);
  }

  // ---------- 网络检查 ----------
  /** 环境名列表，运行中的注明 */
  const withState = (e) => e.names.map((n) => `「${esc(n)}」${e.running.includes(n) ? '<span class="weak">（运行中）</span>' : ''}`).join('、');
  /** 用自己的代理的环境：同一个代理账号归在一起；出口是上次检测看到的，可以在这里重新检测 */
  function ownProxies(state) {
    const byKey = new Map(); // key → { remote, names: [], running: [], exit }
    for (const p of state.profiles) {
      const remote = p.configError ? null : FP.remoteOf(p);
      if (!remote) continue;
      if (!byKey.has(remote.key)) byKey.set(remote.key, { remote, names: [], running: [], exit: null });
      const e = byKey.get(remote.key);
      e.names.push(p.name);
      if (p.running) e.running.push(p.name);
      if (p.exit && (!e.exit || p.exit.checkedAt > e.exit.checkedAt)) e.exit = p.exit;
    }
    return [...byKey.values()].map((e) => {
      const shared = e.names.length > 1, chk = local.exits.get(e.remote.key), x = chk?.result || e.exit;
      const side = chk?.queued ? status('muted', '等待中') : chk?.busy ? '<span class="status status--muted"><span class="ring" aria-hidden="true"></span>检测中</span>' : chk?.error ? status('warn', '不能用')
        : chk?.result ? status(x.rotating ? 'warn' : 'ok', x.rotating ? '每次换 IP' : `能用 · ${FP.num(x.ms / 1000)} 秒`) : '';
      const desc = [`${e.remote.user ? `账号 <span class="mono">${esc(e.remote.user)}</span> · ` : ''}${withState(e)}`,
        chk?.error ? `<span class="fwarn">${esc(chk.error)}</span>` : x ? esc(`出口 ${[x.ip, FP.exitPlace(x)].filter(Boolean).join(' · ')}${chk?.result ? '' : `（${FP.relTime(x.checkedAt)}检测）`}`) : '',
        shared ? '这些环境用同一个代理账号，出口很可能相同；要分开时给它们各用一个代理，或在账号里用不同的会话。' : ''].filter(Boolean).join('<br>');
      return row('vpn', `${esc(FP.proxyLabel(e.remote))}${shared ? ` <span class="tag tag--warn">${e.names.length} 个环境共用</span>` : ''}`, desc,
        `${side}<button class="btn" data-action="check-exit" data-name="${esc(e.names[0])}" data-key="${esc(e.remote.key)}"${chk?.busy ? ' disabled' : ''}>检测代理</button>`);
    });
  }

  /** 按环境的出口：自己的代理按账号归并，本机代理按端口归并（重复的标黄），其余按「跟随系统」「没有代理不打开」归并；risk 为 FP.directRisk 的原因 */
  function exits(state, risk) {
    const ports = new Map(); // 端口 → { urls: Set, names: [], running: [] }
    const system = [], require = [], broken = [];
    for (const p of state.profiles) {
      if (p.configError || FP.remoteOf(p)) continue;
      if (p.remoteProxy) { broken.push(p.name); continue; }
      const raw = typeof p.localProxy === 'string' ? p.localProxy : '';
      const proxy = FP.rules.parseLocalProxy(raw);
      if (proxy) {
        if (!ports.has(proxy.port)) ports.set(proxy.port, { urls: new Set(), names: [], running: [] });
        const e = ports.get(proxy.port);
        e.urls.add(raw);
        e.names.push(p.name);
        if (p.running) e.running.push(p.name);
      } else if (raw) broken.push(p.name);
      else if (p.requireProxy === true) require.push(p.name);
      else system.push(p.name);
    }
    const rows = ownProxies(state).concat([...ports].sort((a, b) => a[0] - b[0]).map(([port, e]) => {
      const shared = e.names.length > 1;
      const chk = local.ports.get(port);
      let result = '';
      if (chk?.busy) result = '<span class="status status--muted"><span class="ring" aria-hidden="true"></span>检测中</span>';
      else if (chk?.error) result = status('warn', chk.error);
      else if (chk?.result) {
        const r = chk.result;
        result = r.listening ? status('ok', r.owner?.name ? `在监听 · ${r.owner.name}` : '在监听') : status('warn', '没有在监听');
      }
      const title = `本机代理端口 ${port}${shared ? ` <span class="tag tag--warn">${e.names.length} 个环境共用出口</span>` : ''}`;
      const desc = `<span class="mono">${[...e.urls].map(esc).join('、')}</span> · ${withState(e)}`
        + (shared ? '<br>这些环境的出口相同，网站看到的是同一个 IP；要分开时，在代理软件里给它们各开一个入站端口。' : '');
      const btn = `<button class="btn" data-action="check-port" data-port="${port}" data-url="${esc([...e.urls][0])}"${chk?.busy ? ' disabled' : ''}>检测端口</button>`;
      return row('vpn', title, desc, `${result}${btn}`);
    }));
    if (system.length) {
      // 与启动器同一条规则（FP.directRisk）：没接管外网路由的 TUN、PAC、不覆盖 HTTPS 的系统代理都挡不住直连
      rows.push(row('world', '跟随系统代理 / TUN', `${names(system, 8)}${risk.length ? `<br>${esc(`当前流量可能直连：${risk.join('；')}`)}。` : ''}`,
        risk.length ? status('warn', `${system.length} 个环境可能直连`) : status('muted', `${system.length} 个环境`)));
    }
    if (require.length) {
      // 与启动器同一条规则：能挡住直连的系统代理，或接管外网路由且 IPv6 不绕过的 TUN 才算；PAC 不算
      const block = FP.requireProxyBlock(state.overview?.network);
      rows.push(row('lock', '跟随系统，没有检测到代理就不打开', `${names(require, 8)}${block ? `<br>${esc(block)}。` : ''}`,
        block ? status('warn', `${require.length} 个现在会拒绝打开`) : status('ok', `${require.length} 个环境`)));
    }
    if (broken.length) rows.push(row('warning', '代理地址无效', `${names(broken, 8)}：启动器会拒绝打开，请在编辑页重新填写代理。`, status('warn', `${broken.length} 个环境`)));
    if (!rows.length) rows.push(row('profiles', state.loading ? '正在读取环境…' : '还没有环境', ''));
    return rows;
  }

  function network(state) {
    const o = state.overview;
    if (!o) return loading('网络检查');
    const n = o.network || {};
    const sp = n.systemProxy || {}, tun = n.tun || {}, v6 = n.ipv6 || {};
    const warnings = FP.networkWarnings(n);
    const warn = (id) => warnings.find((w) => w.id === id);
    // 跟随系统的环境会不会直连、哪些出口真正挡得住（与启动器同一条规则：fp.ps1 Get-FpDirectRisk）
    const risk = FP.directRisk(n);
    const cover = FP.networkCover(n);
    const incomplete = sp.coversHttps == null || sp.bypassAll == null || tun.routed == null;
    const btn = `<button class="btn${local.checking ? ' is-busy' : ''}" data-action="recheck-network" ${local.checking ? 'disabled' : ''}>${
      local.checking ? '<span class="ring" aria-hidden="true"></span>检测中' : icon('refresh') + '重新检测'}</button>`;
    const checked = `上次检测：${esc(FP.relTime(n.checkedAt))}。每次打开环境时，启动器也会重新检测。`;
    const via = [cover.proxy && `系统代理 ${esc(sp.server)}`, cover.tun && `TUN ${esc(tun.adapter)}`].filter(Boolean);
    const banner = warnings.length
      ? alert('warn', `<b>有 ${warnings.length} 项需注意</b>${warnings.map((w) => esc(w.text)).join('<br>')}<br>${checked}`)
      : alert('info', `<b>网络跟随系统代理 / TUN</b>${via.join('、')}，没有需注意的项。${checked}`);

    let v6Row;
    if (!tun.detected) v6Row = row('network', 'IPv6', '只在检测到 TUN 时检查：看 IPv6 默认路由是否经过 TUN。', status('muted', '未检查'));
    else if (warn('ipv6')) v6Row = row('network', 'IPv6 可能绕过 TUN', esc(warn('ipv6').text), status('warn', '需注意'));
    else if (v6.bypassesTun && cover.proxy) {
      v6Row = row('network', 'IPv6', `IPv6 默认路由走 ${esc(v6.adapter)}，没有经过 TUN；当前开着系统代理，浏览器的 HTTP(S) 走代理，不受影响。关闭系统代理、只靠 TUN 时需要处理。`, status('muted', '不受影响'));
    } else if (v6.bypassesTun) {
      // 系统代理开着却挡不住直连（PAC、不覆盖 HTTPS、例外 *）：IPv6 同样会绕过 TUN
      v6Row = row('network', 'IPv6 可能绕过 TUN', `IPv6 默认路由走 ${esc(v6.adapter)}，没有经过 TUN；系统代理挡不住直连时，支持 IPv6 的网站会看到真实 IPv6。`
        + '请在代理软件开启 IPv6 接管，或在该网卡关闭 IPv6。', status('warn', '需注意'));
    } else v6Row = row('network', 'IPv6', 'IPv6 默认路由经过 TUN，或本机没有可用的公网 IPv6。', status('ok', '未绕过'));
    const socks = warn('socks');
    const value = (text) => `<span class="path">${esc(text)}</span>`;

    // 系统代理开着却挡不住直连的原因（PAC 优先、只有按协议的条目、例外列表里有 *）
    let spSide, spNote = '';
    if (!sp.enabled) spSide = status(risk.length ? 'warn' : 'muted', '未开启');
    else if (cover.proxy) spSide = `${value(sp.server)}${status('ok', '已开启')}`;
    else if (incomplete) spSide = `${value(sp.server)}${status('warn', '无法确认')}`;
    else if (sp.pac) { spSide = `${value(sp.server)}${status('warn', 'PAC 优先')}`; spNote = '设置了 PAC 时 Chromium 先按 PAC 脚本走，手动代理只在取不到脚本时才用。'; }
    else if (sp.coversHttps !== true) { spSide = `${value(sp.server)}${status('warn', '不含 HTTPS')}`; spNote = '只有按协议的条目，没有 https= 或 socks=：HTTPS 网站会直连。'; }
    else { spSide = `${value(sp.server)}${status('warn', '例外列表有 *')}`; spNote = '例外列表里有 *：所有网站都不走代理。'; }
    // PAC：脚本可能对网站返回 DIRECT；只有接管外网路由的 TUN 兜得住。「自动检测设置」（WPAD）只作说明
    const wpad = sp.autoDetect === true ? '<br>Windows「自动检测设置」开着，网络里有 WPAD 时它会优先于手动代理。' : '';
    const pacSide = sp.pac ? `${value(sp.pac)}${cover.tun ? status('muted', '已设置') : status('warn', '可能直连')}` : status('muted', '未设置');
    let tunSide;
    if (!tun.detected) tunSide = status(risk.length ? 'warn' : 'muted', '未检测到');
    else if (tun.routeError) tunSide = `${value(tun.adapter)}${status('warn', '无法确认路由')}`;
    else if (tun.routed === true) tunSide = `${value(tun.adapter)}${status('ok', '接管外网路由')}`;
    else tunSide = `${value(tun.adapter)}${status('warn', tun.routed === false ? '外网路由不经过它' : '无法确认')}`;

    return page(`
      ${head('网络检查', '只读查看系统代理、PAC、TUN 与 IPv6 路由，不修改任何系统设置。', btn)}
      ${banner}
      ${group('出口', [
        row('world', '系统代理', `没有设代理的环境，流量交给 Windows 系统代理；设了自己的代理的环境，也先经过它去连那个代理。${spNote ? `<br>${esc(spNote)}` : ''}`, spSide),
        row('code', 'PAC 自动代理', `Windows 的自动配置脚本；设置后 Chromium 优先按脚本选择代理，脚本可能对网站返回 DIRECT。${wpad}`, pacSide),
        row('vpn', 'TUN 网卡', '按名称识别常见的 TUN / VPN 虚拟网卡（Clash、sing-box、WireGuard 等），再看访问外网的路由是否经过它：'
          + `Tailscale、ZeroTier 这类组网 VPN 常驻，却只接管组网流量。${tun.routeError ? `<br>${esc(`查不了路由：${tun.routeError}`)}` : ''}`, tunSide),
        v6Row,
        row('world', 'DNS', 'DNS 出口由系统和 TUN 决定，本工具不改动。', status('muted', '跟随系统')),
      ])}
      ${group('按环境的出口', exits(state, risk), { id: 'net-exits', sub: '设了自己的代理或本机代理端口的环境不跟随系统代理；代理登录不上、端口没在监听时拒绝打开（失效即断网）' })}
      ${group('浏览器侧限制', [
        row('key', 'SOCKS 代理', socks ? esc(socks.text) : '系统代理里没有 socks= 条目。', socks ? status('warn', '存在') : status('ok', '未使用')),
        row('mic', 'WebRTC', '禁止不经代理的 UDP。', status('ok', '已限制')),
        row('lock', '本地网络访问', '公网页面访问 127.0.0.1 和局域网地址默认拒绝。', status('ok', '已拒绝')),
      ])}
      <div class="sgroup">${alert('info', '跟随系统代理不等于自动阻止直连：代理关闭、TUN 规则里的 DIRECT 或 IPv6 绕过都可能产生直连。要失效即断网，请给环境设自己的代理或本机代理端口。')}</div>`);
  }

  // ---------- 内核 ----------
  // 'ok' 只说明构建清单 fp-engine.json 与目录对得上（内核名称、配方、chrome.dll 大小），不是内容校验
  const CHECK_TEXT = {
    ok: '清单相符<span class="weak">（只核对内核名称、配方和 chrome.dll 大小，不核对文件内容）</span>',
    unverified: '<span class="fwarn" title="没有构建清单 fp-engine.json（旧构建）：照常使用，但确认不了目录里是不是这个内核">未验证（旧构建，没有构建清单）</span>',
    mismatch: '<span class="fwarn">构建清单与目录不符，拒绝启动：请重新运行安装程序</span>',
  };
  /** 没有固定在最新内核上的固定环境（配置损坏的不算）：可以改回自动，跟着用最新内核 */
  const pinnedOld = (state, newest) => state.profiles.filter((p) => !p.configError && typeof p.engine === 'string' && p.engine && p.engine !== newest.id);
  function engine(state) {
    // 内核目录来自 listEngines，不依赖概览。第一个是最新内核（启动器的选择顺序），没装也列出；没装的旧内核只在有环境固定到它时列出
    const list = state.engines?.engines;
    const openBtn = `<button class="btn" data-action="page-open-folder" data-dir="install">${icon('folder')}打开安装目录</button>`;
    if (!list) {
      if (!local.enginesError) return skeleton('内核');
      return page(`${head('内核', '没有读到内核目录。', `<button class="btn" data-action="page-reload-engines">${icon('refresh')}重试</button>`)}
        ${alert('warn', `<b>读取失败</b>${esc(local.enginesError)}`)}`);
    }
    const newest = list[0];
    const curEngine = list.find((e) => e.exists) || null;
    const build = state.engines.build;
    const building = build?.state === 'running';
    const block = state.engines.buildBlock || '';
    const rows = list.filter((e) => e === newest || e.exists || Number(e.pinned) > 0).map((e) => {
      const feats = (e.features || []).map(esc).join(' · ');
      let desc = `<span class="mono">${esc(e.id)}\\chrome.exe</span>${feats ? ' · ' + feats : ''}`;
      if (e.id === 'chromium') desc += '。上游原版，没有修复，可用于对照。';
      else if (e !== newest && e !== curEngine) desc += '。旧内核，只有固定到它的环境会用。';
      const pinned = Number(e.pinned) || 0;
      // 原版内核不是这个项目构建的，本来就没有构建清单：不算“未验证”
      const checkText = e.id === 'chromium' && e.check === 'unverified' ? '原版内核（不需要构建清单）' : CHECK_TEXT[e.check] || '';
      const missing = e === newest && !e.exists && !building
        && (block ? `<span class="fwarn">${esc(block)}</span>` : '用安装目录里的原版内核在本机生成，约 430 MB，只要几秒；不联网，不改原版内核');
      const meta = [e.version && `版本 ${esc(e.version)}`, e.exists && checkText, missing,
        pinned && (e.exists ? `${pinned} 个环境固定到这里` : `<span class="fwarn">${pinned} 个环境固定到这里，打开时会拒绝</span>`)].filter(Boolean);
      if (meta.length) desc += `<div class="scard__meta">${meta.join('<span class="sep">·</span>')}</div>`;
      let side;
      if (e.exists && e.check === 'mismatch') side = status('warn', '不能使用');
      else if (e === curEngine) side = status('ok', e === newest ? '默认' : '正在使用');
      else if (e.exists) side = status('muted', '已就绪');
      else if (e !== newest) side = status('muted', '未安装');
      else if (building) side = `<span class="status status--muted"><span class="ring" aria-hidden="true"></span><span data-build-text role="status">${esc(buildText(build))}</span></span>`;
      else side = `${status('muted', '未安装')}<button class="btn btn--accent" data-action="build-engine"${block ? ' disabled' : ''}>${icon('repair')}安装</button>`;
      return row('chip', `${esc(e.label)}${e === newest ? '<span class="tag tag--accent">最新</span>' : ''}`, desc, side);
    });
    const ready = !state.loading;
    const unpinned = ready ? state.profiles.filter((p) => !p.configError && !(typeof p.engine === 'string' && p.engine)) : [];
    const pinDesc = !ready ? '正在读取环境…' : !curEngine ? '没有可用的内核，不能固定。'
      : unpinned.length ? `${unpinned.length} 个环境没有固定内核，用默认的「${engineName(curEngine)}」；装了更新的内核后会自动换用，指纹随之变化一次。固定后就只用现在这个内核，它不在时拒绝打开，不会换用别的。`
        : '所有环境都已固定内核。';
    const canPin = ready && !!curEngine && curEngine.check !== 'mismatch' && unpinned.length > 0 && !local.pinning;
    const ring = '<span class="ring" aria-hidden="true"></span>';
    const pinBtn = `<button class="btn" data-action="pin-all" title="把没有固定内核的环境固定到当前内核" aria-label="把没有固定内核的环境固定到当前内核"${canPin ? '' : ' disabled'}>${
      local.pinning ? ring : icon('pin')}全部固定…</button>`;
    const old = ready && newest.exists ? pinnedOld(state, newest) : [];
    const canUnpin = old.length > 0 && newest.check !== 'mismatch' && !local.pinning;
    const failed = build?.state === 'failed';
    return page(`
      ${head('内核', '新环境和没有固定内核的环境都用最新的内核；也可以在编辑页给单个环境固定某个内核。', openBtn)}
      ${!curEngine ? alert('warn', `<b>没有找到可用的内核</b>启动器会拒绝打开环境。${block ? '请重新运行安装程序，它自带最新内核。' : '请安装最新内核。'}`)
        : !newest.exists && !building ? alert('warn', `<b>最新内核还没有安装</b>没有固定内核的环境现在用的是「${engineName(curEngine)}」，安装后会自动换用最新内核。`) : ''}
      ${failed ? alert('error', `<b>没有装好最新内核</b>${esc(build.message || '原因不明')}。没有留下半成品，可以再试一次。`) : ''}
      ${group('内核目录', rows, { sub: state.engines.version ? `默认版本 ${state.engines.version}` : '' })}
      ${group('已有环境', [
        row('pin', '跟随默认内核的环境', pinDesc, pinBtn),
        old.length ? row('history', '固定在旧内核上的环境', `${names(old.map((p) => p.name))} 共 ${old.length} 个，不会自动换用最新内核。改用后指纹会变化一次。`,
          `<button class="btn" data-action="use-latest"${canUnpin ? '' : ' disabled'}>${local.pinning ? ring : icon('refresh')}改用最新内核…</button>`) : '',
      ], { id: 'engine-pin' })}
      <div class="sgroup">${alert('warn', '<b>换内核会让已有环境的指纹变化一次</b>含文字的 Canvas、音频、ClientRects、字体列表、系统字体名、语音列表、deviceMemory 和多数环境的 CPU 线程数都会变，像浏览器升级一样；已登录的账号可能因此遇到额外验证。')}</div>`);
  }
  const buildText = (b) => (b && b.percent >= 99 ? '正在核对…' : `正在安装 ${Number(b?.percent) || 0}%`);

  /** 读内核目录（每次进内核页都重读：固定数量、验证状态会变） */
  async function loadEngines() {
    try {
      const before = JSON.stringify(FP.state.engines);
      await FP.loadEngines(true);
      local.enginesError = '';
      if (JSON.stringify(FP.state.engines) !== before) rerender('engine');
      // 刷新页面时构建可能还在跑：接着看进度
      if (FP.state.engines?.build?.state === 'running') watchBuild();
    } catch (e) {
      local.enginesError = e?.message || String(e);
      if (FP.state.engines) FP.app.notify('刷新内核目录失败', { sub: local.enginesError, type: 'error', ms: 5000 });
      else rerender('engine');
    }
  }

  const pause = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });
  /** 看着本机构建跑完：只改进度文字，不重画整页；结束后概览、语言包名单和列表一起更新。换页后继续看，重复调用只有一个在跑 */
  async function watchBuild() {
    if (local.polling) return;
    local.polling = true;
    let misses = 0;
    try {
      while (FP.state.engines?.build?.state === 'running') {
        await pause(350);
        try { await FP.loadEngines(true); misses = 0; } catch (e) { if (++misses >= 5) throw e; continue; }
        const el = document.querySelector('[data-build-text]');
        if (el) el.textContent = buildText(FP.state.engines.build);
      }
      const b = FP.state.engines?.build;
      if (b?.state === 'done') {
        await Promise.allSettled([
          api.getOverview().then((o) => { FP.state.overview = o; FP.state.overviewError = ''; }),
          FP.loadChoices(true),
        ]);
        await FP.app.reloadList();
        FP.app.notify('最新内核已经装好，现在是默认内核', { sub: '正在运行的环境关闭后再打开才会换用它', ms: 6000 });
      } else if (b?.state === 'failed') FP.app.notify('没有装好最新内核', { sub: b.message || '', type: 'error', ms: 8000 });
    } catch (e) {
      FP.app.notify('读不到安装进度', { sub: e?.message || String(e), type: 'error', ms: 6000 });
    } finally {
      local.polling = false;
      FP.app.renderHeader();
      FP.app.renderNav();
      rerender('engine');
      rerender('protection');
    }
  }
  /** 批量固定或改回自动（engineId 为 null），改完刷新列表和内核页；返回接口的结果，失败时已经提示过、返回 null */
  async function pinBatch(todo, engineId, failTitle) {
    local.pinning = true;
    rerender('engine');
    let r = null;
    try {
      r = await api.pinProfiles(todo, engineId);
    } catch (e) {
      FP.app.notify(failTitle, { sub: e?.message || String(e), type: 'error', ms: 6000 });
    }
    await FP.app.reloadList();
    try { await FP.loadEngines(true); } catch { /* 固定数量下次进页面再读 */ }
    local.pinning = false;
    rerender('engine');
    return r && { updated: Array.isArray(r.updated) ? r.updated : [], failed: Array.isArray(r.failed) ? r.failed : [] };
  }

  // ---------- 设置 ----------
  function settings(state) {
    const s = state.settings || {};
    const o = state.overview;
    const dir = (path, which) => (path ? `<span class="path" title="${esc(path)}">${esc(path)}</span><button class="btn" data-action="page-open-folder" data-dir="${which}">打开</button>`
      : state.overviewError ? status('warn', '无法读取') : status('muted', '正在读取…'));
    const theme = `<label class="combo" style="width:180px"><select data-ui="theme" aria-label="应用主题">${
      [['light', '浅色'], ['dark', '深色'], ['system', '跟随系统']].map(([v, l]) => `<option value="${v}"${state.theme === v ? ' selected' : ''}>${l}</option>`).join('')
    }</select>${icon('chevronDown')}</label>`;
    return page(`
      ${head('设置', '这些设置只保存在本机。')}
      ${group('外观', [
        row('palette', '应用主题', '跟随系统时随 Windows 的浅色 / 深色自动切换。', theme),
        row('menu', '收起导航栏', '只显示图标；也可以点导航栏顶部的菜单按钮。', toggle('data-ui-setting="navMini"', state.navMini, '收起导航栏')),
        row('pane', '详细信息窗格', '在环境列表右侧显示选中环境的详细信息。', toggle('data-ui-setting="showPane"', state.showPane, '详细信息窗格')),
      ], { id: 'set-look' })}
      ${group('打开环境', [
        row('play', '打开或关闭多个环境前确认', '一次打开或关闭 2 个或更多环境时先确认。', toggle('data-setting="confirmBatch"', s.confirmBatch ?? true, '打开或关闭多个环境前确认')),
      ], { id: 'set-launch' })}
      ${group('目录', [
        row('folder', '安装目录', '内核、启动器和环境目录都在这里。', dir(o?.installDir, 'install')),
        row('folder', '环境目录', '每个环境一个文件夹，里面是 fingerprint.json 和浏览器数据。移到回收站的环境从 Windows 回收站还原后，点列表的「刷新」。', dir(o?.profilesDir, 'profiles')),
      ], { id: 'set-dirs' })}
      ${group('关于', [
        row('<img class="scard__logo" src="img/logo.svg" alt="">', `指纹浏览器${o?.version ? ` ${esc(o.version)}` : ''}`,
          `${o?.engine ? `内核：${engineName(o.engine)}。` : ''}只在本机运行，不收集数据，也不自动检查更新；只有「检测代理」会经环境自己的代理查询出口 IP（ipinfo.io 和 Cloudflare）。「查看新版本」用系统默认浏览器打开发布页。`,
          `<button class="btn" data-action="open-release-page">${icon('world')}查看新版本</button>`),
        row('note', '许可证', '启动器和界面使用 MIT 许可证；内核基于 fingerprint-chromium（BSD-3-Clause）和 Chromium，修改内容见源码仓库。许可证全文在安装目录的 LICENSE.txt 和 THIRD-PARTY-NOTICES.txt。',
          `<button class="btn" data-action="page-open-folder" data-dir="install">${icon('folder')}打开</button>`),
        row('keyboard', '快捷键', 'Ctrl+K 搜索；Alt+N 新建；列表里 Enter 打开、F2 编辑、Delete 移到回收站、Ctrl+A 全选、Shift+F10 菜单；表单里 Ctrl+Enter 保存。'),
      ], { id: 'set-about' })}`);
  }

  // ---------- 注册 ----------
  FP.pages = Object.assign(FP.pages || {}, { protection, network, engine, settings });
  FP.pageEnter = Object.assign(FP.pageEnter || {}, {
    engine: () => { loadEngines(); },
    // 端口检测结果只在这一次停留里有效（端口状态随时会变）；进页面的微任务里清掉，画面上看不到旧结果
    network: () => { if (local.ports.size || local.exits.size) { local.ports.clear(); local.exits.clear(); rerender('network'); } },
  });

  Object.assign(FP.actions, {
    async 'recheck-network'() {
      if (local.checking) return;
      local.checking = true;
      rerender('network');
      try {
        const n = await api.runNetworkCheck();
        if (FP.state.overview) FP.state.overview = { ...FP.state.overview, network: n };
        const w = FP.networkWarnings(n);
        FP.app.notify('检测完成', { sub: w.length ? `有 ${w.length} 项需注意` : '没有发现需注意的项', type: w.length ? 'warning' : 'success' });
      } catch (e) {
        FP.app.notify('检测失败', { sub: e?.message || String(e), type: 'error', ms: 5000 });
      } finally {
        local.checking = false;
        const refocus = FP.state.page === 'network' && (!document.activeElement || document.activeElement === document.body);
        rerender('network');
        FP.app.renderHeader();
        FP.app.renderNav();
        if (refocus) document.querySelector('[data-action="recheck-network"]')?.focus();
      }
    },
    /** 检测本机代理端口有没有程序在监听（只连 127.0.0.1）；结果留在这一页，换页后重新检测 */
    async 'check-port'(el) {
      const port = Number(el.dataset.port);
      if (!port || local.ports.get(port)?.busy) return;
      local.ports.set(port, { busy: true });
      rerender('network');
      try {
        local.ports.set(port, { result: await api.checkLocalProxy(el.dataset.url) });
      } catch (e) {
        local.ports.set(port, { error: e instanceof FP.ValidationError ? Object.values(e.fields || {})[0] || e.message : e?.message || String(e) });
      }
      rerender('network');
      document.querySelector(`[data-action="check-port"][data-port="${port}"]`)?.focus({ preventScroll: true });
    },
    /** 经一个环境自己的代理看出口；结果也记进这个环境（profiles 里的 exit.json） */
    async 'check-exit'(el) {
      const { name, key } = el.dataset;
      if (local.exits.get(key)?.busy) return;
      local.exits.set(key, { busy: true, queued: true });
      const started = () => { local.exits.set(key, { busy: true }); rerender('network'); };
      rerender('network');
      try { local.exits.set(key, { result: await FP.proxy.check({ name }, { onStart: started }) }); } catch (e) { local.exits.set(key, { error: e?.message || String(e) }); }
      try { FP.app.setProfiles(await api.listProfiles()); } catch { /* 列表下次刷新再更新 */ }
      rerender('network');
      // 等的时候焦点可能已经去了别处（例如搜索框）：只在焦点落空时放回来
      if (!document.activeElement || document.activeElement === document.body) document.querySelector(`[data-action="check-exit"][data-key="${CSS.escape(key)}"]`)?.focus({ preventScroll: true });
    },
    /** 启动时没读到概览：重新读一次，成功后状态栏、导航和当前页一起更新 */
    async 'reload-overview'() {
      if (local.overviewLoading) return;
      local.overviewLoading = true;
      const pageId = FP.state.page;
      if (pageId !== 'profiles' && pageId !== 'edit') FP.app.renderPage();
      try {
        FP.state.overview = await api.getOverview();
        FP.state.overviewError = '';
      } catch (e) {
        FP.state.overviewError = e?.message || String(e);
        FP.app.notify('仍然无法读取内核与网络状态', { sub: FP.state.overviewError, type: 'error', ms: 5000 });
      } finally {
        local.overviewLoading = false;
        FP.app.renderHeader();
        if (FP.state.page === 'profiles') FP.app.refreshList();
        else if (FP.state.page === 'edit') FP.app.renderNav();
        else FP.app.renderPage();
      }
    },
    /** 把没有固定内核的环境固定到当前（自动选出的）内核；运行中的跳过（启动器也会拒绝） */
    async 'pin-all'() {
      const list = FP.state.engines?.engines || [];
      const cur = list.find((e) => e.exists);
      if (!cur || local.pinning) return;
      const unpinned = FP.state.profiles.filter((p) => !p.configError && !(typeof p.engine === 'string' && p.engine));
      const running = unpinned.filter((p) => p.running).map((p) => p.name);
      const todo = unpinned.filter((p) => !p.running).map((p) => p.name);
      if (!todo.length) {
        FP.app.notify(running.length ? '没有固定的环境都在运行' : '所有环境都已固定内核', { sub: running.length ? '关闭它们的浏览器窗口后再固定' : '', type: 'info' });
        return;
      }
      const yes = await FP.app.confirmDialog({
        title: `把 ${todo.length} 个环境固定到当前内核？`,
        body: `${FP.app.nameList(todo)}<p>固定到「${engineName(cur)}」。以后安装或删除别的内核，这些环境仍用它打开；它不在时拒绝打开，不会换用别的内核。${
          running.length ? `另有 ${running.length} 个正在运行，会跳过。` : ''}</p>`,
        ok: '固定',
      });
      if (!yes) return;
      const r = await pinBatch(todo, cur.id, '没有固定');
      if (!r) return;
      if (r.updated.length) FP.app.notify(`已把 ${r.updated.length} 个环境固定到「${cur.label}」`, { sub: '想改回自动，在编辑页的「内核」里选' });
      if (r.failed.length) FP.app.failedNotice(`${r.failed.length} 个没有固定`, r.failed);
    },
    /** 把固定在旧内核上的环境改回自动：跟着用最新内核。运行中的跳过 */
    async 'use-latest'() {
      const newest = FP.state.engines?.engines?.[0];
      if (!newest?.exists || local.pinning) return;
      const old = pinnedOld(FP.state, newest);
      const running = old.filter((p) => p.running).map((p) => p.name);
      const todo = old.filter((p) => !p.running).map((p) => p.name);
      if (!todo.length) {
        FP.app.notify(running.length ? '这些环境都在运行' : '没有固定在旧内核上的环境', { sub: running.length ? '关闭它们的浏览器窗口后再改' : '', type: 'info' });
        return;
      }
      const yes = await FP.app.confirmDialog({
        title: `让 ${todo.length} 个环境改用最新内核？`,
        body: `${FP.app.nameList(todo)}<p>取消固定，下次打开时用「${engineName(newest)}」。它们的指纹会变化一次，已登录的账号可能遇到额外验证；想换回来，可以在编辑页重新固定到旧内核。${
          running.length ? `另有 ${running.length} 个正在运行，会跳过。` : ''}</p>`,
        ok: '改用最新内核',
      });
      if (!yes) return;
      const r = await pinBatch(todo, null, '没有改动');
      if (!r) return;
      if (r.updated.length) FP.app.notify(`${r.updated.length} 个环境下次打开时用最新内核`);
      if (r.failed.length) FP.app.failedNotice(`${r.failed.length} 个没有改`, r.failed);
    },
    /** 用安装目录里的原版内核在本机构建最新内核：先说明会影响哪些环境 */
    async 'build-engine'() {
      const newest = FP.state.engines?.engines?.[0];
      if (!newest || newest.exists || FP.state.engines.build?.state === 'running') return;
      const auto = FP.state.profiles.filter((p) => !p.configError && !(typeof p.engine === 'string' && p.engine)).length;
      const yes = await FP.app.confirmDialog({
        title: `安装「${newest.label}」？`,
        body: `<p>用安装目录里的原版内核在本机生成，约 430 MB，只要几秒；不联网，不改原版内核。</p>${auto
          ? `<p>装好后它就是默认内核：${auto} 个没有固定内核的环境下次打开时会换用它，指纹各变化一次，已登录的账号可能遇到额外验证。不想变的环境，请先取消，用下面的「全部固定…」把它们固定到现在的内核。</p>` : ''}`,
        ok: '安装',
      });
      if (!yes) return;
      try {
        FP.state.engines = await api.buildEngine();
      } catch (e) {
        FP.app.notify('不能安装最新内核', { sub: e?.message || String(e), type: 'error', ms: 8000 });
        loadEngines();
        return;
      }
      rerender('engine');
      watchBuild();
    },
    async 'open-release-page'() {
      try {
        const r = await api.openReleasePage();
        FP.app.notify('已用默认浏览器打开发布页', { sub: r.url, type: 'info' });
      } catch (e) {
        FP.app.notify('打开失败', { sub: e?.message || String(e), type: 'error', ms: 5000 });
      }
    },
    'page-reload-engines'() { local.enginesError = ''; rerender('engine'); loadEngines(); },
    async 'page-open-folder'(el) {
      const install = el.dataset.dir === 'install';
      try {
        const r = await (install ? api.openInstallFolder() : api.openProfilesFolder());
        FP.app.notify(install ? '已打开安装目录' : '已打开环境目录', { sub: r.path, type: 'info' });
      } catch (e) {
        FP.app.notify('打开失败', { sub: e?.message || String(e), type: 'error', ms: 5000 });
      }
    },
  });

  document.addEventListener('change', async (e) => {
    const t = e.target;
    if (t.matches('[data-setting]')) {
      try {
        FP.state.settings = await api.saveSettings({ [t.dataset.setting]: t.checked });
        FP.app.notify('设置已保存', { ms: 1400 });
      } catch (err) {
        t.checked = !t.checked;
        FP.app.notify('设置没有保存', { sub: err?.message || String(err), type: 'error', ms: 5000 });
      }
    } else if (t.matches('[data-ui-setting="navMini"]')) {
      FP.state.navMini = t.checked;
      FP.app.renderNav();
      api.saveSettings({ navMini: t.checked }).catch(() => {});
    } else if (t.matches('[data-ui-setting="showPane"]')) {
      FP.state.showPane = t.checked;
      api.saveSettings({ showPane: t.checked }).catch(() => {});
    } else if (t.matches('[data-ui="theme"]')) {
      FP.app.setTheme(t.value);
    }
  });
})();
