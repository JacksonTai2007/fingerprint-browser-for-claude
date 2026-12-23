/*
 * 新建 / 编辑环境整页表单，按 Windows 设置页的样式：基本信息是设置卡片，指纹分组是可展开的卡片
 * （收起时在右侧显示当前值），最下面是启动参数预览，底部是操作栏。
 * 规则与 fp.ps1 / fp-ui.ps1 一致：
 * - 编辑只提交改动过的键（值为 null 表示删除），其余键（包括旧的 proxy 等未知键）由启动器原样保留；打开表单本身不算改动；
 * - 自己的代理的密码只写不读：接口只说有没有存（hasRemoteProxyPassword），密码框留空就是不改；
 * - 配置里手改出的无效值（gpu、fullVersion、engine、localProxy、remoteProxy、remoteProxyUser、requireProxy）不悄悄换成别的值：对应字段报错并显示原值，
 *   用户明确选择之前不能保存，也不写进补丁；requireProxy 不是 false 的非布尔值按“没检测到代理就不打开”预选（偏安全），
 *   写坏的本机代理不从原值里取端口（不会悄悄换成 127.0.0.1 上的另一个出口）；
 * - 配置里没有的 CPU 线程、文字渲染参数由启动器每次按种子派生，界面只显示、不写回；
 * - 换种子时，已保存的这两项按新种子重新生成，没保存的仍由启动器按新种子派生（Reset-IdentityFields）；
 * - 名称改了时先 renameProfile（移动环境目录，浏览器数据跟着走），再 updateProfile 保存其他修改；
 * - 正在运行的环境只能改分组和备注（启动器不读这两项），其他设置只读；正在打开的环境全部只读；
 * - 时区、语言按 getChoices() 的内核名单检查；名单还没读到或读不到时只查格式，由启动器最终把关。
 * 打开：FP.editor.start({ mode: 'create', preset? }) 或 start({ mode: 'edit', name, preset?: { seed, ... }, reason? })。
 * 新建的 preset 可以带 name、seed、platform、brand、timezone、lang、canvas、gpu、fullVersion、deviceMemory、group、note、
 * engine、localProxy、requireProxy（例如克隆时预填源环境的设置）；没带的用新建默认值。
 */
(function () {
  'use strict';
  const FP = window.FP;
  const { api, icon, esc, num } = FP;
  const $ = (s, r = document) => r.querySelector(s);

  const CPU = [4, 6, 8, 12, 16, 20, 24, 32];
  const MEMORY = [2, 4, 8, 16, 32];
  const PLATFORMS = [
    { value: 'windows', label: 'Windows' },
    { value: 'macos', label: 'macOS' },
    { value: 'linux', label: 'Linux' },
    { value: '', label: '本机' },
  ];
  const CUSTOM_LANG = '__custom__';
  const NET_MODES = ['system', 'require', 'remote', 'local'];
  /** 自己的代理还没填时的表单值。remotePassword 是这次输入的密码；remoteClear = 去掉已保存的密码 */
  const NO_REMOTE = { remoteScheme: 'http', remoteHost: '', remotePort: '', remoteUser: '', remotePassword: '', remoteClear: false };
  /** 接口返回的字段错误 → 表单里显示它的位置 */
  const SLOT = { textContrast: 'text', textGamma: 'text', textMode: 'text', cpuMode: 'hardwareConcurrency', memMode: 'deviceMemory',
    newName: 'name', requireProxy: 'localProxy', proxyPort: 'localProxy' };
  /** 错误位置 → 所在的可折叠卡片（出错时自动展开） */
  const CARD_OF = {
    platform: 'fp-system', brand: 'fp-system', fullVersion: 'fp-system', engine: 'fp-system',
    timezone: 'fp-region', lang: 'fp-region', localProxy: 'fp-net', remoteProxy: 'fp-net', remoteProxyUser: 'fp-net', remoteProxyPassword: 'fp-net',
    gpu: 'fp-display', canvas: 'fp-display', text: 'fp-display', hardwareConcurrency: 'fp-hardware', deviceMemory: 'fp-hardware',
  };
  /** 基本信息里的字段（不在可折叠卡片里） */
  const BASE_SLOTS = new Set(['name', 'seed', 'group', 'note']);
  /** 运行中也能改的字段 */
  const META = ['group', 'note'];
  /** 值还没生成时先放占位数字，让 FP.launchArgs 排出对应参数，显示时再换成说明 */
  const STAND_IN = { hardwareConcurrency: 8, textContrast: 0.66, textGamma: 1.6 };
  const collator = new Intl.Collator('zh-CN', { numeric: true });

  // ---------- 状态 ----------
  let ctx = null;            // { mode: 'create' | 'edit', name?, preset?, reason?, missing? }
  let session = 0;           // 每次打开递增；上一次打开时发出的请求返回后直接丢弃
  let orig = null;           // 编辑：打开时读到的配置（原始字段）
  let base = null;           // 编辑：打开时的表单值，用来找出改动、换回原种子时恢复
  let stored = { cpu: false, text: false };   // 编辑：配置里原本有没有这两项
  let derived = { hardwareConcurrency: null, textContrast: null, textGamma: null }; // 启动器按原种子派生的值
  let draft = null;
  let touched = { cpu: false, text: false, name: false }; // 用户亲手改过的分组，换种子时不再覆盖
  let userSlots = new Set(); // 用户亲手动过的字段位置（mark 记下）：无效原值和网络设置只有动过才写进补丁
  let invalid = {};          // 编辑：配置里无效的原值 { gpu?, fullVersion?, engine?, localProxy?, remoteProxy?, remoteProxyUser?, requireProxy? }（原样）
  let changed = false;       // 新建：用户改过表单
  let errors = {};
  let serverErrors = {};     // 接口返回的字段错误；用户改动该项之前一直显示
  let saving = false;        // false | 'save' | 'launch'
  let committed = false;     // 已保存，离开时不再询问
  let seedLoading = false;   // 新建：正在向启动器要随机种子
  let choicesError = '';     // 读不到时区 / 语言名单时的原因
  let proxyCheck = null;     // 「检测端口」：{ url, busy, result, error }
  let exitCheck = null;      // 「检测代理」：{ key, turn, busy, result, error, stop }，key 见 exitKey，turn 是当时的 secretTurn
  let secretTurn = 0;        // 代理密码改过几次：检测结果只对应当时的密码
  let drawing = false;       // 正在重画：被换掉的输入框这时触发的 change、focusout 不是用户的操作
  let footShown = '';        // 底栏现在的内容：没变就不重画，免得吞掉正在进行的点击
  let open = new Set();
  let autoFocus = false;
  let lastScroll = 0;
  let lastFocus = null;
  let seen = {};
  const suggestions = new Map();  // 种子 → suggestIdentity 的结果
  const inflight = new Map();
  let suggestTimer = 0;

  const st = () => FP.state;
  const overview = () => st().overview || null;
  const machine = () => overview()?.machine || null;
  const choices = () => st().choices || null;
  const engineList = () => st().engines || null;
  const finite = (v) => (typeof v === 'number' ? (Number.isFinite(v) ? v : null)
    : typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v)) ? Number(v) : null);
  const validCpu = (v) => Number.isInteger(v) && v >= 1 && v <= 1024;
  const validMemory = (v) => typeof v === 'number' && v >= 0.25 && v <= 32;
  const smooth = () => (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth');
  const scrollToTop = (el, top) => el.scrollTo({ top, behavior: 'instant' });
  const profile = () => (ctx && ctx.mode === 'edit' ? FP.app.byName(ctx.name) || null : null);
  /** 'running' | 'opening' | ''：运行中（fp.ps1 拒绝修改）或正在打开（避免和启动器同时读写配置）的环境只读，与列表行菜单一致 */
  const busy = () => (profile()?.running ? 'running' : ctx && ctx.mode === 'edit' && st().launching?.has(ctx.name) ? 'opening' : '');
  const readOnly = () => !!busy();
  /** 分组、备注运行中也能改，只有正在打开时只读 */
  const metaReadOnly = () => busy() === 'opening';
  const seedChanged = () => !!(ctx && ctx.mode === 'edit' && base && draft && draft.seed !== base.seed);
  const seedError = (v) => (v === '' ? '请输入种子' : FP.rules.seed(v));
  const snapshot = () => ({ overview: st().overview, profiles: st().profiles, running: busy() });
  const asText = (v) => (typeof v === 'string' ? v : v == null ? '' : JSON.stringify(v));
  const isNoise = (v) => typeof v === 'string' && v.toLowerCase() === 'noise';
  const cross = () => draft.platform === 'macos' || draft.platform === 'linux';
  /** 实际生效的 WebGL 显卡：macOS / Linux 只能按种子 */
  const gpuValue = () => (cross() ? 'seed' : draft.gpu);
  const proxyUrl = () => `${draft.proxyScheme}://127.0.0.1:${draft.proxyPort}`;
  /** 主机按启动器的写法归一：小写，IPv6 加上方括号 */
  const remoteHost = () => {
    const h = draft.remoteHost.trim().toLowerCase();
    return h.includes(':') && !h.startsWith('[') ? `[${h}]` : h;
  };
  const remoteUrl = () => `${draft.remoteScheme}://${remoteHost()}:${draft.remotePort}`;
  const hostError = () => (!draft.remoteHost.trim() ? '请填写主机' : FP.rules.proxyHostOk(remoteHost()) ? '' : '主机只能是域名或 IP，例如 gate.example.com');
  /** 主机框里是手打的“主机:端口”或整行代理时拆出来的结果；只是主机名、或认不出来时为 null */
  const typedProxy = () => (draft.netMode === 'remote' && !FP.rules.proxyHostOk(remoteHost()) ? FP.rules.parseProxyText(draft.remoteHost) : null);
  /** 配置里存着代理密码，这次也没有清除 */
  const hasSecret = () => !!orig?.hasRemoteProxyPassword && !draft.remoteClear;
  /** 密码框留空时继续用存着的密码 */
  const keepsPassword = () => hasSecret() && !!draft.remoteUser;
  const canClearPassword = () => hasSecret() && !draft.remotePassword && !readOnly();
  const passwordHint = () => (keepsPassword() ? '密码已保存，留空就不改' : '密码');
  /** 一个环境存着的代理，写法与 exitKey 相同（fp-ui.ps1 Get-UiExitKey）；没有时为 '' */
  const savedKey = (p) => FP.remoteOf(p)?.key || (FP.rules.parseLocalProxy(p?.localProxy) ? p.localProxy : '');
  /** 现在填的是哪个代理：检测结果对应当时填的，改了就不再显示。跟随系统、还没填好时为 '' */
  const exitKey = () => (draft.netMode === 'remote' ? (hostError() || portError(draft.remotePort) ? '' : `${remoteUrl()}|${draft.remoteUser}`)
    : draft.netMode === 'local' && !portError(draft.proxyPort) ? proxyUrl() : '');
  const portError = (v) => (v === '' ? '请填写端口' : /^[1-9][0-9]{0,4}$/.test(v) && Number(v) <= 65535 ? '' : '端口取 1 – 65535 的整数');
  const engineInfo = (id) => (Array.isArray(engineList()?.engines) ? engineList().engines : []).find((e) => e && e.id === id) || null;

  // ---------- 打开 ----------
  function start(c) {
    leave();
    session++;
    ctx = { ...c };
    clearTimeout(suggestTimer);
    suggestions.clear();
    inflight.clear();
    errors = {};
    serverErrors = {};
    saving = false;
    committed = false;
    changed = false;
    seedLoading = false;
    choicesError = '';
    proxyCheck = null;
    touched = { cpu: false, text: false, name: false };
    userSlots = new Set();
    invalid = {};
    autoFocus = true;
    lastScroll = 0;
    lastFocus = null;
    open = new Set(['fp-system', 'fp-region']);
    orig = null;
    base = null;
    stored = { cpu: false, text: false };
    derived = { hardwareConcurrency: null, textContrast: null, textGamma: null };
    if (c.mode === 'edit') startEdit(c); else startCreate(c);
    if (!draft) return;
    validate();
    for (const k of Object.keys(errors)) if (CARD_OF[k]) open.add(CARD_OF[k]);
    seen = snapshot();
    loadLists();
  }

  /** 时区 / 语言名单和内核目录：到了以后重画（名单只读一次；内核目录每次打开都重读，固定数量会变） */
  function loadLists() {
    const s = session;
    Promise.resolve().then(() => FP.loadChoices()).then(() => {
      if (s !== session || !draft) return;
      choicesError = '';
      validate();
      for (const k of ['timezone', 'lang']) if (errors[k]) open.add(CARD_OF[k]);
      refresh();
    }, (err) => {
      if (s !== session) return;
      choicesError = err?.message || String(err);
      refresh();
    });
    Promise.resolve().then(() => FP.loadEngines(true)).then(() => { if (s === session) refresh(); }, () => { /* 只影响固定内核的版本和状态显示 */ });
  }

  /**
   * 配置里的网络设置 → 表单值。本机代理写坏了（不论什么类型）仍按本机代理显示，只取协议、不取端口：原值可能带账号密码或
   * 指向别的主机，换成 127.0.0.1 上的同一个端口等于悄悄换了出口，要用户自己填。requireProxy 只有 false 或缺失才算跟随系统，
   * 其他非布尔值（例如字符串 "true"）按“没检测到代理就不打开”预选（偏安全）。自己的代理写坏时同样只留类型，要用户重新填。
   */
  function netOf(p) {
    if (p.remoteProxy != null && p.remoteProxy !== '') {
      const ok = FP.rules.parseRemoteProxy(p.remoteProxy);
      return { netMode: 'remote', proxyScheme: 'http', proxyPort: '', ...NO_REMOTE, ...(ok ? { remoteScheme: ok.scheme, remoteHost: ok.host, remotePort: String(ok.port) } : {}),
        remoteUser: typeof p.remoteProxyUser === 'string' ? p.remoteProxyUser : '' };
    }
    return { ...NO_REMOTE, ...localOf(p) };
  }
  function localOf(p) {
    const raw = p.localProxy;
    if (raw != null && raw !== '') {
      const ok = FP.rules.parseLocalProxy(raw);
      if (ok) return { netMode: 'local', proxyScheme: ok.scheme, proxyPort: String(ok.port) };
      const m = typeof raw === 'string' ? /^(\w+):\/\//.exec(raw) : null;
      return { netMode: 'local', proxyScheme: m && m[1].toLowerCase() === 'socks5' ? 'socks5' : 'http', proxyPort: '' };
    }
    return { netMode: p.requireProxy != null && p.requireProxy !== false ? 'require' : 'system', proxyScheme: 'http', proxyPort: '' };
  }
  /** 配置里无效的原值（gpu 还包括 macOS / Linux 配 real）：{ 字段: 原值 } */
  function invalidOf(p, platform) {
    const R = FP.rules, out = {};
    if (p.gpu != null && (R.gpu(p.gpu) || (p.gpu === 'real' && (platform === 'macos' || platform === 'linux')))) out.gpu = p.gpu;
    if (p.fullVersion != null && R.fullVersion(p.fullVersion)) out.fullVersion = p.fullVersion;
    if (p.engine != null && R.engine(p.engine)) out.engine = p.engine;
    if (p.localProxy != null && p.localProxy !== '' && !R.parseLocalProxy(p.localProxy)) out.localProxy = p.localProxy;
    if (p.remoteProxy != null && p.remoteProxy !== '' && (!R.parseRemoteProxy(p.remoteProxy) || p.localProxy)) out.remoteProxy = p.remoteProxy;
    if (p.remoteProxy && p.remoteProxyUser != null && typeof p.remoteProxyUser !== 'string') out.remoteProxyUser = p.remoteProxyUser;
    if (p.requireProxy != null && typeof p.requireProxy !== 'boolean') out.requireProxy = p.requireProxy;
    return out;
  }
  const rawText = (v) => { const s = JSON.stringify(v) ?? String(v); return s.length > 60 ? `${s.slice(0, 60)}…` : s; };
  /** 无效原值的字段错误（显示原值；用户明确选择之前一直显示） */
  function invalidError(k) {
    if (k === 'gpu' && invalid.gpu === 'real') return '配置里是真实显卡（real），macOS / Linux 环境只能用按种子档案：请重新选择';
    if (k === 'localProxy') {
      const parts = [];
      if ('remoteProxy' in invalid) {
        return orig?.localProxy && FP.rules.parseRemoteProxy(invalid.remoteProxy) ? '配置里同时设了自己的代理和本机代理端口，只能用一个：请点选确认出口'
          : `配置里的代理地址无效（原值 ${rawText(invalid.remoteProxy)}），不会自动改写：请重新填写，或重新选择出口`;
      }
      if ('localProxy' in invalid) parts.push(`本机代理原值 ${rawText(invalid.localProxy)}`);
      if ('requireProxy' in invalid) parts.push(`requireProxy 原值 ${rawText(invalid.requireProxy)}`);
      const what = `配置里的值无效（${parts.join('；')}），不会自动改写`;
      if ('localProxy' in invalid) return `${what}：请填写 127.0.0.1 上的端口，或重新选择出口`;
      return base?.netMode === 'require' ? `${what}：已按“没检测到代理就不打开”预选，请点选确认或改选其他出口`
        : `${what}：请点选确认出口`;
    }
    if (k === 'remoteProxyUser') return `配置里的账号无效（原值 ${rawText(invalid.remoteProxyUser)}），不会自动改写：请重新填写`;
    return `配置里的值无效（原值 ${rawText(invalid[k])}），请重新选择`;
  }
  /** WebGL 显卡已经由用户定下：点过单选，或改了平台而现在是 macOS / Linux（只能按种子） */
  const gpuChosen = () => userSlots.has('gpu') || (cross() && userSlots.has('platform'));
  /** 无效原值所在的字段还在等用户选择 */
  const pendingInvalid = (k) => {
    if (k === 'gpu') return 'gpu' in invalid && !gpuChosen();
    if (k === 'localProxy') return ('localProxy' in invalid || 'remoteProxy' in invalid || 'requireProxy' in invalid) && !userSlots.has('localProxy');
    return k in invalid && !userSlots.has(k);
  };

  function startEdit(c) {
    const p = FP.app.byName(c.name);
    if (!p) { ctx.missing = true; draft = null; return; }
    orig = JSON.parse(JSON.stringify(p));
    const ov = overview();
    const eff = FP.effective(p, ov);
    // macOS 环境的生效值没有 CPU；切回其他平台时要用保存的值（或派生值），所以按“不指定平台”再取一次
    const cpuEff = FP.effective({ ...p, platform: '' }, ov).hardwareConcurrency;
    stored = { cpu: p.hardwareConcurrency != null, text: p.textContrast != null || p.textGamma != null };
    const d = p.derived || {};
    derived = { hardwareConcurrency: finite(d.hardwareConcurrency), textContrast: finite(d.textContrast), textGamma: finite(d.textGamma) };
    const lang = asText(p.lang);
    base = {
      name: p.name,
      seed: asText(p.seed),
      platform: eff.platform,
      brand: eff.brand,
      timezone: asText(p.timezone),
      lang,
      langMode: FP.LANGS[lang] ? 'list' : 'custom',
      canvas: isNoise(p.canvas) ? 'noise' : 'natural',
      cpuMode: stored.cpu ? 'custom' : 'auto',
      hardwareConcurrency: stored.cpu ? cpuEff : null,
      textMode: stored.text ? 'custom' : 'auto',
      textContrast: stored.text ? eff.textContrast ?? STAND_IN.textContrast : null,
      textGamma: stored.text ? eff.textGamma ?? STAND_IN.textGamma : null,
      memMode: p.deviceMemory != null ? 'custom' : 'machine',
      deviceMemory: finite(p.deviceMemory),
      group: typeof p.group === 'string' ? p.group : '',
      note: typeof p.note === 'string' ? p.note : '',
      // 缺失 = seed；无效的原值不选任何一项（''），用户选了才写入
      gpu: p.gpu === 'real' || p.gpu === 'seed' ? p.gpu : p.gpu == null ? 'seed' : '',
      fullVersion: p.fullVersion === 'engine' || p.fullVersion === 'seed' ? p.fullVersion : p.fullVersion == null ? 'seed' : '',
      // 无效的内核原样显示为“当前值，无效”，选别的才写入
      engine: typeof p.engine === 'string' ? p.engine : p.engine == null ? '' : rawText(p.engine),
      ...netOf(p),
    };
    invalid = invalidOf(p, eff.platform);
    draft = { ...base };
    // 行菜单“换一个种子…”：带着新种子（和启动器为它给出的值）进来，按换种子的规则处理（运行中的环境不改）
    if (c.preset && c.preset.seed != null && !p.running) {
      draft.seed = asText(c.preset.seed);
      const given = identityOf(c.preset);
      if (given) suggestions.set(draft.seed, given);
      applySeedChange();
      scheduleSuggestion(0);
      open.add('fp-display');
      open.add('fp-hardware');
    }
  }

  function startCreate(c) {
    const pre = c.preset || {};
    const text = (k, fallback) => (typeof pre[k] === 'string' ? pre[k] : fallback);
    const lang = text('lang', 'en-US');
    draft = {
      name: typeof pre.name === 'string' && pre.name ? pre.name : suggestName(),
      seed: '',
      platform: typeof pre.platform === 'string' ? pre.platform.toLowerCase() : 'windows',
      brand: text('brand', 'Chrome'),
      timezone: text('timezone', 'America/New_York'),
      lang,
      langMode: FP.LANGS[lang] ? 'list' : 'custom',
      canvas: isNoise(pre.canvas) ? 'noise' : 'natural',
      cpuMode: 'auto', hardwareConcurrency: null, textMode: 'auto', textContrast: null, textGamma: null,
      memMode: finite(pre.deviceMemory) != null ? 'custom' : 'machine', deviceMemory: finite(pre.deviceMemory),
      group: text('group', ''),
      note: text('note', ''),
      gpu: pre.gpu === 'seed' ? 'seed' : 'real',
      fullVersion: pre.fullVersion === 'seed' ? 'seed' : 'engine',
      engine: FP.rules.ENGINE_IDS.includes(pre.engine) ? pre.engine : '',
      ...netOf(pre),
    };
    touched.name = typeof pre.name === 'string' && !!pre.name;
    if (pre.seed != null) { draft.seed = asText(pre.seed); scheduleSuggestion(0); return; }
    seedLoading = true;
    const s = session;
    Promise.resolve().then(() => api.randomSeed()).then((seed) => {
      if (s !== session) return;
      seedLoading = false;
      if (!draft.seed) draft.seed = String(seed);
      scheduleSuggestion(0);
      refresh();
    }, (err) => {
      if (s !== session) return;
      seedLoading = false;
      FP.app.notify('无法生成随机种子', { sub: `${err?.message || err}。可以手动输入种子。`, type: 'error', ms: 5000 });
      refresh();
    });
  }

  function suggestName() {
    const names = new Set(st().profiles.map((p) => String(p.name).toLowerCase()));
    for (let i = 1; ; i++) { const n = `环境${String(i).padStart(2, '0')}`; if (!names.has(n.toLowerCase())) return n; }
  }

  // ---------- 值从哪里来 ----------
  // custom：表单里的值；suggest：按种子新生成，会写入配置（新环境；或配置里本来就有、换了种子 / 改回按种子生成）；
  // derived：配置里没有，启动器每次打开时按种子派生，不写入；later：同上但换了种子，打开时才按新种子派生（值未知）；
  // macos：CPU 由内核按 Apple 机型给出。
  /** 表单当前选的内核（自动或固定）有没有自然模式；概览还没读到时按有处理 */
  const naturalEngine = () => {
    if (draft?.engine && FP.ENGINES[draft.engine]) return FP.ENGINES[draft.engine].naturalMode;
    return overview() ? !!overview().engine?.naturalMode : true;
  };
  function cpuSource() {
    if (draft.platform === 'macos') return 'macos';
    if (draft.cpuMode === 'custom') return 'custom';
    if (ctx.mode === 'create' || stored.cpu) return 'suggest';
    return seedChanged() ? 'later' : 'derived';
  }
  function textSource() {
    if (draft.textMode === 'custom') return 'custom';
    if (ctx.mode === 'create' || stored.text) return 'suggest';
    return seedChanged() ? 'later' : 'derived';
  }
  const suggestion = () => suggestions.get(draft.seed) || null;
  const needsSuggestion = () => cpuSource() === 'suggest' || textSource() === 'suggest';

  /** 界面上的 CPU 线程；还不知道时为 null */
  function cpuValue(src = cpuSource()) {
    if (src === 'custom') return draft.hardwareConcurrency;
    if (src === 'suggest') return suggestion()?.hardwareConcurrency ?? null;
    if (src === 'derived' && naturalEngine()) return derived.hardwareConcurrency;
    return null;
  }
  /** 界面上的文字参数 { c, g }；还不知道时为 null */
  function textValue(src = textSource()) {
    let c = null, g = null;
    if (src === 'custom') { c = draft.textContrast; g = draft.textGamma; }
    else if (src === 'suggest') { const s = suggestion(); c = s?.textContrast ?? null; g = s?.textGamma ?? null; }
    else if (src === 'derived' && naturalEngine()) { c = derived.textContrast; g = derived.textGamma; }
    return c != null && g != null ? { c, g } : null;
  }
  /** 值还不知道时显示的说明 */
  function pendingNote(src) {
    if (src === 'suggest') return seedLoading || seedError(draft.seed) ? '等待有效种子' : '生成中…';
    if (src === 'later') return '打开时按新种子派生';
    if (src === 'derived') return naturalEngine() ? '打开时按种子派生' : '由内核决定';
    return '未选择';
  }

  /** 换种子后哪些值跟着变：“已随之重新生成”（会写入）或“打开时按新种子派生”（不写入）。macOS 的 CPU、噪声模式的文字参数不提 */
  function reseedSentence() {
    const regen = [], later = [];
    const add = (src, label) => { if (src === 'suggest') regen.push(label); else if (src === 'later') later.push(label); };
    add(cpuSource(), 'CPU 线程');
    if (draft.canvas !== 'noise') add(textSource(), '文字渲染参数');
    const bits = [];
    if (regen.length) bits.push(`${regen.join('和')}已随之重新生成`);
    if (later.length) bits.push(`${later.join('和')}会在打开时按新种子派生`);
    return `已换新种子${bits.length ? '，' + bits.join('；') : ''}。`;
  }

  // ---------- 按种子生成（启动器 New-Concurrency / New-TextParams） ----------
  /** suggestIdentity 的结果；不完整时为 null */
  function identityOf(v) {
    const val = { hardwareConcurrency: finite(v?.hardwareConcurrency), textContrast: finite(v?.textContrast), textGamma: finite(v?.textGamma) };
    return val.hardwareConcurrency != null && val.textContrast != null && val.textGamma != null ? val : null;
  }
  function fetchSuggestion(seed) {
    if (suggestions.has(seed)) return Promise.resolve(suggestions.get(seed));
    if (inflight.has(seed)) return inflight.get(seed);
    const s = session;
    const exclude = ctx.mode === 'edit' ? ctx.name : undefined;
    const pr = Promise.resolve().then(() => api.suggestIdentity(seed, exclude)).then((v) => {
      const val = identityOf(v);
      if (!val) throw new Error('启动器没有返回完整的参数');
      if (s === session) suggestions.set(seed, val);
      return val;
    }).finally(() => { if (s === session) inflight.delete(seed); });
    inflight.set(seed, pr);
    return pr;
  }
  /** 需要时向启动器要新种子对应的值；输入种子时稍等片刻再要，只用最后一次的结果 */
  function scheduleSuggestion(delay) {
    clearTimeout(suggestTimer);
    if (!ctx || !draft || !needsSuggestion()) return;
    const seed = draft.seed;
    if (seedError(seed) || suggestions.has(seed)) return;
    const s = session;
    suggestTimer = setTimeout(() => {
      fetchSuggestion(seed).then(() => {
        if (s === session && draft.seed === seed) refresh();
      }, (err) => {
        if (s !== session || draft.seed !== seed) return;
        FP.app.notify('无法按种子生成参数', { sub: err?.message || String(err), type: 'error', ms: 5000 });
        refresh();
      });
    }, delay);
  }

  /** 编辑时换了种子（Reset-IdentityFields）：没亲手改过的 CPU / 文字参数改为按种子生成；换回原种子时恢复原来的值 */
  function applySeedChange() {
    if (ctx.mode !== 'edit' || !base) return;
    const back = draft.seed === base.seed;
    if (!touched.cpu) {
      draft.cpuMode = back ? base.cpuMode : 'auto';
      draft.hardwareConcurrency = back ? base.hardwareConcurrency : null;
    }
    if (!touched.text) {
      draft.textMode = back ? base.textMode : 'auto';
      draft.textContrast = back ? base.textContrast : null;
      draft.textGamma = back ? base.textGamma : null;
    }
  }
  function setSeed(v, delay) {
    draft.seed = v;
    seedLoading = false;
    mark('seed');
    applySeedChange();
    scheduleSuggestion(delay);
  }
  /** 用户改了某一项：新建页记为有改动，记下动过的位置，清掉该项的接口错误 */
  function mark(slot) {
    changed = true;
    userSlots.add(slot);
    delete serverErrors[slot];
  }
  /**
   * 点已经选中的单选项不会触发 change：配置里的原值无效、要等用户明确选择时（例如 requireProxy 写坏了、已按偏安全预选），
   * 把这次点击当作确认
   */
  const RADIO_SLOT = { gpu: 'gpu', fullVersion: 'fullVersion', netMode: 'localProxy' };
  function confirmRadio(rb) {
    const slot = RADIO_SLOT[rb.dataset.radio];
    if (!slot || !draft || readOnly() || rb.disabled || !pendingInvalid(slot)) return;
    const current = { gpu: gpuValue(), fullVersion: draft.fullVersion, netMode: draft.netMode }[rb.dataset.radio];
    if (rb.value !== current) return; // 选了别的项：change 事件会处理
    mark(slot);
    rerender();
  }

  // ---------- 要保存的内容 ----------
  /** 编辑：只含变了的键（null = 删除）；pending 为需要写入、但值还没生成的分组。改名不在这里（先 renameProfile） */
  function buildPatch() {
    const patch = {}, pending = [];
    if (draft.seed !== base.seed) patch.seed = draft.seed;
    for (const k of ['platform', 'brand', 'timezone', 'lang']) if (draft[k] !== base[k]) patch[k] = draft[k];
    if (draft.canvas !== base.canvas) patch.canvas = draft.canvas === 'noise' ? 'noise' : null;

    const cs = cpuSource();
    if (cs === 'macos') {
      if (stored.cpu && seedChanged()) patch.hardwareConcurrency = null; // 换种子时 macOS 环境不再保存 Windows 取值
    } else if (cs === 'custom') {
      if (!stored.cpu || draft.hardwareConcurrency !== base.hardwareConcurrency) patch.hardwareConcurrency = draft.hardwareConcurrency;
    } else if (cs === 'suggest') {
      const v = cpuValue(cs);
      if (v == null) pending.push('cpu');
      else if (seedChanged() || v !== base.hardwareConcurrency) patch.hardwareConcurrency = v;
    }

    const ts = textSource();
    if (ts === 'custom') {
      if (!stored.text || draft.textContrast !== base.textContrast || draft.textGamma !== base.textGamma) {
        patch.textContrast = draft.textContrast;
        patch.textGamma = draft.textGamma;
      }
    } else if (ts === 'suggest') {
      const t = textValue(ts);
      if (!t) pending.push('text');
      else if (seedChanged() || t.c !== base.textContrast || t.g !== base.textGamma) { patch.textContrast = t.c; patch.textGamma = t.g; }
    }

    if (draft.memMode === 'custom') {
      if (base.memMode !== 'custom' || draft.deviceMemory !== base.deviceMemory) patch.deviceMemory = draft.deviceMemory;
    } else if (base.memMode === 'custom') patch.deviceMemory = null;

    // 分组、备注：去掉首尾空白后为空就删除
    if (draft.group.trim() !== base.group.trim()) patch.group = draft.group.trim() || null;
    if (draft.note !== base.note) patch.note = draft.note.trim() ? draft.note : null;

    // 新字段比较实际生效的值（缺失 = seed / 自动）。配置里原来的值无效时，用户明确选择之前不写（表单上一直报错），不悄悄改写
    const gpu = gpuValue();
    if (!('gpu' in invalid)) { if (gpu !== base.gpu) patch.gpu = cross() ? null : gpu; } // macOS / Linux 不写（缺失 = seed）
    else if (gpuChosen() && gpu) patch.gpu = cross() ? null : gpu;
    if (!('fullVersion' in invalid)) { if (draft.fullVersion !== base.fullVersion) patch.fullVersion = draft.fullVersion; }
    else if (userSlots.has('fullVersion') && draft.fullVersion) patch.fullVersion = draft.fullVersion;
    if (draft.engine !== base.engine) patch.engine = draft.engine || null;

    // 网络：自己的代理、本机代理与 requireProxy 一起决定；只有动过网络设置才写（打开时本机代理与 requireProxy: true 并存、原值无效都不算改动）
    if (userSlots.has('localProxy')) {
      const remote = draft.netMode === 'remote';
      const text = (v) => (typeof v === 'string' ? v : v == null ? '' : null);
      const wantRemote = remote ? remoteUrl() : '', wantUser = remote ? draft.remoteUser : '', hadRemote = text(orig.remoteProxy);
      // 手改的配置里没有地址却留着账号密码：这次选了出口，没用上的一起清掉（启动器不收没有地址的账号、没有账号的密码）
      const stray = !orig.remoteProxy && (orig.remoteProxyUser != null || orig.hasRemoteProxyPassword);
      if (wantRemote !== hadRemote?.toLowerCase() || (!remote && stray)) patch.remoteProxy = wantRemote || null;
      // 去掉地址时账号密码、去掉账号时密码，启动器会一起删掉
      if (remote && wantUser !== text(orig.remoteProxyUser)) patch.remoteProxyUser = wantUser || null;
      if (remote && wantUser && draft.remotePassword) patch.remoteProxyPassword = draft.remotePassword;
      else if (remote && orig.hasRemoteProxyPassword && (draft.remoteClear || (stray && !wantUser))) patch.remoteProxyPassword = null;
      const wantProxy = draft.netMode === 'local' ? proxyUrl() : '';
      const hadProxy = typeof orig.localProxy === 'string' ? orig.localProxy : orig.localProxy == null ? '' : null;
      if (wantProxy !== hadProxy) patch.localProxy = wantProxy || null;
      const wantRequire = draft.netMode === 'require';
      if ('requireProxy' in invalid || wantRequire !== (orig.requireProxy === true)) patch.requireProxy = wantRequire ? true : null;
    }
    return { patch, pending };
  }

  /** 新建：createProfile 的参数。CPU / 文字参数还没生成时不传，由启动器按种子生成 */
  function createFields() {
    const f = { name: draft.name.trim(), seed: draft.seed, platform: draft.platform, brand: draft.brand, timezone: draft.timezone, lang: draft.lang };
    if (draft.canvas === 'noise') f.canvas = 'noise';
    const cs = cpuSource();
    if (cs !== 'macos') { const v = cpuValue(cs); if (v != null) f.hardwareConcurrency = v; }
    const t = textValue();
    if (t) { f.textContrast = t.c; f.textGamma = t.g; }
    if (draft.memMode === 'custom') f.deviceMemory = draft.deviceMemory;
    if (!cross()) f.gpu = draft.gpu;
    f.fullVersion = draft.fullVersion;
    if (draft.engine) f.engine = draft.engine;
    if (draft.netMode === 'local') f.localProxy = proxyUrl();
    else if (draft.netMode === 'remote') {
      f.remoteProxy = remoteUrl();
      if (draft.remoteUser) f.remoteProxyUser = draft.remoteUser;
      if (draft.remoteUser && draft.remotePassword) f.remoteProxyPassword = draft.remotePassword;
    } else if (draft.netMode === 'require') f.requireProxy = true;
    if (draft.group.trim()) f.group = draft.group.trim();
    if (draft.note.trim()) f.note = draft.note;
    return f;
  }

  /** 保存后这个环境的样子，给启动参数预览和提醒检查用；unknown 记下还不知道的值及原因。name 保持旧名（自己不算重复） */
  function projected() {
    const unknown = {};
    let p;
    if (ctx.mode === 'create') p = createFields();
    else {
      p = { ...orig };
      for (const [k, v] of Object.entries(buildPatch().patch)) { if (v === null) delete p[k]; else p[k] = v; }
      p.name = ctx.name;
    }
    const d = seedChanged() ? { hardwareConcurrency: null, textContrast: null, textGamma: null } : { ...derived };
    const cs = cpuSource(), ts = textSource();
    if (cs !== 'macos' && cpuValue(cs) == null) {
      unknown.cpu = cs;
      if (cs === 'suggest' || cs === 'custom') p.hardwareConcurrency = STAND_IN.hardwareConcurrency;
      else d.hardwareConcurrency = STAND_IN.hardwareConcurrency;
    }
    if (!textValue(ts)) {
      unknown.text = ts;
      if (ts === 'suggest' || ts === 'custom') { p.textContrast = STAND_IN.textContrast; p.textGamma = STAND_IN.textGamma; }
      else { d.textContrast = STAND_IN.textContrast; d.textGamma = STAND_IN.textGamma; }
    }
    if (draft.netMode === 'local' && portError(draft.proxyPort)) unknown.proxy = true;
    // 密码只用来保存；出口按现在填的代理算
    p.hasRemoteProxyPassword = draft.netMode === 'remote' && !!draft.remoteUser && (!!draft.remotePassword || keepsPassword());
    delete p.remoteProxyPassword;
    p.exit = currentExit();
    p.derived = d;
    return { p, unknown };
  }

  /** 一次渲染用到的全部推导值 */
  function model() {
    const cs = cpuSource(), ts = textSource();
    const { p, unknown } = projected();
    let notes = [];
    try { notes = FP.notices(p, st().profiles, overview(), choices()) || []; } catch { notes = []; }
    const twin = draft.canvas !== 'noise' && !unknown.text ? notes.find((n) => n.kind === 'twin') || null : null;
    const engine = FP.resolveEngine({ engine: draft.engine }, overview(), engineList());
    const gpu = gpuValue();
    const gpuProfile = gpu === 'seed' ? FP.gpuProfile(draft.seed, draft.platform) : null;
    return {
      cs, ts, cpu: cpuValue(cs), text: textValue(ts), p, unknown, twin, engine, gpu, gpuProfile,
      gpuMatch: gpuProfile ? FP.gpuMatch(gpuProfile, overview()) : 'unknown',
      shared: notes.find((n) => n.kind === 'proxy') || null,
      zoneOff: notes.some((n) => n.kind === 'exit'),
      cjk: notes.find((n) => n.kind === 'cjk') || null,
    };
  }

  /** 启动参数预览：还不知道的值显示为说明，这时不能复制。预览里的目录用表单上的新名字 */
  function argsOf(m) {
    let list;
    const name = ctx.mode === 'edit' && draft.name && !errors.name ? draft.name : m.p.name;
    try { list = FP.launchArgs({ ...m.p, name }, overview(), engineList()); } catch (err) {
      return { html: esc(`无法生成预览：${err?.message || err}`), text: '', blocked: true };
    }
    const holes = {};
    if (m.unknown.cpu) holes['--fingerprint-hardware-concurrency'] = pendingNote(m.unknown.cpu);
    if (m.unknown.text) holes['--text-contrast'] = holes['--text-gamma'] = pendingNote(m.unknown.text);
    if (m.unknown.proxy) holes['--proxy-server'] = '填写端口';
    if (!m.engine?.version) holes['--fingerprint-brand-version'] = m.engine?.exists === false ? '内核没有安装' : '取不到内核版本';
    let blocked = false;
    const html = list.map((a) => {
      const i = a.indexOf('=');
      const flag = i < 0 ? a : a.slice(0, i);
      if (i >= 0 && holes[flag]) {
        blocked = true;
        return `<b>${esc(flag)}</b>=<span class="weak">&lt;${esc(holes[flag])}&gt;</span>`;
      }
      return `<b>${esc(flag)}</b>${i < 0 ? '' : '=' + esc(a.slice(i + 1))}`;
    }).join('\n');
    return { html, text: list.join(' '), blocked };
  }

  // ---------- 校验 ----------
  function validate() {
    const r = FP.rules;
    const e = {};
    const b = busy();
    if (!b) {
      const names = st().profiles.map((p) => p.name);
      if (ctx.mode === 'create') e.name = r.name(draft.name, names);
      else if (draft.name !== ctx.name) e.name = r.name(draft.name, names.filter((n) => String(n).toLowerCase() !== ctx.name.toLowerCase()));
      e.seed = seedLoading ? '' : seedError(draft.seed);
      e.platform = r.platform(draft.platform);
      // 已有配置里内核不识别的品牌照常能用：只在新建或改了品牌时按白名单检查
      e.brand = ctx.mode === 'create' || draft.brand !== base.brand ? r.brand(draft.brand) : '';
      e.timezone = r.timezone(draft.timezone, choices()?.timezones);
      e.lang = r.lang(draft.lang, choices()?.locales);
      // 配置里的无效原值：用户明确选择之前一直报错（显示原值），不能保存
      if (pendingInvalid('gpu')) e.gpu = invalidError('gpu');
      e.fullVersion = pendingInvalid('fullVersion') ? invalidError('fullVersion') : r.fullVersion(draft.fullVersion);
      e.engine = 'engine' in invalid && draft.engine === base.engine ? invalidError('engine') : r.engine(draft.engine);
      if (pendingInvalid('localProxy')) e.localProxy = invalidError('localProxy');
      else if (draft.netMode === 'local') e.localProxy = portError(draft.proxyPort);
      else if (draft.netMode === 'remote') {
        e.remoteProxy = typedProxy() ? '' : hostError() || portError(draft.remotePort); // 整行代理在离开主机框、检测或保存时拆开
        e.remoteProxyUser = pendingInvalid('remoteProxyUser') ? invalidError('remoteProxyUser')
          : r.remoteProxyUser(draft.remoteUser) || (draft.remotePassword && !draft.remoteUser ? '填了密码也要填账号' : '')
            || (hasSecret() && !draft.remoteUser && base?.netMode === 'remote' && !base.remoteUser ? '配置里有密码但没有账号，启动器会拒绝打开：请填写账号，或清除密码' : '');
        e.remoteProxyPassword = r.remoteProxyPassword(draft.remotePassword);
      }
      if (cpuSource() === 'custom' && !validCpu(draft.hardwareConcurrency)) e.hardwareConcurrency = 'CPU 线程取 1 – 1024 的整数';
      if (draft.memMode === 'custom' && !validMemory(draft.deviceMemory)) e.deviceMemory = '内存取值 0.25 – 32 GB';
    }
    if (b !== 'opening') {
      e.group = r.group(draft.group.trim() || null);
      e.note = r.note(draft.note);
    }
    for (const [k, v] of Object.entries(serverErrors)) if (v && !e[k] && (!b || META.includes(k))) e[k] = String(v);
    errors = {};
    for (const [k, v] of Object.entries(e)) if (v) errors[k] = v;
    return !Object.keys(errors).length;
  }

  // ---------- 小组件 ----------
  /** 文字参数两位小数：取值与启动参数相同（FP.num 的舍入），只补齐末尾的 0 */
  const f2 = (v) => FP.num2(v);
  const errSlot = (k) => `<span class="ferr" id="err-${k}" data-err="${k}"${errors[k] ? '' : ' hidden'}>${esc(errors[k] || '')}</span>`;
  const describe = (k, hint = true) => `aria-describedby="err-${k}${hint ? ` hint-${k}` : ''}" aria-invalid="${errors[k] ? 'true' : 'false'}"`;
  const radio = (group, value, text, checked, disabled) => `<label class="radio">
      <input type="radio" name="ed-${group}" value="${esc(value)}" data-radio="${group}"${checked ? ' checked' : ''}${disabled ? ' disabled' : ''}>
      <span class="radio__dot" aria-hidden="true"></span><span class="radio__label">${esc(text)}</span></label>`;
  const radioGroup = (labelId, html, vertical = false) => `<div class="radio-row" role="radiogroup" aria-labelledby="${labelId}"${
    vertical ? ' style="flex-direction:column;align-items:flex-start;gap:0"' : ''}>${html}</div>`;
  /** opts 为 [{ value, label, disabled? }] */
  function select(f, opts, value, { disabled = false, hint = true } = {}) {
    const list = opts.map((o) => `<option value="${esc(o.value)}"${String(o.value) === String(value) ? ' selected' : ''}${o.disabled ? ' disabled' : ''}>${esc(o.label)}</option>`).join('');
    return `<label class="combo${errors[f] ? ' is-error' : ''}"><select data-f="${f}" aria-labelledby="lbl-${f}" ${describe(f, hint)}${disabled ? ' disabled' : ''}>${list}</select>${icon('chevronDown')}</label>`;
  }
  /** 列表里没有当前值时补在最前面，标“当前值” */
  function withCurrent(values, current, fmt) {
    const opts = values.map((v) => ({ value: v, label: fmt(v) }));
    if (current != null && current !== '' && !values.some((v) => String(v) === String(current))) opts.unshift({ value: current, label: `${fmt(current)}（当前值）` });
    return opts;
  }
  const tag = (t, cls = '') => `<span class="tag${cls ? ' ' + cls : ''}">${esc(t)}</span>`;
  /** tone：info | warn | ok */
  const infobar = (tone, html, compact = false) => `<div class="infobar infobar--${tone}${compact ? ' infobar--compact' : ''}">${FP.sevIcon(tone)}<div class="infobar__text">${html}</div></div>`;
  const hint = (text, id = '', warn = false) => `<div class="fhint${warn ? ' fhint--warn' : ''}"${id ? ` id="${id}"` : ''}>${esc(text)}</div>`;
  const pct = (v, lo, hi) => `${Math.min(100, Math.max(0, ((v - lo) / (hi - lo)) * 100))}%`;
  const platformInfo = (v) => PLATFORMS.find((x) => x.value === v) || null;
  /** 改已有环境的指纹来源时的提醒 */
  const changeNote = (what) => hint(`${what}：像浏览器或驱动升级一样，指纹会变化。`, '', true);

  /** 展开卡片里的一行：标题（含错误提示）+ 右侧控件；more 是下方的补充内容（说明、单选、滑块等） */
  const srow = (k, title, ctrl = '', more = '') => `<div class="srow" data-field="${k}">
      <div class="srow__line"><div class="srow__label"><div class="srow__title"><span id="lbl-${k}">${esc(title)}</span>${errSlot(k)}</div></div>${
        ctrl ? `<div class="srow__ctrl">${ctrl}</div>` : ''}</div>${more}</div>`;

  const CARD_META = {
    'fp-system': { icon: 'monitor', desc: '操作系统、浏览器品牌、完整版本号与内核' },
    'fp-region': { icon: 'world', desc: '时区、语言与 Accept-Language' },
    'fp-net': { icon: 'network', desc: '代理出口，以及没有代理时要不要打开' },
    'fp-display': { icon: 'palette', desc: 'WebGL 显卡、Canvas、音频、ClientRects 与文字渲染' },
    'fp-hardware': { icon: 'chip', desc: 'CPU 线程与设备内存' },
  };
  function card(id, title, preview, body) {
    const isOpen = open.has(id);
    const meta = CARD_META[id];
    return `<section class="sexp${isOpen ? ' is-open' : ''}" data-card="${id}" aria-labelledby="ttl-${id}">
      <div class="sexp__head" data-ed="toggle-card" data-card-id="${id}" role="button" tabindex="0" aria-expanded="${isOpen}" aria-controls="body-${id}">
        ${icon(meta.icon, 'scard__icon')}
        <div class="scard__body"><div class="scard__title" id="ttl-${id}">${esc(title)}</div><div class="scard__desc">${esc(meta.desc)}</div></div>
        <div class="sexp__summary" data-preview="${id}">${preview}</div>
        <span class="sexp__chev" aria-hidden="true">${icon('chevronDown')}</span>
      </div>
      <div class="sexp__body" id="body-${id}">${body}</div>
    </section>`;
  }

  // ---------- 卡片收起时右侧的摘要 ----------
  function memoryTag() {
    if (draft.memMode === 'custom') return `内存 ${num(draft.deviceMemory)} GB（自定义）`;
    if (!naturalEngine()) return '内存 内核默认';
    const bucket = finite(machine()?.memoryBucket);
    return bucket != null ? `内存跟随电脑 ${num(bucket)} GB` : '内存跟随电脑';
  }
  function netSummary() {
    if (draft.netMode === 'remote') {
      const t = typedProxy(), host = t ? t.host : hostError() ? '' : remoteHost(), port = t ? t.port : draft.remotePort;
      // 主机框里认不出来的内容可能带着密码：不放到摘要里
      return `代理 ${FP.PROXY_LABEL[t?.scheme || draft.remoteScheme]} ${host ? `${host}${port ? `:${port}` : ''}` : draft.remoteHost.trim() ? '（主机不对）' : '（未填写）'}`;
    }
    if (draft.netMode === 'local') return `本机代理 ${draft.proxyScheme === 'socks5' ? 'SOCKS5' : 'HTTP'} :${draft.proxyPort || '?'}`;
    return draft.netMode === 'require' ? '跟随系统，没代理不打开' : '跟随系统代理 / TUN';
  }
  function gpuSummary(m) {
    if (m.gpu === 'real') return '真实显卡';
    if (m.gpuProfile) return `显卡档案 ${m.gpuProfile.label}`;
    if (!m.gpu) return '显卡未选择';
    return draft.platform === 'linux' ? '显卡不伪装' : '显卡按种子';
  }
  /** 档案与本机显卡厂商不同 / 双显卡时可能不同 */
  const gpuTag = (m) => (m.gpuMatch === 'differ' ? tag('显卡厂商不符', 'tag--warn') : m.gpuMatch === 'maybe' ? tag('显卡可能不符', 'tag--warn') : '');
  const fixTag = (...keys) => (keys.some((k) => errors[k]) ? tag('需修改', 'tag--warn') : '');
  const sum = (parts, tags = '') => `<span class="sexp__text">${parts.filter(Boolean).map(esc).join(' · ')}</span>${tags}`;
  function previews(m) {
    const pl = platformInfo(draft.platform);
    const brandOk = !FP.rules.brand(draft.brand);
    const regionBad = errors.timezone || errors.lang;
    const fv = draft.fullVersion === 'engine' ? '版本随内核' : draft.fullVersion === 'seed' ? '版本按种子' : '版本未选择';
    return {
      'fp-system': sum([pl?.label, draft.brand || '不指定品牌', fv, draft.engine ? `固定 ${FP.engineLabel(draft.engine, engineList())}` : '内核自动'],
        (pl ? '' : tag(`平台无效：${draft.platform}`, 'tag--warn')) + (cross() ? tag('可被识破', 'tag--warn') : '') + (brandOk ? '' : tag('品牌不识别', 'tag--warn'))
        + fixTag('fullVersion', 'engine')),
      'fp-region': sum([draft.timezone ? `${FP.city(draft.timezone)} ${FP.utcOffset(draft.timezone)}`.trim() : '未设置时区', draft.lang || '未设置语言'],
        regionBad ? tag('需修改', 'tag--warn') : ''),
      'fp-net': sum([netSummary()], (m.shared ? tag('共用出口') : '') + (m.zoneOff ? tag('时区不符', 'tag--warn') : '') + fixTag('localProxy', 'remoteProxy', 'remoteProxyUser', 'remoteProxyPassword')),
      'fp-display': draft.canvas === 'noise' ? sum([gpuSummary(m)], tag('噪声模式', 'tag--warn') + gpuTag(m) + fixTag('gpu'))
        : sum([gpuSummary(m), naturalEngine() ? '自然模式' : '自然模式（未生效）', m.text ? `文字 ${f2(m.text.c)} / ${f2(m.text.g)}` : `文字 ${pendingNote(m.ts)}`],
          gpuTag(m) + (m.twin ? tag('文字参数重复', 'tag--warn') : '') + fixTag('gpu')),
      'fp-hardware': sum([m.cs === 'macos' ? 'CPU 按机型' : m.cpu != null ? `CPU ${m.cpu} 线程` : `CPU ${pendingNote(m.cs)}`, memoryTag()]),
    };
  }

  // ---------- 表单 ----------
  function topAlerts() {
    if (busy() === 'opening') return infobar('warn', '<b>该环境正在打开，配置只读。</b>打开后要先关闭它的浏览器窗口才能修改指纹设置。');
    if (readOnly()) return infobar('warn', '<b>该环境正在运行。</b>现在只能改分组和备注；其他设置要关闭它的浏览器窗口后才能修改，关闭后这里会自动刷新。');
    if (ctx.preset && seedChanged()) return infobar('info', `${esc(reseedSentence())}点「保存」后才会写入。`);
    if (ctx.reason && !ctx.preset) return infobar('info', esc(ctx.reason));
    return '';
  }

  function seedHint() {
    if (ctx.mode === 'create') return '种子决定这个环境的整套指纹。';
    return seedChanged() ? reseedSentence() : '换种子会让这个环境的指纹整体变化。';
  }
  function nameHint(ro) {
    if (ctx.mode === 'create') return '会作为 profiles 下的目录名。';
    if (ro) return '名称就是环境目录名；运行中不能改。';
    return draft.name !== ctx.name ? '保存时先把目录改成新名字，浏览器数据跟着目录走。' : '名称就是环境目录名；改名会移动目录，浏览器数据跟着走。';
  }
  const noteCount = () => `${draft.note.length} / 500`;

  function baseSection(ro) {
    const create = ctx.mode === 'create';
    const metaRo = metaReadOnly();
    return `<section class="sgroup" id="sec-base"><h2 class="sgroup__title">基本</h2><div class="sgroup__cards">
      <div class="scard" data-field="name">${icon('tag', 'scard__icon')}
        <div class="scard__body"><div class="scard__title"><span id="lbl-name"${ro ? '' : ' class="req"'}>环境名称</span></div>
          <div class="scard__desc" id="hint-name" data-live="name">${esc(nameHint(ro))}</div>${errSlot('name')}</div>
        <div class="scard__side ed-ctrl"><input class="input${errors.name ? ' is-error' : ''}" data-f="name" value="${esc(draft.name)}" maxlength="64"${
          ro ? ' readonly' : ' aria-required="true"'} autocomplete="off" spellcheck="false" aria-labelledby="lbl-name" ${describe('name')}></div>
      </div>
      <div class="scard" data-field="seed">${icon('logo', 'scard__icon')}
        <div class="scard__body"><div class="scard__title"><span id="lbl-seed" class="req">种子</span></div>
          <div class="scard__desc" id="hint-seed">${esc(seedHint())}</div>${errSlot('seed')}</div>
        <div class="scard__side ed-ctrl">
          <input class="input num${errors.seed ? ' is-error' : ''}" data-f="seed" value="${esc(draft.seed)}" inputmode="numeric" autocomplete="off" spellcheck="false" aria-required="true" aria-labelledby="lbl-seed" ${describe('seed')}${
            seedLoading ? ' disabled placeholder="正在生成…"' : ''}${ro ? ' readonly' : ''}>
          <button type="button" class="btn" data-ed="random-seed" title="随机生成种子"${ro || seedLoading ? ' disabled' : ''}>${icon('shuffle')}随机</button>
        </div>
      </div>
      <div class="scard" data-field="group">${icon('list', 'scard__icon')}
        <div class="scard__body"><div class="scard__title"><span id="lbl-group">分组</span></div>
          <div class="scard__desc" id="hint-group">用来在列表里筛选和批量操作；只写进本机的配置，启动器不读。</div>${errSlot('group')}</div>
        <div class="scard__side ed-ctrl"><input class="input${errors.group ? ' is-error' : ''}" data-f="group" list="ed-group-list" value="${esc(draft.group)}" maxlength="32"
          placeholder="未分组" autocomplete="off" spellcheck="false" aria-labelledby="lbl-group" ${describe('group')}${metaRo ? ' readonly' : ''}></div>
      </div>
      <div class="scard" data-field="note" style="align-items:flex-start">${icon('edit', 'scard__icon')}
        <div class="scard__body"><div class="scard__title"><span id="lbl-note">备注</span>${errSlot('note')}</div>
          <textarea class="input${errors.note ? ' is-error' : ''}" data-f="note" rows="3" maxlength="500" placeholder="账号用途、登录注意事项等，只存在本机"
            spellcheck="false" aria-labelledby="lbl-note" ${describe('note')}${metaRo ? ' readonly' : ''}
            style="display:block;height:auto;min-height:72px;margin-top:8px;padding:6px 11px;line-height:20px;resize:vertical">${esc(draft.note)}</textarea>
          <div class="fhint num" id="hint-note" data-live="note" style="text-align:right">${esc(noteCount())}</div></div>
      </div>
    </div></section>`;
  }

  function platformSeg(ro) {
    const v = draft.platform;
    return `<div class="segmented" role="group" aria-labelledby="lbl-platform" aria-describedby="err-platform hint-platform">${
      PLATFORMS.map((o) => {
        const risky = o.value === 'macos' || o.value === 'linux';
        return `<button type="button" class="seg${v === o.value ? ' is-active' : ''}" data-ed="platform" data-value="${o.value}" aria-pressed="${v === o.value}"${
          risky ? ' title="可被识破：WebGPU、触控、系统字体、字体集合和语音会露出 Windows 的特征"' : ''}${ro ? ' disabled' : ''}>${esc(o.label)}${
          risky ? '<small style="font-size:11px;font-weight:400;color:var(--warn-text)">可被识破</small>' : ''}</button>`;
      }).join('')}</div>`;
  }

  function brandHint() {
    const b = draft.brand;
    if (b === 'Chrome') return hint('网页看到 Google Chrome。真实 Chrome 自带的 Google 在线语音无法复现。', 'hint-brand');
    if (b === 'Edge') return infobar('info', '<b>Edge 有复现不了的部分</b>真实 Edge 支持 PlayReady，还有几百个在线语音；内核声明 Edge 时 PlayReady 不可用，也没有这些语音。', true);
    if (!b) return hint('不传品牌参数：网页只看到 Chromium，没有 Google Chrome。', 'hint-brand');
    return hint(`内核不识别「${b}」，效果等同不指定（Opera、Vivaldi 也是）。不改它就照原样保存；换成上面的选项才会写入。`, 'hint-brand', true);
  }

  function fullVersionHtml(m) {
    const v = m.engine?.version;
    const branch = v ? `${v.split('.').slice(0, 3).join('.')}.x` : '同一大版本';
    let h;
    if (draft.brand !== 'Chrome') h = hint(`只在品牌为 Chrome 时生效：${draft.brand === 'Edge' ? 'Edge' : draft.brand ? `「${draft.brand}」` : '不指定品牌'}时不传版本参数。`, 'hint-fullVersion');
    else if (draft.fullVersion === 'engine') {
      h = v ? hint(`网页看到的完整版本号就是内核的真实版本 ${v}。`, 'hint-fullVersion')
        : m.engine?.exists === false ? hint('网页看到的完整版本号是所选内核的真实版本（内核装好后才能读到）。', 'hint-fullVersion')
          : hint('取不到内核版本，启动器会拒绝打开；可以改成按种子。', 'hint-fullVersion', true);
    }
    else if (draft.fullVersion === 'seed') h = hint(`按种子从 ${branch} 里取一个，可能比内核的实际版本还新。`, 'hint-fullVersion');
    else h = hint('请选择完整版本号的来源。', 'hint-fullVersion');
    const changedHere = ctx.mode === 'edit' && draft.fullVersion !== base.fullVersion && !('fullVersion' in invalid);
    return h + (changedHere && draft.brand === 'Chrome' ? changeNote('改了完整版本号') : '');
  }

  function engineOptions() {
    const auto = overview()?.engine;
    const opts = [{ value: '', label: auto ? `自动（当前 ${auto.label}）` : '自动' }];
    for (const id of FP.rules.ENGINE_IDS) {
      const info = engineInfo(id);
      const missing = info ? !info.exists : false;
      opts.push({ value: id, label: `固定到 ${FP.engineLabel(id, engineList())}${missing ? '（未安装）' : ''}`, disabled: missing && draft.engine !== id });
    }
    if (draft.engine && !FP.rules.ENGINE_IDS.includes(draft.engine)) opts.unshift({ value: draft.engine, label: `${draft.engine}（当前值，无效）` });
    return opts;
  }
  function engineHtml(m) {
    const e = m.engine;
    const parts = [];
    const ver = e?.version ? `版本 ${e.version}` : '';
    // 原版内核不是 repair_canvas.py 构建的，本来就没有构建清单；'ok' 只说明清单与目录对得上，不是内容校验
    const check = e?.check === 'unverified' ? (e.id === 'chromium' ? '原版内核（不需要构建清单）' : '未验证（旧构建，没有构建清单）')
      : e?.check === 'ok' ? '清单相符（只核对内核名称、配方和 chrome.dll 大小，不核对文件内容）' : '';
    const facts = [ver, check].filter(Boolean).join(' · ');
    if (draft.engine && !FP.rules.ENGINE_IDS.includes(draft.engine)) {
      parts.push(hint('配置里的内核值无效，启动器会拒绝打开这个环境；请选择自动，或固定到一个已知的内核。', 'hint-engine', true));
    } else if (!draft.engine) {
      parts.push(hint(`由启动器按顺序选第一个已安装的内核${e ? `，现在是「${e.label}」` : '；现在没有可用的内核'}。以后装了别的内核会自动换用，指纹可能随之变化。${facts ? ` ${facts}` : ''}`, 'hint-engine'));
    } else {
      parts.push(hint(`只用这个内核：它不在时拒绝打开，不会换用别的内核。${facts ? ` ${facts}` : ''}`, 'hint-engine'));
      if (e?.exists === false) parts.push(hint('这个内核没有安装，现在打开会被拒绝。', '', true));
    }
    if (e?.check === 'mismatch') parts.push(hint('内核的构建清单与目录对不上，启动器会拒绝打开。', '', true));
    const last = ctx.mode === 'edit' ? (profile() || orig)?.lastEngine : null;
    if (last && e) {
      parts.push(last !== e.id ? hint(`上次用「${FP.engineLabel(last, engineList())}」打开，这次会用「${e.label}」：内核不同，指纹会变化。`, '', true)
        : hint('上次也是用这个内核打开的。'));
    }
    return parts.join('');
  }

  function systemBody(m, ro) {
    const v = draft.platform;
    const valid = !!platformInfo(v);
    const platformHint = !valid ? hint('配置里的平台值无效，启动器会拒绝打开这个环境；请选择一个。', '', true)
      : v === 'macos' || v === 'linux' ? infobar('warn', `<b>在 Windows 上伪装 ${esc(platformInfo(v).label)}，可被识破</b>网页仍能看到这五处 Windows 的特征：
          <ol style="margin:4px 0 2px;padding-left:20px">${FP.CROSS_TELLS[v].map((t) => `<li>${esc(t)}</li>`).join('')}</ol>启动参数补不上，建议只用 Windows。`, true)
        : hint(v === '' ? '不传平台参数，由内核按本机系统给出。' : '与本机系统一致，最不容易露出破绽。');
    const brands = [{ value: 'Chrome', label: 'Chrome' }, { value: 'Edge', label: 'Edge' }, { value: '', label: '不指定（Chromium）' }];
    if (!brands.some((b) => b.value === draft.brand)) brands.unshift({ value: draft.brand, label: `${draft.brand}（当前值，内核不识别）` });
    return srow('platform', '操作系统', platformSeg(ro), `<div class="srow__more" id="hint-platform">${platformHint}</div>`)
      + srow('brand', '浏览器品牌', select('brand', brands, draft.brand, { disabled: ro }), brandHint())
      + srow('fullVersion', '完整版本号', '', `<div class="srow__more">
          ${radioGroup('lbl-fullVersion', radio('fullVersion', 'engine', '与内核一致（推荐）', draft.fullVersion === 'engine', ro) + radio('fullVersion', 'seed', '按种子', draft.fullVersion === 'seed', ro))}
          ${fullVersionHtml(m)}</div>`)
      + srow('engine', '内核', select('engine', engineOptions(), draft.engine, { disabled: ro }), engineHtml(m));
  }

  // ---------- 区域与语言 ----------
  let tzListFor = null, tzListHtml = '';
  /** 时区候选（datalist）：内核名单，没读到时用常用时区；每项显示城市和 UTC 偏移 */
  function tzOptions() {
    const list = Array.isArray(choices()?.timezones) && choices().timezones.length ? choices().timezones : FP.TIMEZONES;
    if (tzListFor !== list) {
      tzListFor = list;
      tzListHtml = list.map((z) => `<option value="${esc(z)}" label="${esc(`${FP.city(z)} · ${FP.utcOffset(z) || '—'}`)}"></option>`).join('');
    }
    return tzListHtml;
  }
  /** 分组候选：已有环境用过的分组 */
  function groupOptions() {
    const set = new Set();
    for (const p of st().profiles || []) if (typeof p.group === 'string' && p.group.trim()) set.add(p.group.trim());
    return [...set].sort(collator.compare).map((g) => `<option value="${esc(g)}"></option>`).join('');
  }
  const listsHtml = () => `<datalist id="ed-tz-list">${tzOptions()}</datalist><datalist id="ed-group-list">${groupOptions()}</datalist>`;
  let listsShown = '';
  /** 候选列表放在表单外面，表单重画时不跟着重建 */
  function updateLists() {
    const box = $('#ed-lists');
    if (!box) return;
    const html = listsHtml();
    if (html !== listsShown) { box.innerHTML = html; listsShown = html; }
  }

  function tzInfo() {
    const tz = draft.timezone;
    if (errors.timezone) return choicesError ? hint(`读不到内核的时区名单（${choicesError}），只检查了格式。`, 'hint-timezone', true) : '';
    const name = FP.city(tz);
    const head = name && name !== tz ? `${name} · ` : '';
    const note = choicesError ? `　读不到内核的时区名单，只检查了格式，打开时由启动器把关。` : '';
    return `<div class="fhint" id="hint-timezone">${esc(head)}当地时间 <span class="num" data-clock="${esc(tz)}">${esc(FP.localTime(tz))}</span> · ${esc(FP.utcOffset(tz))}${esc(note)}</div>`;
  }
  const chipsHtml = (ro) => FP.TZ_PRESETS.map((z) => `<button type="button" class="chip${draft.timezone === z ? ' is-active' : ''}" data-ed="tz" data-value="${esc(z)}" aria-pressed="${draft.timezone === z}"${
    ro ? ' disabled' : ''}>${esc(FP.city(z))}<small>${esc(FP.utcOffset(z))}</small></button>`).join('');

  function langHint(m) {
    const parts = [hint(draft.langMode === 'custom' ? '写成 en-US 这样的形式，要用内核有语言包的语言；网页看到的语言、Accept-Language 和可用语音都跟随这里。'
      : '网页看到的语言、Accept-Language 和可用语音都跟随这里。', 'hint-lang')];
    if (m.cjk) parts.push(hint(`${m.cjk.title}：${m.cjk.text}`));
    return parts.join('');
  }

  function regionBody(m, ro) {
    const tz = draft.timezone;
    const tzInput = `<input class="input${errors.timezone ? ' is-error' : ''}" data-f="timezone" list="ed-tz-list" value="${esc(tz)}" placeholder="输入城市或时区，例如 Tokyo"
      autocomplete="off" spellcheck="false" style="width:260px" aria-labelledby="lbl-timezone" ${describe('timezone')}${ro ? ' readonly' : ''}>`;
    const langs = Object.keys(FP.LANGS);
    const listed = draft.langMode === 'list' && langs.includes(draft.lang);
    const langOpts = [...langs.map((l) => ({ value: l, label: `${FP.LANGS[l]}（${l}）` })), { value: CUSTOM_LANG, label: '自定义…' }];
    const custom = listed ? '' : `<div class="srow__more"><input class="input${errors.lang ? ' is-error' : ''}" data-f="langCustom" value="${esc(draft.lang)}"
      placeholder="例如 pt-BR、zh-HK、fil" maxlength="20" autocomplete="off" spellcheck="false" style="width:260px" aria-label="自定义语言" ${describe('lang')}${ro ? ' readonly' : ''}></div>`;
    return srow('timezone', '时区', tzInput,
      `<div data-live="tz">${tzInfo()}</div><div class="srow__more tz-chips" role="group" aria-label="常用时区" data-live="chips">${chipsHtml(ro)}</div>`)
      + srow('lang', '语言', select('lang', langOpts, listed ? draft.lang : CUSTOM_LANG, { disabled: ro }), `${custom}<div data-live="lang">${langHint(m)}</div>`);
  }

  // ---------- 网络 ----------
  function systemNetText() {
    const n = overview()?.network;
    if (!n) return '';
    const sp = n.systemProxy || {}, tun = n.tun || {};
    const via = [sp.enabled && `系统代理 ${sp.server}`, !sp.enabled && sp.pac && 'PAC 自动代理', tun.detected && `TUN ${tun.adapter}`].filter(Boolean);
    return via.length ? `现在检测到：${via.join(' · ')}。` : '';
  }
  function proxyLive(m) {
    const parts = [];
    const mode = draft.netMode;
    const n = overview()?.network;
    // 与启动器同一条规则（fp.ps1 Get-FpDirectRisk）：没接管外网路由的 TUN、PAC、不覆盖 HTTPS 的系统代理都挡不住直连
    const risk = n ? FP.directRisk(n) : [];
    if (mode === 'system') {
      parts.push(hint(`走 Windows 系统代理、PAC 或 TUN（和以前一样）；代理退出或规则直连时会直连。${systemNetText()}`, 'hint-localProxy'));
      if (risk.length) parts.push(hint(`现在打开可能直连：${risk.join('；')}。`, '', true));
    } else if (mode === 'require') {
      parts.push(hint('打开前检查：要有覆盖 HTTPS、没有 PAC、例外列表里没有 * 的系统代理，或接管了外网路由、IPv6 也不绕过的 TUN，否则不打开'
        + `（PAC 不算：脚本可能让网站直连）；打开后代理退出仍可能直连。${systemNetText()}`, 'hint-localProxy'));
      if (risk.length) parts.push(hint(`现在打开会被拒绝：${risk.join('；')}。`, '', true));
    } else if (mode === 'remote') {
      parts.push(hint('打开前先登录这个代理，登录不上就不打开；中途断了网页就打不开，不会改走别的路（失效即断网）。域名由代理解析；开着系统代理时，先经过它去连这个代理。密码用 Windows 加密后只存在本机，不会导出。', 'hint-localProxy'));
      parts.push(exitHtml());
      if (m.shared) parts.push(hint(`${m.shared.title}：两个环境的出口很可能相同，网站看到同一个 IP。`, '', true));
    } else {
      parts.push(hint('只走这个端口：端口没在监听就不打开；代理中途退出时网页打不开，不会改走系统代理（失效即断网）。域名由代理解析。', 'hint-localProxy'));
      const c = proxyCheck && proxyCheck.url === proxyUrl() ? proxyCheck : null;
      if (c?.busy) parts.push(`<div class="fhint" style="display:flex;align-items:center;gap:8px"><span class="ring" aria-hidden="true"></span>正在检测端口 ${esc(draft.proxyPort)}…</div>`);
      else if (c?.error) parts.push(infobar('warn', `<b>检测失败</b>${esc(c.error)}`, true));
      else if (c?.result) {
        const r = c.result, o = r.owner;
        parts.push(r.listening
          ? infobar('ok', `<b>端口 ${esc(r.port)} 正在监听</b>${o ? `${esc(o.name)}（PID ${esc(o.pid)}）` : '查不到是哪个程序在监听。'}`, true)
          : infobar('warn', `<b>端口 ${esc(r.port)} 没有程序在监听</b>现在打开这个环境会被拒绝；请先启动代理软件，或检查端口号。`, true));
      }
      parts.push(exitHtml());
      if (m.shared) parts.push(hint(`与「${m.shared.with}」用同一个端口：两个环境的出口相同，网站看到同一个 IP。`, '', true));
    }
    return parts.join('');
  }

  // ---------- 检测代理 ----------
  /** 现在填的代理的出口：这次检测的结果，否则上次检测、那以后没换过代理的 */
  function currentExit() {
    const key = exitKey();
    if (!key) return null;
    return exitNow()?.result || (ctx.mode === 'edit' && orig?.exit && savedKey(orig) === key ? orig.exit : null);
  }
  /** 对应现在填的代理和密码的那次检测；填的改过以后就不算了 */
  const exitNow = () => (exitCheck && exitCheck.key === exitKey() && exitCheck.turn === secretTurn ? exitCheck : null);
  function exitHtml() {
    const c = exitNow();
    if (c?.busy) return '<div class="fhint" style="display:flex;align-items:center;gap:8px"><span class="ring" aria-hidden="true"></span>正在登录代理，看它从哪里出去…</div>';
    if (c?.error) {
      // 类型选错时启动器会说出是哪一种：直接给个按钮
      const type = draft.netMode === 'remote' && !readOnly() ? /请把类型改成 (HTTPS?|SOCKS5)/.exec(c.error)?.[1] : null;
      return infobar('warn', `<b>代理不能用</b>${esc(c.error)}${type ? `<div class="infobar__acts"><button type="button" class="btn btn--sm" data-ed="use-type" data-value="${type.toLowerCase()}">改成 ${type}</button></div>` : ''}`, true);
    }
    const x = currentExit();
    if (!x) return '';
    const fresh = !!c?.result;
    const lines = [], acts = [];
    lines.push([x.org, x.timezone && `时区 ${x.timezone}`, fresh ? `接通用了 ${num(x.ms / 1000)} 秒` : `${FP.relTime(x.checkedAt)}检测的`,
      fresh && x.via && `先经过系统代理 ${x.via.replace(/^http:\/\//, '')}`].filter(Boolean).join(' · '));
    if (fresh && x.previous && x.previous.ip !== x.ip) lines.push(`和上次检测的不同：上次是 ${[x.previous.ip, FP.exitPlace(x.previous)].filter(Boolean).join('，')}（${FP.relTime(x.previous.checkedAt)}）。`);
    let warn = false;
    if (fresh && x.rotating) {
      warn = true;
      lines.push('两条连接看到的 IP 不同：这个代理每次连接都换出口，用来登录账号容易被当成异常。请在代理账号里加上会话（session）参数，或换成固定 IP 的代理。');
    }
    if (!FP.proxy.zoneKnown(x)) {
      if (fresh) { warn = true; lines.push(x.timezone ? '内核不认识出口的时区，没法和环境的时区核对。' : '没有查到出口的时区，没法和环境的时区核对。'); }
    } else if (FP.zonesDiffer(x.timezone, draft.timezone)) {
      warn = true;
      lines.push(`环境的时区是 ${FP.city(draft.timezone)}（${FP.utcOffset(draft.timezone)}），和出口所在地不符，网站一比对就能发现。`);
      acts.push(`<button type="button" class="btn btn--sm" data-ed="use-exit-zone">时区改成${esc(FP.city(x.timezone))}</button>`);
    }
    const lang = FP.langOfCountry(x.country);
    if (lang && lang !== draft.lang) acts.push(`<button type="button" class="btn btn--sm" data-ed="use-exit-lang" title="${esc(FP.countryName(x.country))}最常见的浏览器语言">语言改成${esc(FP.langLabel(lang))}</button>`);
    return infobar(warn ? 'warn' : 'ok', `<b>出口 ${esc([x.ip, FP.exitPlace(x)].filter(Boolean).join(' · '))}</b>${lines.map(esc).join('<br>')}${
      acts.length && !readOnly() ? `<div class="infobar__acts">${acts.join('')}</div>` : ''}`, true);
  }
  function netBody(m, ro) {
    const mode = draft.netMode;
    const local = mode === 'local' ? `<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:4px 0 4px 28px">
        <label class="combo" style="width:116px"><select data-f="proxyScheme" aria-label="代理协议"${ro ? ' disabled' : ''}>
          <option value="http"${draft.proxyScheme === 'http' ? ' selected' : ''}>HTTP</option><option value="socks5"${draft.proxyScheme === 'socks5' ? ' selected' : ''}>SOCKS5</option>
        </select>${icon('chevronDown')}</label>
        <span class="num weak">127.0.0.1 :</span>
        <input class="input num${errors.localProxy ? ' is-error' : ''}" data-f="proxyPort" value="${esc(draft.proxyPort)}" inputmode="numeric" maxlength="5"
          placeholder="${pendingInvalid('localProxy') ? '端口' : '7890'}"
          autocomplete="off" spellcheck="false" style="width:96px" aria-label="端口" ${describe('localProxy')}${ro ? ' readonly' : ''}>
        <button type="button" class="btn" data-ed="check-port"${ro || portError(draft.proxyPort) || proxyCheck?.busy ? ' disabled' : ''}>${icon('refresh')}检测端口</button>
        <button type="button" class="btn" data-ed="check-exit" title="经这个端口看一次出口 IP 和时区"${canCheckExit() ? '' : ' disabled'}>${icon('world')}检测出口</button>
      </div>` : '';
    const input = (f, slot, placeholder, label, attrs = '') => `<input class="input${errors[slot] ? ' is-error' : ''}" data-f="${f}" value="${esc(draft[f])}" placeholder="${esc(placeholder)}"
        autocomplete="off" spellcheck="false" aria-label="${label}" aria-describedby="err-${slot}" aria-invalid="${errors[slot] ? 'true' : 'false'}"${ro ? ' readonly' : ''}${attrs}>`;
    const remote = mode === 'remote' ? `<div class="proxy-form">
        <div class="proxy-form__row">
          <label class="combo proxy-form__type"><select data-f="remoteScheme" aria-label="代理类型"${ro ? ' disabled' : ''}>${
            [['http', 'HTTP'], ['socks5', 'SOCKS5'], ['https', 'HTTPS（到代理也加密）']].map(([v, l]) => `<option value="${v}"${draft.remoteScheme === v ? ' selected' : ''}>${l}</option>`).join('')
          }</select>${icon('chevronDown')}</label>
          ${input('remoteHost', 'remoteProxy', '主机', '代理主机', ' maxlength="1200"')}<span class="weak">:</span>
          ${input('remotePort', 'remoteProxy', '端口', '代理端口', ' inputmode="numeric" maxlength="5"')}
        </div>${errSlot('remoteProxy')}
        <div class="proxy-form__row">
          ${input('remoteUser', 'remoteProxyUser', '账号，没有就留空', '代理账号')}
          ${input('remotePassword', 'remoteProxyPassword', passwordHint(), '代理密码')}
          <button type="button" class="btn btn--subtle" data-ed="clear-password" title="去掉已保存的密码"${canClearPassword() ? '' : ' hidden'}>清除密码</button>
        </div>${errSlot('remoteProxyUser')}${errSlot('remoteProxyPassword')}
        <div class="proxy-form__row">
          <button type="button" class="btn" data-ed="check-exit" title="登录这个代理，看出口 IP、位置和时区"${canCheckExit() ? '' : ' disabled'}>${icon('world')}检测代理</button>
          <span class="fhint">代理商给的整行（例如 主机:端口:账号:密码）可以直接粘贴到主机框。</span>
        </div></div>` : '';
    return srow('localProxy', '出口', '', `<div class="srow__more">
        ${radioGroup('lbl-localProxy', radio('netMode', 'system', '跟随系统代理 / TUN（默认）', mode === 'system', ro)
          + radio('netMode', 'require', '跟随系统，没检测到代理就不打开', mode === 'require', ro)
          + radio('netMode', 'remote', '自己的代理（HTTP / SOCKS5，可以带账号密码）', mode === 'remote', ro) + remote
          + radio('netMode', 'local', '本机代理端口', mode === 'local', ro) + local, true)}
        <div data-live="proxy">${proxyLive(m)}</div></div>`);
  }

  // ---------- 显示与图形 ----------
  function gpuHtml(m) {
    const host = FP.hostGpus(overview());
    const hostNames = [...new Set(host.map((g) => g.name || g.vendorLabel))].join('、');
    const parts = [];
    if (draft.platform === 'linux') parts.push(hint('Linux 环境内核不伪装 WebGL：网页看到本机显卡，渲染器名还带 Direct3D11，一看就是 Windows。', 'hint-gpu', true));
    else if (m.gpu === 'real') {
      const which = host.length > 1 ? `本机正在用的显卡（本机有 ${hostNames}）` : `本机显卡${hostNames ? `（${hostNames}）` : ''}`;
      parts.push(hint(`WebGL 报${which}，和 WebGPU 一致。用真实显卡的环境 WebGL 渲染器都相同，和同一台电脑上的普通浏览器一样。`, 'hint-gpu'));
    } else if (!m.gpu) parts.push(hint('请选择真实显卡或按种子档案。', 'hint-gpu'));
    else if (!m.gpuProfile) parts.push(hint(seedError(draft.seed) ? '种子有效后显示对应的显卡档案。' : '这个平台没有显卡档案。', 'hint-gpu'));
    else {
      const p = m.gpuProfile;
      if (m.gpuMatch === 'differ') {
        parts.push(infobar('warn', `<b>档案：${esc(p.label)}</b>与本机显卡（${esc(hostNames)}）厂商不同：WebGL 报 ${esc(p.vendorLabel)}，WebGPU 仍报本机显卡，网页一对比就能发现。改用真实显卡可以消除。`, true));
      } else if (m.gpuMatch === 'maybe') {
        parts.push(infobar('warn', `<b>档案：${esc(p.label)}</b>双显卡（${esc(hostNames)}）：WebGPU 只报浏览器正在用的那块显卡（Windows 上不随 powerPreference 改变），`
          + `可能与按种子的 ${esc(p.vendorLabel)} 档案不同；请用「体检」确认，或改用真实显卡。`, true));
      } else {
        const tail = m.gpuMatch === 'same' ? `与本机显卡同为 ${p.vendorLabel}；型号不同时 WebGPU 报的架构仍可能对不上，以体检结果为准。` : '读不到本机显卡，无法比较厂商。';
        parts.push(`<div class="fhint" id="hint-gpu">档案：<span title="${esc(p.renderer)}">${esc(p.label)}</span>。${esc(tail)}</div>`);
      }
    }
    if (draft.platform === 'macos') parts.push(hint('macOS 环境只能用按种子档案（Apple M 系列）。'));
    if (ctx.mode === 'edit' && m.gpu !== base.gpu && !('gpu' in invalid)) parts.push(changeNote('改了 WebGL 显卡'));
    return parts.join('');
  }

  function range(f, name, v, lo, hi, step, enabled, src) {
    const known = v != null;
    const at = known ? v : (lo + hi) / 2;
    return `<div class="slider"><span class="slider__label" id="lbl-${f}">${name}</span>
      <input type="range" min="${lo}" max="${hi}" step="${step}" value="${esc(at)}" data-f="${f}" style="--p:${pct(at, lo, hi)}" aria-labelledby="lbl-text lbl-${f}" aria-valuetext="${
        esc(known ? num(v) : pendingNote(src))}"${enabled && known ? '' : ' disabled'}>
      <span class="slider__val" data-val="${f}">${known ? esc(f2(v)) : '—'}</span></div>`;
  }

  function twinHtml(m) {
    if (m.twin) {
      const who = m.twin.with ? `与「${m.twin.with}」的文字渲染参数相同。` : `${m.twin.title || '文字渲染参数与其他环境相同'}。`;
      return infobar('warn', `<b>${esc(who)}</b>两个环境含文字的 Canvas 输出会一样，可被关联；请换一组参数或换一个种子。`, true);
    }
    if (!m.text) {
      if (m.ts === 'later') return hint('这个环境没有保存文字参数，打开时由启动器按新种子派生，不写入配置。');
      if (m.ts === 'derived') return hint(naturalEngine() ? '这个环境没有保存文字参数，打开时由启动器按种子派生。' : '这个环境没有保存文字参数；所选内核没有自然模式，不传文字参数。');
      return hint(pendingNote(m.ts) === '生成中…' ? '正在按种子生成…' : '种子有效后按种子生成。');
    }
    if (m.ts === 'derived') return hint('这个环境没有保存文字参数，启动器每次按种子派生；选「自定义」后才会写入配置。');
    return hint('只改变文字抗锯齿，取值都在真实 Chrome 的范围内（contrast 0.40 – 1.00，gamma 1.20 – 2.20）。');
  }

  function displayBody(m, ro) {
    const natural = draft.canvas !== 'noise';
    const gpuRow = srow('gpu', 'WebGL 显卡', '', `<div class="srow__more">
        ${radioGroup('lbl-gpu', radio('gpu', 'real', '真实显卡（推荐）', m.gpu === 'real', ro || cross()) + radio('gpu', 'seed', '按种子档案', m.gpu === 'seed', ro))}
        <div data-live="gpu">${gpuHtml(m)}</div></div>`);
    const canvasHint = !natural ? '沿用旧内核的像素、音频与坐标噪声，可被检测脚本识别。'
      : naturalEngine() ? '读回不加噪声，和真实浏览器一致；环境之间靠文字渲染参数区分。'
        : '所选内核不支持自然模式，选它不会生效；需要 chromium-privacy-150 隐私内核。';
    const custom = m.ts === 'custom';
    const canvasRow = srow('canvas', 'Canvas / 音频 / ClientRects', '', `<div class="srow__more">
        ${radioGroup('lbl-canvas', radio('canvas', 'natural', '自然模式（推荐）', natural, ro) + radio('canvas', 'noise', '噪声模式', !natural, ro))}
        ${hint(canvasHint, '', natural && !naturalEngine())}</div>`);
    if (!natural) return gpuRow + canvasRow;
    return gpuRow + canvasRow + srow('text', '文字渲染', '', `<div class="srow__more">
        ${radioGroup('lbl-text', radio('textMode', 'auto', '按种子生成', !custom, ro) + radio('textMode', 'custom', '自定义', custom, ro))}
        <div class="ed-sliders">
          ${range('textContrast', 'contrast', m.text?.c, 0.4, 1, 0.01, custom && !ro, m.ts)}
          ${range('textGamma', 'gamma', m.text?.g, 1.2, 2.2, 0.05, custom && !ro, m.ts)}
        </div>
        <div data-twin>${twinHtml(m)}</div></div>`);
  }

  // ---------- 硬件 ----------
  function memoryHint() {
    const bucket = finite(machine()?.memoryBucket);
    if (draft.memMode === 'custom') {
      const v = draft.deviceMemory;
      if (v == null) return { text: 'Device-Memory 请求头始终是本机档位。' };
      if (bucket != null && v === bucket) return { text: '与本机档位相同，JS 与 Device-Memory 请求头一致。' };
      return { warn: true, text: bucket != null
        ? `JS 报 ${num(v)} GB，Device-Memory 请求头仍是本机 ${num(bucket)} GB，两者不一致，可被检测。`
        : 'Device-Memory 请求头仍是本机档位，与自定义值不同时可被检测。' };
    }
    if (!naturalEngine()) return { warn: true, text: '不传内存参数：所选内核按种子给 JS 值，Device-Memory 请求头仍是本机档位，两者可能不一致。' };
    return { text: 'JS 与 Device-Memory 请求头都是本机真实档位，互相一致。' };
  }

  function hardwareBody(m, ro) {
    const threads = finite(machine()?.cpuThreads);
    let cpuRow;
    if (m.cs === 'macos') cpuRow = srow('hardwareConcurrency', 'CPU 线程', '', hint('macOS 环境由内核按 Apple 机型提供，不需要设置。', 'hint-hardwareConcurrency'));
    else {
      const custom = m.cs === 'custom';
      let list = CPU.filter((v) => threads == null || v <= threads);
      if (!list.length) list = [threads];
      let opts;
      if (m.cpu != null) opts = withCurrent(list, m.cpu, (v) => `${v} 线程`);
      else if (custom) opts = [{ value: '', label: '请选择' }, ...list.map((v) => ({ value: v, label: `${v} 线程` }))];
      else opts = [{ value: '', label: pendingNote(m.cs) }];
      const cpuHint = m.cs === 'derived' ? (naturalEngine() ? `没有保存，打开时由启动器按种子派生；本机 ${threads ?? '—'} 线程。` : '没有保存，由内核按种子给出。')
        : m.cs === 'later' ? '没有保存，打开时由启动器按新种子派生，不写入配置。'
          : `只列常见值，本机 ${threads ?? '—'} 线程。`;
      cpuRow = srow('hardwareConcurrency', 'CPU 线程', select('hardwareConcurrency', opts, m.cpu ?? '', { disabled: ro || !custom }),
        `<div class="srow__more">${radioGroup('lbl-hardwareConcurrency', radio('cpuMode', 'auto', '按种子生成', !custom, ro) + radio('cpuMode', 'custom', '自定义', custom, ro))}
          ${hint(cpuHint, 'hint-hardwareConcurrency')}</div>`);
    }
    const bucket = finite(machine()?.memoryBucket);
    const memCustom = draft.memMode === 'custom';
    const machineLabel = !naturalEngine() ? '内核默认' : bucket != null ? `跟随电脑（${num(bucket)} GB）` : '跟随电脑';
    const memOpts = withCurrent(MEMORY, draft.deviceMemory, (v) => `${num(v)} GB`);
    if (draft.deviceMemory == null) memOpts.unshift({ value: '', label: '请选择' });
    const mh = memoryHint();
    return cpuRow + srow('deviceMemory', '设备内存', memCustom ? select('deviceMemory', memOpts, draft.deviceMemory ?? '', { disabled: ro }) : '',
      `<div class="srow__more">${radioGroup('lbl-deviceMemory', radio('memMode', 'machine', machineLabel, !memCustom, ro) + radio('memMode', 'custom', '自定义', memCustom, ro))}
        ${hint(mh.text, 'hint-deviceMemory', !!mh.warn)}</div>`);
  }

  function argsSection(args) {
    return `<section class="sgroup" id="sec-args"><h2 class="sgroup__title">启动参数预览<small>按当前设置，启动器会这样启动内核</small></h2>
      <div class="scard args-card"><pre class="args" id="args-preview">${args.html}</pre>
        <div class="args-card__foot"><button type="button" class="btn btn--sm" data-ed="copy-args"${args.blocked ? ' disabled title="有参数要等启动器生成，暂时不能复制"' : ''}>${icon('copy')}复制</button></div>
      </div></section>`;
  }

  function renderForm() {
    const m = model();
    const ro = readOnly();
    const pv = previews(m);
    return `<div class="edit-form">
      ${topAlerts()}
      ${baseSection(ro)}
      <section class="sgroup" id="sec-fp"><h2 class="sgroup__title">指纹</h2><div class="sgroup__cards">
        ${card('fp-system', '浏览器与系统', pv['fp-system'], systemBody(m, ro))}
        ${card('fp-region', '区域与语言', pv['fp-region'], regionBody(m, ro))}
        ${card('fp-net', '网络', pv['fp-net'], netBody(m, ro))}
        ${card('fp-display', '显示与图形', pv['fp-display'], displayBody(m, ro))}
        ${card('fp-hardware', '硬件', pv['fp-hardware'], hardwareBody(m, ro))}
      </div></section>
      ${argsSection(argsOf(m))}
    </div>`;
  }

  const missingHtml = () => `<div class="edit-form">${infobar('warn', `找不到环境「${esc(ctx.name)}」，它可能已被删除或改名。请返回列表刷新后再试。`)}</div>`;
  const headState = () => (busy() ? `<span class="tag tag--accent">${busy() === 'opening' ? '正在打开' : '运行中'}</span>` : '');
  const headTitle = () => (ctx.mode === 'create' ? '新建环境' : ctx.name);

  /** 运行中：改了分组 / 备注以外的东西（这些不能保存） */
  function lockedChanges() {
    if (!ctx || ctx.mode !== 'edit' || !base || busy() !== 'running') return false;
    const { patch } = buildPatch();
    return draft.name !== ctx.name || Object.keys(patch).some((k) => !META.includes(k));
  }

  function footHtml() {
    if (!ctx || ctx.missing || !draft) return '<span class="edit-foot__note"></span><button type="button" class="btn" data-ed="cancel">返回</button>';
    const b = busy();
    const create = ctx.mode === 'create';
    const n = Object.keys(errors).length;
    const locked = lockedChanges();
    const block = b === 'opening' ? '该环境正在打开，暂时不能修改'
      : locked ? '运行中只能保存分组和备注'
        : seedLoading ? '正在生成种子…' : n ? `有 ${n} 项需要修改` : '';
    const launchBlock = block || (b === 'running' ? '该环境已在运行' : '');
    const btn = (key, cls, text, title, blocked) => `<button type="button" class="btn${cls}${saving === key ? ' is-busy' : ''}" data-ed="${key === 'save' ? 'save' : 'save-launch'}"${
      blocked || saving ? ' disabled' : ''}${saving === key ? ' aria-busy="true"' : ''} title="${esc(blocked || title)}">${saving === key ? '<span class="ring" aria-hidden="true"></span>' : ''}${text}</button>`;
    const note = b === 'opening' ? `${FP.sevIcon('warn')}正在打开的环境不能修改配置`
      : b === 'running' ? `${FP.sevIcon('warn')}${locked ? '运行中只能保存分组和备注，其他修改要等关闭浏览器窗口后再保存' : n ? `有 ${n} 项需要修改` : '运行中只能修改分组和备注'}`
        : n ? `${FP.sevIcon('warn')}有 ${n} 项需要修改` : `${icon('lock')}配置只写入本机的 fingerprint.json，不会上传`;
    return `<span class="edit-foot__note">${note}</span>
      ${btn('save', ' btn--accent', create ? '创建' : '保存', '保存（Ctrl+Enter）', block)}
      ${btn('launch', '', create ? '创建并打开' : '保存并打开', create ? '创建后立即打开' : '保存后立即打开', launchBlock)}
      <button type="button" class="btn" data-ed="cancel">取消</button>`;
  }

  function render() {
    if (!ctx) return '';
    // 应用整页重画（替换 #content）之前会先调这里：记下焦点和滚动位置，mounted() 里放回去
    const old = $('#edit-scroll');
    if (old && !autoFocus) { lastFocus = captureFocus(); lastScroll = old.scrollTop; }
    if (draft) validate();
    const title = headTitle();
    listsShown = draft ? listsHtml() : '';
    footShown = footHtml();
    // 应用接着就用返回的内容换掉旧的表单
    drawing = true;
    queueMicrotask(() => { drawing = false; });
    return `<div class="edit">
      <div class="edit-head">
        <nav class="crumbs" aria-label="位置"><button type="button" class="crumb-link" data-ed="back" title="返回环境列表">环境</button>${icon('chevronRight')}<span
          class="crumb-cur" role="heading" aria-level="1" title="${esc(title)}">${esc(title)}</span></nav>
        <span id="edit-head-state">${draft ? headState() : ''}</span>
        <span class="edit-head__space"></span>
        ${draft ? `<button type="button" class="btn" data-ed="randomize" title="换一个随机种子，并按新种子重新生成 CPU 线程和文字渲染参数"${readOnly() ? ' disabled' : ''}>${icon('shuffle')}随机生成指纹</button>` : ''}
      </div>
      <div class="edit-scroll" id="edit-scroll">${draft ? renderForm() : missingHtml()}</div>
      <div class="edit-foot" id="edit-foot">${footShown}</div>
      <div id="ed-lists" hidden>${listsShown}</div>
    </div>`;
  }

  // ---------- 挂载、焦点 ----------
  function mounted() {
    const scroll = $('#edit-scroll');
    if (!scroll || !ctx) return;
    scroll.addEventListener('scroll', (e) => { lastScroll = e.currentTarget.scrollTop; }, { passive: true });
    if (autoFocus) {
      // 只在打开时聚焦一次；之后整页重画（例如列表数据刷新）不再抢焦点、不回到顶部
      autoFocus = false;
      if (ctx.mode === 'create') { const n = $('.edit [data-f="name"]'); n?.focus(); n?.select(); }
    } else {
      scrollToTop(scroll, lastScroll);
      if (!document.activeElement || document.activeElement === document.body) restoreFocus(lastFocus);
      lastFocus = null;
    }
    seen = snapshot();
  }

  /** 记下焦点所在的控件和输入框的选区，重画后放回去 */
  function captureFocus(el = document.activeElement) {
    if (!el || el === document.body || !el.closest?.('.edit')) return null;
    const d = el.dataset || {};
    let sel = '';
    if (d.f) sel = `[data-f="${d.f}"]`;
    else if (d.radio) sel = `[data-radio="${d.radio}"][value="${CSS.escape(el.value)}"]`;
    else if (d.ed) {
      sel = `[data-ed="${d.ed}"]`;
      if (d.value !== undefined) sel += `[data-value="${CSS.escape(d.value)}"]`;
      else if (d.cardId) sel += `[data-card-id="${CSS.escape(d.cardId)}"]`;
    }
    if (!sel) return null;
    let range = null;
    try { if (typeof el.selectionStart === 'number') range = [el.selectionStart, el.selectionEnd, el.selectionDirection || 'none']; } catch { /* 没有选区的控件 */ }
    return { sel, range };
  }
  function restoreFocus(f) {
    if (!f) return;
    const el = document.querySelector(`.edit ${f.sel}`);
    if (!el || el.disabled) return;
    el.focus({ preventScroll: true });
    if (f.range && typeof el.setSelectionRange === 'function') {
      try { el.setSelectionRange(f.range[0], f.range[1], f.range[2]); } catch { /* 没有选区的控件 */ }
    }
  }

  function renderFoot() {
    const foot = $('#edit-foot'), html = footHtml();
    if (!foot || html === footShown) return;
    const f = foot.contains(document.activeElement) ? captureFocus() : null;
    foot.innerHTML = footShown = html;
    restoreFocus(f);
  }

  /** 结构变化：重画表单和底栏，保留滚动位置、焦点与选区 */
  function rerender() {
    if (!ctx || !draft) return;
    validate();
    const scroll = $('#edit-scroll');
    if (!scroll) return;
    const f = captureFocus();
    const top = scroll.scrollTop;
    drawing = true;
    try { scroll.innerHTML = renderForm(); } finally { drawing = false; }
    scrollToTop(scroll, top);
    renderFoot();
    const head = $('#edit-head-state');
    if (head) head.innerHTML = headState();
    const cur = $('.edit-head .crumb-cur');
    if (cur && cur.textContent !== headTitle()) { cur.textContent = headTitle(); cur.title = headTitle(); }
    const rb = $('.edit-head [data-ed="randomize"]');
    if (rb) rb.disabled = readOnly();
    updateLists();
    restoreFocus(f);
    seen = snapshot();
  }
  function refresh() {
    if (FP.state.page === 'edit' && ctx && draft && $('#edit-scroll')) rerender();
  }

  // 输入框 → 它的错误位置；输入时只更新这些，不重画输入框
  const TEXT_FIELDS = [['remoteHost', 'remoteProxy'], ['remotePort', 'remoteProxy'], ['remoteUser', 'remoteProxyUser'], ['remotePassword', 'remoteProxyPassword'], ['name', 'name'], ['seed', 'seed'], ['timezone', 'timezone'], ['langCustom', 'lang'], ['group', 'group'], ['note', 'note'], ['proxyPort', 'localProxy']];
  /** 输入文字、拖动滑块：只更新错误、摘要、说明、参数与底栏，不重画输入框 */
  function soft() {
    validate();
    for (const [f, k] of TEXT_FIELDS) {
      const el = $(`.edit [data-err="${k}"]`);
      if (el) { el.hidden = !errors[k]; el.textContent = errors[k] || ''; }
      const input = $(`.edit [data-f="${f}"]`);
      if (input) { input.classList.toggle('is-error', !!errors[k]); input.setAttribute('aria-invalid', errors[k] ? 'true' : 'false'); }
    }
    const m = model();
    for (const [id, html] of Object.entries(previews(m))) { const el = $(`[data-preview="${id}"]`); if (el) el.innerHTML = html; }
    const live = (k, html) => { const el = $(`.edit [data-live="${k}"]`); if (el && el.innerHTML !== html) el.innerHTML = html; };
    live('tz', tzInfo());
    live('lang', langHint(m));
    live('proxy', proxyLive(m));
    live('gpu', gpuHtml(m));
    const nameEl = $('.edit [data-live="name"]');
    if (nameEl) nameEl.textContent = nameHint(readOnly());
    const count = $('.edit [data-live="note"]');
    if (count) count.textContent = noteCount();
    for (const c of document.querySelectorAll('.edit [data-ed="tz"]')) {
      const on = c.dataset.value === draft.timezone;
      c.classList.toggle('is-active', on);
      c.setAttribute('aria-pressed', String(on));
    }
    const port = $('.edit [data-ed="check-port"]');
    if (port) port.disabled = readOnly() || !!portError(draft.proxyPort) || !!proxyCheck?.busy;
    const exit = $('.edit [data-ed="check-exit"]');
    if (exit) exit.disabled = !canCheckExit();
    const secret = $('.edit [data-f="remotePassword"]');
    if (secret) secret.placeholder = passwordHint();
    const clear = $('.edit [data-ed="clear-password"]');
    if (clear) clear.hidden = !canClearPassword();
    const box = $('[data-twin]');
    if (box) box.innerHTML = twinHtml(m);
    const args = argsOf(m);
    const pre = $('#args-preview');
    if (pre) pre.innerHTML = args.html;
    const copy = $('.edit [data-ed="copy-args"]');
    if (copy) {
      copy.disabled = args.blocked;
      if (args.blocked) copy.title = '有参数要等启动器生成，暂时不能复制'; else copy.removeAttribute('title');
    }
    renderFoot();
    seen = snapshot();
  }

  /** 展开有错误的卡片，滚到第一个错误并聚焦 */
  function revealErrors() {
    validate();
    for (const k of Object.keys(errors)) if (CARD_OF[k]) open.add(CARD_OF[k]);
    rerender();
    const first = $('.edit [data-err]:not([hidden])');
    const field = first?.closest('[data-field]');
    if (!field) return;
    field.scrollIntoView({ block: 'center', behavior: smooth() });
    field.querySelector('input:not([disabled]):not([readonly]), textarea:not([readonly]), select:not([disabled]), button:not([disabled])')?.focus({ preventScroll: true });
  }

  /** 接口返回的字段错误：有位置的显示在对应字段，没有位置的用通知说明 */
  function applyServerErrors(fields) {
    serverErrors = {};
    const orphans = [];
    for (const [k, v] of Object.entries(fields || {})) {
      // 自己的代理的输入框只在选了它时才有：选着别的出口时，它的错误显示在「出口」这一行
      const slot = SLOT[k] || (k.startsWith('remoteProxy') && draft.netMode !== 'remote' ? 'localProxy' : k);
      const visible = slot === 'text' ? draft.canvas !== 'noise' : BASE_SLOTS.has(slot) || !!CARD_OF[slot];
      if (visible) serverErrors[slot] = String(v);
      else orphans.push(String(v));
    }
    revealErrors();
    if (orphans.length) FP.app.notify('保存失败', { sub: orphans.join('；'), type: 'error', ms: 6000 });
  }

  // ---------- 保存 ----------
  function noChanges() {
    saving = false;
    committed = true;
    FP.app.navigate('profiles', { force: true });
    FP.app.notify('未作任何修改', { type: 'info', ms: 1800 });
  }
  /** 目录已经改名：之后的请求都用新名字；列表在后台刷新 */
  function renamed(p) {
    ctx.name = p.name;
    if (orig) orig.name = p.name;
    if (base) base.name = p.name;
  }

  async function save(launchAfter) {
    if (saving || !ctx || !draft || seedLoading) return;
    splitHost();
    const b = busy();
    const created = ctx.mode === 'create';
    if (b === 'opening' || (b === 'running' && (launchAfter || created || lockedChanges()))) return;
    if (!validate()) { revealErrors(); return; }
    const s = session;
    saving = launchAfter ? 'launch' : 'save';
    renderFoot();
    let saved;
    let didRename = false;
    try {
      if (b === 'running') {
        // 运行中只保存分组和备注（启动器不读这两项）
        const { patch } = buildPatch();
        const meta = {};
        for (const k of META) if (k in patch) meta[k] = patch[k];
        if (!Object.keys(meta).length) { noChanges(); return; }
        saved = await api.updateProfile(ctx.name, meta);
      } else {
        // 按种子生成的值还在路上：等它回来，保存的就是界面上显示的值
        if (needsSuggestion() && !suggestions.has(draft.seed)) {
          try { await fetchSuggestion(draft.seed); } catch (err) { if (!created) throw err; /* 新建：不传，由启动器按种子生成 */ }
        }
        if (s !== session) return;
        if (created) saved = await api.createProfile(createFields());
        else {
          const { patch, pending } = buildPatch();
          if (pending.length) throw new Error('CPU 线程或文字渲染参数还没有按新种子生成，请稍后再试。');
          const newName = draft.name !== ctx.name ? draft.name : null;
          if (!newName && !Object.keys(patch).length) {
            if (!launchAfter) { noChanges(); return; }
            saved = profile() || orig;
          } else {
            // 先改目录名，再按新名字保存其他修改
            if (newName) {
              saved = await api.renameProfile(ctx.name, newName);
              if (s !== session) return;
              renamed(saved);
              didRename = true;
            }
            if (Object.keys(patch).length) saved = await api.updateProfile(ctx.name, patch);
          }
        }
      }
    } catch (err) {
      if (s !== session) return;
      saving = false;
      if (didRename) {
        // 名字已经改了，只是其他修改没保存：列表换成新名字，留在编辑页重试
        Promise.resolve().then(() => api.listProfiles()).then((list) => FP.app.setProfiles(list)).catch(() => {});
        FP.app.notify(`已改名为「${ctx.name}」，但其他修改没有保存`, { sub: err?.message || String(err), type: 'warning', ms: 6000 });
      }
      if (err instanceof FP.ValidationError || (err && err.fields && typeof err.fields === 'object')) { applyServerErrors(err.fields); return; }
      rerender();
      if (!didRename) FP.app.notify('保存失败', { sub: err?.message || String(err), type: 'error', ms: 5000 });
      if (ctx.mode === 'edit') checkRunning();
      return;
    }
    if (s !== session) return;
    committed = true;
    try {
      await FP.app.afterSave(saved, { launchAfter, created });
    } catch (err) {
      // 已经写入；只是刷新列表等后续步骤失败，不能留在编辑页让人再保存一次
      FP.app.notify(created ? '已创建，但刷新列表失败' : '已保存，但刷新列表失败', { sub: err?.message || String(err), type: 'warning', ms: 5000 });
      if (FP.state.page === 'edit') FP.app.navigate('profiles', { force: true });
    } finally {
      if (s === session) { saving = false; if (FP.state.page !== 'edit') leave(); }
    }
  }

  async function newSeed() {
    try { return String(await api.randomSeed()); } catch (err) {
      FP.app.notify('无法生成随机种子', { sub: err?.message || String(err), type: 'error', ms: 5000 });
      return null;
    }
  }

  async function copyArgs() {
    const a = argsOf(model());
    if (a.blocked || !a.text) return;
    try { await navigator.clipboard.writeText(a.text); FP.app.notify('已复制启动参数'); }
    catch { FP.app.notify('复制失败', { sub: '没有剪贴板权限', type: 'error' }); }
  }

  /** 「检测端口」：只连 127.0.0.1，结果对应当时的协议和端口，改了就不再显示 */
  async function checkPort() {
    if (!draft || readOnly() || draft.netMode !== 'local' || portError(draft.proxyPort) || proxyCheck?.busy) return;
    const s = session, url = proxyUrl();
    proxyCheck = { url, busy: true, result: null, error: '' };
    soft();
    let next;
    try { next = { url, busy: false, result: await api.checkLocalProxy(url), error: '' }; } catch (err) {
      next = { url, busy: false, result: null, error: err?.fields ? Object.values(err.fields)[0] : err?.message || String(err) };
    }
    if (s !== session) return;
    proxyCheck = next;
    soft();
  }

  const canCheckExit = () => !!(exitKey() || typedProxy()) && !exitNow()?.busy && !errors.remoteProxyUser && !errors.remoteProxyPassword;
  /** 「检测代理」：经代理看出口。运行中的环境也能查（只读表单，不改什么）；结果对应当时填的代理 */
  async function checkExit() {
    if (!draft) return;
    splitHost();
    if (!exitKey() || !canCheckExit()) return;
    const s = session, key = exitKey(), turn = secretTurn;
    const target = draft.netMode === 'local' ? { localProxy: proxyUrl() } : { remoteProxy: remoteUrl(), remoteProxyUser: draft.remoteUser };
    if (ctx.mode === 'edit') target.name = ctx.name;
    // 没有输入新密码时不带这一项：启动器用这个环境已保存的密码
    if (draft.netMode === 'remote' && !keepsPassword()) target.remoteProxyPassword = draft.remoteUser ? draft.remotePassword : '';
    if (draft.netMode === 'remote' && draft.remotePassword) target.remoteProxyPassword = draft.remotePassword;
    // 上一次还没有结果、填的又改了：不等它
    exitCheck?.stop?.abort();
    const mine = exitCheck = { key, turn, busy: true, result: null, error: '', stop: new AbortController() };
    soft();
    let next;
    try { next = { result: await FP.proxy.check(target, { signal: mine.stop.signal }), error: '' }; } catch (err) {
      next = { result: null, error: err?.fields ? Object.values(err.fields)[0] : err?.message || String(err) };
    }
    if (s !== session || exitCheck !== mine) return;
    exitCheck = { ...next, key, turn, busy: false };
    // 检测的就是这个环境存着的代理时，启动器已经记下出口（exit.json）：列表里的跟着更新
    const p = next.result && profile();
    if (p && savedKey(p) === key) p.exit = Object.fromEntries(['ip', 'country', 'region', 'city', 'org', 'timezone', 'checkedAt'].map((k) => [k, next.result[k]]));
    soft();
  }
  /** 把一整行代理填进表单；只有“主机:端口”时账号密码不动 */
  function applyProxy(p) {
    draft.remoteScheme = p.scheme || draft.remoteScheme;
    draft.remoteHost = p.host;
    draft.remotePort = String(p.port);
    mark('localProxy');
    mark('remoteProxy');
    if (p.user) {
      Object.assign(draft, { remoteUser: p.user, remotePassword: p.password, remoteClear: !p.password });
      secretTurn++;
      mark('remoteProxyUser');
      mark('remoteProxyPassword');
    }
    // 写进现有的输入框，不重画：焦点、正在进行的点击都不受影响
    for (const f of ['remoteScheme', 'remoteHost', 'remotePort', 'remoteUser', 'remotePassword']) {
      const el = $(`.edit [data-f="${f}"]`);
      if (el && el.value !== draft[f]) el.value = draft[f];
    }
    soft();
  }
  /** 主机框里是手打的“主机:端口”或整行代理：拆开填进各个框 */
  function splitHost() {
    const p = draft && !readOnly() && typedProxy();
    if (p) applyProxy(p);
  }
  /** 离开编辑页：还没有结果的检测不等了；输入过的密码不留着（正在保存时等存完） */
  function leave() {
    exitCheck?.stop?.abort();
    exitCheck = null;
    if (draft && !saving) draft.remotePassword = '';
  }

  function toggleCard(t) {
    const id = t.dataset.cardId;
    if (open.has(id)) open.delete(id); else open.add(id);
    t.closest('.sexp')?.classList.toggle('is-open', open.has(id));
    t.setAttribute('aria-expanded', String(open.has(id)));
  }

  function onRadio(group, value) {
    if (group === 'canvas') { draft.canvas = value === 'noise' ? 'noise' : 'natural'; mark('canvas'); return; }
    if (group === 'gpu') { draft.gpu = value === 'seed' ? 'seed' : 'real'; mark('gpu'); return; }
    if (group === 'fullVersion') { draft.fullVersion = value === 'seed' ? 'seed' : 'engine'; mark('fullVersion'); return; }
    if (group === 'netMode') {
      draft.netMode = NET_MODES.includes(value) ? value : 'system';
      mark('localProxy');
      for (const k of ['remoteProxy', 'remoteProxyUser', 'remoteProxyPassword']) delete serverErrors[k]; // 账号的无效原值要改过才算处理了
      return;
    }
    if (group === 'cpuMode') {
      if (value === 'custom' && draft.hardwareConcurrency == null) {
        draft.hardwareConcurrency = cpuValue() ?? suggestion()?.hardwareConcurrency ?? derived.hardwareConcurrency ?? 8;
      }
      draft.cpuMode = value;
      touched.cpu = true;
      mark('hardwareConcurrency');
    } else if (group === 'textMode') {
      if (value === 'custom' && (draft.textContrast == null || draft.textGamma == null)) {
        const t = textValue();
        draft.textContrast = t?.c ?? suggestion()?.textContrast ?? derived.textContrast ?? STAND_IN.textContrast;
        draft.textGamma = t?.g ?? suggestion()?.textGamma ?? derived.textGamma ?? STAND_IN.textGamma;
      }
      draft.textMode = value;
      touched.text = true;
      mark('text');
    } else if (group === 'memMode') {
      if (value === 'custom' && draft.deviceMemory == null) draft.deviceMemory = finite(machine()?.memoryBucket) ?? 8;
      draft.memMode = value;
      mark('deviceMemory');
      return;
    }
    scheduleSuggestion(0);
  }

  // ---------- 运行状态 ----------
  /** 回到窗口时问一次启动器：用户多半刚关掉（或打开）了这个环境的浏览器 */
  async function checkRunning() {
    if (FP.state.page !== 'edit' || !ctx || ctx.mode !== 'edit' || typeof api.listRunning !== 'function') return;
    const s = session;
    let names;
    try { names = await api.listRunning(); } catch { return; }
    const p = profile();
    if (s !== session || !p || !Array.isArray(names)) return;
    const running = names.includes(p.name);
    if (!!p.running === running) return;
    p.running = running;
    FP.app.renderNav?.();
    refresh();
  }
  window.addEventListener('focus', checkRunning);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) checkRunning(); });
  // 列表数据、概览或这个环境的运行状态在别处更新后，表单跟着刷新（只比较引用）；
  // 只读（运行中）时另外每隔几秒问一次启动器，关掉浏览器窗口后这里自动变成可编辑
  let lastRunCheck = 0;
  setInterval(() => {
    if (FP.state.page !== 'edit' || !ctx || !draft || saving || !$('#edit-scroll')) return;
    if (readOnly() && !document.hidden && Date.now() - lastRunCheck > 4000) { lastRunCheck = Date.now(); checkRunning(); }
    const now = snapshot();
    if (now.overview === seen.overview && now.profiles === seen.profiles && now.running === seen.running) return;
    if (ctx.mode === 'create' && !touched.name && now.profiles !== seen.profiles) draft.name = suggestName();
    rerender();
  }, 1000);

  // ---------- 事件（委托在 #content 上） ----------
  const content = $('#content');
  content.addEventListener('click', async (e) => {
    if (FP.state.page !== 'edit' || !ctx) return;
    const rb = e.target.closest?.('input[data-radio]');
    if (rb) { confirmRadio(rb); return; }
    const t = e.target.closest('[data-ed]');
    if (!t || t.disabled) return;
    const act = t.dataset.ed;
    if (act === 'back' || act === 'cancel') { FP.app.navigate('profiles'); return; }
    if (act === 'toggle-card') { toggleCard(t); return; }
    if (act === 'copy-args') { copyArgs(); return; }
    if (act === 'save' || act === 'save-launch') { save(act === 'save-launch'); return; }
    if (act === 'check-exit') { checkExit(); return; }
    if (!draft || readOnly()) return;
    const s = session;
    if (act === 'platform') { draft.platform = t.dataset.value; mark('platform'); }
    else if (act === 'tz') { draft.timezone = t.dataset.value; mark('timezone'); }
    else if (act === 'check-port') { checkPort(); return; }
    else if (act === 'clear-password') { draft.remoteClear = true; secretTurn++; mark('localProxy'); mark('remoteProxyPassword'); }
    else if (act === 'use-type') { draft.remoteScheme = FP.PROXY_LABEL[t.dataset.value] ? t.dataset.value : draft.remoteScheme; mark('localProxy'); refresh(); checkExit(); return; }
    else if (act === 'use-exit-zone') {
      const x = currentExit();
      if (!x?.timezone) return;
      draft.timezone = x.timezone;
      mark('timezone');
      FP.app.notify(`时区已改成${FP.city(x.timezone)}`, { sub: '保存后生效', type: 'info', ms: 1800 });
    } else if (act === 'use-exit-lang') {
      const lang = FP.langOfCountry(currentExit()?.country);
      if (!lang) return;
      draft.lang = lang;
      draft.langMode = FP.LANGS[lang] ? 'list' : 'custom';
      mark('lang');
      FP.app.notify(`语言已改成${FP.langLabel(lang)}`, { sub: '保存后生效', type: 'info', ms: 1800 });
    }
    else if (act === 'random-seed') {
      const seed = await newSeed();
      if (seed == null || s !== session) return;
      setSeed(seed, 0);
    } else if (act === 'randomize') {
      const seed = await newSeed();
      if (seed == null || s !== session) return;
      touched.cpu = false;
      touched.text = false;
      draft.cpuMode = 'auto';
      draft.textMode = 'auto';
      draft.hardwareConcurrency = draft.textContrast = draft.textGamma = null;
      setSeed(seed, 0);
      refresh();
      FP.app.notify(reseedSentence().replace(/。$/, ''), { type: 'info', ms: 2400 });
      return;
    } else return;
    refresh();
  });

  content.addEventListener('keydown', (e) => {
    if (FP.state.page !== 'edit' || !ctx) return;
    const t = e.target.closest?.('[data-ed="toggle-card"]');
    if (t && e.target === t && (e.key === 'Enter' || e.key === ' ') && !(e.ctrlKey || e.metaKey)) { e.preventDefault(); toggleCard(t); }
    // 端口框里按 Enter 直接检测
    if (e.key === 'Enter' && !(e.ctrlKey || e.metaKey) && e.target.dataset?.f === 'proxyPort' && !e.isComposing) { e.preventDefault(); checkPort(); }
    // 代理的输入框里按 Enter 检测代理
    if (e.key === 'Enter' && !(e.ctrlKey || e.metaKey) && /^remote/.test(e.target.dataset?.f || '') && !e.isComposing) { e.preventDefault(); checkExit(); }
  });

  /** 整行代理粘贴到主机框：拆开填好 */
  content.addEventListener('paste', (e) => {
    if (FP.state.page !== 'edit' || !draft || readOnly() || e.target.dataset?.f !== 'remoteHost') return;
    const p = FP.rules.parseProxyText(e.clipboardData?.getData('text'));
    if (!p) return; // 只是主机名：照常粘贴
    e.preventDefault();
    applyProxy(p);
    if (p.user) checkExit();
  });
  // 手打的“主机:端口”或整行：离开主机框时拆开。窗口失去焦点（activeElement 不变）不算离开，可能是去别处看剩下的
  content.addEventListener('focusout', (e) => {
    if (FP.state.page === 'edit' && !drawing && e.target.dataset?.f === 'remoteHost' && document.activeElement !== e.target) splitHost();
  });

  // Ctrl+Enter 保存：与「保存」按钮同一个条件（保存中、出错、只读时不响应），确认框打开时也不响应
  document.addEventListener('keydown', (e) => {
    if (FP.state.page !== 'edit' || !ctx || e.key !== 'Enter' || !(e.ctrlKey || e.metaKey) || e.isComposing) return;
    if ($('#dialog-root')?.children.length) return;
    e.preventDefault();
    const btn = $('#edit-foot [data-ed="save"]');
    if (!saving && btn && !btn.disabled) save(false);
  });

  content.addEventListener('input', (e) => {
    if (FP.state.page !== 'edit' || !ctx || !draft) return;
    const t = e.target, f = t.dataset.f;
    // 分组、备注运行中也能改
    if (f === 'group' || f === 'note') {
      if (metaReadOnly()) return;
      draft[f] = t.value;
      mark(f);
      soft();
      return;
    }
    if (readOnly()) return;
    if (f === 'name') { draft.name = t.value; touched.name = true; mark('name'); soft(); }
    else if (f === 'seed') { setSeed(t.value.trim(), 300); rerender(); }
    else if (f === 'timezone') { draft.timezone = t.value; mark('timezone'); soft(); }
    else if (f === 'langCustom') { draft.lang = t.value; mark('lang'); soft(); }
    else if (f === 'proxyPort') { draft.proxyPort = t.value.trim(); mark('localProxy'); soft(); }
    else if (f === 'remoteHost' || f === 'remotePort' || f === 'remoteUser' || f === 'remotePassword') {
      draft[f] = f === 'remotePassword' ? t.value : t.value.trim();
      if (f === 'remotePassword') secretTurn++;
      mark('localProxy');
      mark({ remoteUser: 'remoteProxyUser', remotePassword: 'remoteProxyPassword' }[f] || 'remoteProxy');
      soft();
    }
    else if (f === 'textContrast' || f === 'textGamma') {
      draft[f] = Number(t.value);
      touched.text = true;
      mark('text');
      const [lo, hi] = f === 'textContrast' ? [0.4, 1] : [1.2, 2.2];
      t.style.setProperty('--p', pct(draft[f], lo, hi));
      t.setAttribute('aria-valuetext', num(draft[f]));
      const val = $(`.edit [data-val="${f}"]`);
      if (val) val.textContent = f2(draft[f]);
      soft();
    }
  });

  content.addEventListener('change', (e) => {
    if (FP.state.page !== 'edit' || !ctx || !draft || drawing || readOnly()) return;
    const t = e.target;
    if (t.dataset.radio) { onRadio(t.dataset.radio, t.value); rerender(); return; }
    const f = t.dataset.f;
    if (f === 'brand' || f === 'engine') { draft[f] = t.value; mark(f); }
    else if (f === 'lang') {
      if (t.value === CUSTOM_LANG) draft.langMode = 'custom';
      else { draft.langMode = 'list'; draft.lang = t.value; }
      mark('lang');
    } else if (f === 'proxyScheme') { draft.proxyScheme = t.value === 'socks5' ? 'socks5' : 'http'; mark('localProxy'); }
    else if (f === 'remoteScheme') { draft.remoteScheme = FP.PROXY_LABEL[t.value] ? t.value : 'http'; mark('localProxy'); mark('remoteProxy'); }
    else if (f === 'hardwareConcurrency') { draft.hardwareConcurrency = finite(t.value); touched.cpu = true; mark(f); }
    else if (f === 'deviceMemory') { draft.deviceMemory = finite(t.value); mark(f); }
    else return; // 文本框（时区、端口等）在 input 里已经处理；失去焦点时不整页重画，免得吞掉正在进行的点击
    rerender();
  });

  FP.editor = {
    start, render, mounted, leave,
    isDirty() {
      if (!ctx || !draft || committed) return false;
      if (ctx.mode === 'create') return changed;
      const { patch, pending } = buildPatch();
      return draft.name !== ctx.name || Object.keys(patch).length > 0 || pending.length > 0;
    },
  };
})();
