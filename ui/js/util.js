/*
 * 通用工具：转义、格式化、时区；以及与 fp.ps1 一致的生效值、启动参数、网络提醒和环境提醒。
 * 跟内核有关的取值（自然模式、Canvas 开关、完整版本号）按环境实际用的内核算：配置里固定了 engine 就用它，
 * 否则用启动器自动选出的当前内核（overview.engine）。
 * 名单数据（getChoices）和内核目录（listEngines）由 FP.loadChoices() / FP.loadEngines() 读一次，存进 FP.state.choices / FP.state.engines，
 * notices / launchArgs 等函数省略对应参数时就用它们。
 */
(function () {
  'use strict';
  const FP = window.FP;

  const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  /** 所有拼进 HTML 的动态文本都必须经过它（环境名、配置值、本机信息等） */
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => ESC[c]);

  /**
   * 最多两位小数，与 fp.ps1 Format-Number（.NET Framework 的 ToString('0.##')）逐字相同：先取 15 位有效数字的十进制写法，
   * 再在第二位小数处四舍五入（远离零），去掉末尾的 0。例如 1.005 → '1.01'、0.285 → '0.29'（Math.round(n * 100) 会少 0.01）。
   * 不是有限数字时返回 '—'，不会出现 NaN。
   */
  const num = (v) => {
    const n = typeof v === 'number' ? v : typeof v === 'string' && v.trim() ? Number(v) : NaN;
    if (!Number.isFinite(n)) return '—';
    const abs = Math.abs(n);
    if (abs >= 1e15) return String(n);
    // 小于 1e-6 时 toPrecision 用指数写法；这么小的数在两位小数处都是 0
    const [whole, frac = ''] = abs < 1e-6 ? ['0', ''] : abs.toPrecision(15).split('.');
    let cents = Number(whole) * 100 + Number((frac + '00').slice(0, 2));
    if (Number(frac[2] || '0') >= 5) cents += 1;
    const rest = cents % 100;
    const text = `${Math.floor(cents / 100)}${rest ? `.${String(rest).padStart(2, '0').replace(/0$/, '')}` : ''}`;
    return n < 0 && cents ? `-${text}` : text;
  };
  /** 固定两位小数（列表、窗格和编辑页显示文字参数时对齐用）：取值与 num() 相同（也就是启动参数里的值），只补齐末尾的 0 */
  const num2 = (v) => {
    const s = num(v);
    if (s === '—' || /e/i.test(s)) return s;
    const [whole, frac = ''] = s.split('.');
    return `${whole}.${frac.padEnd(2, '0')}`;
  };

  // 常用时区（编辑页的快捷选项和旧版下拉框都来自这里；data/timezones.txt 必须包含全部 25 个）
  const CITY = {
    'America/New_York': '纽约', 'America/Chicago': '芝加哥', 'America/Denver': '丹佛', 'America/Los_Angeles': '洛杉矶',
    'America/Toronto': '多伦多', 'America/Vancouver': '温哥华', 'America/Sao_Paulo': '圣保罗', 'America/Mexico_City': '墨西哥城',
    'Europe/London': '伦敦', 'Europe/Paris': '巴黎', 'Europe/Berlin': '柏林', 'Europe/Amsterdam': '阿姆斯特丹',
    'Europe/Madrid': '马德里', 'Europe/Moscow': '莫斯科', 'Asia/Tokyo': '东京', 'Asia/Seoul': '首尔',
    'Asia/Singapore': '新加坡', 'Asia/Hong_Kong': '香港', 'Asia/Taipei': '台北', 'Asia/Shanghai': '上海',
    'Asia/Dubai': '迪拜', 'Asia/Kolkata': '加尔各答', 'Australia/Sydney': '悉尼', 'Pacific/Auckland': '奥克兰', 'UTC': 'UTC',
  };
  // 其他常见时区的中文名（只用于显示）
  const CITY_MORE = {
    'Asia/Calcutta': '加尔各答', 'Asia/Bangkok': '曼谷', 'Asia/Jakarta': '雅加达', 'Asia/Manila': '马尼拉',
    'Asia/Kuala_Lumpur': '吉隆坡', 'Asia/Saigon': '胡志明市', 'Asia/Ho_Chi_Minh': '胡志明市', 'Asia/Karachi': '卡拉奇',
    'Asia/Dhaka': '达卡', 'Asia/Riyadh': '利雅得', 'Asia/Tehran': '德黑兰', 'Asia/Jerusalem': '耶路撒冷',
    'Asia/Macau': '澳门', 'Asia/Ulaanbaatar': '乌兰巴托', 'Asia/Katmandu': '加德满都', 'Asia/Kathmandu': '加德满都',
    'Asia/Rangoon': '仰光', 'Asia/Yangon': '仰光', 'Europe/Rome': '罗马', 'Europe/Istanbul': '伊斯坦布尔',
    'Europe/Kiev': '基辅', 'Europe/Kyiv': '基辅', 'Europe/Warsaw': '华沙', 'Europe/Stockholm': '斯德哥尔摩',
    'Europe/Zurich': '苏黎世', 'Europe/Dublin': '都柏林', 'Europe/Lisbon': '里斯本', 'Europe/Vienna': '维也纳',
    'Europe/Brussels': '布鲁塞尔', 'Europe/Prague': '布拉格', 'Europe/Athens': '雅典', 'Europe/Helsinki': '赫尔辛基',
    'America/Phoenix': '凤凰城', 'America/Anchorage': '安克雷奇', 'Pacific/Honolulu': '檀香山', 'America/Bogota': '波哥大',
    'America/Lima': '利马', 'America/Buenos_Aires': '布宜诺斯艾利斯', 'America/Santiago': '圣地亚哥', 'America/Halifax': '哈利法克斯',
    'America/Edmonton': '埃德蒙顿', 'America/Winnipeg': '温尼伯', 'Africa/Cairo': '开罗', 'Africa/Johannesburg': '约翰内斯堡',
    'Africa/Lagos': '拉各斯', 'Africa/Nairobi': '内罗毕', 'Australia/Melbourne': '墨尔本', 'Australia/Perth': '珀斯',
    'Australia/Brisbane': '布里斯班', 'Australia/Adelaide': '阿德莱德', 'US/Eastern': '美国东部', 'US/Central': '美国中部',
    'US/Mountain': '美国山地', 'US/Pacific': '美国太平洋', 'Etc/UTC': 'UTC',
  };
  const TIMEZONES = Object.keys(CITY);
  const TZ_PRESETS = ['America/New_York', 'America/Los_Angeles', 'Asia/Tokyo', 'Europe/London', 'Asia/Singapore'];

  // 常用语言（编辑页的语言列表；其他写法用“自定义”）。都能在 150 内核的语言包里找到
  const LANGS = {
    'en-US': '英语（美国）', 'en-GB': '英语（英国）', 'en-CA': '英语（加拿大）', 'en-AU': '英语（澳大利亚）',
    'ja-JP': '日语', 'ko-KR': '韩语', 'de-DE': '德语', 'fr-FR': '法语', 'es-ES': '西班牙语', 'pt-BR': '葡萄牙语（巴西）',
    'zh-CN': '简体中文', 'zh-TW': '繁体中文', 'ru-RU': '俄语', 'it-IT': '意大利语', 'nl-NL': '荷兰语',
    'zh-HK': '繁体中文（香港）', 'es-MX': '西班牙语（墨西哥）', 'pt-PT': '葡萄牙语（葡萄牙）', 'pl-PL': '波兰语',
    'tr-TR': '土耳其语', 'vi-VN': '越南语', 'th-TH': '泰语', 'id-ID': '印尼语', 'sv-SE': '瑞典语', 'uk-UA': '乌克兰语',
  };

  /** 平台显示名；'' 表示不传 --fingerprint-platform，由内核按本机给出 */
  const PLATFORM = {
    windows: { label: 'Windows', icon: 'windows' },
    macos: { label: 'macOS', icon: 'apple' },
    linux: { label: 'Linux', icon: 'linux' },
    '': { label: '本机', icon: 'system' },
  };

  /** 在 Windows 上伪装 macOS / Linux 时网页仍能看到的破绽（150.0.7871.186 实测，换启动参数消除不了） */
  const CROSS_TELLS = {
    macos: [
      'WebGPU：适配器报本机显卡，和 WebGL 的 Apple 档案对不上',
      '触控：触点数跟随本机，本机有触屏时就和 Mac 对不上',
      '系统字体：菜单、状态栏等系统字体报 Segoe UI',
      '字体集合：能看到 Segoe UI、Calibri 等 Windows 字体，看不到 Helvetica Neue、PingFang 等 Mac 字体',
      '语音：只有 Windows 的 Microsoft 语音',
    ],
    linux: [
      'WebGPU：适配器报本机显卡；WebGL 也不伪装，渲染器名带 Direct3D11',
      '触控：触点数跟随本机',
      '系统字体：菜单、状态栏等系统字体报 Segoe UI',
      '字体集合：能看到 Segoe UI、Calibri 等 Windows 字体',
      '语音：只有 Windows 的 Microsoft 语音',
    ],
  };

  const timeFmt = new Map();
  function localTime(tz, date = new Date()) {
    try {
      if (!timeFmt.has(tz)) {
        timeFmt.set(tz, new Intl.DateTimeFormat('zh-CN', { timeZone: tz, hour: '2-digit', minute: '2-digit', hour12: false }));
      }
      return timeFmt.get(tz).format(date);
    } catch { return '--:--'; }
  }
  const offsetFmt = new Map();
  function utcOffset(tz, date = new Date()) {
    try {
      if (!offsetFmt.has(tz)) offsetFmt.set(tz, new Intl.DateTimeFormat('en-US', { timeZone: tz, timeZoneName: 'shortOffset' }));
      const part = offsetFmt.get(tz).formatToParts(date).find((p) => p.type === 'timeZoneName');
      return part ? part.value.replace('GMT', 'UTC') : '';
    } catch { return ''; }
  }
  /** 时区的城市名；Etc/GMT+5 这类按实际偏移显示（它是 UTC−5，名字里的符号是反的） */
  function city(tz) {
    const s = String(tz ?? '');
    if (CITY[s]) return CITY[s];
    if (CITY_MORE[s]) return CITY_MORE[s];
    if (s.startsWith('Etc/')) return utcOffset(s) || s;
    return s.split('/').pop().replace(/_/g, ' ');
  }
  const langLabel = (l) => LANGS[l] || l;

  /** 两个时区全年里有没有不同的时候：比冬天和夏天的偏移（America/Toronto 和 America/New_York 算相同，凤凰城和丹佛不同） */
  function zonesDiffer(a, b) {
    const year = new Date().getUTCFullYear();
    return [0, 6].some((month) => { const d = new Date(Date.UTC(year, month, 1)); return utcOffset(a, d) !== utcOffset(b, d); });
  }

  // ---------- 代理的出口（checkProxy 的结果、环境的 exit） ----------
  let regions = null;
  try { regions = new Intl.DisplayNames(['zh-CN'], { type: 'region' }); } catch { /* 只影响国家的中文名 */ }
  /** 国家 / 地区代码（两个大写字母）的中文名，例如 US → 美国 */
  function countryName(code) {
    if (!/^[A-Z]{2}$/.test(String(code || ''))) return '';
    try { return regions?.of(code) || code; } catch { return code; }
  }
  /** 出口的位置，例如“美国 纽约州 Newark”；什么都没有时为 '' */
  const exitPlace = (x) => [countryName(x?.country), x?.region && x.region !== x.city ? x.region : '', x?.city].filter(Boolean).join(' ');
  // 各国 / 地区的浏览器最常见的语言：语言 → 国家代码。只收内核有语言包的语言
  const LANG_COUNTRIES = {
    en: 'US GB CA AU NZ IE SG IN ZA PH NG KE GH PK LK JM TT MT', zh: 'CN TW HK', ja: 'JP', ko: 'KR', de: 'DE AT CH LI', fr: 'FR BE LU MC CI SN CM',
    es: 'ES MX AR CL CO PE VE EC UY PY BO CR PA DO GT HN NI SV PR CU', pt: 'BR PT AO MZ', it: 'IT SM', nl: 'NL', ru: 'RU BY KZ KG', uk: 'UA', pl: 'PL', cs: 'CZ', sk: 'SK',
    hu: 'HU', ro: 'RO MD', bg: 'BG', el: 'GR CY', tr: 'TR', he: 'IL', ar: 'SA AE EG IQ JO KW LB QA BH OM MA DZ TN LY YE', th: 'TH', vi: 'VN', id: 'ID', ms: 'MY', sv: 'SE',
    nb: 'NO', da: 'DK', fi: 'FI', et: 'EE', lv: 'LV', lt: 'LT', hr: 'HR', sr: 'RS', sl: 'SI', bn: 'BD',
  };
  const COUNTRY_LANG = new Map(Object.entries(LANG_COUNTRIES).flatMap(([lang, list]) => list.split(' ').map((c) => [c, `${lang}-${c}`])));
  COUNTRY_LANG.set('MO', 'zh-HK');
  /** 出口所在国家 / 地区最常见的语言；不知道、或内核没有它的语言包时为 '' */
  function langOfCountry(code, locales = FP.state?.choices?.locales) {
    const lang = COUNTRY_LANG.get(code) || '';
    return lang && !FP.rules.lang(lang, locales) ? lang : '';
  }

  const rtf = new Intl.RelativeTimeFormat('zh-CN', { numeric: 'auto' });
  /** 相对时间；没有时间戳（null = 未知）时返回 '—' */
  function relTime(ts) {
    const t = Number(ts);
    if (ts == null || ts === '' || !Number.isFinite(t) || t <= 0) return '—';
    const diff = (t - Date.now()) / 1000;
    const abs = Math.abs(diff);
    if (abs < 45) return '刚刚';
    if (abs < 3600) return rtf.format(Math.round(diff / 60), 'minute');
    if (abs < 86400) return rtf.format(Math.round(diff / 3600), 'hour');
    if (abs < 86400 * 30) return rtf.format(Math.round(diff / 86400), 'day');
    return new Date(t).toLocaleDateString('zh-CN');
  }

  // ---------- 与 fp.ps1 一致的取值规则 ----------
  /** Test-NumberInRange：数字或数字文本、在范围内才有效；返回数值或 null */
  const NUM_TEXT = /^\s*[+-]?(\d+\.?\d*|\.\d+)(e[+-]?\d+)?\s*$/i;
  function numIn(v, lo, hi) {
    const n = typeof v === 'number' ? v : typeof v === 'string' && NUM_TEXT.test(v) ? Number(v) : NaN;
    return Number.isFinite(n) && n >= lo && n <= hi ? n : null;
  }
  const finite = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  /** PowerShell 的 [int]：四舍六入五成双 */
  const toInt = (n) => { const r = Math.round(n); return Math.abs(n % 1) === 0.5 && r % 2 ? r - 1 : r; };
  /** fp.ps1 启动时把字符串平台转小写；缺失为 ''。非字符串的值原样转成文本（fp.ps1 会拒绝启动） */
  const platformOf = (v) => (v == null ? '' : String(v).toLowerCase());
  /** fp.ps1 用 -eq 'noise' 比较，不分大小写 */
  const isNoise = (v) => typeof v === 'string' && v.toLowerCase() === 'noise';
  const validSeed = (v) => !FP.rules.seed(v);
  const has = (o, k) => Object.prototype.hasOwnProperty.call(o, k);

  // ---------- 内核 ----------
  /** 启动器认识的内核（Resolve-FpEngine）：只有隐私内核有自然模式；原版内核关掉 Canvas 伪装（base 为它固定的 --disable-spoofing 值） */
  const ENGINES = {
    'chromium-privacy-150': { label: '150 隐私内核', naturalMode: true, base: '' },
    'chromium-canvas-font-fixed-150': { label: '150 修复内核（Canvas + CJK 字体）', naturalMode: false, base: '' },
    'chromium-canvas-fixed-150': { label: '150 修复内核（Canvas）', naturalMode: false, base: '' },
    chromium: { label: '原版内核（Canvas 伪装禁用）', naturalMode: false, base: 'canvas' },
  };
  const engineListOf = (v) => (Array.isArray(v) ? v : Array.isArray(v?.engines) ? v.engines : []);
  /** 内核显示名：优先用 listEngines 给的名称 */
  function engineLabel(id, engines = FP.state?.engines) {
    const e = engineListOf(engines).find((x) => x && x.id === id);
    return e?.label || ENGINES[id]?.label || String(id ?? '');
  }

  /**
   * 环境实际用的内核（fp.ps1 Resolve-FpEngine）：配置里固定了 engine 就用它（不存在时启动器拒绝打开，不会回退），
   * 否则用自动选出的当前内核 overview.engine。engines 为 listEngines() 的结果（省略时取 FP.state.engines），
   * 只用来取固定内核的版本、是否存在、名称和验证状态；能力按内核 id 判断。
   * 返回 { id, pinned, naturalMode, base, version, exists, label, check }；没有可用内核时为 null。
   * 固定内核没有列表数据时，版本按当前内核的版本算（同一安装目录的内核都由同一个原版构建）。
   */
  function resolveEngine(p, overview, engines = FP.state?.engines) {
    const pin = typeof p?.engine === 'string' ? p.engine : '';
    const auto = overview?.engine || null;
    if (pin && has(ENGINES, pin)) {
      const e = engineListOf(engines).find((x) => x && x.id === pin);
      return {
        id: pin, pinned: true, naturalMode: ENGINES[pin].naturalMode, base: ENGINES[pin].base,
        version: e ? e.version || null : auto?.version || null,
        exists: e ? !!e.exists : auto?.id === pin ? true : null,
        label: e?.label || ENGINES[pin].label, check: e ? e.check ?? null : null,
      };
    }
    if (!auto) return null;
    const known = ENGINES[auto.id];
    const e = engineListOf(engines).find((x) => x && x.id === auto.id);
    return {
      id: auto.id, pinned: false, naturalMode: !!auto.naturalMode, base: known ? known.base : auto.naturalMode ? '' : 'canvas',
      version: auto.version || e?.version || null, exists: true, label: auto.label || known?.label || auto.id, check: e ? e.check ?? null : null,
    };
  }
  const engineNatural = (p, overview, engines) => !!resolveEngine(p, overview, engines)?.naturalMode;

  /** 该环境 Canvas / 音频 / ClientRects 是否为自然模式（隐私内核且不是 noise）。第二个参数可以是 overview 或旧写法的 engine */
  const isNatural = (p, o, engines) => (o && 'naturalMode' in o && !('engine' in o)
    ? !!o.naturalMode && !isNoise(p?.canvas) : engineNatural(p, o, engines) && !isNoise(p?.canvas));

  // ---------- 显卡档案 ----------
  // 内核按种子从静态表里选 WebGL 渲染器（data/gpu_profiles_150.json；150.0.7871.186 逐条实测）。WebGPU 从不伪装。
  const GPU_WIN = [
    ['intel', 'ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x000046A6) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['intel', 'ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x0000A7A0) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['intel', 'ANGLE (Intel, Intel(R) Iris(R) Xe Graphics (0x00009A49) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['amd', 'ANGLE (AMD, AMD Radeon(TM) Graphics (0x00001638) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['amd', 'ANGLE (AMD, AMD Radeon 780M Graphics (0x00001900) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['nvidia', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU (0x000028E0) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['nvidia', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 Laptop GPU (0x000028A0) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['nvidia', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 Laptop GPU (0x00002560) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['nvidia', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3060 (0x00002504) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['nvidia', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 4060 (0x00002882) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['nvidia', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 3050 Laptop GPU (0x000025E2) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['nvidia', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 5060 Ti (0x00002D04) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
    ['nvidia', 'ANGLE (NVIDIA, NVIDIA GeForce RTX 5060 (0x00002D05) Direct3D11 vs_5_0 ps_5_0, D3D11)'],
  ];
  const GPU_MAC = ['Apple M4', 'Apple M3', 'Apple M5', 'Apple M1', 'Apple M2', 'Apple M4 Pro']
    .map((m) => ['apple', `ANGLE (Apple, ANGLE Metal Renderer: ${m}, Unspecified Version)`]);
  const VENDOR = { intel: 'Intel', amd: 'AMD', nvidia: 'NVIDIA', apple: 'Apple' };

  /** 渲染器名的简称：去掉 ANGLE 外壳和 (R) / (TM)，设备号只留有效位，例如 Intel Iris Xe Graphics (46A6) */
  function gpuLabel(renderer) {
    const s = String(renderer || '');
    let m = /^ANGLE \([^,]+, (.+?) \(0x0*([0-9A-Fa-f]+)\) Direct3D/.exec(s);
    if (m) return `${m[1].replace(/\((R|TM)\)/g, '').replace(/\s+/g, ' ').trim()} (${m[2].toUpperCase()})`;
    m = /Metal Renderer: ([^,]+)/.exec(s);
    return m ? m[1].trim() : s;
  }
  /**
   * 种子对应的 WebGL 档案（fp.ps1 Get-FpGpuProfile）：windows 或不指定平台取 13 条里的第 seed % 13 条，
   * macOS 取 6 条里的 seed % 6；Linux（内核不伪装）和无效种子为 null。
   * 返回 { index, vendor（intel | amd | nvidia | apple）, vendorLabel, webglVendor, renderer, label }。
   */
  function gpuProfile(seed, platform) {
    if (!validSeed(seed)) return null;
    const pl = platformOf(platform);
    const table = pl === 'macos' ? GPU_MAC : pl === 'windows' || pl === '' ? GPU_WIN : null;
    if (!table) return null;
    const index = Number(BigInt(String(seed)) % BigInt(table.length));
    const [vendor, renderer] = table[index];
    return { index, vendor, vendorLabel: VENDOR[vendor], webglVendor: `Google Inc. (${VENDOR[vendor]})`, renderer, label: gpuLabel(renderer) };
  }

  const PCI_VENDOR = { '10de': 'nvidia', '1002': 'amd', '1022': 'amd', '8086': 'intel', '106b': 'apple' };
  /** 显卡的厂商：先看 PNP 设备号里的 VEN_xxxx，再看名称；认不出（虚拟显示器、远程桌面适配器等）为 '' */
  function gpuVendorOf(g) {
    const id = /VEN_([0-9A-F]{4})/i.exec(String(g?.pnpDeviceId || ''));
    if (id && PCI_VENDOR[id[1].toLowerCase()]) return PCI_VENDOR[id[1].toLowerCase()];
    const n = String(g?.name || '');
    if (/nvidia|geforce|quadro|\brtx\b|\bgtx\b/i.test(n)) return 'nvidia';
    if (/\bamd\b|radeon/i.test(n)) return 'amd';
    if (/intel/i.test(n)) return 'intel';
    return '';
  }
  /** 本机显卡（getOverview().machine.gpus）：[{ name, vendor, vendorLabel }]，只留认得厂商的 */
  function hostGpus(overview) {
    const list = Array.isArray(overview?.machine?.gpus) ? overview.machine.gpus : [];
    return list.map((g) => ({ name: String(g?.name || '').trim(), vendor: gpuVendorOf(g) }))
      .filter((g) => g.vendor).map((g) => ({ ...g, vendorLabel: VENDOR[g.vendor] }));
  }
  /**
   * 档案和本机显卡比厂商：'same'（本机认得厂商的显卡全部与档案同厂商）| 'maybe'（本机有不止一家厂商的显卡，其中有与档案相同的：
   * Windows 上 WebGPU 只报浏览器正在用的那一块，不随 powerPreference 改变，与档案可能相同也可能不同）|
   * 'differ'（没有一块与档案同厂商）| 'unknown'（读不到本机显卡）
   */
  function gpuMatch(profile, overview) {
    const host = hostGpus(overview);
    if (!profile || !host.length) return 'unknown';
    const same = host.filter((g) => g.vendor === profile.vendor).length;
    return !same ? 'differ' : same === host.length ? 'same' : 'maybe';
  }

  // ---------- 生效值 ----------
  /**
   * 环境实际生效的值。保存的有效值优先，缺失或无效时用启动器按种子派生的值（p.derived）；从不返回 NaN。
   * platform 为转小写后的保存值或 ''；hardwareConcurrency 对 macOS 为 null，没保存时只有所用内核是隐私内核（自然模式）
   * 才按种子派生（启动器只给它传 --fingerprint-hardware-concurrency），其他内核为 null（由内核决定）；
   * natural = 所用内核是隐私内核且不是噪声模式；memory = 保存的 deviceMemory，否则隐私内核下为本机档位
   * （与 fp.ps1 一致，噪声模式的环境同样传本机档位），都没有时为 null。另有：
   *   engine        resolveEngine 的结果（固定 / 自动、版本、是否存在）或 null
   *   gpu           'real' | 'seed'（缺失 = seed）
   *   webgl         gpu 为 seed 时内核报的档案（gpuProfile），真实显卡或 Linux 为 null
   *   fullVersion   'engine' | 'seed'（缺失 = seed）
   *   brandVersion  传给 --fingerprint-brand-version 的值：只有 fullVersion 为 engine 且品牌为 Chrome 时有，取不到内核版本时为 null
   *   localProxy    有效的本机代理地址，没有为 ''；proxyPort 为它的端口或 null
   *   remote        自己的代理 { url, scheme, host, port, user, key }，没有（或地址无效）时为 null；key 相同就是同一个代理的同一个账号
   *   requireProxy  没有自己的代理、也没有本机代理，且 requireProxy 为 true
   *   network       'remote'（自己的代理）| 'local'（本机代理）| 'require'（没有系统代理就不打开）| 'system'（跟随系统）
   *   group / note  分组（去首尾空白）与备注，没有为 ''
   */
  /** 环境自己的代理；没有、或地址无效时为 null */
  function remoteOf(p) {
    const r = FP.rules.parseRemoteProxy(p?.remoteProxy);
    if (!r) return null;
    const user = typeof p.remoteProxyUser === 'string' ? p.remoteProxyUser : '';
    return { url: p.remoteProxy, ...r, user, key: `${p.remoteProxy.toLowerCase()}|${user}` };
  }
  const PROXY_LABEL = { http: 'HTTP', https: 'HTTPS', socks5: 'SOCKS5' };
  /** 代理的简称，例如“SOCKS5 gate.example.com:7000” */
  const proxyLabel = (r) => (r ? `${PROXY_LABEL[r.scheme]} ${r.host}:${r.port}` : '');

  function effective(p, overview, engines) {
    p = p || {};
    const d = p.derived || {};
    const platform = platformOf(p.platform);
    const cpu = numIn(p.hardwareConcurrency, 1, 1024);
    const engine = resolveEngine(p, overview, engines);
    const naturalEngine = !!engine?.naturalMode;
    const brand = p.brand == null ? '' : String(p.brand);
    const gpu = p.gpu === 'real' ? 'real' : 'seed';
    const fullVersion = p.fullVersion === 'engine' ? 'engine' : 'seed';
    const proxy = FP.rules.parseLocalProxy(p.localProxy);
    const remote = remoteOf(p);
    return {
      platform,
      brand,
      hardwareConcurrency: platform === 'macos' ? null : cpu != null ? toInt(cpu) : naturalEngine ? finite(d.hardwareConcurrency) : null,
      textContrast: numIn(p.textContrast, 0, 1) ?? finite(d.textContrast),
      textGamma: numIn(p.textGamma, 1, 2.2) ?? finite(d.textGamma),
      natural: naturalEngine && !isNoise(p.canvas),
      memory: numIn(p.deviceMemory, 0.25, 32) ?? (naturalEngine ? finite(overview?.machine?.memoryBucket) : null),
      engine,
      gpu,
      webgl: gpu === 'seed' ? gpuProfile(p.seed, platform) : null,
      fullVersion,
      brandVersion: fullVersion === 'engine' && brand === 'Chrome' ? engine?.version || null : null,
      localProxy: proxy ? p.localProxy : '',
      proxyPort: proxy ? proxy.port : null,
      remote,
      requireProxy: !remote && !proxy && p.requireProxy === true,
      network: remote ? 'remote' : proxy ? 'local' : p.requireProxy === true ? 'require' : 'system',
      group: typeof p.group === 'string' ? p.group.trim() : '',
      note: typeof p.note === 'string' ? p.note : '',
    };
  }

  /**
   * 实际传给内核的文字参数（fp.ps1 Get-EffectiveTextParams）：噪声模式不传；两个值都保存且有效时用保存值（任何内核）；
   * 否则只有隐私内核按种子派生缺失的那个。返回 { contrast, gamma } 或 null。
   */
  function textParams(p, overview, engines) {
    p = p || {};
    if (isNoise(p.canvas)) return null;
    const c = numIn(p.textContrast, 0, 1), g = numIn(p.textGamma, 1, 2.2);
    if (c != null && g != null) return { contrast: c, gamma: g };
    if (!engineNatural(p, overview, engines)) return null;
    const contrast = c ?? finite(p.derived?.textContrast), gamma = g ?? finite(p.derived?.textGamma);
    return contrast != null && gamma != null ? { contrast, gamma } : null;
  }

  /**
   * 与 fp.ps1 组装启动参数的规则一致（只用于预览和复制，不会执行）。路径取自 overview.installDir / profilesDir；
   * engines 为 listEngines() 的结果，省略时取 FP.state.engines（只影响固定内核的版本号）。
   * 新字段：gpu 为 real 时在唯一的 --disable-spoofing 值末尾加 gpu；fullVersion 为 engine 且品牌为 Chrome 时
   * 紧跟 --fingerprint-brand 传 --fingerprint-brand-version=<内核版本>；有 localProxy 时最后传 --proxy-server；有自己的
   * 代理时 --proxy-server 是本机转发程序的地址，端口在打开时才分配（账号密码从不出现在参数里）。
   * 没有这些字段的已有环境，参数与以前逐字节相同。
   */
  function launchArgs(p, overview, engines) {
    p = p || {};
    const o = overview || {};
    const engine = resolveEngine(p, o, engines);
    const natural = !!engine?.naturalMode;
    const install = o.installDir || '<安装目录>';
    const profilesDir = o.profilesDir || `${install}\\profiles`;
    const a = [`--fingerprint=${p.seed ?? ''}`, `--user-data-dir="${profilesDir}\\${p.name ?? ''}\\data"`,
      '--no-first-run', '--no-default-browser-check', '--profile-directory=Default', '--disable-quic'];
    // 隐私内核的自然模式关掉三项噪声；原版内核只关 Canvas；修复内核和 noise 环境不传。真实显卡再加 gpu
    const base = natural && !isNoise(p.canvas) ? 'canvas,audio,clientrects' : engine?.base || '';
    const spoof = p.gpu === 'real' ? (base ? `${base},gpu` : 'gpu') : base;
    if (spoof) a.push(`--disable-spoofing=${spoof}`);
    const platform = platformOf(p.platform);
    const storedCpu = numIn(p.hardwareConcurrency, 1, 1024);
    const cpu = platform === 'macos' ? null : storedCpu != null ? toInt(storedCpu) : natural ? finite(p.derived?.hardwareConcurrency) : null;
    if (cpu) a.push(`--fingerprint-hardware-concurrency=${cpu}`);
    const text = textParams(p, o, engines);
    if (text) a.push(`--text-contrast=${num(text.contrast)}`, `--text-gamma=${num(text.gamma)}`);
    const memory = numIn(p.deviceMemory, 0.25, 32) ?? (natural ? finite(o.machine?.memoryBucket) : null);
    if (memory) a.push(`--fingerprint-memory=${num(memory)}`);
    if (platform) a.push(`--fingerprint-platform=${platform}`);
    if (p.brand) a.push(`--fingerprint-brand=${p.brand}`);
    if (p.fullVersion === 'engine' && p.brand === 'Chrome') a.push(`--fingerprint-brand-version=${engine?.version || '<内核版本>'}`);
    if (p.timezone) a.push(`--timezone=${p.timezone}`);
    if (p.lang) {
      const lang = String(p.lang), primary = lang.split('-')[0];
      a.push(`--lang=${lang}`, `--accept-lang=${primary !== lang ? `${lang},${primary}` : lang}`);
    }
    if (typeof p.localProxy === 'string' && p.localProxy) a.push(`--proxy-server=${p.localProxy}`);
    if (typeof p.remoteProxy === 'string' && p.remoteProxy) a.push('--proxy-server=socks5://127.0.0.1:<打开时分配>');
    return a;
  }

  // ---------- 网络：会不会直连（与 fp.ps1 Get-FpDirectRisk 同一规则，原因文字逐字相同） ----------
  /**
   * 这份网络摘要里能挡住直连的出口（Get-FpDirectRisk 的 proxyOk / tunOk）：
   *   proxy：开着系统代理，覆盖 HTTPS（coversHttps），没有 PAC，例外列表里没有单独的 *；
   *   tun：检测到 TUN，访问外网的路由经过它（routed，查询没有出错），IPv6 也不绕过它。
   * 返回 { proxy, tun }；摘要缺 coversHttps / bypassAll / tun.routed 时两者都为 false（无法确认）。
   */
  const pacOf = (sp) => (typeof sp.pac === 'string' ? sp.pac.trim() : ''); // 与 fp.ps1 相同：PAC 地址去首尾空白
  function networkCover(n) {
    const sp = n?.systemProxy || {}, tun = n?.tun || {}, v6 = n?.ipv6 || {};
    if (sp.coversHttps == null || sp.bypassAll == null || tun.routed == null) return { proxy: false, tun: false };
    const routeError = typeof tun.routeError === 'string' ? tun.routeError : '';
    return {
      proxy: !!sp.enabled && sp.coversHttps === true && !pacOf(sp) && sp.bypassAll !== true,
      tun: !!tun.detected && tun.routed === true && !routeError && !v6.bypassesTun,
    };
  }
  /** 可能直连的原因 [{ id: 'R1' … 'R8', text }]，顺序与 fp.ps1 相同；能挡住直连时为 [] */
  function riskItems(n) {
    const sp = n?.systemProxy || {}, tun = n?.tun || {}, v6 = n?.ipv6 || {};
    if (!n || typeof n !== 'object' || sp.coversHttps == null || sp.bypassAll == null || tun.routed == null) {
      return [{ id: 'R8', text: '网络摘要不完整，无法确认有没有代理' }];
    }
    const cover = networkCover(n);
    if (cover.proxy || cover.tun) return [];
    const pac = pacOf(sp);
    const routeError = typeof tun.routeError === 'string' ? tun.routeError : '';
    const out = [];
    if (sp.enabled) {
      if (pac) out.push({ id: 'R1', text: `设置了 PAC 自动代理（${pac}）：Chromium 优先按 PAC 脚本决定，脚本可能对网站返回 DIRECT，手动代理只在取不到脚本时才用` });
      else if (sp.coversHttps !== true) out.push({ id: 'R3', text: `系统代理（${sp.server ?? ''}）只有按协议的条目，没有 https= 或 socks=：HTTPS 网站会直连` });
      else if (sp.bypassAll === true) out.push({ id: 'R4', text: '系统代理的例外列表里有 *：所有网站都不走代理' });
    }
    if (tun.detected) {
      if (routeError) out.push({ id: 'R5b', text: `无法确认 TUN 网卡 ${tun.adapter ?? ''} 是否接管访问外网的路由（${routeError}）` });
      else if (tun.routed !== true) out.push({ id: 'R5', text: `TUN 网卡 ${tun.adapter ?? ''} 没有接管访问外网的路由（例如 Tailscale、ZeroTier 只接管组网流量）` });
      else if (v6.bypassesTun) {
        out.push({ id: 'R6', text: `IPv6 默认路由走网卡 ${v6.adapter ?? ''}，没有经过 TUN：支持 IPv6 的网站会看到真实 IPv6。请在代理软件开启 IPv6 接管，或在该网卡关闭 IPv6` });
      }
    }
    if (!sp.enabled && pac) out.push({ id: 'R2', text: `只有 PAC 自动代理（${pac}）：脚本可能对网站返回 DIRECT，代理软件没开、取不到脚本时 Chromium 也会直连` });
    if (!out.length) out.push({ id: 'R7', text: '没有检测到系统代理、PAC 或 TUN' });
    return out;
  }
  /**
   * 跟随系统的环境按这份网络摘要可能直连的原因（fp.ps1 Get-FpDirectRisk）：字符串数组，空数组表示有保护。
   * 摘要缺 coversHttps / bypassAll / tun.routed（null 或缺失）时只有“网络摘要不完整”一条。
   */
  const directRisk = (n) => riskItems(n).map((r) => r.text);

  /**
   * 网络提醒（fp.ps1 Get-ConsistencyWarnings 的网络部分）：directRisk 去掉 IPv6 那一条后不为空时提醒可能直连；
   * IPv6 绕过 TUN 只在没开系统代理时提醒；系统代理含 socks= 时提醒。界面上的提醒数都用这个数组的长度。
   * fp.ps1 只在检测到 TUN 时才检查 IPv6（Ipv6Bypass 不会在没有 TUN 时为真），这里同样要求 tun.detected，
   * 与网络页 IPv6 行的“未检查”一致。设了本机代理的环境不受这些影响（启动器对它们不出这类提醒）。
   */
  function networkWarnings(n) {
    if (!n) return [];
    const sp = n.systemProxy || {}, tun = n.tun || {}, v6 = n.ipv6 || {};
    const out = [];
    const direct = riskItems(n).filter((r) => r.id !== 'R6').map((r) => r.text);
    if (direct.length) out.push({ id: 'direct', title: '流量可能直连', text: `当前流量可能直连：${direct.join('；')}。` });
    if (v6.bypassesTun && tun.detected && !sp.enabled) {
      out.push({ id: 'ipv6', title: 'IPv6 可能绕过 TUN',
        text: `IPv6 默认路由走网卡 ${v6.adapter || '（未知）'}（有公网 IPv6），没有经过 TUN：未开系统代理时，支持 IPv6 的网站（含 claude.ai）可能绕过 TUN 直连并看到真实 IPv6。请在代理软件开启 IPv6 接管，或在该网卡关闭 IPv6。` });
    }
    if (sp.enabled && sp.socks) {
      const scope = /(^|;)\s*https=/i.test(String(sp.server || '')) ? 'WebSocket' : 'HTTPS 和 WebSocket';
      out.push({ id: 'socks', title: '系统代理含 socks=',
        text: `Chromium 按 SOCKS4 使用它，${scope} 连接的域名会在本机解析，DNS 可能不经代理。建议只用代理软件的 HTTP / 混合端口。` });
    }
    return out;
  }

  /**
   * requireProxy 的环境按这份网络摘要会不会被拒绝打开（fp.ps1 Get-FpRequireProxyBlock，文字相同）：
   * 返回 '按设置不打开：' + 全部原因（directRisk），能打开时返回 ''；没有摘要（还没读到）时返回 ''。
   */
  function requireProxyBlock(n) {
    if (!n) return '';
    const risk = directRisk(n);
    return risk.length ? `按设置不打开：${risk.join('；')}` : '';
  }

  // 文字参数相同的环境（fp.ps1 Get-OtherTextParams）：按列表数组缓存一次，避免每行都扫描全部环境。
  // 列表变化时请换成新数组（listProfiles 每次都返回新数组），不要原地修改。
  const twinCache = new WeakMap();
  function twinIndex(all, overview) {
    if (!Array.isArray(all)) return new Map();
    const key = overview?.engine?.id || '';
    let c = twinCache.get(all);
    if (!c || c.key !== key || c.length !== all.length) {
      const map = new Map();
      for (const o of all) {
        if (!o || !validSeed(o.seed)) continue; // fp.ps1 跳过种子无效的配置
        const t = textParams(o, overview);
        if (!t) continue;
        const k = `${num(t.contrast)}/${num(t.gamma)}`;
        if (map.has(k)) map.get(k).push(o.name); else map.set(k, [o.name]);
      }
      c = { key, length: all.length, map };
      twinCache.set(all, c);
    }
    return c.map;
  }
  // 出口相同的环境：本机代理端口，或自己的代理的 key（地址 + 账号）→ 环境名
  const proxyCache = new WeakMap();
  function proxyIndex(all) {
    if (!Array.isArray(all)) return new Map();
    let c = proxyCache.get(all);
    if (!c || c.length !== all.length) {
      const map = new Map();
      for (const o of all) {
        const key = remoteOf(o)?.key || FP.rules.parseLocalProxy(o?.localProxy)?.port;
        if (!key) continue;
        if (map.has(key)) map.get(key).push(o.name); else map.set(key, [o.name]);
      }
      c = { length: all.length, map };
      proxyCache.set(all, c);
    }
    return c.map;
  }

  const FIELD_LABEL = { brand: '品牌（brand）', gpu: 'WebGL 显卡（gpu）', fullVersion: '完整版本号（fullVersion）',
    localProxy: '本机代理（localProxy）', remoteProxy: '代理地址（remoteProxy）', remoteProxyUser: '代理账号（remoteProxyUser）', requireProxy: '没有代理就不打开（requireProxy）', engine: '内核（engine）' };
  const shown = (v) => { const s = typeof v === 'string' ? v : JSON.stringify(v); return s.length > 40 ? `${s.slice(0, 40)}…` : s; };
  const CJK = { zh: '中文', ja: '日文', ko: '韩文' };

  /**
   * 环境的提醒：[{ kind, level: 'warn' | 'info', tag?, title, text, field?, with? }]，tag 是列表里的短标签。
   *   warn：'config'（配置文件读不了）、'seed'（种子无效）、'invalid'（品牌 / gpu / fullVersion / localProxy / remoteProxy /
   *         remoteProxyUser / requireProxy / engine 的值无效，或两种代理同时设了，启动器会拒绝打开）、'exit'（时区与代理出口所在地不符）、'region'（时区或语言不在内核名单里，field 为 timezone | lang）、'twin'（文字参数重复）、
   *         'platform'（macOS / Linux 伪装可被识破，或平台值无效）、'gpu'（WebGL 档案与本机显卡厂商不同；双显卡时可能不同）、
   *         'brand'（内核不识别的品牌）、'engine'（固定的内核没有安装、构建清单不符或取不到版本，启动器会拒绝打开；
   *         FP.state.engines 读到后才检查是否安装。固定到原版内核时 Canvas 伪装已禁用，启动器每次打开都提醒）、
   *         'cpu'（保存的 CPU 线程数超过本机，启动器每次打开都提醒）
   *   info：'gpu'（WebGL 按种子档案）、'brand'（Edge 无法复现的部分）、'proxy'（与其他环境共用本机代理端口或同一个代理账号）、
   *         'cjk'（语言与本机界面语言同为中 / 日 / 韩文，语言包字体被内核隐藏）、'noise'（噪声模式）
   * overview 省略时取 FP.state.overview；choices（getChoices 的结果）省略时取 FP.state.choices，还没读到时不检查名单。
   */
  function notices(p, all, overview = FP.state?.overview, choices = FP.state?.choices) {
    p = p || {};
    const out = [];
    // fingerprint.json 读不了：其他检查都没有意义
    if (p.configError) {
      out.push({ kind: 'config', level: 'warn', tag: '配置损坏', title: 'fingerprint.json 无法读取',
        text: `${p.configError}。启动器会拒绝打开这个环境；请用文本编辑器修复这个文件。` });
      return out;
    }
    if (!validSeed(p.seed)) {
      out.push({ kind: 'seed', level: 'warn', tag: '种子无效', title: `种子无效：${p.seed == null || p.seed === '' ? '（缺失）' : String(p.seed)}`,
        text: '启动器只接受 1 – 9223372036854775807 的整数种子，会拒绝打开这个环境；请在编辑页换一个种子。' });
    }
    const platform = platformOf(p.platform);

    // 时区、语言：先查格式，名单读到后再查内核认不认识
    const r = FP.rules;
    if (r.timezone(p.timezone)) {
      out.push({ kind: 'region', field: 'timezone', level: 'warn', tag: '时区无效', title: `时区无效：${p.timezone == null || p.timezone === '' ? '（缺失）' : shown(p.timezone)}`,
        text: '启动器会拒绝打开这个环境；请在编辑页从列表里选一个时区。' });
    } else if (Array.isArray(choices?.timezones) && choices.timezones.length && r.timezone(p.timezone, choices.timezones)) {
      const fix = r.timezoneFix(p.timezone, choices.timezones);
      out.push(fix
        ? { kind: 'region', field: 'timezone', level: 'warn', tag: '时区无效', title: `时区写法不对：${p.timezone}`,
            text: `应写作 ${fix}（区分大小写）。启动器会拒绝打开这个环境，免得网页悄悄回落到本机时区。` }
        : { kind: 'region', field: 'timezone', level: 'warn', tag: '时区无效', title: `时区「${p.timezone}」内核不认识`,
            text: '启动器会拒绝打开这个环境，免得网页悄悄回落到本机时区；请在编辑页从列表里选一个。' });
    }
    if (r.lang(p.lang)) {
      out.push({ kind: 'region', field: 'lang', level: 'warn', tag: '语言无效', title: `语言无效：${p.lang == null || p.lang === '' ? '（缺失）' : shown(p.lang)}`,
        text: '启动器会拒绝打开这个环境；语言要写成 en-US 这样的形式。' });
    } else if (Array.isArray(choices?.locales) && choices.locales.length && r.lang(p.lang, choices.locales)) {
      // 没有语言包、写法内核不按主语言处理、大小写不规范、只写 zh：原因见 rules.js 的语言规则
      out.push({ kind: 'region', field: 'lang', level: 'warn', tag: '语言无效', title: `语言「${p.lang}」不能用`,
        text: `${r.lang(p.lang, choices.locales)}。启动器会拒绝打开这个环境，免得 Intl 悄悄回落到本机区域；请在编辑页换一个语言。` });
    }

    // 新字段的值无效：启动器拒绝打开
    const bad = [];
    if (r.brandChars(p.brand)) bad.push('brand');
    for (const k of ['fullVersion', 'localProxy', 'remoteProxy', 'remoteProxyUser', 'requireProxy', 'engine']) {
      if (r[k](p[k]) && !(k === 'remoteProxyUser' && !p.remoteProxy)) bad.push(k); // 没有代理地址时，留下的账号启动器不看
    }
    if (p.gpu != null && r.gpu(p.gpu)) bad.push('gpu');
    for (const k of bad) {
      out.push({ kind: 'invalid', field: k, level: 'warn', tag: '配置无效', title: `${FIELD_LABEL[k]}的值无效：${shown(p[k])}`,
        text: '启动器会拒绝打开这个环境；请在编辑页重新选择。' });
    }
    if (p.gpu === 'real' && (platform === 'macos' || platform === 'linux')) {
      out.push({ kind: 'invalid', field: 'gpu', level: 'warn', tag: '配置无效', title: 'macOS / Linux 环境不能用真实显卡',
        text: '配置里 gpu 是 real，启动器会拒绝打开；请在编辑页改为按种子档案。' });
    }

    const remote = remoteOf(p);
    if (remote && p.localProxy) {
      out.push({ kind: 'invalid', field: 'remoteProxy', level: 'warn', tag: '配置无效', title: '同时设了自己的代理和本机代理端口',
        text: '只能用一个，启动器会拒绝打开；请在编辑页重新选择出口。' });
    } else if (remote && p.hasRemoteProxyPassword && !remote.user) {
      out.push({ kind: 'invalid', field: 'remoteProxyUser', level: 'warn', tag: '配置无效', title: '有代理密码但没有账号',
        text: '启动器会拒绝打开；请在编辑页重新填写代理的账号密码。' });
    }
    // 时区和代理出口对不上（检测过代理才知道出口在哪）
    const exit = p.exit;
    if (exit?.timezone && !r.timezone(p.timezone) && utcOffset(exit.timezone) && zonesDiffer(p.timezone, exit.timezone)) {
      out.push({ kind: 'exit', level: 'warn', tag: '时区不符', title: `时区与代理出口不符：环境是${city(p.timezone)}，出口在${exitPlace(exit) || city(exit.timezone)}`,
        text: `上次检测时出口 IP 是 ${exit.ip}（${exit.timezone}）。网站会拿 IP 所在地和浏览器时区比对；可以用「检测代理」一键改成出口的时区。` });
    }

    const text = textParams(p, overview);
    if (text) {
      const names = twinIndex(all, overview).get(`${num(text.contrast)}/${num(text.gamma)}`) || [];
      const other = names.find((n) => n !== p.name);
      if (other) {
        out.push({ kind: 'twin', level: 'warn', tag: '文字参数重复', with: other,
          title: `与「${other}」的文字渲染参数相同`, text: '两个环境含文字的 Canvas 输出会完全一样，可被关联。' });
      }
    }
    // CPU 线程数超过本机（fp.ps1 每次打开都提醒）：只有保存的值会超过，按种子派生的值不超过本机；macOS 不传 CPU
    const cpuHost = Number(overview?.machine?.cpuThreads);
    const cpuSaved = platform === 'macos' ? null : numIn(p.hardwareConcurrency, 1, 1024);
    if (cpuSaved != null && Number.isFinite(cpuHost) && cpuHost > 0 && toInt(cpuSaved) > cpuHost) {
      out.push({ kind: 'cpu', level: 'warn', tag: 'CPU 超过本机', title: `CPU 线程数 ${toInt(cpuSaved)} 超过本机的 ${cpuHost} 个`,
        text: '与实际并行能力不符，可能被识破；请在编辑页换一个不超过本机的值。' });
    }
    if (platform && platform !== 'windows') {
      const pl = has(PLATFORM, platform) ? PLATFORM[platform] : null;
      out.push(pl
        ? { kind: 'platform', level: 'warn', tag: '跨平台伪装', title: `在 Windows 上伪装 ${pl.label}，可被识破`,
            text: `网页仍能看到：${CROSS_TELLS[platform].join('；')}。建议只用 Windows。` }
        : { kind: 'platform', level: 'warn', tag: '跨平台伪装', title: `平台值无效：${platform}`,
            text: '启动器只接受 windows、macos、linux 或留空，会拒绝打开这个环境；请在编辑页重新选择操作系统。' });
    }

    // WebGL 档案与本机显卡
    const gpuOk = p.gpu == null || p.gpu === 'seed';
    const profile = gpuOk ? gpuProfile(p.seed, platform) : null;
    if (profile) {
      const host = hostGpus(overview);
      const match = gpuMatch(profile, overview);
      const hostText = [...new Set(host.map((g) => g.name || g.vendorLabel))].join('、');
      if (match === 'differ') {
        out.push({ kind: 'gpu', level: 'warn', tag: '显卡不符', title: `WebGL 档案「${profile.label}」与本机显卡厂商不同`,
          text: `WebGL 报 ${profile.vendorLabel}，WebGPU 仍报本机的 ${hostText}，网页对比两者就能识破；改用真实显卡可以消除。` });
      } else if (match === 'maybe') {
        out.push({ kind: 'gpu', level: 'warn', tag: '显卡可能不符', title: `WebGL 档案「${profile.label}」可能与 WebGPU 报的显卡厂商不同`,
          text: `双显卡（本机有 ${hostText}）：WebGPU 只报浏览器正在用的那块显卡（Windows 上不随 powerPreference 改变），`
            + `可能与按种子的 ${profile.vendorLabel} 档案不同；请用「体检」确认，或改用真实显卡。` });
      } else {
        out.push({ kind: 'gpu', level: 'info', title: `WebGL 按种子档案：${profile.label}`,
          text: match === 'same'
            ? `与本机显卡同为 ${profile.vendorLabel}；型号不同时 WebGPU 报的架构仍可能对不上，改用真实显卡最稳妥。`
            : '读不到本机显卡，无法判断与 WebGPU 是否一致；改用真实显卡最稳妥。' });
      }
    }

    // 品牌
    if (p.brand === 'Edge') {
      out.push({ kind: 'brand', level: 'info', title: 'Edge 品牌有复现不了的部分',
        text: '真实 Edge 支持 PlayReady，还有几百个在线语音；内核声明 Edge 时 PlayReady 不可用，也没有这些语音。' });
    } else if (typeof p.brand === 'string' && p.brand && !r.brandChars(p.brand) && r.brand(p.brand)) {
      out.push({ kind: 'brand', level: 'warn', tag: '品牌不识别', title: `内核不识别品牌「${p.brand}」`,
        text: '效果等同不指定品牌（Opera、Vivaldi 也是），其他名字还会在 UA 末尾多出一段；请在编辑页改成 Chrome、Edge 或不指定。' });
    }

    // 与其他环境用同一个代理账号，或同一个本机代理端口
    if (remote) {
      const other = (proxyIndex(all).get(remote.key) || []).find((n) => n !== p.name);
      if (other) {
        out.push({ kind: 'proxy', level: 'info', tag: '共用出口', with: other, title: `与「${other}」用同一个代理${remote.user ? '账号' : ''}`,
          text: '两个环境的出口很可能相同，网站看到的是同一个 IP。要分开时，给它们各用一个代理，或在账号里用不同的会话（session）。' });
      }
    }
    const port = remote ? 0 : r.parseLocalProxy(p.localProxy)?.port;
    if (port) {
      const other = (proxyIndex(all).get(port) || []).find((n) => n !== p.name);
      if (other) {
        out.push({ kind: 'proxy', level: 'info', tag: '共用出口', with: other, title: `与「${other}」共用本机代理端口 ${port}`,
          text: '两个环境的出口相同，网站看到的是同一个 IP。要分开时，在代理软件里给它们各开一个入站端口。' });
      }
    }

    // 所用内核：固定的内核不在、构建清单不符、取不到版本时启动器拒绝打开（内核目录 FP.state.engines 读到后才知道是否存在）
    const engine = resolveEngine(p, overview);
    if (engine?.pinned && engine.exists === false) {
      out.push({ kind: 'engine', level: 'warn', tag: '内核不在', title: `固定的内核「${engine.label}」没有安装`,
        text: '启动器会拒绝打开这个环境，不会换用别的内核；请安装这个内核，或在编辑页把内核改回自动。' });
    } else if (engine?.check === 'mismatch') {
      out.push({ kind: 'engine', level: 'warn', tag: '内核不符', title: `内核「${engine.label}」的构建清单与目录不符`,
        text: '启动器会拒绝用这个内核打开环境；可能是安装中断了，请重新运行安装程序。' });
    } else if (engine && engine.exists !== false && !engine.version && p.fullVersion === 'engine' && p.brand === 'Chrome') {
      out.push({ kind: 'engine', level: 'warn', tag: '取不到版本', title: `取不到内核「${engine.label}」的版本`,
        text: '完整版本号设为与内核一致时，启动器会拒绝打开；可以在编辑页改成按种子。' });
    }
    // 固定到原版内核：Canvas 伪装关闭（--disable-spoofing=canvas），启动器每次打开都提醒，文字与 fp.ps1 相同
    if (engine?.pinned && engine.id === 'chromium' && engine.exists !== false) {
      out.push({ kind: 'engine', level: 'warn', tag: '原版内核', title: '这个环境固定使用原版内核：Canvas 伪装已禁用。',
        text: '网页读到的 Canvas 是本机的真实输出，同一台电脑上固定在原版内核的环境之间可能相同、可被关联；在编辑页把内核改回自动，或固定到修复内核。' });
    }

    // 语言与本机界面语言同为中 / 日 / 韩文：隐私内核（和 CJK 修复内核）隐藏了语言包字体
    const primary = typeof p.lang === 'string' ? p.lang.split('-')[0].toLowerCase() : '';
    const host = String(overview?.machine?.uiLanguage || '').split('-')[0].toLowerCase();
    if (CJK[primary] && primary === host && (engine?.id === 'chromium-privacy-150' || engine?.id === 'chromium-canvas-font-fixed-150')) {
      out.push({ kind: 'cjk', level: 'info', title: `${CJK[primary]}语言包字体被内核隐藏`,
        text: `本机是${CJK[primary]} Windows，但内核隐藏了这门语言的语言包字体${engine.id === 'chromium-privacy-150' ? '，系统界面字体也报 Segoe UI' : ''}，`
          + `和真实的${CJK[primary]} Windows 不一样。根因在内核，启动参数补不上。` });
    }

    if (isNoise(p.canvas)) {
      out.push({ kind: 'noise', level: 'info', title: '噪声模式', text: 'Canvas、音频、ClientRects 噪声可被检测脚本识别；自然模式更像真实浏览器。' });
    }
    return out;
  }

  // ---------- 名单与内核目录（读一次，存进 FP.state） ----------
  let choicesReq = null;
  /** getChoices()：时区名单、内核语言包、品牌。读到后存进 FP.state.choices；失败时下次调用再试 */
  function loadChoices(force = false) {
    if (force || !choicesReq) {
      choicesReq = Promise.resolve().then(() => FP.api.getChoices()).then((c) => {
        if (FP.state) FP.state.choices = c;
        return c;
      }, (err) => { choicesReq = null; throw err; });
    }
    return choicesReq;
  }
  let enginesReq = null;
  /** listEngines()：每个内核的版本、验证状态和固定数量。读到后存进 FP.state.engines；force 时重新读 */
  function loadEngines(force = false) {
    if (force || !enginesReq) {
      enginesReq = Promise.resolve().then(() => FP.api.listEngines()).then((e) => {
        if (FP.state) FP.state.engines = e;
        return e;
      }, (err) => { enginesReq = null; throw err; });
    }
    return enginesReq;
  }

  const debounce = (fn, ms) => {
    let t;
    return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
  };

  Object.assign(FP, {
    esc, num, num2, city, langLabel, localTime, utcOffset, relTime, debounce, zonesDiffer, countryName, exitPlace, langOfCountry, remoteOf, proxyLabel, PROXY_LABEL,
    effective, textParams, launchArgs, networkCover, directRisk, networkWarnings, requireProxyBlock, notices, isNatural,
    resolveEngine, engineLabel, gpuProfile, gpuLabel, gpuVendorOf, hostGpus, gpuMatch, loadChoices, loadEngines,
    TIMEZONES, TZ_PRESETS, LANGS, PLATFORM, ENGINES, CROSS_TELLS, GPU_VENDORS: VENDOR,
  });
})();
