/*
 * 界面核心：状态、标题栏、导航、环境列表（命令栏 / 筛选 / 详细列表 / 详细信息窗格）、状态栏、菜单、通知、对话框与全局事件。
 * 列表的选择方式与资源管理器相同：单击选中，Ctrl / Shift 多选，双击或 Enter 打开，F2 编辑，Delete 移到回收站，右键或 Shift+F10 弹出菜单。
 * 对话框（WinUI 内容对话框）：确认框、输入框（重命名、克隆、设置分组）、批量新建、导入配置；都是模态的，背后的页面 inert。
 */
(function () {
  'use strict';
  const FP = window.FP;
  const { api, icon, esc, num } = FP;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

  // 可选列（名称、状态固定显示）；w 是列宽，表格的最小宽度按显示的列相加（见 app.css .dl）。
  // 「最近打开」取自 state.json（新版启动器每次打开后写入），有记录后才能按它排序。
  const COLUMNS = [
    { id: 'platform', label: '平台', cls: 'col-platform', w: 80 },
    { id: 'region', label: '地区', cls: 'col-region', w: 128 },
    { id: 'hw', label: 'CPU', cls: 'col-hw', w: 80 },
    { id: 'render', label: '文字渲染', cls: 'col-render', w: 96 },
    { id: 'group', label: '分组', cls: 'col-group', w: 104 },
    { id: 'note', label: '备注', cls: 'col-note', w: 180 },
    { id: 'network', label: '网络', cls: 'col-network', w: 176 },
    { id: 'engine', label: '内核', cls: 'col-engine', w: 120 },
    { id: 'created', label: '创建时间', cls: 'col-created', sort: 'created', w: 132 },
    { id: 'last', label: '最近打开', cls: 'col-last', sort: 'recent', w: 96 },
  ];
  const DEFAULT_COLUMNS = ['platform', 'region', 'hw', 'render'];
  const SORTS = [['seq', '创建顺序'], ['name', '名称'], ['created', '创建时间'], ['recent', '最近打开']];
  const FILTERS = [['all', '全部'], ['running', '运行中'], ['idle', '未运行'], ['attention', '需注意']];
  const TAG_TEXT = { twin: '参数重复', exit: '时区不符', platform: '跨平台', seed: '种子无效', config: '配置损坏' };
  // 一行只显示一个提醒标签（其余的算进「+N」）：按启动器会不会拒绝打开排先后
  const TAG_ORDER = ['config', 'seed', 'region', 'invalid', 'engine', 'exit', 'twin', 'cpu', 'platform', 'gpu', 'brand'];
  // 分组筛选：ALL_GROUPS = 不按分组筛选，'' = 未分组
  const ALL_GROUPS = '*';
  // 内核的短名（列表列宽有限）
  const ENGINE_SHORT = { 'chromium-privacy-150': '隐私 150', 'chromium-canvas-font-fixed-150': 'Canvas+CJK 150', 'chromium-canvas-fixed-150': 'Canvas 150', chromium: '原版' };
  const NET_TEXT = { system: '跟随系统', require: '必须有代理', local: '本机代理', remote: '自己的代理' };
  const IMPORT_MAX = 60 * 1024;
  const POLL_MS = 5000;
  const NOTIFY_MAX = 3;
  const ROW_H = 40;

  const NAV = [
    { id: 'profiles', label: '环境', icon: 'profiles' },
    { id: 'protection', label: '隐私防护', icon: 'shield' },
    { id: 'network', label: '网络检查', icon: 'network' },
    { id: 'engine', label: '内核', icon: 'chip' },
  ];
  const NAV_SETTINGS = { id: 'settings', label: '设置', icon: 'settings' };

  const state = (FP.state = {
    page: 'profiles',
    edit: null,
    overview: null,
    overviewError: '',
    profiles: [],
    loading: true,
    loadError: '',
    filter: 'all',
    group: ALL_GROUPS,  // 分组筛选
    query: '',
    sort: { key: 'seq', dir: 'asc' },
    selected: new Set(),
    anchor: null,       // Shift 多选的起点
    current: null,      // 键盘焦点所在的行：只有这一行 tabindex=0
    launching: new Set(),
    closing: new Set(), // 已发出关闭、正在等浏览器退出的环境
    columns: DEFAULT_COLUMNS.slice(),
    theme: 'light',
    navMini: false,
    showPane: true,
    argsOpen: false,
    settings: {},
    flash: null,        // { names: Set, until }：新建 / 导入的行短暂高亮
    choices: null,      // getChoices()（FP.loadChoices 写入）
    engines: null,      // listEngines()（FP.loadEngines 写入）
  });

  /** 一条异常配置不能让整页渲染失败：出错时返回 fallback，并在控制台留一条记录 */
  function safe(fn, fallback, what) {
    try { return fn(); } catch (err) { console.warn(`[指纹浏览器] ${what}失败`, err); return fallback; }
  }

  // ---------- 派生数据：只在列表或概览换掉时重算（提醒检查是 O(n²)，不能每次渲染都跑） ----------
  const collator = new Intl.Collator('zh-CN', { numeric: true });
  const lower = (v) => (typeof v === 'string' ? v.toLowerCase() : '');
  const fallbackEffective = (p) => ({ platform: lower(p.platform), brand: p.brand || '', hardwareConcurrency: null, textContrast: null, textGamma: null,
    natural: false, memory: null, engine: null, gpu: p.gpu === 'real' ? 'real' : 'seed', webgl: null, fullVersion: p.fullVersion === 'engine' ? 'engine' : 'seed',
    brandVersion: null, localProxy: '', proxyPort: null, remote: null, requireProxy: false, network: 'system', group: typeof p.group === 'string' ? p.group.trim() : '', note: '' });
  const groupOf = (p) => (typeof p.group === 'string' ? p.group.trim() : '');
  let memo = null;
  function derived() {
    if (memo && memo.profiles === state.profiles && memo.overview === state.overview && memo.choices === state.choices && memo.engines === state.engines) return memo;
    const list = state.profiles, o = state.overview;
    const effective = new Map(), notices = new Map(), index = new Map(), groups = new Map();
    for (const p of list) {
      index.set(p.name, p);
      // 生效值和提醒按环境实际用的内核算；名单（时区、语言包）和内核目录读到后才检查对应的项
      effective.set(p.name, safe(() => FP.effective(p, o, state.engines), null, `读取「${p.name}」的参数`) || fallbackEffective(p));
      notices.set(p.name, safe(() => FP.notices(p, list, o, state.choices), null, `检查「${p.name}」`) || []);
      const g = groupOf(p);
      if (g) groups.set(g, (groups.get(g) || 0) + 1);
    }
    // 创建顺序；没有创建时间的旧环境排在最后
    const created = (p) => (p.created ? String(p.created) : '');
    const seq = new Map(list.slice()
      .sort((a, b) => (created(a) ? 0 : 1) - (created(b) ? 0 : 1) || created(a).localeCompare(created(b)) || collator.compare(a.name, b.name))
      .map((p, i) => [p.name, i + 1]));
    memo = {
      profiles: list, overview: o, choices: state.choices, engines: state.engines, effective, notices, index, seq,
      groups: [...groups].sort((a, b) => collator.compare(a[0], b[0])), // [[分组, 数量]]
      ungrouped: list.filter((p) => !groupOf(p)).length,
      hasLast: list.some((p) => typeof p.lastLaunched === 'number'),
    };
    return memo;
  }

  const byName = (name) => derived().index.get(name);
  const effectiveOf = (p) => derived().effective.get(p.name) || fallbackEffective(p);
  const noticesOf = (p) => derived().notices.get(p.name) || [];
  const isWarn = (n) => (n.level ? n.level === 'warn' : n.kind !== 'noise');
  const needsAttention = (p) => noticesOf(p).some(isWarn);
  const isNoise = (p) => lower(p.canvas) === 'noise';
  const netWarnings = () => (state.overview?.network ? safe(() => FP.networkWarnings(state.overview.network), null, '检查网络') || [] : []);
  const selectedNames = () => [...state.selected].filter((n) => byName(n));
  // 配置文件读不了的环境启动器会拒绝打开，不算可打开
  const launchable = (names) => names.filter((n) => !byName(n).running && !state.launching.has(n) && !byName(n).configError);
  /** 能关闭的：正在运行、还没发出关闭 */
  const closable = (names) => names.filter((n) => byName(n)?.running && !state.closing.has(n));
  /** 能移到回收站的：没在运行、没在打开或关闭 */
  const recyclable = (names) => names.filter((n) => byName(n) && !busyText(byName(n)));
  const busyText = (p) => (state.closing.has(p.name) ? '正在关闭' : p.running ? '运行中' : state.launching.has(p.name) ? '正在打开' : '');
  /** 编辑页能不能打开：运行中可以（只能改分组和备注），正在打开或关闭时不行 */
  const editBlock = (p) => (state.closing.has(p.name) ? '正在关闭' : state.launching.has(p.name) ? '正在打开' : '');
  const someNames = (names, max = 6) => names.slice(0, max).map((n) => `「${n}」`).join('、') + (names.length > max ? ` 等 ${names.length} 个` : '');
  /** 列表里文字参数统一两位小数，方便对齐；取值与启动参数相同（fp.ps1 Format-Number 的舍入），只补齐末尾的 0 */
  const fix2 = (v) => FP.num2(v);

  function saveSettings(patch) {
    state.settings = { ...state.settings, ...patch };
    Promise.resolve().then(() => api.saveSettings(patch))
      .catch((err) => notify('设置没有保存', { sub: err?.message || '', type: 'error' }));
  }

  // ---------- 焦点：重画后按同一个控件找回焦点 ----------
  const FOCUS_DATA = ['name', 'filter', 'key', 'page', 'value', 'col', 'dir', 'port'];
  function focusKey(el) {
    if (!el || el === document.body || !el.dataset) return null;
    if (el.id) return `#${CSS.escape(el.id)}`;
    if (el.matches('tr[data-row]')) return `tr[data-row="${CSS.escape(el.dataset.row)}"]`;
    if (el.matches('[data-select-all]')) return '[data-select-all]';
    if (el.dataset.select != null) return `[data-select="${CSS.escape(el.dataset.select)}"]`;
    if (!el.dataset.action) return null;
    return `[data-action="${CSS.escape(el.dataset.action)}"]`
      + FOCUS_DATA.map((k) => (el.dataset[k] == null ? '' : `[data-${k}="${CSS.escape(el.dataset[k])}"]`)).join('');
  }
  const focusLost = () => !document.activeElement || document.activeElement === document.body || !document.activeElement.isConnected;
  /** 用 innerHTML 重画容器；焦点原本在里面时找回同一个控件 */
  function rerender(container, html) {
    if (!container) return;
    const key = container.contains(document.activeElement) ? focusKey(document.activeElement) : null;
    container.innerHTML = html;
    if (key && focusLost()) container.querySelector(key)?.focus({ preventScroll: true });
  }

  // ---------- 主题 ----------
  const media = window.matchMedia('(prefers-color-scheme: dark)');
  function applyTheme() {
    const t = state.theme === 'system' ? (media.matches ? 'dark' : 'light') : state.theme;
    document.body.classList.toggle('body--dark', t === 'dark');
    document.body.classList.toggle('body--light', t !== 'dark');
    // theme-boot.js 在下次启动的首帧前读它
    try { localStorage.setItem('fp.theme', state.theme); } catch { /* 预览环境可能禁用存储，只影响首帧 */ }
  }
  media.addEventListener('change', () => { if (state.theme === 'system') applyTheme(); });
  function setTheme(t) {
    if (!['light', 'dark', 'system'].includes(t)) return;
    state.theme = t;
    applyTheme();
    saveSettings({ theme: t });
    if (state.page === 'settings') renderPage();
  }

  // ---------- 标题栏、导航、状态栏 ----------
  function renderChrome() {
    $('#search-icon')?.insertAdjacentHTML('afterend', icon('search'));
    $('#search-icon')?.remove();
    $('#search-clear').innerHTML = icon('x');
    $$('[data-win]').forEach((b) => { b.innerHTML = icon({ min: 'min', max: 'max', close: 'close' }[b.dataset.win]); });
  }

  /** 搜索框在标题栏里、不随页面重画：只同步它的值和清除按钮 */
  function syncSearch() {
    const s = $('#search');
    if (s && document.activeElement !== s && s.value !== state.query) s.value = state.query;
    const clear = $('#search-clear');
    if (clear) clear.hidden = !state.query;
  }

  function renderStatus() {
    const ready = !state.loading && !state.loadError;
    const c = counts();
    const sel = selectedNames().length;
    const warns = netWarnings();
    const n = state.overview?.network;
    let net;
    if (!state.overview) net = state.overviewError ? `${FP.sevIcon('warn')}无法读取网络状态` : '正在读取网络状态…';
    else if (warns.length) net = `${FP.sevIcon('warn')}网络：${warns.length} 项提醒`;
    else {
      // 只列真正挡住直连的出口（FP.directRisk 为空时才走到这里）：没接管外网路由的 TUN、被 PAC 接管的系统代理不算
      const sp = n?.systemProxy || {}, tun = n?.tun || {};
      const cover = safe(() => FP.networkCover(n), { proxy: false, tun: false }, '检查网络');
      const via = [cover.proxy && `系统代理 ${sp.server}`, cover.tun && `TUN ${tun.adapter}`].filter(Boolean);
      net = `<span class="dot dot--ok"></span>${esc(via.join(' · ') || '网络正常')}`;
    }
    const left = ready ? `<span>${c.all} 个环境</span>${sel ? `<span>已选 ${sel} 个</span>` : ''}<span>${c.running} 个运行中</span>`
      : `<span>${state.loadError ? '无法读取环境' : '正在读取环境…'}</span>`;
    const tip = warns.length ? warns.map((w) => w.text || w.title).join('\n') : '查看网络检查';
    rerender($('#statusbar'), `<div class="sb-left">${left}</div>
      <div class="sb-right"><button class="sb-btn" data-action="nav" data-page="network" title="${esc(tip)}">${net}</button></div>`);
  }
  /** 旧名字：别的模块在网络、内核状态变化后调用它 */
  function renderHeader() { syncSearch(); renderStatus(); }

  let navHtml = '';
  function renderNav() {
    $('#app').classList.toggle('is-compact', state.navMini);
    const ready = !state.loading && !state.loadError;
    const c = counts();
    const k = netWarnings().length;
    const item = (n) => {
      const active = state.page === n.id || (state.page === 'edit' && n.id === 'profiles');
      const extra = n.id === 'profiles' && ready ? `<span class="nav-item__count">${c.all}</span>`
        : n.id === 'network' && k ? `<span class="nav-item__badge" title="${k} 项提醒">${k}</span>` : '';
      return `<button class="nav-item${active ? ' is-active' : ''}" data-action="nav" data-page="${n.id}" title="${esc(n.label)}"${active ? ' aria-current="page"' : ''}>
        ${icon(n.icon)}<span class="nav-item__label">${esc(n.label)}</span>${extra}</button>`;
    };
    const e = state.overview?.engine;
    const foot = e
      ? `<div class="nav-foot"><b><span class="dot ${e.naturalMode ? 'dot--ok' : 'dot--warn'}"></span>${esc(e.label)}</b>${
        esc([e.naturalMode ? '自然模式' : '不是最新内核', e.version].filter(Boolean).join(' · '))}</div>`
      : state.overview ? `<div class="nav-foot"><b>${FP.sevIcon('warn')}没有可用的内核</b>暂时不能打开环境</div>`
        : state.overviewError ? `<div class="nav-foot"><b>${FP.sevIcon('warn')}无法读取内核状态</b></div>` : '';
    const html = `<button class="nav-item nav-item--toggle" data-action="toggle-nav" title="${state.navMini ? '展开导航' : '收起导航'}"
        aria-label="${state.navMini ? '展开导航' : '收起导航'}" aria-expanded="${!state.navMini}">${icon('menu')}</button>
      ${NAV.map(item).join('')}<div class="nav-space"></div>${foot}<div class="nav-sep"></div>${item(NAV_SETTINGS)}`;
    if (html === navHtml) return;
    navHtml = html;
    rerender($('#nav'), html);
  }

  // ---------- 列表数据 ----------
  /** 状态计数；scoped 时只数当前分组筛选里的（筛选胶囊上的数字） */
  function counts(scoped = false) {
    let running = 0, attention = 0, all = 0;
    for (const p of state.profiles) {
      if (scoped && !inGroup(p)) continue;
      all += 1;
      if (p.running) running += 1;
      if (needsAttention(p)) attention += 1;
    }
    return { all, running, idle: all - running, attention };
  }

  const inGroup = (p) => state.group === ALL_GROUPS || groupOf(p) === state.group;
  /** 分组筛选的显示名 */
  const groupLabel = (g) => (g === ALL_GROUPS ? '全部分组' : g === '' ? '未分组' : g);

  function matches(p, q) {
    // 名称、时区、语言、分组、备注、代理主机和出口 IP 都按子串（纯数字也一样，例如分组「2024」、备注里的账号）；
    // 种子只在纯数字且至少 4 位时按子串（否则一个数字会命中几乎所有环境）
    if ([p.name, p.timezone, FP.city(p.timezone), p.lang, FP.langLabel(p.lang), groupOf(p), typeof p.note === 'string' ? p.note : '',
      FP.remoteOf(p)?.host, p.exit?.ip, FP.countryName(p.exit?.country)]
      .some((v) => String(v ?? '').toLowerCase().includes(q))) return true;
    return /^\d{4,}$/.test(q) && String(p.seed ?? '').includes(q);
  }

  function filtered() {
    // 还没有环境记录过打开时间（state.json）时，「最近打开」回到创建顺序
    if (state.sort.key === 'recent' && !derived().hasLast) state.sort = { key: 'seq', dir: 'asc' };
    // 选中的分组已经没有环境（改了分组或移到了回收站）：回到全部分组
    if (state.group !== ALL_GROUPS && !state.profiles.some(inGroup)) state.group = ALL_GROUPS;
    const q = state.query.trim().toLowerCase();
    const { seq } = derived();
    const list = state.profiles.filter((p) => {
      if (!inGroup(p)) return false;
      if (state.filter === 'running' && !p.running) return false;
      if (state.filter === 'idle' && p.running) return false;
      if (state.filter === 'attention' && !needsAttention(p)) return false;
      return !q || matches(p, q);
    });
    const { key, dir } = state.sort;
    const value = {
      seq: (p) => seq.get(p.name),
      name: (p) => String(p.name),
      recent: (p) => (typeof p.lastLaunched === 'number' ? p.lastLaunched : null),
      created: (p) => (p.created ? String(p.created) : null),
    }[key] || ((p) => seq.get(p.name));
    const cmp = key === 'name' ? collator.compare : key === 'created' ? (a, b) => a.localeCompare(b) : (a, b) => a - b;
    const sign = dir === 'desc' ? -1 : 1;
    const bySeq = (a, b) => seq.get(a.name) - seq.get(b.name);
    // 没有值的（打开时间未知、缺创建时间）无论升序降序都排在最后
    return list.sort((a, b) => {
      const va = value(a), vb = value(b);
      if (va == null || vb == null) return va == null && vb == null ? bySeq(a, b) : va == null ? 1 : -1;
      return sign * cmp(va, vb) || bySeq(a, b);
    });
  }

  // ---------- 环境页 ----------
  const view = { list: [] }; // 最近一次渲染用的筛选结果（选择、全选、键盘移动共用）

  function renderListPage() {
    return `<div class="page-list${state.showPane ? '' : ' no-pane'}" id="page-list">
      <div class="list-main">
        <h1 class="page-title">环境</h1>
        <p class="page-sub" id="list-sub">${esc(subText())}</p>
        <div class="cmdbar" id="cmdbar" role="toolbar" aria-label="环境命令">${renderCmdbar()}</div>
        <div class="chips" id="chips" role="group" aria-label="按状态筛选">${renderChips()}</div>
        <div class="list-wrap" id="table-wrap">${renderTable(view.list)}</div>
      </div>
      <aside class="pane" id="pane" aria-label="详细信息">${renderPane()}</aside>
    </div>`;
  }

  function subText() {
    if (state.loading) return '正在读取环境…';
    if (state.loadError) return '无法读取环境';
    const c = counts();
    return `${c.all} 个环境 · ${c.running} 个正在运行 · 数据只保存在本机`;
  }

  function renderCmdbar() {
    const sel = selectedNames();
    const one = sel.length === 1 ? byName(sel[0]) : null;
    const block = one ? editBlock(one) : '';
    const n = launchable(sel).length;
    const k = closable(sel).length;
    const cmd = (action, ic, label, { disabled = false, title = '', cls = '' } = {}) =>
      `<button class="cmd${cls}" data-action="${action}"${disabled ? ' disabled' : ''}${title ? ` title="${esc(title)}"` : ''}>${icon(ic)}<span class="cmd__label">${label}</span></button>`;
    const drop = (action, ic, label) =>
      `<button class="cmd" data-action="${action}" aria-haspopup="menu" aria-expanded="false">${icon(ic)}<span class="cmd__label">${label}</span>${icon('chevronDown', 'ic--xs')}</button>`;
    // 拆分按钮：左边直接新建，右边的箭头弹出「新建 / 批量新建… / 导入配置…」
    const split = `<span class="split" role="group" aria-label="新建">${cmd('new-profile', 'plus', '新建', { cls: ' cmd--accent', title: '新建环境（Alt+N）' })}<button
      class="cmd cmd--accent cmd--chev" data-action="new-menu" title="更多新建方式" aria-label="更多新建方式" aria-haspopup="menu" aria-expanded="false">${icon('chevronDown', 'ic--xs')}</button></span>`;
    return split
      + cmd('launch-selected', 'play', n > 1 ? `打开 ${n} 个` : '打开', { disabled: !n, title: sel.length && !n ? '选中的环境都在运行' : '打开选中的环境（Enter）' })
      + (k ? cmd('close-selected', 'stop', k > 1 ? `关闭 ${k} 个` : '关闭', { title: '关闭选中环境的浏览器窗口（像点窗口的 ×）' }) : '')
      + cmd('edit-selected', 'edit', '编辑', {
        disabled: !one || !!block,
        title: block ? `${block}的环境不能修改` : one?.running ? '运行中：只能改分组和备注（F2）' : one ? '编辑（F2）' : '选中一个环境后编辑',
      })
      // 列表窄时这两个只显示图标（app.css .cmd--collapse），说明在 title 里
      + cmd('copy-selected-args', 'copy', '复制启动参数', { disabled: !sel.length, cls: ' cmd--collapse', title: '复制选中环境的启动参数' })
      + '<span class="cmd-sep" aria-hidden="true"></span>'
      + cmd('open-selected-folder', 'folder', '打开文件夹', { cls: ' cmd--collapse', disabled: !one, title: one ? '在资源管理器中打开这个环境的目录' : '选中一个环境后打开它的目录' })
      + '<span class="cmdbar__space"></span>'
      + drop('sort-menu', 'sort', '排序')
      + drop('view-menu', 'view', '查看')
      + `<button class="cmd cmd--icon" data-action="refresh" title="刷新列表" aria-label="刷新列表">${icon('refresh')}</button>`
      + `<button class="cmd cmd--icon" data-action="more-actions" title="更多" aria-label="更多" aria-haspopup="menu" aria-expanded="false">${icon('more')}</button>`;
  }
  function updateCmdbar() { rerender($('#cmdbar'), renderCmdbar()); }

  const chipCount = (c, id) => (state.loading || state.loadError ? '' : c[id]);
  function renderChips() {
    const c = counts(true);
    return FILTERS.map(([id, label]) => `<button class="chip${state.filter === id ? ' is-active' : ''}" data-action="filter" data-filter="${id}" aria-pressed="${state.filter === id}">
      ${label}<small>${chipCount(c, id)}</small></button>`).join('')
      + `<span class="chips-sep" aria-hidden="true"></span>${groupChip()}`;
  }
  /** 状态胶囊后面的分组下拉：选了分组时高亮，文字是分组名 */
  function groupChip() {
    const on = state.group !== ALL_GROUPS;
    const label = on ? groupLabel(state.group) : '分组';
    return `<button class="chip chip--drop${on ? ' is-active' : ''}" data-action="group-menu" data-group="${esc(state.group)}" aria-haspopup="menu" aria-expanded="false"
      title="按分组筛选${on ? `：${esc(groupLabel(state.group))}` : ''}">${icon('tag', 'ic--sm')}<span class="chip__text">${esc(label)}</span>${icon('chevronDown', 'ic--xs')}</button>`;
  }
  /** 筛选只改选中态和数字，不重建按钮（焦点留在原处）；分组筛选换了才重建分组下拉 */
  function updateChips() {
    const c = counts(true);
    $$('#chips .chip[data-filter]').forEach((b) => {
      const on = b.dataset.filter === state.filter;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-pressed', String(on));
      const n = b.querySelector('small');
      if (n) n.textContent = chipCount(c, b.dataset.filter);
    });
    const g = $('#chips [data-action="group-menu"]');
    if (g && g.dataset.group !== state.group) {
      const focused = document.activeElement === g;
      g.insertAdjacentHTML('afterend', groupChip());
      const next = g.nextElementSibling;
      g.remove();
      if (menuAnchor === g) closeMenu();
      if (focused) next.focus({ preventScroll: true });
    }
  }

  const ariaSort = (key) => (state.sort.key !== key ? 'none' : state.sort.dir === 'asc' ? 'ascending' : 'descending');
  function sortButton(label, key) {
    const active = state.sort.key === key;
    return `<button class="th-btn${active ? ' is-active' : ''}" data-action="sort" data-key="${key}" title="按${label}排序">${label}${
      active ? icon(state.sort.dir === 'asc' ? 'chevronUp' : 'chevronDown', 'ic--xs') : ''}</button>`;
  }

  function tableHead(cols) {
    return `<tr>
      <th class="col-check"><span class="cbx"><input type="checkbox" data-select-all aria-label="全选"><i aria-hidden="true"></i></span></th>
      <th class="col-name" aria-sort="${ariaSort('name')}">${sortButton('名称', 'name')}</th>
      <th class="col-status">状态</th>
      ${cols.map((c) => (c.sort && (c.id !== 'last' || derived().hasLast)
        ? `<th class="${c.cls}" aria-sort="${ariaSort(c.sort)}">${sortButton(c.label, c.sort)}</th>`
        : `<th class="${c.cls}"${c.id === 'last' ? ' title="还没有环境用新版启动器打开过（没有打开记录），暂不能排序"' : ''}>${esc(c.label)}</th>`)).join('')}
      <th class="col-actions"><span class="visually-hidden">操作</span></th></tr>`;
  }
  /** 显示的可选列的宽度：表格的最小宽度按它们相加，列多时横向滚动，名称列不会被挤没（app.css .dl） */
  const colWidths = (cols) => cols.map((c) => `--w-${c.id}:${c.w}px`).join(';');

  const rovingName = (list) => (list.some((p) => p.name === state.current) ? state.current : list[0]?.name ?? null);

  function renderTable(list) {
    const cols = COLUMNS.filter((c) => state.columns.includes(c.id));
    const span = cols.length + 4;
    let body;
    if (state.loading) body = skeletonRows(cols);
    else if (state.loadError) {
      body = emptyRow(span, `无法读取环境：${esc(state.loadError)}`, `<button class="btn" data-action="refresh">${icon('refresh')}重试</button>`);
    } else if (!list.length) body = emptyState(span);
    else {
      const roving = rovingName(list);
      body = list.map((p) => renderRow(p, cols, p.name === roving)).join('');
    }
    const multi = selectedNames().length > 1;
    return `<table class="dl${multi ? ' is-multi' : ''}" role="grid" aria-multiselectable="true" aria-label="环境列表"${state.loading ? ' aria-busy="true"' : ''} style="${colWidths(cols)}">
      <colgroup><col class="col-check"><col class="col-name"><col class="col-status">${cols.map((c) => `<col class="${c.cls}">`).join('')}<col class="col-actions"></colgroup>
      <thead>${tableHead(cols)}</thead><tbody>${body}</tbody></table>`;
  }

  const skeletonRows = (cols) => Array.from({ length: 8 }, (_, i) => `<tr class="row"><td class="col-check"></td>
    <td class="col-name"><div class="nm"><span class="skeleton skeleton--sq"></span><span class="skeleton" style="width:${90 + (i * 37) % 70}px"></span></div></td>
    <td class="col-status"><span class="skeleton" style="width:56px"></span></td>
    ${cols.map((c) => `<td class="${c.cls}"><span class="skeleton" style="width:${50 + (c.id.length * 9 + i * 13) % 50}px"></span></td>`).join('')}<td class="col-actions"></td></tr>`).join('');

  // 空状态放在同一张表里（一行跨全部列），表头列宽不会跳
  const emptyRow = (span, text, actions = '') => `<tr class="row-empty"><td colspan="${span}"><div class="empty">${icon('profiles', 'ic--xl')}
    <div class="empty__text">${text}</div>${actions ? `<div class="empty__actions">${actions}</div>` : ''}</div></td></tr>`;

  function emptyState(span) {
    const q = state.query.trim();
    const tab = (FILTERS.find(([id]) => id === state.filter) || FILTERS[0])[1];
    const scope = state.group !== ALL_GROUPS ? `分组「${esc(groupLabel(state.group))}」` : '';
    const clear = '<button class="btn" data-action="clear-search">清除搜索</button>';
    const all = (label) => `<button class="btn" data-action="filter" data-filter="all">${label}</button>`;
    const allGroups = scope ? `<button class="btn" data-action="set-group-filter" data-value="${ALL_GROUPS}">查看全部分组</button>` : '';
    if (q && (state.filter !== 'all' || scope)) {
      const where = [scope, state.filter !== 'all' ? `「${tab}」` : ''].filter(Boolean).join('的');
      return emptyRow(span, `${where}中没有匹配「${esc(q)}」的环境`, clear + (state.filter !== 'all' ? all('在全部中查看') : allGroups));
    }
    if (q) return emptyRow(span, `没有找到与「${esc(q)}」匹配的环境`, clear);
    if (state.filter === 'all' && !scope) return emptyRow(span, '还没有环境', `<button class="btn btn--accent" data-action="new-profile">${icon('plus')}新建环境</button>`);
    const text = { running: '没有运行中的环境', idle: '没有未运行的环境', attention: '没有需注意的环境' }[state.filter] || '没有环境';
    return emptyRow(span, scope ? `${scope}中${text}` : text, state.filter !== 'all' ? all('查看全部') : allGroups);
  }

  function tagText(n, e) {
    if (n.kind === 'platform' && !FP.PLATFORM[e.platform ?? '']) return '平台无效';
    return TAG_TEXT[n.kind] || n.tag || '需注意';
  }
  /**
   * 行里的提醒标签：只显示最要紧的一个，其余的合成「+N」；悬停看全部。名称列窄时（app.css 的容器查询）只剩图标和总数，
   * 名称不会被挤没。
   */
  function rowTags(p, e) {
    const warns = noticesOf(p).filter(isWarn);
    if (!warns.length) return '';
    const rank = (n) => { const i = TAG_ORDER.indexOf(n.kind); return i < 0 ? TAG_ORDER.length : i; };
    const [first, ...rest] = warns.slice().sort((a, b) => rank(a) - rank(b));
    const all = esc([first, ...rest].map((n) => n.title || n.text).join('\n'));
    const tag = `<span class="tag tag--warn tag--row" title="${all}">${icon('warning')}<span class="tag__text">${esc(tagText(first, e))}</span>${
      rest.length ? `<span class="tag__count">${warns.length}</span>` : ''}</span>`;
    return rest.length ? `${tag}<span class="tag tag--warn tag--more" title="${all}">+${rest.length}</span>` : tag;
  }

  function stateCell(p) {
    if (state.closing.has(p.name)) return '<span class="state"><span class="ring" aria-hidden="true"></span>正在关闭</span>';
    if (p.running) return '<span class="state"><span class="dot dot--ok"></span>运行中</span>';
    if (state.launching.has(p.name)) return '<span class="state"><span class="ring" aria-hidden="true"></span>正在打开</span>';
    return '<span class="state state--idle"><span class="dot"></span>未运行</span>';
  }

  function renderRow(p, cols, roving) {
    const name = esc(p.name);
    const sel = state.selected.has(p.name);
    const flash = !!state.flash?.names?.has(p.name) && state.flash.until > Date.now();
    const head = `<tr class="row${sel ? ' is-selected' : ''}${flash ? ' is-new' : ''}" data-row="${name}" tabindex="${roving ? 0 : -1}" aria-selected="${sel}">
      <td class="col-check"><span class="cbx"><input type="checkbox" data-select="${name}" tabindex="-1"${sel ? ' checked' : ''} aria-label="选择「${name}」"><i aria-hidden="true"></i></span></td>`;
    // 行尾的快捷按钮：未运行时「打开」，运行中「关闭」，正在打开或关闭时留空
    const open = p.running && !state.closing.has(p.name)
      ? `<button class="icon-btn" data-action="close-profile" data-name="${name}" tabindex="-1" title="关闭" aria-label="关闭「${name}」">${icon('stop')}</button>`
      : p.running || state.launching.has(p.name) || p.configError ? '<span class="icon-btn-space"></span>'
        : `<button class="icon-btn" data-action="launch" data-name="${name}" tabindex="-1" title="打开" aria-label="打开「${name}」">${icon('play')}</button>`;
    const tail = `<td class="col-actions"><div class="row-acts">${open}<button class="icon-btn" data-action="row-menu" data-name="${name}" tabindex="-1"
      title="更多操作" aria-label="「${name}」的更多操作" aria-haspopup="menu" aria-expanded="false">${icon('more')}</button></div></td></tr>`;
    const nameCell = (tags) => `<td class="col-name"><div class="nm">${FP.print(p.seed || p.name, 's')}<span class="nm__text" title="${name}">${name}</span>${tags}</div></td>`;
    try {
      const e = effectiveOf(p);
      return `${head}${nameCell(rowTags(p, e))}<td class="col-status">${stateCell(p)}</td>${cols.map((c) => cellTd(c, p, e)).join('')}${tail}`;
    } catch (err) {
      console.warn(`[指纹浏览器] 显示「${p.name}」失败`, err);
      return `${head}${nameCell(`<span class="tag tag--warn" title="${esc(err?.message)}">${icon('warning')}配置无法显示</span>`)}
        <td class="col-status">${stateCell(p)}</td>${cols.map((c) => `<td class="${c.cls}"><span class="cell-weak">—</span></td>`).join('')}${tail}`;
    }
  }

  function cellTd(col, p, e) {
    let title = '';
    if (col.id === 'region' && p.timezone) title = `${p.timezone} · ${p.lang || '—'}`;
    else if (col.id === 'group' && e.group) title = e.group;
    else if (col.id === 'note' && e.note) title = e.note;
    else if (col.id === 'network') title = e.network === 'remote' ? `${e.remote.url}${e.remote.user ? `\n账号：${e.remote.user}` : ''}${p.exit ? `\n出口：${p.exit.ip} ${FP.exitPlace(p.exit)}（${FP.relTime(p.exit.checkedAt)}检测）` : ''}`
      : e.network === 'local' ? `本机代理 ${e.localProxy}` : e.network === 'require' ? '跟随系统代理 / TUN；没有检测到代理就不打开' : '跟随系统代理 / TUN';
    else if (col.id === 'engine' && e.engine) title = `${e.engine.pinned ? '固定' : '自动'}：${e.engine.label}${e.engine.version ? ` ${e.engine.version}` : ''}`;
    else if (col.id === 'last' && typeof p.lastLaunched === 'number') title = `${new Date(p.lastLaunched).toLocaleString('zh-CN')}${p.lastEngine ? ` · ${FP.engineLabel(p.lastEngine)}` : ''}`;
    return `<td class="${col.cls}"${title ? ` title="${esc(title)}"` : ''}>${cellFor(col, p, e)}</td>`;
  }
  /** 本机代理端口、或代理账号和其他环境相同（共用出口） */
  const sharedPort = (p) => noticesOf(p).some((n) => n.kind === 'proxy');

  function cellFor(col, p, e) {
    switch (col.id) {
      case 'platform': {
        const pl = FP.PLATFORM[e.platform ?? ''];
        return pl ? esc(pl.label) : `<span class="tag tag--warn">${esc(e.platform)}</span>`;
      }
      case 'region':
        if (!p.timezone) return `<span class="cell-weak">— · ${esc(p.lang || '—')}</span>`;
        return `${esc(FP.city(p.timezone))} <span class="cell-weak">· ${esc(p.lang || '—')}</span>`;
      case 'hw':
        // 内存多数环境都是本机档位，放在详细信息窗格里。没保存 CPU、所用内核又不是隐私内核时启动器不传，由内核决定（与编辑页一致）
        return e.hardwareConcurrency != null ? esc(`${e.hardwareConcurrency} 线程`)
          : e.platform === 'macos' ? '按机型' : '<span class="cell-weak" title="没有保存 CPU 线程数，所用内核不是隐私内核：启动器不传，由内核决定">由内核决定</span>';
      case 'render': {
        if (isNoise(p)) return '<span class="tag">噪声模式</span>';
        // 与 fp.ps1 Get-EffectiveTextParams 一致：保存过就传保存值；没保存的只有隐私内核才按种子派生
        const t = FP.textParams(p, state.overview);
        return t ? `<span class="num">${fix2(t.contrast)} / ${fix2(t.gamma)}</span>`
          : '<span class="cell-weak" title="所用的内核不是隐私内核，不传文字渲染参数">—</span>';
      }
      case 'group':
        return e.group ? esc(e.group) : '<span class="cell-weak">—</span>';
      case 'note':
        // 只显示第一行，悬停看全文
        return e.note ? `<span class="cell-weak">${esc(e.note.split('\n').find((l) => l.trim()) || '')}</span>` : '<span class="cell-weak">—</span>';
      case 'network':
        if (e.network === 'remote') {
          const text = FP.proxyLabel(e.remote);
          return sharedPort(p) ? `<span class="tag tag--warn" title="与其他环境用同一个代理账号">${esc(text)}</span>` : `<span class="num">${esc(text)}</span>`;
        }
        if (e.network === 'local') {
          const proxy = FP.rules.parseLocalProxy(e.localProxy);
          const text = `${proxy.scheme === 'socks5' ? 'SOCKS5' : 'HTTP'} :${proxy.port}`;
          return sharedPort(p) ? `<span class="tag tag--warn" title="与其他环境共用本机代理端口">${esc(text)}</span>` : `<span class="num">${esc(text)}</span>`;
        }
        return `<span class="cell-weak">${NET_TEXT[e.network] || '跟随系统'}</span>`;
      case 'engine': {
        const en = e.engine;
        if (!en) return '<span class="cell-weak">—</span>';
        if (!en.pinned) return '<span class="cell-weak">自动</span>';
        if (en.exists === false) return '<span class="tag tag--warn">未安装</span>';
        return esc(ENGINE_SHORT[en.id] || en.label);
      }
      case 'last':
        if (typeof p.lastLaunched !== 'number') return '<span class="cell-weak" title="还没用新版启动器打开过">—</span>';
        return `<span class="cell-weak">${p.lastLaunched > 0 ? esc(FP.relTime(p.lastLaunched)) : '从未打开'}</span>`;
      case 'created':
        return p.created ? `<span class="cell-weak num">${esc(String(p.created).slice(0, 16))}</span>` : '<span class="cell-weak">—</span>';
      default: return '';
    }
  }

  // ---------- 详细信息窗格 ----------
  const argsHtml = (list) => list.map((a) => {
    const i = a.indexOf('=');
    return i < 0 ? `<b>${esc(a)}</b>` : `<b>${esc(a.slice(0, i))}</b>=${esc(a.slice(i + 1))}`;
  }).join('\n');
  const noteBar = (n) => {
    const tone = isWarn(n) ? 'warn' : 'info';
    return `<div class="infobar infobar--compact infobar--${tone}">${FP.sevIcon(tone)}<div class="infobar__text"><b>${esc(n.title)}</b>${esc(n.text)}</div></div>`;
  };

  function renderPane() {
    if (state.loading) {
      return `<div class="pane-head"><span class="skeleton" style="width:48px;height:48px;border-radius:10px"></span>
        <div class="pane-head__text"><span class="skeleton" style="width:140px;height:16px"></span></div></div>
        <span class="skeleton" style="width:70%"></span><span class="skeleton" style="width:50%"></span>`;
    }
    const sel = state.loadError ? [] : selectedNames();
    if (sel.length === 1) {
      return safe(() => paneProfile(byName(sel[0])),
        `<div class="infobar infobar--warn">${FP.sevIcon('warn')}<div class="infobar__text"><b>无法显示「${esc(sel[0])}」</b>它的配置可能有问题，可以打开编辑页查看。</div></div>`,
        `显示「${sel[0]}」`);
    }
    if (sel.length > 1) return paneMulti(sel);
    return paneSummary();
  }
  function renderPaneNow() { rerender($('#pane'), renderPane()); }

  /** WebGL 显卡的说明：真实显卡 / 按种子的档案名；Linux 内核不伪装 */
  function webglText(e) {
    if (e.gpu === 'real') {
      const host = [...new Set(FP.hostGpus(state.overview).map((g) => g.name))];
      return `真实显卡${host.length ? `<br><span class="weak small">${esc(host.join('、'))}</span>` : ''}`;
    }
    if (e.webgl) return `按种子：${esc(e.webgl.label)}`;
    return e.platform === 'linux' ? '按种子（Linux 不伪装，报本机显卡）' : '按种子';
  }
  /** 网络：自己的代理、本机代理（共用时注明）/ 跟随系统 / 没有代理就不打开 */
  function networkText(p, e) {
    const shared = noticesOf(p).find((n) => n.kind === 'proxy');
    if (e.network === 'remote') {
      return `<span class="num">${esc(FP.proxyLabel(e.remote))}</span>${e.remote.user ? `<br><span class="weak small">${esc(e.remote.user)}</span>` : ''}${
        shared ? `<br><span class="fwarn">与「${esc(shared.with)}」用同一个代理账号</span>` : ''}`;
    }
    if (e.network === 'local') return `本机代理 <span class="num">${esc(e.localProxy)}</span>${shared ? `<br><span class="fwarn">与「${esc(shared.with)}」共用出口</span>` : ''}`;
    return e.network === 'require' ? '跟随系统代理 / TUN<br><span class="weak">没有检测到代理就不打开</span>' : '跟随系统代理 / TUN';
  }
  /** 上次检测代理看到的出口；没检测过时给个「检测」按钮 */
  function exitText(p) {
    const x = p.exit;
    const btn = `<button class="link-btn" data-action="check-proxy" data-name="${esc(p.name)}">${x ? '重新检测' : '检测'}</button>`;
    return x ? `<span class="num">${esc(x.ip)}</span> ${esc(FP.exitPlace(x))}<br><span class="weak small">${esc(FP.relTime(x.checkedAt))}检测的</span> ${btn}` : `<span class="weak">还没检测过</span> ${btn}`;
  }
  /** 内核：自动（当前 X）/ 固定到 X；固定的内核没装时注明 */
  function engineText(e) {
    const en = e.engine;
    if (!en) return '<span class="weak">没有可用的内核</span>';
    const ver = en.version ? ` <span class="weak">${esc(en.version)}</span>` : '';
    if (!en.pinned) return `自动<span class="weak">（当前 ${esc(en.label)}）</span>${ver}`;
    return `固定：${esc(en.label)}${ver}${en.exists === false ? '<br><span class="fwarn">没有安装，打开时会拒绝</span>' : ''}`;
  }
  /** 上次打开用的内核和时间（state.json）；与这次要用的内核不同时提醒 */
  function lastText(p, e) {
    if (typeof p.lastLaunched !== 'number') return '<span class="weak">还没用新版启动器打开过</span>';
    const when = `<span class="weak">${esc(FP.relTime(p.lastLaunched))}</span>`;
    if (!p.lastEngine) return when;
    const changed = e.engine && e.engine.id !== p.lastEngine;
    return `${esc(FP.engineLabel(p.lastEngine))} · ${when}${changed ? '<br><span class="fwarn">这次会换内核，指纹会变化</span>' : ''}`;
  }

  function paneProfile(p) {
    const name = esc(p.name);
    const busy = busyText(p);
    const block = editBlock(p);
    const e = effectiveOf(p);
    const o = state.overview;
    const pl = FP.PLATFORM[e.platform ?? ''];
    const created = p.created ? String(p.created).slice(0, 16) : '';
    const natural = !isNoise(p);
    const engineNatural = !!e.engine?.naturalMode;
    const t = natural ? FP.textParams(p, o) : null;
    const storedText = p.textContrast != null && p.textGamma != null;
    const text = !natural ? '不传（噪声模式）' : t ? `contrast ${fix2(t.contrast)} · gamma ${fix2(t.gamma)}${storedText ? '' : '（按种子派生）'}`
      : '不传（所用内核不是隐私内核）';
    const cpu = e.platform === 'macos' ? '按 Apple 机型' : e.hardwareConcurrency != null
      ? `${e.hardwareConcurrency} 线程${p.hardwareConcurrency != null ? '' : '（按种子派生）'}` : '由内核决定';
    const mem = p.deviceMemory != null && e.memory != null ? `${num(e.memory)} GB（自定义）` : e.memory != null ? `${num(e.memory)} GB（本机档位）` : '内核默认';
    const fullVersion = e.fullVersion === 'engine' && e.brand === 'Chrome' ? `与内核一致 <span class="num">${esc(e.brandVersion || '（取不到内核版本）')}</span>`
      : e.fullVersion === 'engine' ? '按种子<span class="weak">（品牌不是 Chrome 时不固定）</span>' : '按种子';
    const tz = p.timezone ? `${esc(FP.city(p.timezone))} <span class="weak">${esc(p.timezone)}</span>` : '<span class="weak">未设置</span>';
    const clock = p.timezone ? `<span data-clock="${esc(p.timezone)}">${esc(FP.localTime(p.timezone))}</span> <span class="weak">${esc(FP.utcOffset(p.timezone))}</span>` : '—';
    const lang = !p.lang ? '<span class="weak">未设置</span>' : FP.LANGS[p.lang] ? `${esc(FP.LANGS[p.lang])} <span class="weak">${esc(p.lang)}</span>` : esc(p.lang);
    let args;
    try { args = argsHtml(FP.launchArgs(p, o)); } catch (err) { args = esc(`无法生成：${err?.message || err}`); }
    // 主按钮：未运行时「打开」，运行中「关闭」，正在打开 / 关闭时显示进度
    let main;
    if (state.closing.has(p.name)) main = `<button class="btn" disabled><span class="ring" aria-hidden="true"></span>正在关闭</button>`;
    else if (p.running) main = `<button class="btn" data-action="close-profile" data-name="${name}" title="关闭浏览器窗口（像点窗口的 ×）">${icon('stop')}关闭</button>`;
    else main = `<button class="btn btn--accent" data-action="launch" data-name="${name}"${busy ? ' disabled' : p.configError ? ' disabled title="配置文件无法读取，不能打开"' : ''}>${
      busy ? '<span class="ring" aria-hidden="true"></span>' : icon('play')}${busy || '打开'}</button>`;
    const sub = state.closing.has(p.name) ? '<span class="ring" aria-hidden="true"></span>正在关闭' : p.running ? '<span class="dot dot--ok"></span>运行中'
      : busy ? '<span class="ring" aria-hidden="true"></span>正在打开' : '<span class="dot"></span>未运行';
    return `<div class="pane-head">${FP.print(p.seed || p.name, 'l')}<div class="pane-head__text">
        <h2 class="pane-title">${name}</h2>
        <div class="pane-sub">${sub}${e.group ? ` · ${esc(e.group)}` : created ? ` · 创建于 ${esc(created.slice(0, 10))}` : ''}</div></div></div>
      <div class="pane-actions">
        ${main}
        <button class="btn" data-action="edit" data-name="${name}"${block ? ` disabled title="${block}的环境不能修改"` : p.running ? ' title="运行中：只能改分组和备注"' : ''}>${icon('edit')}编辑</button>
        <button class="btn btn--icon" data-action="pane-more" data-name="${name}" title="更多操作" aria-label="更多操作" aria-haspopup="menu" aria-expanded="false">${icon('more')}</button>
      </div>
      ${noticesOf(p).map(noteBar).join('')}
      <section class="pgroup"><h3 class="pgroup__title">身份</h3><dl class="kv">
        <dt>种子</dt><dd class="num">${esc(p.seed ?? '—')}</dd>
        <dt>平台</dt><dd>${pl ? esc(pl.label) : `<span class="tag tag--warn">${esc(e.platform)}</span>`}${e.brand ? ` · ${esc(e.brand)}` : ''}</dd>
        <dt>分组</dt><dd>${e.group ? esc(e.group) : '<span class="weak">未分组</span>'}</dd>
        <dt>创建于</dt><dd class="num">${created ? esc(created) : '<span class="weak">旧环境，没有记录</span>'}</dd></dl></section>
      ${e.note ? `<section class="pgroup"><h3 class="pgroup__title">备注</h3><p class="pane-note">${esc(e.note)}</p></section>` : ''}
      <section class="pgroup"><h3 class="pgroup__title">区域</h3><dl class="kv">
        <dt>时区</dt><dd>${tz}</dd><dt>当地时间</dt><dd class="num">${clock}</dd><dt>语言</dt><dd>${lang}</dd></dl></section>
      <section class="pgroup"><h3 class="pgroup__title">网络与内核</h3><dl class="kv">
        <dt>网络</dt><dd>${networkText(p, e)}</dd>
        ${FP.proxy.hasProxy(p) ? `<dt>出口</dt><dd>${exitText(p)}</dd>` : ''}
        <dt>内核</dt><dd>${engineText(e)}</dd>
        <dt>上次使用</dt><dd>${lastText(p, e)}</dd></dl></section>
      <section class="pgroup"><h3 class="pgroup__title">渲染与硬件</h3><dl class="kv">
        <dt>Canvas</dt><dd>${natural ? (engineNatural ? '自然模式' : '自然模式（所用内核不支持）') : '噪声模式'}</dd>
        <dt>WebGL</dt><dd>${webglText(e)}</dd>
        <dt>完整版本</dt><dd>${fullVersion}</dd>
        <dt>文字渲染</dt><dd class="num">${esc(text)}</dd>
        <dt>CPU</dt><dd class="num">${esc(cpu)}</dd>
        <dt>内存</dt><dd class="num">${esc(mem)}</dd></dl></section>
      <details class="pgroup pgroup--exp" id="pane-args"${state.argsOpen ? ' open' : ''}>
        <summary class="pgroup__title">${icon('chevronRight', 'ic--xs exp-chev')}启动参数</summary>
        <pre class="args">${args}</pre>
        <div class="pgroup__foot"><button class="btn btn--sm" data-action="copy-args" data-name="${name}">${icon('copy')}复制</button></div>
      </details>`;
  }

  function paneMulti(names) {
    const list = names.map(byName).filter(Boolean);
    const run = list.filter((p) => p.running).length;
    const att = list.filter(needsAttention).length;
    const n = launchable(names).length;
    const k = closable(names).length;
    return `<div class="pane-head"><span class="pane-tile">${icon('profiles')}</span>
        <div class="pane-head__text"><h2 class="pane-title">已选 ${list.length} 个环境</h2>
        <div class="pane-sub">${run} 个运行中${att ? ` · ${att} 个需注意` : ''}</div></div></div>
      <div class="pane-actions">
        <button class="btn btn--accent" data-action="launch-selected"${n ? '' : ' disabled'}>${icon('play')}${n ? `打开 ${n} 个` : '都在运行'}</button>
        ${k ? `<button class="btn" data-action="close-selected">${icon('stop')}关闭 ${k} 个</button>` : ''}
        <button class="btn" data-action="set-proxy-selected">${icon('vpn')}设置代理…</button>
        <button class="btn btn--icon" data-action="pane-multi-more" title="更多操作" aria-label="更多操作" aria-haspopup="menu" aria-expanded="false">${icon('more')}</button>
      </div>
      <section class="pgroup"><h3 class="pgroup__title">已选的环境</h3><ul class="pane-list">
        ${list.slice(0, 10).map((p) => `<li>${FP.print(p.seed || p.name, 's')}<span>${esc(p.name)}</span>${
          p.running ? '<span class="weak">运行中</span>' : groupOf(p) ? `<span class="weak">${esc(groupOf(p))}</span>` : ''}</li>`).join('')}
        ${list.length > 10 ? `<li class="weak">另有 ${list.length - 10} 个</li>` : ''}</ul></section>
      <div><button class="btn btn--subtle" data-action="clear-selection">${icon('clearSelection')}取消选择</button></div>`;
  }

  function paneSummary() {
    const ready = !state.loading && !state.loadError;
    const c = counts();
    const o = state.overview;
    const warns = netWarnings();
    return `<div class="pane-empty">${icon('profiles', 'ic--xl')}<div>选择一个环境查看详细信息</div>
        <div class="pane-empty__hint">单击选中，按住 Ctrl 或 Shift 多选，双击打开</div></div>
      <section class="pgroup"><h3 class="pgroup__title">概况</h3><dl class="kv">
        <dt>环境</dt><dd>${ready ? `${c.all} 个，${c.running} 个运行中` : '—'}</dd>
        <dt>需注意</dt><dd>${ready ? (c.attention ? `${c.attention} 个` : '没有') : '—'}</dd>
        <dt>内核</dt><dd>${o?.engine ? esc(o.engine.label) : o ? '没有可用的内核' : '—'}</dd>
        <dt>网络</dt><dd>${!o ? '—' : warns.length ? `${warns.length} 项提醒` : '没有提醒'}</dd></dl></section>`;
  }

  // ---------- 提醒标签的宽度 ----------
  /** 名称被提醒标签挤得放不下时，这一行的标签只留图标和总数（.nm.is-compact）；先全部复原，再一次读完、一次写完 */
  function fitTags() {
    const cells = $$('#table-wrap .nm');
    cells.forEach((c) => c.classList.remove('is-compact'));
    cells.filter((c) => {
      const t = c.firstElementChild?.nextElementSibling;
      return c.querySelector('.tag--row') && t && t.scrollWidth > t.clientWidth;
    }).forEach((c) => c.classList.add('is-compact'));
  }
  // 列表区域变宽变窄（窗口、导航栏、详细信息窗格）时重新量
  const tableSize = typeof ResizeObserver === 'function' ? new ResizeObserver(() => fitTags()) : null;
  let watchedWrap = null;
  function watchTable() {
    const wrap = $('#table-wrap');
    if (!tableSize || wrap === watchedWrap) return;
    if (watchedWrap) tableSize.unobserve(watchedWrap);
    if (wrap) tableSize.observe(wrap);
    watchedWrap = wrap;
  }

  // ---------- 局部刷新 ----------
  /**
   * 列表局部刷新：命令栏、筛选、表格、窗格、状态栏一起更新；保留滚动位置、焦点和打开着的菜单。
   * 选择收窄到仍然显示的行（筛选、搜索变化，或运行状态变化让行离开当前筛选时都一样），批量命令不会作用到看不见的环境。
   */
  function refreshList({ top = false } = {}) {
    const wrap = $('#table-wrap');
    // 不在环境页（例如编辑页）时只更新导航和状态栏，绝不重画别的页面
    if (state.page !== 'profiles' || !wrap) { renderNav(); renderStatus(); return; }
    view.list = filtered();
    keepVisibleSelection();
    const focus = focusInfo(document.activeElement);
    const scrollTop = top ? 0 : wrap.scrollTop;
    const sub = $('#list-sub');
    if (sub) sub.textContent = subText();
    updateCmdbar();
    updateChips();
    wrap.innerHTML = renderTable(view.list);
    fitTags();
    wrap.scrollTop = scrollTop;
    if (scrollTop) {
      // 恢复滚动位置会触发一次 scroll 事件，别让它把菜单关掉
      restoredScroll = { el: wrap, top: wrap.scrollTop };
      requestAnimationFrame(() => { if (restoredScroll?.el === wrap) restoredScroll = null; });
    }
    if (focus.key && focusLost()) restoreFocus(focus);
    reanchorMenu();
    syncSelectAll();
    renderPaneNow();
    renderStatus();
    renderNav();
  }

  function focusInfo(el) {
    const tr = el?.closest?.('#table-wrap tr[data-row]');
    return { key: focusKey(el), row: tr?.dataset.row, index: tr ? $$('#table-wrap tr[data-row]').indexOf(tr) : -1 };
  }

  function restoreFocus({ key, row, index }) {
    let el = document.querySelector(key);
    if (!el && row) el = $(`#table-wrap tr[data-row="${CSS.escape(row)}"]`);
    // 这一行已不在当前列表里（例如在「未运行」里打开了它）：给同一位置的行；一行都没有时给当前的筛选
    if (!el && index >= 0) {
      const rows = $$('#table-wrap tr[data-row]');
      el = rows.length ? rows[Math.min(index, rows.length - 1)] : $('#chips .chip.is-active');
      if (el?.dataset.row) setCurrent(el.dataset.row, false);
    }
    el?.focus({ preventScroll: true });
  }

  function syncSelectAll() {
    const all = $('[data-select-all]');
    if (!all) return;
    const rows = state.loading || state.loadError ? [] : view.list;
    const n = rows.filter((p) => state.selected.has(p.name)).length;
    all.checked = rows.length > 0 && n === rows.length;
    all.indeterminate = n > 0 && n < rows.length;
    all.disabled = !rows.length;
  }

  /** 选择变化：只改行状态、命令栏、窗格和状态栏，不重画表格 */
  function onSelectionChange() {
    $('#table-wrap .dl')?.classList.toggle('is-multi', selectedNames().length > 1);
    $$('#table-wrap tr[data-row]').forEach((tr) => {
      const on = state.selected.has(tr.dataset.row);
      tr.classList.toggle('is-selected', on);
      tr.setAttribute('aria-selected', String(on));
      const cb = tr.querySelector('[data-select]');
      if (cb) cb.checked = on;
    });
    syncSelectAll();
    updateCmdbar();
    renderPaneNow();
    renderStatus();
  }

  /** 只保留当前显示的行里的选择（列表还在读取或读取失败时不动） */
  function keepVisibleSelection() {
    if (state.loading || state.loadError) return;
    const shown = new Set(view.list.map((p) => p.name));
    [...state.selected].forEach((n) => { if (!shown.has(n)) state.selected.delete(n); });
  }

  /** 换列表的唯一入口：去掉已经不存在的选择与打开中标记 */
  function setProfiles(list) {
    state.profiles = Array.isArray(list) ? list : [];
    const names = new Set(state.profiles.map((p) => p.name));
    [...state.selected].forEach((n) => { if (!names.has(n)) state.selected.delete(n); });
    [...state.launching].forEach((n) => { if (!names.has(n)) state.launching.delete(n); });
    [...state.closing].forEach((n) => { if (!names.has(n)) state.closing.delete(n); });
  }
  /** 重新读列表（改名、回收、导入等之后）；失败时保留当前显示并提示 */
  async function reloadList() {
    try {
      setProfiles(await api.listProfiles());
      state.loadError = '';
    } catch (err) {
      notify('刷新列表失败', { sub: err?.message || String(err), type: 'warning' });
    }
    refreshList();
  }

  // ---------- 选择 ----------
  function selectOnly(name) { state.selected = new Set([name]); state.anchor = name; }
  function toggleSel(name) {
    if (state.selected.has(name)) state.selected.delete(name); else state.selected.add(name);
    state.anchor = name;
  }
  /** 从起点到 to 的连续一段；additive 时加到已有的选择上（Ctrl+Shift） */
  function selectRange(to, additive) {
    const names = view.list.map((p) => p.name);
    const b = names.indexOf(to);
    let a = names.indexOf(state.anchor);
    if (a < 0) { a = b; state.anchor = to; }
    if (!additive) state.selected.clear();
    for (let i = Math.min(a, b); i <= Math.max(a, b); i++) state.selected.add(names[i]);
  }
  /** 键盘焦点移到某一行（只有它 tabindex=0）；focus 为真时聚焦并滚进视野 */
  function setCurrent(name, focus) {
    state.current = name;
    $$('#table-wrap tr[data-row]').forEach((tr) => { tr.tabIndex = tr.dataset.row === name ? 0 : -1; });
    if (!focus || !name) return;
    const tr = $(`#table-wrap tr[data-row="${CSS.escape(name)}"]`);
    if (!tr) return;
    tr.focus({ preventScroll: true });
    tr.scrollIntoView({ block: 'nearest' });
  }

  function rowClick(name, e) {
    if (e.shiftKey) selectRange(name, e.ctrlKey || e.metaKey);
    else if (e.ctrlKey || e.metaKey) toggleSel(name);
    else selectOnly(name);
    setCurrent(name, true);
    onSelectionChange();
  }

  function onRowKey(e, tr) {
    const names = view.list.map((p) => p.name);
    const name = tr.dataset.row;
    const i = names.indexOf(name);
    const ctrl = e.ctrlKey || e.metaKey;
    let j = null;
    if (e.key === 'ArrowDown') j = i + 1;
    else if (e.key === 'ArrowUp') j = i - 1;
    else if (e.key === 'Home') j = 0;
    else if (e.key === 'End') j = names.length - 1;
    else if (e.key === 'PageDown' || e.key === 'PageUp') {
      const step = Math.max(1, Math.floor(($('#table-wrap').clientHeight - 34) / ROW_H) - 1);
      j = i + (e.key === 'PageDown' ? step : -step);
    }
    if (j != null) {
      e.preventDefault();
      const to = names[Math.max(0, Math.min(names.length - 1, j))];
      if (e.shiftKey) selectRange(to, ctrl);
      else if (!ctrl) selectOnly(to); // Ctrl+方向键只移动焦点，不改选择
      setCurrent(to, true);
      onSelectionChange();
    } else if (e.key === ' ') {
      e.preventDefault();
      if (ctrl) toggleSel(name); else if (e.shiftKey) selectRange(name, false); else selectOnly(name);
      onSelectionChange();
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (!state.selected.has(name)) { selectOnly(name); onSelectionChange(); }
      launchSelected();
    } else if (e.key === 'F2') {
      // 与「编辑」按钮一致：正在打开或关闭的环境不能修改；运行中的只能改分组和备注（编辑页里其他项只读）
      e.preventDefault();
      const p = byName(name);
      const block = p ? editBlock(p) : '';
      if (block) notify(`「${name}」${block}`, { sub: '稍等片刻再修改', type: 'info' });
      else handlers.edit({ dataset: { name } });
    } else if (e.key === 'Delete' && !ctrl && !e.altKey) {
      // 与资源管理器相同：Delete 把选中的环境移到回收站（先确认）
      e.preventDefault();
      if (!state.selected.has(name)) { selectOnly(name); onSelectionChange(); }
      recycle(selectedNames());
    } else if (ctrl && e.key.toLowerCase() === 'a') {
      e.preventDefault();
      names.forEach((n) => state.selected.add(n));
      onSelectionChange();
    }
  }

  // ---------- 页面切换 ----------
  function renderPage() {
    const content = $('#content');
    if (state.page === 'profiles') {
      view.list = filtered();
      keepVisibleSelection();
      content.innerHTML = renderListPage();
      fitTags();
      syncSelectAll();
    } else if (state.page === 'edit') content.innerHTML = FP.editor.render();
    else rerender(content, FP.pages[state.page](state));
    renderNav();
    renderStatus();
    if (state.page === 'edit') FP.editor.mounted();
    watchTable();
    syncPolling();
  }

  function navigate(page, opts = {}) {
    closeMenu();
    if (state.page === 'edit' && page !== 'edit' && !opts.force && FP.editor.isDirty()) {
      confirmDialog({ title: '放弃未保存的修改？', body: '离开后，这次在表单里做的修改不会保存。', ok: '放弃修改', cancel: '继续编辑', danger: true })
        .then((yes) => { if (yes) navigate(page, { ...opts, force: true }); });
      return;
    }
    const from = state.page === 'edit' ? state.edit?.name : null;
    if (state.page === 'edit' && page !== 'edit') FP.editor.leave();
    state.page = page;
    if (page !== 'edit') state.edit = null;
    renderPage();
    Promise.resolve().then(() => FP.pageEnter?.[page]?.(state))
      .catch((err) => notify('页面数据读取失败', { sub: err?.message || '', type: 'error' }));
    // after 在新页面画好之后才执行
    if (opts.after) opts.after();
    else if (page === 'profiles' && from) revealRow(from);
  }

  function openEditor(ctx) {
    closeMenu();
    state.edit = ctx;
    state.page = 'edit';
    syncPolling();
    const shown = () => { if (state.page === 'edit' && state.edit === ctx) renderPage(); };
    const failed = (err) => {
      if (state.edit !== ctx) return;
      state.page = 'profiles';
      state.edit = null;
      renderPage();
      notify('无法打开编辑页', { sub: err?.message || '', type: 'error' });
    };
    let started;
    try { started = FP.editor.start(ctx); } catch (err) { failed(err); return; }
    if (started && typeof started.then === 'function') started.then(shown, failed);
    else shown();
  }

  /** 把某一行滚进视野并聚焦；新建的行短暂高亮（tr.is-new） */
  function revealRow(name) {
    if (!name || !$(`#table-wrap tr[data-row="${CSS.escape(name)}"]`)) return;
    setCurrent(name, true);
    const flash = state.flash;
    if (!flash?.names?.has(name)) return;
    setTimeout(() => {
      $$('#table-wrap tr.is-new').forEach((tr) => tr.classList.remove('is-new'));
      if (state.flash === flash) state.flash = null;
    }, Math.max(0, flash.until - Date.now()));
  }
  /** 新建 / 导入 / 克隆之后：回到全部环境，选中并高亮新的行，把第一行滚进视野 */
  function showCreated(names) {
    const list = names.filter((n) => byName(n));
    if (!list.length) { navigate('profiles', { force: true }); return; }
    state.filter = 'all';
    state.group = ALL_GROUPS;
    state.query = '';
    state.sort = { key: 'seq', dir: 'asc' };
    syncSearch();
    state.flash = { names: new Set(list), until: Date.now() + 2000 };
    state.selected = new Set(list);
    state.anchor = list[0];
    state.current = list[0];
    navigate('profiles', { force: true, after: () => revealRow(list[0]) });
  }

  // ---------- 弹出菜单 ----------
  let menuAnchor = null;
  let menuPoint = null;
  let menuAlignTo = null;
  let menuClosed = null; // { anchor, at }：刚关掉的菜单是谁打开的（菜单项打开对话框时用来还焦点）
  let restoredScroll = null;
  const menuItems = (menu) => $$('.menu__item:not([disabled])', menu);

  /** point 为 { x, y } 时在该点弹出（右键菜单），否则贴着 anchor（或 alignTo，例如整个拆分按钮）弹出 */
  function openMenu(anchor, html, { align = 'right', label = '', point = null, alignTo = null } = {}) {
    closeMenu();
    menuAnchor = anchor;
    menuPoint = point;
    menuAlignTo = alignTo;
    anchor.classList.add('is-open');
    if (anchor.hasAttribute('aria-haspopup')) anchor.setAttribute('aria-expanded', 'true');
    const menu = document.createElement('div');
    menu.className = 'menu';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-label', label || anchor.getAttribute('aria-label') || anchor.textContent.trim());
    menu.dataset.align = align;
    menu.innerHTML = html;
    $$('.menu__item', menu).forEach((b) => { b.tabIndex = -1; });
    menu.addEventListener('keydown', onMenuKey);
    $('#popover-root').appendChild(menu);
    positionMenu();
    menuItems(menu)[0]?.focus();
  }

  function positionMenu() {
    const menu = $('#popover-root .menu');
    if (!menu || !menuAnchor) return;
    const mw = menu.offsetWidth, mh = menu.offsetHeight;
    let left, top;
    if (menuPoint) {
      left = menuPoint.x;
      top = menuPoint.y + mh > window.innerHeight - 8 ? menuPoint.y - mh : menuPoint.y;
    } else {
      const r = (menuAlignTo?.isConnected ? menuAlignTo : menuAnchor).getBoundingClientRect();
      left = menu.dataset.align === 'left' ? r.left : r.right - mw;
      top = r.bottom + 4;
      if (top + mh > window.innerHeight - 8) top = r.top - mh - 4;
    }
    menu.style.left = `${Math.max(8, Math.min(left, window.innerWidth - mw - 8))}px`;
    menu.style.top = `${Math.max(8, top)}px`;
  }

  function onMenuKey(e) {
    const items = menuItems(e.currentTarget);
    const n = items.length;
    if (!n) return;
    const i = items.indexOf(document.activeElement);
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const down = e.key === 'ArrowDown';
      items[i < 0 ? (down ? 0 : n - 1) : (i + (down ? 1 : n - 1)) % n].focus();
    } else if (e.key === 'Home' || e.key === 'End') {
      e.preventDefault();
      items[e.key === 'Home' ? 0 : n - 1].focus();
    } else if (e.key === 'Tab') {
      // 关菜单、焦点回到菜单按钮；不阻止默认行为，Tab 接着移到下一个控件
      closeMenu()?.focus();
    }
  }

  /** 关闭菜单，返回打开它的控件（调用方可以把焦点还给它） */
  function closeMenu() {
    const a = menuAnchor;
    menuAnchor = null;
    menuPoint = null;
    menuAlignTo = null;
    if (a) menuClosed = { anchor: a, at: performance.now() };
    $('#popover-root').innerHTML = '';
    if (a) {
      a.classList.remove('is-open');
      if (a.hasAttribute('aria-expanded')) a.setAttribute('aria-expanded', 'false');
    }
    return a;
  }

  /** 重画后把打开着的菜单挂到新的同一个控件上；控件不在了就关掉 */
  function reanchorMenu() {
    if (!menuAnchor || menuAnchor.isConnected) return;
    const key = focusKey(menuAnchor);
    const a = key && $(key);
    if (!a) { closeMenu(); return; }
    a.classList.add('is-open');
    if (a.hasAttribute('aria-expanded')) a.setAttribute('aria-expanded', 'true');
    menuAnchor = a;
    if (menuAlignTo && !menuAlignTo.isConnected) menuAlignTo = a.closest('.split');
    positionMenu();
  }

  const SEP = '<div class="menu__sep" role="separator"></div>';
  const menuItem = (action, ic, label, { attrs = '', disabled = false, key = '', title = '' } = {}) =>
    `<button class="menu__item" role="menuitem" data-action="${action}" ${attrs}${disabled ? ' disabled' : ''}${title ? ` title="${esc(title)}"` : ''}><span class="menu__lead">${
      ic ? icon(ic) : ''}</span>${esc(label)}${key ? `<span class="menu__key">${esc(key)}</span>` : ''}</button>`;
  const checkItem = (role, attrs, label, on, disabled = false) =>
    `<button class="menu__item" role="${role}" aria-checked="${on}" ${attrs}${disabled ? ' disabled' : ''}><span class="menu__lead">${on ? icon('check') : ''}</span>${esc(label)}</button>`;
  const setChecked = (el, on) => {
    el.setAttribute('aria-checked', String(on));
    const lead = el.querySelector('.menu__lead');
    if (lead) lead.innerHTML = on ? icon('check') : '';
  };

  /**
   * 一个环境的操作菜单（行菜单、窗格的「更多」共用）。与 fp.ps1 一致：运行中（或正在打开、关闭）的环境不能换种子、改名、
   * 移到回收站；运行中的只能在编辑页改分组和备注。withOpen 为假时不放「打开」「编辑」（窗格上已有按钮）。
   */
  function profileMenu(p, { withOpen = true } = {}) {
    const busy = busyText(p);
    const block = editBlock(p);
    const closing = state.closing.has(p.name);
    const a = `data-name="${esc(p.name)}"`;
    const title = closing ? '正在关闭浏览器窗口…' : p.running ? '运行中：只能改分组和备注' : busy ? `${busy}…` : '';
    return (title ? `<div class="menu__title" aria-hidden="true">${esc(title)}</div>` : '')
      + (withOpen ? menuItem('launch', 'play', '打开', { attrs: a, disabled: !!busy || !!p.configError, key: 'Enter' })
        + menuItem('edit', 'edit', '编辑', { attrs: a, disabled: !!block, key: 'F2' }) : '')
      + menuItem('check-profile', 'health', '体检', { attrs: a, disabled: !!busy || !!p.configError, title: '用这个环境打开离线体检页，核对指纹是否与配置一致' })
      + SEP + menuItem('set-proxy', 'vpn', '设置代理…', { attrs: a, disabled: !!busy || !!p.configError })
      + (FP.proxy.hasProxy(p) ? menuItem('check-proxy', 'world', '检测代理', { attrs: a, title: '经它的代理看出口 IP、位置和时区' }) : '')
      + SEP + menuItem('copy-args', 'copy', '复制启动参数', { attrs: a })
      + menuItem('open-folder', 'folder', '打开文件夹', { attrs: a })
      + SEP + menuItem('rename', 'rename', '重命名…', { attrs: a, disabled: !!busy })
      + menuItem('clone', 'clone', '克隆…', { attrs: a, disabled: !!p.configError })
      + (p.running ? SEP + menuItem('close-profile', 'stop', '关闭', { attrs: a, disabled: closing })
        + menuItem('restart-profile', 'restart', '重启', { attrs: a, disabled: closing }) : '')
      + SEP + menuItem('reseed', 'shuffle', '换一个种子…', { attrs: a, disabled: !!busy })
      + menuItem('recycle', 'recycle', '移到回收站…', { attrs: a, disabled: !!busy, key: 'Delete' });
  }
  /** 多选时的操作菜单（行菜单、窗格的「更多」共用） */
  function selectionMenu(sel, { withMain = true } = {}) {
    const n = launchable(sel).length, k = closable(sel).length, r = recyclable(sel).length;
    return (withMain ? menuItem('launch-selected', 'play', n ? `打开 ${n} 个环境` : '选中的环境都在运行', { disabled: !n, key: 'Enter' })
        + (k ? menuItem('close-selected', 'stop', `关闭 ${k} 个环境`) : '') + SEP : '')
      + menuItem('set-group-selected', 'tag', '设置分组…')
      + (withMain ? menuItem('set-proxy-selected', 'vpn', '设置代理…') : '')
      + (sel.some((x) => FP.proxy.hasProxy(byName(x))) ? menuItem('check-proxy-selected', 'world', '检测代理') : '')
      + SEP + menuItem('copy-selected-args', 'copy', `复制 ${sel.length} 个环境的启动参数`)
      + menuItem('export-selected', 'export', '导出选中的配置')
      + SEP + menuItem('recycle-selected', 'recycle', r ? `把 ${r} 个移到回收站…` : '移到回收站…', { disabled: !r, key: 'Delete' })
      + SEP + menuItem('clear-selection', 'clearSelection', '取消选择');
  }

  function openRowMenu(name, anchor, point = null) {
    if (!state.selected.has(name)) { selectOnly(name); setCurrent(name, false); onSelectionChange(); }
    const sel = selectedNames();
    if (sel.length > 1) {
      openMenu(anchor, selectionMenu(sel), { label: `已选 ${sel.length} 个环境`, point });
      return;
    }
    const p = byName(name);
    if (!p) return;
    const busy = busyText(p);
    openMenu(anchor, profileMenu(p), { label: `「${p.name}」的操作${busy ? `（${busy}）` : ''}`, point });
  }

  // ---------- 通知与确认 ----------
  /** 通知：相同内容只留最新一条，最多同时显示 NOTIFY_MAX 条；ms 为 0 时一直显示到调用 close() */
  function notify(text, { sub = '', lines = null, type = 'success', ms } = {}) {
    const root = $('#notify-root');
    const life = ms ?? (type === 'error' || type === 'warning' ? 5000 : 2600);
    const subHtml = (lines && lines.length ? lines : sub ? [sub] : []).map((l) => esc(l)).join('<br>');
    const el = document.createElement('div');
    el.className = `notify notify--${type}`;
    el.dataset.key = `${type}|${text}|${subHtml}`;
    el.innerHTML = `${FP.sevIcon({ success: 'ok', info: 'info', warning: 'warn', error: 'error' }[type] || 'info')}<div class="notify__body">
      <div class="notify__title">${esc(text)}</div>${subHtml ? `<div class="notify__sub">${subHtml}</div>` : ''}</div>`;
    $$('.notify', root).forEach((n) => { if (n.dataset.key === el.dataset.key) n.remove(); });
    const live = $$('.notify:not(.is-leaving)', root).filter((n) => !n.dataset.sticky);
    while (live.length >= NOTIFY_MAX) live.shift().remove();
    if (!life) el.dataset.sticky = '1';
    root.appendChild(el);
    let timer = 0;
    const close = () => {
      clearTimeout(timer);
      if (!el.isConnected || el.classList.contains('is-leaving')) return;
      el.classList.add('is-leaving');
      setTimeout(() => el.remove(), 220);
    };
    if (life) timer = setTimeout(close, life);
    return { close, update(t) { const s = el.querySelector('.notify__title'); if (s) s.textContent = t; } };
  }

  // ---------- 对话框 ----------
  let dialog = null;
  const FOCUSABLE = 'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]';
  /**
   * 内容对话框（模态，与 Windows 的 ContentDialog 一样点外面不关闭）：背后的页面 inert，Tab 在对话框里循环，快捷键不穿透到页面。
   * 按钮：primary（强调色）、secondary、close（默认「取消」，传 null 不要）。Esc = close；单行输入框里按 Enter = primary。
   * onAction(id, dlg) 处理 primary / secondary，可以是异步的：返回 false 时对话框留着（例如显示错误），其他值作为结果关闭；
   * 运行期间按钮和输入框都禁用、Esc 不响应。dlg.update({ title, body, primary, secondary, close }) 换内容（分步的对话框）。
   * 结果：{ action: 'primary' | 'secondary' | 'close', value }。body 是 HTML，调用方负责转义。
   * danger 时用 alertdialog，默认焦点在关闭按钮（「取消」）。
   */
  function openDialog(o) {
    dialog?.close();
    // 从菜单项打开时，菜单项已经随菜单关掉了：关闭后把焦点还给打开菜单的控件
    const active = document.activeElement;
    const fromMenu = menuAnchor && $('#popover-root').contains(active) ? menuAnchor
      : (!active || active === document.body) && menuClosed && performance.now() - menuClosed.at < 1000 ? menuClosed.anchor : null;
    const last = fromMenu || active;
    const lastInfo = focusInfo(last); // 背后的列表在对话框开着时重画过：按同一个控件或同一行找回来
    closeMenu();
    return new Promise((resolve) => {
      const root = $('#dialog-root');
      const app = $('#app');
      const self = { busy: false, opts: { ...o } };
      const buttons = () => {
        const b = self.opts;
        return [b.primary && ['primary', b.primary], b.secondary && ['secondary', b.secondary], b.close !== null && ['close', b.close ?? '取消']].filter(Boolean);
      };
      const paint = () => {
        const b = buttons();
        root.innerHTML = `<div class="dialog-root">
          <div class="dialog${self.opts.wide ? ' dialog--wide' : ''}" role="${self.opts.danger ? 'alertdialog' : 'dialog'}" aria-modal="true" aria-labelledby="dlg-title" aria-describedby="dlg-body">
            <div class="dialog__main"><div class="dialog__title" id="dlg-title">${esc(self.opts.title)}</div><div class="dialog__body" id="dlg-body">${self.opts.body || ''}</div></div>
            <div class="dialog__actions dialog__actions--${b.length}">${b.map(([id, label]) =>
              `<button class="btn${id === 'primary' ? ' btn--accent' : ''}" data-dialog="${id}"${id === 'primary' && self.opts.primaryDisabled ? ' disabled' : ''}>${esc(label)}</button>`).join('')}</div></div></div>`;
        self.el = root.querySelector('.dialog');
        self.opts.onMount?.(self);
        const f = self.opts.focus && root.querySelector(self.opts.focus);
        (f || root.querySelector(self.opts.danger ? '[data-dialog="close"]' : '.dialog__body input:not([type=radio]):not([type=checkbox]):not([type=file])')
          || root.querySelector('[data-dialog="primary"]:not(:disabled)') || root.querySelector('[data-dialog]'))?.focus();
      };
      const finish = (result) => {
        if (dialog !== self) return;
        dialog = null;
        app.inert = false;
        root.innerHTML = '';
        root.onclick = null;
        document.removeEventListener('keydown', onKey, true);
        if (last && last !== document.body) { if (last.isConnected) last.focus({ preventScroll: true }); else restoreFocus(lastInfo); }
        resolve(result);
      };
      /** 运行 primary / secondary 的处理：期间禁用控件，返回 false 时留着 */
      const act = async (id) => {
        if (self.busy) return;
        if (!self.opts.onAction) { finish({ action: id }); return; }
        const btn = root.querySelector(`[data-dialog="${id}"]`);
        const label = btn?.textContent;
        const before = document.activeElement;
        self.setBusy(true);
        if (btn) btn.innerHTML = `<span class="ring" aria-hidden="true"></span>${esc(label)}`;
        let value;
        try { value = await self.opts.onAction(id, self); } catch (err) { console.warn('[指纹浏览器] 对话框操作失败', err); value = false; }
        if (dialog !== self) return;
        self.setBusy(false);
        if (btn?.isConnected) btn.textContent = label;
        if (value !== false) { finish({ action: id, value }); return; }
        // 运行期间控件都禁用了，焦点会掉到 body：留在对话框里时放回原处
        const now = document.activeElement;
        if ((!now || now === document.body) && before?.isConnected && !before.disabled) before.focus();
      };
      /** Tab 能停的控件：单选按钮每组只停选中的那个（与原生表单一样，组内用方向键） */
      const tabStops = () => {
        const groups = new Set();
        return $$(FOCUSABLE, root).filter((el) => {
          if (el.offsetParent === null && el !== document.activeElement) return false;
          if (el.type !== 'radio' || !el.name) return true;
          if (groups.has(el.name)) return false;
          const pick = root.querySelector(`input[type=radio][name="${CSS.escape(el.name)}"]:checked:not(:disabled)`) || el;
          if (pick !== el) return false;
          groups.add(el.name);
          return true;
        });
      };
      const onKey = (e) => {
        if (e.key === 'Escape') {
          e.preventDefault();
          e.stopImmediatePropagation();
          if (!self.busy && self.opts.close !== null) finish({ action: 'close' });
          return;
        }
        if (e.key === 'Tab') {
          e.preventDefault();
          const f = tabStops();
          if (!f.length) return;
          const i = f.indexOf(document.activeElement);
          f[i < 0 ? 0 : (i + (e.shiftKey ? f.length - 1 : 1)) % f.length].focus();
          return;
        }
        const t = e.target;
        if (e.key === 'Enter' && !e.isComposing && !e.ctrlKey && !e.altKey && t.matches?.('.dialog__body input:not([type=radio]):not([type=checkbox]):not([type=file]):not([type=button])')) {
          e.preventDefault();
          const p = root.querySelector('[data-dialog="primary"]');
          if (p && !p.disabled) act('primary');
        }
        // Ctrl+K、Alt+N、Delete 等快捷键不能在对话框背后操作页面（输入框里的复制、粘贴不受影响）
        if (e.ctrlKey || e.metaKey || e.altKey || e.key === 'Delete') e.stopImmediatePropagation();
      };
      self.close = () => finish({ action: 'close' });
      self.root = root;
      self.update = (patch) => { self.opts = { ...self.opts, ...patch }; paint(); root.firstElementChild.classList.add('is-update'); };
      self.setBusy = (on) => {
        self.busy = on;
        $$('.dialog button, .dialog input, .dialog select, .dialog textarea', root).forEach((el) => {
          if (on) { if (!el.disabled) { el.disabled = true; el.dataset.busy = '1'; } } else if (el.dataset.busy) { el.disabled = false; delete el.dataset.busy; }
        });
        if (!on) self.syncPrimary();
      };
      /** 主按钮可用与否（输入无效时禁用） */
      self.setPrimaryEnabled = (on) => {
        self.opts.primaryDisabled = !on;
        const p = root.querySelector('[data-dialog="primary"]');
        if (p && !self.busy) p.disabled = !on;
      };
      self.syncPrimary = () => self.setPrimaryEnabled(!self.opts.primaryDisabled);
      dialog = self;
      app.inert = true;
      document.addEventListener('keydown', onKey, true);
      root.onclick = (e) => {
        const t = e.target.closest('[data-dialog]');
        if (!t || t.disabled) return;
        if (t.dataset.dialog === 'close') { if (!self.busy) finish({ action: 'close' }); } else act(t.dataset.dialog);
      };
      paint();
    });
  }

  /** 确认框：返回 true / false。危险操作（danger）默认聚焦「取消」。body 是 HTML，调用方负责转义 */
  function confirmDialog({ title, body = '', ok = '确定', cancel = '取消', danger = false }) {
    return openDialog({ title, body, primary: ok, close: cancel, danger }).then((r) => r.action === 'primary');
  }

  /** 对话框里的名字列表（最多 max 个，其余给数量） */
  const nameList = (names, max = 8) => `<ul class="dlg-names">${names.slice(0, max).map((n) => `<li>${esc(n)}</li>`).join('')}${
    names.length > max ? `<li class="weak">另有 ${names.length - max} 个</li>` : ''}</ul>`;

  /**
   * 输入框对话框（重命名、克隆的新名、设置分组）。validate(value) 返回错误文字或 ''（有错时主按钮禁用，错误显示在输入框下面）；
   * submit(value, action) 是保存动作：抛出 FP.ValidationError 或其他错误时把提示显示在输入框下面，对话框留着。
   * hint 是 HTML（调用方负责转义）。返回 { action, value: submit 的结果 } 或关闭时 { action: 'close' }。
   */
  function inputDialog({ title, label, value = '', hint = '', ok = '确定', secondary = '', placeholder = '', list = [], maxLength = 0, validate = () => '', submit }) {
    const id = 'dlg-input';
    const listId = list.length ? 'dlg-input-list' : '';
    const body = `<label class="field" for="${id}"><span class="field__label">${esc(label)}</span>
        <input class="input" id="${id}" type="text" value="${esc(value)}" autocomplete="off" spellcheck="false"${placeholder ? ` placeholder="${esc(placeholder)}"` : ''}${
          maxLength ? ` maxlength="${maxLength}"` : ''}${listId ? ` list="${listId}"` : ''} aria-describedby="dlg-input-err${hint ? ' dlg-input-hint' : ''}"></label>
      ${listId ? `<datalist id="${listId}">${list.map((v) => `<option value="${esc(v)}"></option>`).join('')}</datalist>` : ''}
      <div class="ferr" id="dlg-input-err" role="alert"></div>${hint ? `<div class="fhint" id="dlg-input-hint">${hint}</div>` : ''}`;
    const showError = (dlg, msg) => {
      const input = $(`#${id}`, dlg.root);
      $('#dlg-input-err', dlg.root).textContent = msg;
      input.classList.toggle('is-error', !!msg);
    };
    const check = (dlg) => {
      const err = validate($(`#${id}`, dlg.root).value);
      showError(dlg, err);
      dlg.setPrimaryEnabled(!err);
      return err;
    };
    return openDialog({
      title, body, primary: ok, secondary: secondary || undefined, focus: `#${id}`,
      onMount(dlg) {
        const input = $(`#${id}`, dlg.root);
        input.addEventListener('input', () => check(dlg));
        check(dlg);
        setTimeout(() => { if (document.activeElement === input) input.select(); }, 0);
      },
      async onAction(action, dlg) {
        const input = $(`#${id}`, dlg.root);
        if (action === 'primary' && check(dlg)) return false;
        try {
          return await submit(input.value, action);
        } catch (err) {
          showError(dlg, err instanceof FP.ValidationError ? Object.values(err.fields || {})[0] || err.message : err?.message || String(err));
          setTimeout(() => input.focus(), 0);
          return false;
        }
      },
    });
  }

  // 表单小件（批量新建、导入对话框）
  const field = (id, label, control, { span = false, hint = '', err = id } = {}) => `<div class="field${span ? ' field--span' : ''}">
      <label class="field__label" for="${id}">${esc(label)}</label>${control}${hint ? `<div class="fhint">${hint}</div>` : ''}<div class="ferr" data-err="${err}" role="alert"></div></div>`;
  const combo = (id, options, value) => `<span class="combo"><select id="${id}">${options.map(([v, l]) =>
    `<option value="${esc(v)}"${v === value ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>${icon('chevronDown')}</span>`;
  const radio = (name, value, label, checked, sub = '') => `<label class="radio"><input type="radio" name="${name}" value="${esc(value)}"${checked ? ' checked' : ''}><span class="radio__dot"></span>
    <span class="radio__label">${esc(label)}${sub ? `<small>${esc(sub)}</small>` : ''}</span></label>`;
  const datalist = (id, options) => `<datalist id="${id}">${options.map(([v, l]) => `<option value="${esc(v)}"${l ? ` label="${esc(l)}"` : ''}></option>`).join('')}</datalist>`;
  /** 时区候选：内核名单（getChoices）读到前用常用时区；显示城市和 UTC 偏移 */
  const tzOptions = () => (state.choices?.timezones?.length ? state.choices.timezones : FP.TIMEZONES).map((z) => [z, `${FP.city(z)} ${FP.utcOffset(z)}`.trim()]);
  /** 语言候选：常用语言，加上内核语言包里的其他写法 */
  const langOptions = () => {
    const seen = new Set(Object.keys(FP.LANGS));
    const more = (state.choices?.locales || []).filter((l) => !seen.has(l));
    return [...Object.entries(FP.LANGS), ...more.map((l) => [l, ''])];
  };
  const fieldErrors = (root, errors) => {
    $$('[data-err]', root).forEach((el) => { el.textContent = errors[el.dataset.err] || ''; });
    $$('.input, .combo', root).forEach((el) => {
      const k = el.closest('.field')?.querySelector('[data-err]')?.dataset.err;
      el.classList.toggle('is-error', !!(k && errors[k]));
    });
  };

  // ---------- 批量新建 ----------
  const PLATFORM_OPTIONS = [['windows', 'Windows'], ['macos', 'macOS（可被识破）'], ['linux', 'Linux（可被识破）'], ['', '本机（不指定）']];
  const BRAND_OPTIONS = [['Chrome', 'Chrome'], ['Edge', 'Edge'], ['', '不指定']];
  /** 批量名称：<前缀><序号>，序号按数量的位数补零（与启动器 createProfiles 相同） */
  const batchNames = (prefix, count, start) => Array.from({ length: count }, (_, i) => `${prefix}${String(start + i).padStart(String(count).length, '0')}`);
  const BATCH_ERR = { count: 'count', startIndex: 'startIndex', namePrefix: 'namePrefix', timezone: 'timezone', lang: 'lang', group: 'group' };

  /** 读批量新建的表单：{ template, opts, names, errors }。规则与启动器一致，最终以启动器的整体预检为准 */
  function readBatch(root) {
    const v = (id) => $(`#${id}`, root).value;
    const R = FP.rules;
    const errors = {};
    const countText = v('bc-count').trim(), startText = v('bc-start').trim();
    const count = Number(countText), start = Number(startText);
    const prefix = v('bc-prefix');
    if (!/^\d+$/.test(countText) || count < 1 || count > 50) errors.count = '数量取 1 – 50 的整数';
    if (!/^\d+$/.test(startText) || start > 99999) errors.startIndex = '起始序号取 0 – 99999 的整数';
    let names = [];
    if (!errors.count && !errors.startIndex) {
      names = batchNames(prefix, count, start);
      const taken = state.profiles.map((p) => p.name);
      for (const n of names) {
        const e = R.name(n, taken);
        if (e) { errors.namePrefix = `「${n}」：${e}`; break; }
        taken.push(n);
      }
    }
    const platform = v('bc-platform');
    const timezone = v('bc-tz').trim(), lang = v('bc-lang').trim(), group = v('bc-group');
    const tzErr = R.timezone(timezone, state.choices?.timezones);
    const langErr = R.lang(lang, state.choices?.locales);
    const groupErr = R.group(group);
    if (tzErr) errors.timezone = tzErr;
    if (langErr) errors.lang = langErr;
    if (groupErr) errors.group = groupErr;
    const cross = platform === 'macos' || platform === 'linux';
    const template = { platform, brand: v('bc-brand'), timezone, lang, fullVersion: $('input[name="bc-fv"]:checked', root)?.value === 'seed' ? 'seed' : 'engine' };
    // macOS / Linux 不写 gpu（只能按种子档案）；其他平台按选择写
    if (!cross) template.gpu = $('input[name="bc-gpu"]:checked', root)?.value === 'seed' ? 'seed' : 'real';
    if (group.trim()) template.group = group.trim();
    if (v('bc-net') === 'require') template.requireProxy = true;
    return { template, opts: { count, namePrefix: prefix, startIndex: start }, names, errors };
  }

  function batchDialog() {
    closeMenu();
    const taken = new Set(state.profiles.map((p) => p.name.toLowerCase()));
    const count = 5, prefix = '环境';
    // 起始序号取第一个不和现有环境重名的
    let start = 1;
    while (start < 99999 && batchNames(prefix, count, start).some((n) => taken.has(n.toLowerCase()))) start += 1;
    const group = state.group !== ALL_GROUPS ? state.group : '';
    const groups = derived().groups.map(([g]) => [g, '']);
    const tells = (pl) => (!FP.CROSS_TELLS[pl] ? '' : `在 Windows 上伪装 ${pl === 'macos' ? 'macOS' : 'Linux'} 可被识破：WebGPU、触控、系统字体、字体集合和语音会露出 Windows 的特征；${
      pl === 'macos' ? 'WebGL 只能按种子用 Apple 档案。' : 'Linux 的 WebGL 不伪装，报本机显卡（Direct3D11）。'}`);
    const body = `<div class="form-grid">
        ${field('bc-count', '数量（1 – 50）', `<input class="input num" id="bc-count" type="number" min="1" max="50" step="1" value="${count}">`, { err: 'count' })}
        ${field('bc-start', '起始序号', `<input class="input num" id="bc-start" type="number" min="0" max="99999" step="1" value="${start}">`, { err: 'startIndex' })}
        ${field('bc-prefix', '名称前缀', `<input class="input" id="bc-prefix" type="text" value="${esc(prefix)}" maxlength="58" autocomplete="off" spellcheck="false">`,
          { span: true, err: 'namePrefix', hint: '<span id="bc-names"></span>' })}
        <h3 class="form-sub field--span">模板</h3>
        ${field('bc-platform', '操作系统', combo('bc-platform', PLATFORM_OPTIONS, 'windows'), { err: 'platform' })}
        ${field('bc-brand', '品牌', combo('bc-brand', BRAND_OPTIONS, 'Chrome'), { err: 'brand' })}
        ${field('bc-tz', '时区', `<input class="input" id="bc-tz" type="text" list="bc-tz-list" value="America/New_York" autocomplete="off" spellcheck="false">${datalist('bc-tz-list', tzOptions())}`, { err: 'timezone' })}
        ${field('bc-lang', '语言', `<input class="input" id="bc-lang" type="text" list="bc-lang-list" value="en-US" autocomplete="off" spellcheck="false">${datalist('bc-lang-list', langOptions())}`, { err: 'lang' })}
        ${field('bc-group', '分组', `<input class="input" id="bc-group" type="text" list="bc-group-list" value="${esc(group)}" maxlength="64" placeholder="不分组" autocomplete="off" spellcheck="false">${datalist('bc-group-list', groups)}`, { err: 'group' })}
        ${field('bc-net', '网络', combo('bc-net', [['system', '跟随系统代理 / TUN'], ['require', '没有检测到代理就不打开']], 'system'), { err: 'requireProxy' })}
        <div class="field field--span"><span class="field__label">WebGL 显卡</span><div class="radio-row">
          ${radio('bc-gpu', 'real', '真实显卡（推荐）', true)}${radio('bc-gpu', 'seed', '按种子档案', false)}</div>
          <div class="fhint fhint--warn" id="bc-cross"></div><div class="ferr" data-err="gpu"></div></div>
        <div class="field field--span"><span class="field__label">完整版本号</span><div class="radio-row">
          ${radio('bc-fv', 'engine', '与内核一致（推荐）', true)}${radio('bc-fv', 'seed', '按种子', false)}</div><div class="ferr" data-err="fullVersion"></div></div>
      </div>
      <p class="fhint">每个环境用随机种子；CPU 线程和文字渲染参数按种子生成，并避开其他环境在用的值。创建后会选中它们，可以接着用「设置代理…」一次给每个环境分一个代理。</p>
      <div class="ferr" data-err="_" role="alert"></div>`;
    const sync = (dlg, showAll = true) => {
      const root = dlg.root;
      const r = readBatch(root);
      const pl = $('#bc-platform', root).value;
      const cross = pl === 'macos' || pl === 'linux';
      const real = $('input[name="bc-gpu"][value="real"]', root);
      if (cross && real.checked) $('input[name="bc-gpu"][value="seed"]', root).checked = true;
      real.disabled = cross;
      $('#bc-cross', root).textContent = tells(pl);
      const preview = $('#bc-names', root);
      if (preview) {
        const n = r.names;
        preview.textContent = !n.length ? '' : `将创建 ${n.length} 个：${n.length <= 3 ? n.join('、') : `${n[0]}、${n[1]} … ${n[n.length - 1]}`}`;
      }
      if (showAll) fieldErrors(root, r.errors);
      dlg.setPrimaryEnabled(!Object.keys(r.errors).length);
      return r;
    };
    return openDialog({
      title: '批量新建', body, primary: '创建', wide: true, focus: '#bc-count',
      onMount(dlg) {
        // 挂在这次画出来的对话框上（#dialog-root 是共用的，挂在它上面会留给以后的对话框）
        dlg.el.addEventListener('input', () => sync(dlg));
        dlg.el.addEventListener('change', () => sync(dlg));
        sync(dlg);
      },
      async onAction(action, dlg) {
        const r = sync(dlg);
        if (Object.keys(r.errors).length) return false;
        try {
          return await api.createProfiles(r.template, r.opts);
        } catch (err) {
          const errors = {};
          if (err instanceof FP.ValidationError) {
            for (const [k, msg] of Object.entries(err.fields || {})) errors[BATCH_ERR[k] || (k in r.template ? k : '_')] = msg;
          } else errors._ = err?.message || String(err);
          fieldErrors(dlg.root, errors);
          return false;
        }
      },
    }).then(async (res) => {
      if (res.action !== 'primary' || !res.value) return;
      const created = (res.value.created || []).map((p) => p.name);
      const failed = res.value.failed || [];
      await reloadList();
      showCreated(created);
      if (created.length) notify(`已创建 ${created.length} 个环境`, { sub: someNames(created, 3) });
      if (failed.length) failedNotice(`${failed.length} 个没有创建`, failed);
    });
  }

  /** 批量操作里失败的条目：[{ name, message }] → 一条错误通知 */
  function failedNotice(title, failed) {
    const lines = failed.slice(0, 3).map((f) => (String(f.message || '').includes(f.name) ? f.message : `「${f.name}」：${f.message}`));
    if (failed.length > 3) lines.push(`另有 ${failed.length - 3} 个`);
    notify(title, { lines, type: 'error', ms: 10000 });
  }

  // ---------- 导入配置 ----------
  const IMPORT_FORMAT = 'fingerprint-browser.profiles';
  /**
   * 去掉 JSON 字符串以外的空白（导出文件是缩进排版的）：内容和数字原样不动（大种子不会丢精度），
   * 只让请求体小一些，免得放进 { args: [...] } 转义后超过本机服务的请求体上限。只用于已经能解析的 JSON。
   */
  function compactJson(text) {
    let out = '', inStr = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (inStr) {
        out += c;
        if (c === '\\') { out += text[i + 1] ?? ''; i += 1; } else if (c === '"') inStr = false;
      } else if (c === '"') { inStr = true; out += c; } else if (c !== ' ' && c !== '\n' && c !== '\r' && c !== '\t') out += c;
    }
    return out;
  }
  /** 读出导入文件的概要（只用于预览；字段由启动器逐个检查） */
  function previewImport(text) {
    let doc;
    try { doc = JSON.parse(text); } catch { return { error: '不是有效的 JSON 文件' }; }
    if (!doc || typeof doc !== 'object' || doc.format !== IMPORT_FORMAT) return { error: '不是指纹浏览器导出的配置文件' };
    if (doc.version !== 1) return { error: `不支持这个版本的配置文件（version ${JSON.stringify(doc.version) ?? '缺失'}）` };
    if (!Array.isArray(doc.profiles) || !doc.profiles.length) return { error: '文件里没有环境' };
    if (doc.profiles.length > 100) return { error: `一次最多导入 100 个环境，文件里有 ${doc.profiles.length} 个` };
    const existing = new Set(state.profiles.map((p) => p.name.toLowerCase()));
    const items = doc.profiles.map((p) => {
      const name = p && typeof p.name === 'string' ? p.name : '';
      return { name, conflict: !!name && existing.has(name.toLowerCase()) };
    });
    const when = Number(doc.exportedAt);
    const eng = doc.engine && typeof doc.engine === 'object' ? doc.engine : {};
    return {
      items,
      exportedAt: Number.isFinite(when) && when > 0 ? new Date(when).toLocaleString('zh-CN') : '',
      engine: [typeof eng.id === 'string' && eng.id ? FP.engineLabel(eng.id) : '', typeof eng.version === 'string' ? eng.version : ''].filter(Boolean).join(' '),
    };
  }
  function previewHtml(pv) {
    if (!pv) return '';
    if (pv.error) return `<div class="infobar infobar--compact infobar--warn">${FP.sevIcon('warn')}<div class="infobar__text">${esc(pv.error)}</div></div>`;
    const conflicts = pv.items.filter((i) => i.conflict).length;
    const meta = [pv.exportedAt && `导出于 ${esc(pv.exportedAt)}`, pv.engine && `导出时的内核：${esc(pv.engine)}`].filter(Boolean).join(' · ');
    return `<div class="imp-sum">文件里有 ${pv.items.length} 个环境${conflicts ? `，其中 ${conflicts} 个与现有环境重名` : ''}${meta ? `<div class="weak small">${meta}</div>` : ''}</div>
      <ul class="dlg-names">${pv.items.slice(0, 8).map((i) => `<li>${i.name ? esc(i.name) : '<span class="weak">（没有名称）</span>'}${
        i.conflict ? '<span class="tag tag--warn">重名</span>' : ''}</li>`).join('')}${pv.items.length > 8 ? `<li class="weak">另有 ${pv.items.length - 8} 个</li>` : ''}</ul>`;
  }
  function importResultHtml(r) {
    const created = r.created || [], skipped = r.skipped || [], failed = r.failed || [];
    const sec = (title, items) => (items.length ? `<section class="dlg-result"><h3 class="dlg-result__title">${esc(title)}（${items.length}）</h3><ul class="dlg-names">${items.join('')}</ul></section>` : '');
    const login = created.filter((p) => FP.remoteOf(p)).length;
    return `<p>已创建 ${created.length} 个${skipped.length ? `，跳过 ${skipped.length} 个` : ''}${failed.length ? `，${failed.length} 个失败` : ''}。</p>
      ${login ? `<p>其中 ${login} 个有自己的代理：文件里没有账号密码，要账号密码的请重新填写（选中后用「设置代理…」）。</p>` : ''}
      ${sec('已创建', created.map((p) => `<li>${esc(p.name)}</li>`))}
      ${sec('已跳过：与现有环境重名', skipped.map((n) => `<li>${esc(n)}</li>`))}
      ${sec('失败', failed.map((f) => `<li><b>${esc(f.name)}</b>：${esc(f.message)}</li>`))}`;
  }

  function importDialog() {
    closeMenu();
    let text = '', fileName = '', pv = null, created = [];
    const body = `<p class="dlg-p">选择用「导出选中的配置」保存的 .json 文件（不超过 60 KB）。只导入配置，不含浏览器数据。</p>
      <div class="file-pick"><button class="btn" type="button" id="imp-pick">${icon('folder')}选择文件…</button>
        <span class="file-pick__name" id="imp-name">还没有选择文件</span><input type="file" id="imp-file" accept=".json,application/json" hidden></div>
      <div id="imp-preview"></div>
      <div class="form-grid form-grid--options">
        <div class="field"><span class="field__label">重名时</span><div class="radio-col">
          ${radio('imp-conflict', 'skip', '跳过', true)}${radio('imp-conflict', 'rename', '改名导入', false, '例如「名称 (2)」')}</div></div>
        <div class="field"><span class="field__label">种子</span><div class="radio-col">
          ${radio('imp-identity', 'regenerate', '重新生成（推荐）', true, 'CPU 和文字参数随之重新生成；别人给的文件一定要重新生成，否则和对方共用指纹')}${
            radio('imp-identity', 'keep', '保留文件里的种子', false, '只用于自己导出的备份；与现有环境种子相同的会失败')}</div></div>
      </div>
      <div class="ferr" id="imp-err" role="alert"></div>`;
    const showErr = (root, html) => { const el = $('#imp-err', root); if (el) el.innerHTML = html; };
    return openDialog({
      title: '导入配置', body, primary: '导入', wide: true, primaryDisabled: true, focus: '#imp-pick',
      onMount(dlg) {
        const root = dlg.root;
        const input = $('#imp-file', root);
        $('#imp-pick', root)?.addEventListener('click', () => input?.click());
        input?.addEventListener('change', async () => {
          const file = input.files?.[0];
          if (!file) return;
          text = '';
          pv = null;
          showErr(root, '');
          $('#imp-name', root).textContent = `${file.name}（${file.size < 1024 ? `${file.size} 字节` : `${num(file.size / 1024)} KB`}）`;
          fileName = file.name;
          if (file.size > IMPORT_MAX) pv = { error: `文件太大：导入文件不能超过 60 KB（这个有 ${num(file.size / 1024)} KB）` };
          else {
            try { text = await file.text(); pv = previewImport(text); } catch (err) { pv = { error: `读不了这个文件：${err?.message || err}` }; }
          }
          if (dialog !== dlg || fileName !== file.name) return;
          $('#imp-preview', root).innerHTML = previewHtml(pv);
          dlg.setPrimaryEnabled(!!text && !pv?.error);
        });
      },
      async onAction(action, dlg) {
        if (!text || pv?.error) return false;
        const opts = {
          onConflict: $('input[name="imp-conflict"]:checked', dlg.root)?.value === 'rename' ? 'rename' : 'skip',
          identity: $('input[name="imp-identity"]:checked', dlg.root)?.value === 'keep' ? 'keep' : 'regenerate',
        };
        let r;
        try {
          r = await api.importProfiles(compactJson(text), opts);
        } catch (err) {
          if (err instanceof FP.ValidationError) {
            const msgs = Object.values(err.fields || {});
            showErr(dlg.root, `<b>文件里有 ${msgs.length} 处问题，没有导入任何环境：</b><ul class="dlg-errs">${msgs.slice(0, 12).map((m) => `<li>${esc(m)}</li>`).join('')}${
              msgs.length > 12 ? `<li>另有 ${msgs.length - 12} 处</li>` : ''}</ul>`);
          } else showErr(dlg.root, esc(err?.message || String(err)));
          return false;
        }
        created = (r.created || []).map((p) => p.name);
        // 列表先更新，结果留在对话框里看
        await reloadList();
        if (created.length) showCreated(created);
        dlg.update({ title: '导入结果', body: importResultHtml(r), primary: undefined, secondary: undefined, close: '完成', wide: true, focus: '[data-dialog="close"]' });
        return false;
      },
    }).then(() => { if (created.length) revealRow(created[0]); });
  }

  // ---------- 动作 ----------
  /**
   * 启动器一次只开一个环境：逐个调用，按环境收集结果和提醒。opts 原样交给 launchProfile（只有体检用 { check: true }）；
   * 没有 opts 时不传第二个参数。
   */
  async function launch(names, opts) {
    const known = names.filter((n) => byName(n));
    const todo = launchable(known);
    if (!todo.length) {
      if (known.length) {
        const broken = known.filter((n) => byName(n).configError);
        notify(known.some((n) => state.launching.has(n)) ? '正在打开，请稍候'
          : broken.length === known.length ? (known.length > 1 ? '选中环境的配置文件都无法读取，不能打开' : `「${known[0]}」的配置文件无法读取，不能打开`)
            : known.length > 1 ? '选中的环境都已在运行' : `「${known[0]}」已在运行${opts?.check ? '：关闭它的浏览器窗口后才能体检' : ''}`, { type: 'info' });
      }
      return;
    }
    todo.forEach((n) => state.launching.add(n));
    refreshList();
    const progress = todo.length > 1 ? notify(`正在打开 ${todo.length} 个环境…`, { type: 'info', ms: 0 }) : null;
    const ok = [], bad = [];
    for (const [i, name] of todo.entries()) {
      progress?.update(`正在打开第 ${i + 1} / ${todo.length} 个环境…`);
      try {
        const r = await (opts ? api.launchProfile(name, opts) : api.launchProfile(name));
        ok.push({ name, warnings: Array.isArray(r?.warnings) ? r.warnings.filter(Boolean).map(String) : [] });
        const p = byName(name);
        if (p) p.running = true;
      } catch (err) {
        bad.push({ name, message: err?.message || String(err) });
      }
      state.launching.delete(name);
      refreshList();
    }
    progress?.close();
    reportLaunch(ok, bad, opts?.check);
    // 运行状态（和打开记录 lastLaunched / lastEngine）以启动器为准
    try { setProfiles(await api.listProfiles()); } catch { try { await syncRunning(); } catch { /* 轮询会再对齐 */ } }
    refreshList();
  }

  function reportLaunch(ok, bad, check = false) {
    const warnings = [...new Set(ok.flatMap((r) => r.warnings))];
    if (ok.length) {
      const title = check ? `已用「${ok[0].name}」打开体检页` : ok.length === 1 ? `已打开「${ok[0].name}」` : `已打开 ${ok.length} 个环境`;
      if (!warnings.length) notify(title);
      else {
        const lines = warnings.slice(0, 3);
        if (warnings.length > 3) lines.push(`另有 ${warnings.length - 3} 条提醒`);
        notify(`${title}，有 ${warnings.length} 条提醒`, { lines, type: 'warning', ms: Math.min(14000, 6000 + 2500 * lines.length) });
      }
    }
    if (bad.length === 1) notify(`没有打开「${bad[0].name}」`, { sub: bad[0].message, type: 'error', ms: 8000 });
    else if (bad.length > 1) {
      const lines = bad.slice(0, 3).map((b) => (b.message.includes(b.name) ? b.message : `「${b.name}」：${b.message}`));
      if (bad.length > 3) lines.push(`另有 ${bad.length - 3} 个`);
      notify(`${bad.length} 个环境没有打开`, { lines, type: 'error', ms: 10000 });
    }
  }

  async function launchSelected() {
    const names = selectedNames();
    const todo = launchable(names);
    if (todo.length > 1 && state.settings.confirmBatch !== false) {
      const skip = names.length - todo.length;
      const list = todo.slice(0, 6).map((n) => `「${esc(n)}」`).join('、') + (todo.length > 6 ? ` 等 ${todo.length} 个` : '');
      const yes = await confirmDialog({
        title: `打开 ${todo.length} 个环境？`,
        body: `将依次打开${list}。${skip ? `另有 ${skip} 个已在运行或正在打开，会跳过。` : ''}`,
        ok: '打开',
      });
      if (!yes) return;
    }
    launch(names);
  }

  async function copyText(text, what) {
    try { await navigator.clipboard.writeText(text); notify(`已复制${what}`); }
    catch { notify('复制失败', { sub: '没有剪贴板权限', type: 'error' }); }
  }
  function copyArgs(list) {
    if (!list.length) return;
    let text;
    try { text = list.map((p) => FP.launchArgs(p, state.overview).join(' ')).join('\n'); }
    catch (err) { notify('无法生成启动参数', { sub: err?.message || '', type: 'error' }); return; }
    copyText(text, list.length > 1 ? ` ${list.length} 个环境的启动参数` : '启动参数');
  }

  // ---------- 关闭、重启 ----------
  /**
   * 关闭浏览器窗口（closeProfiles：像点窗口的 ×，不强杀）。返回启动器的结果；quiet 时不报「已关闭」（重启自己报）。
   * 超时还在运行的多半是网页弹出了离开确认框，列在通知里。
   */
  async function closeEnvs(names, { quiet = false } = {}) {
    const todo = closable(names);
    if (!todo.length) {
      const known = names.filter((n) => byName(n));
      if (known.length) notify(known.some((n) => state.closing.has(n)) ? '正在关闭，请稍候' : known.length > 1 ? '选中的环境都没有在运行' : `「${known[0]}」没有在运行`, { type: 'info' });
      return null;
    }
    todo.forEach((n) => state.closing.add(n));
    if (menuAnchor && todo.includes(menuAnchor.dataset.name)) closeMenu();
    refreshList();
    const progress = todo.length > 1 ? notify(`正在关闭 ${todo.length} 个环境…`, { type: 'info', ms: 0 }) : null;
    let r = null;
    try {
      r = await api.closeProfiles(todo);
    } catch (err) {
      notify(todo.length > 1 ? `没有关闭 ${todo.length} 个环境` : `没有关闭「${todo[0]}」`, { sub: err?.message || String(err), type: 'error', ms: 6000 });
    } finally {
      todo.forEach((n) => state.closing.delete(n));
      progress?.close();
    }
    if (r) {
      const closed = Array.isArray(r.closed) ? r.closed : [], still = Array.isArray(r.stillRunning) ? r.stillRunning : [];
      for (const n of [...closed, ...(Array.isArray(r.notRunning) ? r.notRunning : [])]) { const p = byName(n); if (p) p.running = false; }
      if (closed.length && !quiet) notify(closed.length > 1 ? `已关闭 ${closed.length} 个环境` : `已关闭「${closed[0]}」`);
      if (still.length) {
        notify(still.length > 1 ? `${still.length} 个环境还没有关闭` : `「${still[0]}」还没有关闭`, {
          lines: [still.length > 1 ? someNames(still, 4) : '', '网页可能弹出了离开确认框：切到它的窗口处理后再关闭。'].filter(Boolean),
          type: 'warning', ms: 9000,
        });
      }
    }
    try { await syncRunning(); } catch { /* 轮询会再对齐 */ }
    refreshList();
    return r;
  }

  async function closeSelected() {
    const todo = closable(selectedNames());
    if (todo.length > 1 && state.settings.confirmBatch !== false) {
      const yes = await confirmDialog({
        title: `关闭 ${todo.length} 个环境？`,
        body: `将关闭${esc(someNames(todo))}的浏览器窗口，像点窗口的 × 一样；网页可以弹出离开确认。`,
        ok: '关闭',
      });
      if (!yes) return;
    }
    closeEnvs(todo);
  }

  /** 重启：先关闭，确实关掉了再打开（打开时应用当前的配置） */
  async function restart(name) {
    const r = await closeEnvs([name], { quiet: true });
    if (!r) return;
    if ((r.closed || []).includes(name) || (r.notRunning || []).includes(name)) launch([name]);
    else if (!(r.stillRunning || []).includes(name)) notify(`「${name}」没有重启`, { type: 'info' });
  }

  // ---------- 改名、克隆、分组、回收站、导出 ----------
  /** 按改名结果更新选择、焦点和多选起点 */
  function renameInState(from, to) {
    if (state.selected.delete(from)) state.selected.add(to);
    if (state.current === from) state.current = to;
    if (state.anchor === from) state.anchor = to;
  }

  async function renameProfile(name) {
    const p = byName(name);
    if (!p) return;
    const busy = busyText(p);
    if (busy) { notify(`「${name}」${busy}`, { sub: '关闭它的浏览器窗口后才能改名', type: 'info' }); return; }
    const others = state.profiles.filter((x) => x.name !== name).map((x) => x.name);
    const res = await inputDialog({
      title: '重命名', label: '新名称', value: name, ok: '重命名', maxLength: 64,
      hint: '环境目录随之改名，浏览器数据（Cookie、登录状态）跟着走，指纹不变。',
      validate: (v) => FP.rules.name(v, others),
      submit: async (v) => (v === name ? null : api.renameProfile(name, v)),
    });
    if (res.action !== 'primary' || !res.value) return;
    const to = res.value.name || name;
    renameInState(name, to);
    await reloadList();
    revealRow(to);
    notify(`已改名为「${to}」`);
  }

  /** 克隆的默认名：「名称 副本」，重名时加序号；不超过 64 个字符 */
  function cloneName(name) {
    const taken = new Set(state.profiles.map((p) => p.name.toLowerCase()));
    for (let i = 1; i < 1000; i++) {
      const tail = i === 1 ? ' 副本' : ` 副本 ${i}`;
      const n = name.slice(0, 64 - tail.length).trimEnd() + tail;
      if (!taken.has(n.toLowerCase()) && !FP.rules.name(n)) return n;
    }
    return '';
  }
  /**
   * 克隆沿用的设置（与编辑页的克隆预填相同）：平台、品牌、时区、语言、Canvas、WebGL 显卡、完整版本号、内存、分组、备注和
   * 「没有检测到代理就不打开」；种子、CPU、文字参数重新生成，自己的代理、本机代理和固定内核不沿用。原环境设了代理（不论地址是否有效），
   * 或 requireProxy 不是 false（包括写坏的值）时，副本跟随系统代理、但没有检测到代理就不打开，不会悄悄变成可能直连。
   * 启动器不认的品牌按不指定（效果相同），无效的值不带；没保存（或写坏了）WebGL 显卡、完整版本号的旧环境，副本用新建默认值
   * （真实显卡、与内核一致），提示里照实说明（cloneHint）。
   */
  function cloneFields(p) {
    const R = FP.rules;
    const out = {};
    if (!R.platform(p.platform)) out.platform = typeof p.platform === 'string' ? p.platform.toLowerCase() : '';
    // 缺失 = 不指定（不传 --fingerprint-brand）；createProfile 缺失时会写 Chrome，所以明确传 ''
    out.brand = R.BRANDS.includes(p.brand) ? p.brand : '';
    for (const k of ['timezone', 'lang']) if (typeof p[k] === 'string') out[k] = p[k];
    if (isNoise(p)) out.canvas = 'noise';
    if (p.gpu === 'real' || p.gpu === 'seed') out.gpu = p.gpu;
    if (out.gpu === 'real' && (out.platform === 'macos' || out.platform === 'linux')) delete out.gpu;
    if (p.fullVersion === 'engine' || p.fullVersion === 'seed') out.fullVersion = p.fullVersion;
    const mem = Number(p.deviceMemory);
    if (p.deviceMemory != null && Number.isFinite(mem) && mem >= 0.25 && mem <= 32) out.deviceMemory = mem;
    if (typeof p.group === 'string' && p.group.trim() && !R.group(p.group)) out.group = p.group.trim();
    if (typeof p.note === 'string' && p.note && !R.note(p.note)) out.note = p.note;
    if ((p.remoteProxy != null && p.remoteProxy !== '') || (p.localProxy != null && p.localProxy !== '') || (p.requireProxy != null && p.requireProxy !== false)) out.requireProxy = true;
    return out;
  }
  /** 克隆对话框的说明：照实列出沿用的设置；用了新建默认值、改成“没有检测到代理就不打开”的单独说明 */
  function cloneHint(p, fields) {
    const cross = fields.platform === 'macos' || fields.platform === 'linux';
    const kept = ['平台', '品牌', '时区', '语言', 'Canvas'], missing = [], defaults = [];
    // macOS / Linux 新建时不写 gpu（按种子），与原环境相同
    if ('gpu' in fields || cross) kept.push('WebGL 显卡'); else { missing.push('WebGL 显卡'); defaults.push('真实显卡'); }
    if ('fullVersion' in fields) kept.push('完整版本号'); else { missing.push('完整版本号'); defaults.push('与内核一致'); }
    kept.push('内存', '分组', '备注');
    let text = `沿用${kept.join('、')}和「没有检测到代理就不打开」；种子、CPU 线程和文字渲染参数重新生成，代理和固定内核不沿用。`;
    if (missing.length) {
      text += `原环境没有保存（或写坏了）${missing.join('和')}，副本用新建的推荐默认值（${defaults.join('、')}），不沿用原环境按种子的设置。`;
    }
    const raw = p.localProxy != null && p.localProxy !== '';
    if (p.remoteProxy != null && p.remoteProxy !== '') {
      text += '原环境用自己的代理：两个环境共用一个代理账号就是同一个出口，所以副本先设成没有检测到代理就不打开，要用代理请给它另设一个。';
    } else if (raw) {
      text += FP.rules.parseLocalProxy(p.localProxy) ? '原环境用本机代理端口，副本改为跟随系统代理、没有检测到代理就不打开。'
        : '原环境的本机代理地址无效，副本改为跟随系统代理、没有检测到代理就不打开。';
    } else if (fields.requireProxy && p.requireProxy !== true) {
      text += '原环境的 requireProxy 值无效，副本按“没有检测到代理就不打开”。';
    }
    return text;
  }

  async function cloneProfile(name) {
    const p = byName(name);
    if (!p || p.configError) return;
    const fields = cloneFields(p);
    const res = await inputDialog({
      title: `克隆「${name}」`, label: '新环境名称', value: cloneName(name), ok: '克隆', secondary: '在编辑页调整…', maxLength: 64,
      hint: cloneHint(p, fields),
      validate: (v) => FP.rules.name(v, state.profiles.map((x) => x.name)),
      submit: async (v, action) => {
        if (action === 'secondary') return { edit: true, name: v };
        const seed = String(await api.randomSeed());
        return api.createProfile({ ...fields, name: v, seed });
      },
    });
    if (res.action === 'secondary') {
      // 编辑页预填（名称、种子由用户确认；种子没带，编辑页会要一个新的）
      openEditor({ mode: 'create', preset: { ...fields, name: res.value?.name || cloneName(name) } });
      return;
    }
    if (res.action !== 'primary' || !res.value?.name) return;
    await reloadList();
    showCreated([res.value.name]);
    notify(`已克隆为「${res.value.name}」`, { sub: '种子和身份参数是新生成的' });
  }

  async function setGroup(names) {
    const list = names.filter((n) => byName(n));
    if (!list.length) return;
    const current = [...new Set(list.map((n) => groupOf(byName(n))))];
    const res = await inputDialog({
      title: list.length > 1 ? `设置 ${list.length} 个环境的分组` : `设置「${list[0]}」的分组`,
      label: '分组', value: current.length === 1 ? current[0] : '', ok: '保存', placeholder: '不分组', maxLength: 64,
      list: derived().groups.map(([g]) => g),
      hint: '可以选已有的分组，也可以输入新的；留空表示移出分组。运行中的环境也能改。',
      validate: (v) => FP.rules.group(v),
      submit: (v) => api.updateProfiles(list, { group: v.trim() ? v.trim() : null }),
    });
    if (res.action !== 'primary' || !res.value) return;
    const updated = (res.value.updated || []).map((p) => p.name);
    const failed = res.value.failed || [];
    const group = groupOf((res.value.updated || [])[0] || {});
    await reloadList();
    if (updated.length) notify(group ? `已把 ${updated.length > 1 ? `${updated.length} 个环境` : `「${updated[0]}」`}放进分组「${group}」` : `已把 ${updated.length > 1 ? `${updated.length} 个环境` : `「${updated[0]}」`}移出分组`);
    if (failed.length) failedNotice(`${failed.length} 个没有改`, failed);
  }

  /** 移到 Windows 回收站（可还原）：运行中的跳过；危险确认框列出名称，默认焦点在「取消」 */
  async function recycle(names) {
    const known = names.filter((n) => byName(n));
    if (!known.length) return;
    const todo = recyclable(known);
    const skipped = known.length - todo.length;
    if (!todo.length) {
      notify(known.length > 1 ? '选中的环境都在运行' : `「${known[0]}」${busyText(byName(known[0]))}`, { sub: '关闭浏览器窗口后才能移到回收站', type: 'info' });
      return;
    }
    const yes = await confirmDialog({
      title: todo.length > 1 ? `把 ${todo.length} 个环境移到回收站？` : `把「${todo[0]}」移到回收站？`,
      body: `${todo.length > 1 ? nameList(todo) : ''}<p>配置和浏览器数据（Cookie、登录状态、历史记录）一起移到 Windows 回收站，可以从回收站还原；还原后点列表的「刷新」。${
        skipped ? `另有 ${skipped} 个正在运行，会跳过。` : ''}</p>`,
      ok: '移到回收站', danger: true,
    });
    if (!yes) return;
    let r;
    try {
      r = await api.recycleProfiles(todo);
    } catch (err) {
      notify('没有移到回收站', { sub: err?.message || String(err), type: 'error', ms: 6000 });
      return;
    }
    const recycled = Array.isArray(r?.recycled) ? r.recycled : [];
    const failed = Array.isArray(r?.failed) ? r.failed : [];
    await reloadList();
    if (recycled.length) notify(recycled.length > 1 ? `已把 ${recycled.length} 个环境移到回收站` : `已把「${recycled[0]}」移到回收站`, { sub: '可以从 Windows 回收站还原' });
    if (failed.length) failedNotice(`${failed.length} 个没有移到回收站`, failed);
  }

  /** 导出配置：启动器给出文件名和内容，界面用浏览器下载保存（不含浏览器数据，但含种子） */
  async function exportNames(names) {
    const list = names.filter((n) => byName(n));
    if (!list.length) return;
    let r;
    try {
      r = await api.exportProfiles(list);
    } catch (err) {
      notify('没有导出', { sub: err?.message || String(err), type: 'error', ms: 6000 });
      return;
    }
    const fileName = /^[\w.-]{1,80}\.json$/.test(String(r?.fileName || '')) ? r.fileName : 'fp-profiles.json';
    const url = URL.createObjectURL(new Blob([String(r?.content ?? '')], { type: 'application/json' }));
    const a = document.createElement('a');
    a.href = url;
    a.download = fileName;
    a.hidden = true;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 30000);
    const login = list.some((n) => FP.remoteOf(byName(n))?.user);
    notify(list.length > 1 ? `已导出 ${list.length} 个环境的配置` : `已导出「${list[0]}」的配置`, {
      sub: `${fileName}：文件里有种子，请当作敏感文件保管${login ? '；代理的账号密码没有导出' : ''}`, ms: 6000 });
  }

  async function reseed(name) {
    const p = byName(name);
    if (!p) return;
    if (busyText(p)) {
      notify(`「${name}」${busyText(p)}`, { sub: '关闭它的浏览器窗口后才能换种子', type: 'info' });
      return;
    }
    try {
      const seed = String(await api.randomSeed());
      const identity = await api.suggestIdentity(seed, name);
      const e = effectiveOf(p);
      // macOS 的 CPU 由内核按机型给，噪声模式不用文字参数：只提真正随种子变化的部分
      const parts = [e.platform !== 'macos' && 'CPU 线程', !isNoise(p) && '文字渲染参数'].filter(Boolean);
      openEditor({
        mode: 'edit', name, preset: { seed, ...identity },
        reason: `已换新种子${parts.length ? `，${parts.join('和')}已随之重新生成` : ''}。点「保存」后才会写入。`,
      });
    } catch (err) {
      notify('没有换种子', { sub: err?.message || '', type: 'error' });
    }
  }

  async function openFolder(call, done) {
    try {
      const r = await call();
      notify(done, { sub: r?.path || '', type: 'info' });
    } catch (err) {
      notify('没有打开目录', { sub: err?.message || '', type: 'error' });
    }
  }

  let reloading = false;
  async function reload() {
    if (reloading) return;
    reloading = true;
    const retry = !!state.loadError;
    if (retry) { state.loading = true; refreshList(); }
    try {
      setProfiles(await api.listProfiles());
      state.loadError = '';
      notify('列表已刷新', { type: 'info', ms: 1600 });
    } catch (err) {
      if (retry) state.loadError = err?.message || String(err);
      notify('刷新失败', { sub: err?.message || '', type: 'error' });
    } finally {
      reloading = false;
      state.loading = false;
      refreshList();
      syncPolling();
    }
  }

  async function afterSave(profile, { launchAfter = false, created = false } = {}) {
    const name = profile?.name;
    try {
      setProfiles(await api.listProfiles());
    } catch (err) {
      if (name) setProfiles([...state.profiles.filter((p) => p.name !== name), profile]);
      notify('已保存，但刷新列表失败', { sub: err?.message || '', type: 'warning' });
    }
    if (created) {
      state.filter = 'all';
      state.group = ALL_GROUPS;
      state.query = '';
      state.sort = { key: 'seq', dir: 'asc' };
      state.flash = { names: new Set([name]), until: Date.now() + 2000 };
      syncSearch();
    }
    // 保存后选中这个环境，详细信息窗格显示它
    if (name && byName(name)) { state.selected = new Set([name]); state.anchor = name; state.current = name; }
    navigate('profiles', { force: true, after: () => revealRow(name) });
    notify(created ? `已创建「${name}」` : `已保存「${name}」`, { sub: created || launchAfter ? '' : '下次打开时生效' });
    if (launchAfter) launch([name]);
  }

  // ---------- 运行状态轮询（只在环境页可见时） ----------
  let pollTimer = 0;
  let polling = false;
  function syncPolling() {
    const want = state.page === 'profiles' && !document.hidden && !state.loading && !state.loadError;
    if (want && !pollTimer) pollTimer = setInterval(pollRunning, POLL_MS);
    else if (!want && pollTimer) { clearInterval(pollTimer); pollTimer = 0; }
  }
  /** 按启动器的进程列表对齐 running，返回变化了的环境名 */
  async function syncRunning() {
    const names = await api.listRunning();
    const on = new Set(Array.isArray(names) ? names : []);
    const changed = [];
    for (const p of state.profiles) {
      const v = on.has(p.name);
      if (!!p.running !== v) { p.running = v; changed.push(p.name); }
    }
    return changed;
  }
  async function pollRunning() {
    if (polling || state.page !== 'profiles' || document.hidden || state.loading || state.loadError) return;
    polling = true;
    try {
      const changed = await syncRunning();
      if (changed.length) {
        // 菜单里「编辑」「换种子」的可用状态取决于运行状态，变了就关掉菜单
        if (menuAnchor && (changed.includes(menuAnchor.dataset.name) || changed.includes(menuAnchor.dataset.row))) closeMenu();
        refreshList();
      }
    } catch { /* 读不到运行状态时保留当前显示，下次再试 */ } finally {
      polling = false;
    }
  }

  // ---------- 事件 ----------
  const toggleMenu = (el, build) => { if (menuAnchor === el) closeMenu(); else build(); };
  const handlers = (FP.actions = {
    nav: (el) => navigate(el.dataset.page),
    'toggle-nav': () => {
      state.navMini = !state.navMini;
      renderNav();
      $$('[data-ui-setting="navMini"]').forEach((cb) => { cb.checked = state.navMini; });
      saveSettings({ navMini: state.navMini });
    },
    // 无边框窗口的按钮要由桌面外壳实现（FP.api 没有窗口接口）；浏览器预览里只说明，不假装做了什么
    win: () => notify('窗口按钮：界面原型，尚未接入桌面外壳', { sub: '浏览器预览里请用浏览器自己的窗口按钮', type: 'info' }),
    'set-theme': (el) => setTheme(el.dataset.value),
    'new-profile': () => { closeMenu(); openEditor({ mode: 'create' }); },
    'new-menu': (el) => toggleMenu(el, () => {
      openMenu(el, menuItem('new-profile', 'plus', '新建', { key: 'Alt+N' })
        + menuItem('batch-new', 'profiles', '批量新建…')
        + menuItem('import-profiles', 'import', '导入配置…'), { label: '新建', align: 'left', alignTo: el.closest('.split') });
    }),
    'batch-new': () => batchDialog(),
    'import-profiles': () => importDialog(),
    edit: (el) => {
      closeMenu();
      const p = byName(el.dataset.name);
      if (!p) { notify('找不到这个环境', { sub: '列表可能已过期，请刷新', type: 'error' }); return; }
      const block = editBlock(p);
      if (block) { notify(`「${p.name}」${block}`, { sub: '稍等片刻再修改', type: 'info' }); return; }
      openEditor({ mode: 'edit', name: p.name });
    },
    'edit-selected': () => { const [name] = selectedNames(); if (name) handlers.edit({ dataset: { name } }); },
    filter: (el) => { state.filter = el.dataset.filter; refreshList({ top: true }); },
    'group-menu': (el) => toggleMenu(el, () => {
      const { groups, ungrouped } = derived();
      const item = (value, label, count, disabled = false) => checkItem('menuitemradio', `data-action="set-group-filter" data-value="${esc(value)}"`,
        `${label}`, state.group === value, disabled).replace('</button>', `<span class="menu__key">${count}</span></button>`);
      openMenu(el, item(ALL_GROUPS, '全部分组', state.profiles.length)
        + item('', '未分组', ungrouped, !ungrouped)
        + (groups.length ? SEP + groups.map(([g, n]) => item(g, g, n)).join('') : `<div class="menu__title" aria-hidden="true">还没有分组：在编辑页或「设置分组…」里添加</div>`),
      { label: '按分组筛选', align: 'left' });
    }),
    'set-group-filter': (el) => {
      closeMenu();
      state.group = el.dataset.value ?? ALL_GROUPS;
      refreshList({ top: true });
    },
    sort: (el) => {
      const key = el.dataset.key;
      const def = key === 'recent' || key === 'created' ? 'desc' : 'asc';
      state.sort = state.sort.key === key ? { key, dir: state.sort.dir === 'asc' ? 'desc' : 'asc' } : { key, dir: def };
      refreshList({ top: true });
    },
    'set-sort': (el) => {
      closeMenu();
      const key = el.dataset.key;
      if (key !== state.sort.key) state.sort = { key, dir: key === 'recent' || key === 'created' ? 'desc' : 'asc' };
      refreshList({ top: true });
    },
    'set-sort-dir': (el) => { closeMenu(); state.sort = { ...state.sort, dir: el.dataset.dir === 'desc' ? 'desc' : 'asc' }; refreshList({ top: true }); },
    'clear-search': () => {
      closeMenu();
      state.query = '';
      const s = $('#search');
      if (s) { s.value = ''; s.focus(); }
      syncSearch();
      refreshList({ top: true });
    },
    launch: (el) => { closeMenu(); launch([el.dataset.name]); },
    'launch-selected': () => { closeMenu(); launchSelected(); },
    'check-profile': (el) => { closeMenu(); launch([el.dataset.name], { check: true }); },
    'close-profile': (el) => { closeMenu(); closeEnvs([el.dataset.name]); },
    'close-selected': () => { closeMenu(); closeSelected(); },
    'restart-profile': (el) => { closeMenu(); restart(el.dataset.name); },
    rename: (el) => { closeMenu(); renameProfile(el.dataset.name); },
    clone: (el) => { closeMenu(); cloneProfile(el.dataset.name); },
    recycle: (el) => { closeMenu(); recycle([el.dataset.name]); },
    'recycle-selected': () => { closeMenu(); recycle(selectedNames()); },
    'set-group-selected': () => { closeMenu(); setGroup(selectedNames()); },
    'set-proxy': (el) => { closeMenu(); FP.proxy.assignDialog([el.dataset.name]); },
    'set-proxy-selected': () => { closeMenu(); FP.proxy.assignDialog(selectedNames()); },
    'check-proxy': (el) => { closeMenu(); FP.proxy.checkDialog([el.dataset.name]); },
    'check-proxy-selected': () => { closeMenu(); FP.proxy.checkDialog(selectedNames()); },
    'export-selected': () => { closeMenu(); exportNames(selectedNames()); },
    'copy-selected-args': () => { closeMenu(); copyArgs(selectedNames().map(byName)); },
    'copy-args': (el) => { closeMenu(); const p = byName(el.dataset.name); if (p) copyArgs([p]); },
    'open-folder': (el) => { closeMenu(); openFolder(() => api.openProfileFolder(el.dataset.name), `已打开「${el.dataset.name}」的目录`); },
    'open-selected-folder': () => { const [name] = selectedNames(); if (name) handlers['open-folder']({ dataset: { name } }); },
    'open-profiles-folder': () => { closeMenu(); openFolder(() => api.openProfilesFolder(), '已打开环境目录'); },
    'open-install-folder': () => { closeMenu(); openFolder(() => api.openInstallFolder(), '已打开安装目录'); },
    reseed: (el) => { closeMenu(); reseed(el.dataset.name); },
    'reseed-selected': () => { const [name] = selectedNames(); if (name) handlers.reseed({ dataset: { name } }); },
    refresh: () => { closeMenu(); reload(); },
    'select-all': () => { closeMenu(); view.list.forEach((p) => state.selected.add(p.name)); onSelectionChange(); },
    'clear-selection': () => { closeMenu(); state.selected.clear(); onSelectionChange(); },
    'toggle-pane': (el) => {
      state.showPane = !state.showPane;
      $('#page-list')?.classList.toggle('no-pane', !state.showPane);
      if (el?.classList?.contains('menu__item')) setChecked(el, state.showPane);
      $$('[data-ui-setting="showPane"]').forEach((cb) => { cb.checked = state.showPane; });
      saveSettings({ showPane: state.showPane });
    },
    'sort-menu': (el) => toggleMenu(el, () => {
      const { hasLast } = derived();
      openMenu(el, SORTS.map(([key, label]) => checkItem('menuitemradio', `data-action="set-sort" data-key="${key}"`, label, state.sort.key === key,
        key === 'recent' && !hasLast)).join('')
        + SEP + checkItem('menuitemradio', 'data-action="set-sort-dir" data-dir="asc"', '升序', state.sort.dir === 'asc')
        + checkItem('menuitemradio', 'data-action="set-sort-dir" data-dir="desc"', '降序', state.sort.dir === 'desc'), { label: '排序方式' });
    }),
    'view-menu': (el) => toggleMenu(el, () => {
      openMenu(el, '<div class="menu__title" aria-hidden="true">显示的列</div>'
        + COLUMNS.map((c) => checkItem('menuitemcheckbox', `data-action="toggle-column" data-col="${c.id}"`, c.label, state.columns.includes(c.id))).join('')
        + menuItem('reset-columns', '', '恢复默认列')
        + SEP + checkItem('menuitemcheckbox', 'data-action="toggle-pane"', '详细信息窗格', state.showPane), { label: '查看' });
    }),
    'more-actions': (el) => toggleMenu(el, () => {
      const sel = selectedNames();
      const r = recyclable(sel).length;
      openMenu(el, menuItem('select-all', 'selectAll', '全选', { disabled: !view.list.length, key: 'Ctrl+A' })
        + menuItem('clear-selection', 'clearSelection', '取消选择', { disabled: !sel.length })
        + SEP + menuItem('set-group-selected', 'tag', '设置分组…', { disabled: !sel.length, title: sel.length ? '' : '先选中环境' })
        + menuItem('set-proxy-selected', 'vpn', '设置代理…', { disabled: !sel.length, title: sel.length ? '' : '先选中环境' })
        + menuItem('check-proxy-selected', 'world', '检测代理', { disabled: !sel.some((n) => FP.proxy.hasProxy(byName(n))), title: sel.length ? '' : '先选中环境' })
        + menuItem('export-selected', 'export', '导出选中的配置', { disabled: !sel.length, title: sel.length ? '' : '先选中环境' })
        + menuItem('recycle-selected', 'recycle', '移到回收站…', { disabled: !r, key: 'Delete', title: sel.length && !r ? '选中的环境都在运行' : '' })
        + SEP + menuItem('open-profiles-folder', 'folder', '打开环境目录')
        + menuItem('open-install-folder', '', '打开安装目录'), { label: '更多操作' });
    }),
    'toggle-column': (el) => {
      const id = el.dataset.col;
      const on = !state.columns.includes(id);
      state.columns = COLUMNS.map((c) => c.id).filter((c) => (c === id ? on : state.columns.includes(c)));
      setChecked(el, on);
      saveSettings({ columns: state.columns });
      refreshList();
    },
    'reset-columns': () => {
      closeMenu();
      state.columns = DEFAULT_COLUMNS.slice();
      saveSettings({ columns: state.columns });
      refreshList();
    },
    'row-menu': (el) => toggleMenu(el, () => openRowMenu(el.dataset.name, el)),
    'pane-more': (el) => toggleMenu(el, () => {
      const p = byName(el.dataset.name);
      if (!p) return;
      openMenu(el, profileMenu(p, { withOpen: false }), { label: `「${p.name}」的更多操作` });
    }),
    'pane-multi-more': (el) => toggleMenu(el, () => {
      const sel = selectedNames();
      if (sel.length > 1) openMenu(el, selectionMenu(sel, { withMain: false }), { label: `已选 ${sel.length} 个环境的更多操作` });
    }),
  });

  // 菜单里的勾选项（列、窗格）点了不关菜单
  const KEEP_OPEN = new Set(['toggle-column', 'toggle-pane']);
  document.addEventListener('click', (e) => {
    const target = e.target.closest('[data-action]');
    const inMenu = !!e.target.closest('.menu');
    if (menuAnchor && !inMenu && target !== menuAnchor) closeMenu();
    if (!target) {
      // 单击行：选中（Ctrl / Shift 多选）；点在复选框、按钮上的交给它们自己
      const tr = e.target.closest('#table-wrap tr[data-row]');
      if (tr && !e.target.closest('input, button, a')) rowClick(tr.dataset.row, e);
      return;
    }
    if (target.disabled) return;
    const anchor = inMenu ? menuAnchor : null;
    handlers[target.dataset.action]?.(target, e);
    if (inMenu && !KEEP_OPEN.has(target.dataset.action) && menuAnchor) closeMenu();
    // 菜单项执行完、菜单已关且焦点落空时，把焦点还给打开菜单的控件（重画过就找新的同一个）
    if (anchor && !menuAnchor && focusLost()) {
      const key = anchor.isConnected ? null : focusKey(anchor);
      (key ? $(key) : anchor)?.focus({ preventScroll: true });
    }
  });

  document.addEventListener('dblclick', (e) => {
    const tr = e.target.closest('#table-wrap tr[data-row]');
    if (!tr || e.target.closest('input, button, a')) return;
    const p = byName(tr.dataset.row);
    if (!p) return;
    if (p.running || state.launching.has(p.name)) notify(`「${p.name}」${p.running ? '已在运行' : '正在打开'}`, { type: 'info' });
    else launch([p.name]);
  });

  document.addEventListener('contextmenu', (e) => {
    const tr = e.target.closest('#table-wrap tr[data-row]');
    if (!tr) return;
    e.preventDefault();
    // 键盘（菜单键、Shift+F10）触发时坐标不在这一行上：贴着行弹出
    const r = tr.getBoundingClientRect();
    const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
    openRowMenu(tr.dataset.row, tr, inside ? { x: e.clientX, y: e.clientY } : { x: r.left + 48, y: r.bottom });
  });

  document.addEventListener('change', (e) => {
    const t = e.target;
    if (t.matches('[data-select]')) {
      const n = t.dataset.select;
      if (t.checked) state.selected.add(n); else state.selected.delete(n);
      state.anchor = n;
      setCurrent(n, false);
      onSelectionChange();
    } else if (t.matches('[data-select-all]')) {
      const all = view.list.length > 0 && view.list.every((p) => state.selected.has(p.name));
      view.list.forEach((p) => (all ? state.selected.delete(p.name) : state.selected.add(p.name)));
      onSelectionChange();
    }
  });

  // 详细信息窗格里「启动参数」的展开状态跨选择保留（toggle 事件不冒泡，在捕获阶段听）
  document.addEventListener('toggle', (e) => { if (e.target.id === 'pane-args') state.argsOpen = e.target.open; }, true);

  const onSearch = FP.debounce(() => { closeMenu(); refreshList({ top: true }); }, 150);
  document.addEventListener('input', (e) => {
    if (e.target.id !== 'search') return;
    state.query = e.target.value;
    syncSearch();
    // 搜索框在标题栏，任何页面都能输入：结果在环境页
    if (state.page !== 'profiles') navigate('profiles');
    onSearch();
  });

  document.addEventListener('keydown', (e) => {
    if (e.isComposing) return;
    const k = (e.key || '').toLowerCase();
    if ((e.ctrlKey || e.metaKey) && !e.altKey && k === 'k') {
      e.preventDefault();
      closeMenu();
      const s = $('#search');
      s?.focus();
      s?.select();
    } else if (e.altKey && !e.ctrlKey && !e.metaKey && (k === 'n' || e.code === 'KeyN')) {
      // Ctrl+N 被浏览器留给「新窗口」，页面收不到；用 Alt+N
      e.preventDefault();
      if (state.page !== 'edit') openEditor({ mode: 'create' });
    } else if (e.key === 'Escape') {
      if (menuAnchor) { e.preventDefault(); closeMenu()?.focus(); return; }
      if (e.target.id === 'search' && state.query) handlers['clear-search']();
    } else if (e.key === 'ArrowDown' && e.target.id === 'search' && state.page === 'profiles') {
      // 从搜索框按 ↓ 进入列表
      const name = rovingName(view.list);
      if (!name) return;
      e.preventDefault();
      if (!selectedNames().length) { selectOnly(name); onSelectionChange(); }
      setCurrent(name, true);
    } else {
      const tr = e.target.closest?.('#table-wrap tr[data-row]');
      if (tr && e.target === tr) onRowKey(e, tr);
    }
  });

  window.addEventListener('resize', () => closeMenu());
  // 只有菜单所在的滚动区域滚动时才关菜单（表格重画恢复滚动位置那一次除外）
  document.addEventListener('scroll', (e) => {
    if (!menuAnchor || !(e.target instanceof Node)) return;
    if (restoredScroll && e.target === restoredScroll.el && e.target.scrollTop === restoredScroll.top) { restoredScroll = null; return; }
    if (e.target.contains(menuAnchor)) closeMenu();
  }, true);
  document.addEventListener('visibilitychange', () => { syncPolling(); if (!document.hidden) pollRunning(); });
  window.addEventListener('focus', () => pollRunning());
  setInterval(() => { $$('[data-clock]').forEach((el) => { el.textContent = FP.localTime(el.dataset.clock); }); }, 20000);

  renderChrome();
  FP.app = {
    state, notify, confirmDialog, openDialog, inputDialog, renderPage, refreshList, renderHeader, renderNav, renderStatus, navigate, openEditor,
    applyTheme, setTheme, byName, setProfiles, reloadList, launch, afterSave, closeEnvs, recycle, batchDialog, importDialog, failedNotice,
    nameList, COLUMNS, DEFAULT_COLUMNS, busyText, ui: { field, combo, radio },
  };
})();
