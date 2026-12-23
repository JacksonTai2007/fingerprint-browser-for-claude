/*
 * 字段规则与校验错误：模拟数据层（mock-api.js）和真实数据层（api.js）共用，界面表单也用它们即时提示。
 * 规则与 fp.ps1 / fp-ui.ps1 一致（返回 '' 表示通过）；最终以启动器的校验为准。
 * 名单类检查（时区名单、内核语言包）要传入 getChoices() 的结果；没有传时只做格式检查。
 */
(function () {
  'use strict';
  const FP = (window.FP = window.FP || {});

  /** 字段校验失败：fields 为 { 字段名: 提示 }，code 为 'INVALID_CONFIG' */
  class ValidationError extends Error {
    constructor(fields) {
      super(Object.values(fields || {})[0] || '配置无效');
      this.name = 'ValidationError';
      this.code = 'INVALID_CONFIG';
      this.fields = fields || {};
    }
  }
  FP.ValidationError = ValidationError;

  const MAX_LONG = 9223372036854775807n;
  const INVALID_NAME = /[\u0000-\u001f"<>|:*?\\/]/;
  // 名称逐个码点检查（补充平面的字符不会被拆成代理项），与 fp-ui.ps1 Get-UiNameError 同一规则、同样的先后和提示：
  // 1) 不可见：Unicode 的 Default_Ignorable_Code_Point（零宽、方向控制、组合字形连接符、变体选择符、韩文填充符、标签字符等），
  //    以及控制字符（含 U+0080–U+009F）、格式字符、行 / 段分隔符、孤立代理项；2) U+0020 以外的空格（不换行空格、全角空格等）；
  // 3) 私用区和未分配的码点。这些字符启动器打不开，或能做出和别的环境看起来一样的名字
  const INVISIBLE_NAME = new RegExp('[\\p{Cc}\\p{Cf}\\p{Zl}\\p{Zp}\\p{Cs}'
    + '\\u00AD\\u034F\\u061C\\u115F\\u1160\\u17B4\\u17B5\\u180B-\\u180F\\u200B-\\u200F\\u202A-\\u202E\\u2060-\\u206F\\u3164'
    + '\\uFE00-\\uFE0F\\uFEFF\\uFFA0\\uFFF0-\\uFFF8\\u{1BCA0}-\\u{1BCA3}\\u{1D173}-\\u{1D17A}\\u{E0000}-\\u{E0FFF}]', 'u');
  const ODD_SPACE = /(?! )\p{Zs}/u;
  const ODD_CHAR = /[\p{Co}\p{Cn}]/u;
  function nameCharError(v) {
    for (const ch of v) {
      if (INVISIBLE_NAME.test(ch)) return '不能包含控制字符或零宽、方向控制等不可见字符';
      if (ODD_SPACE.test(ch)) return '不能包含全角空格、不换行空格等特殊空格，只能用普通空格';
      if (ODD_CHAR.test(ch)) return '不能包含私用区字符或系统字符表里没有的字符（例如较新的表情符号）';
    }
    return '';
  }
  const RESERVED_NAME = /^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$/i;
  const CONTROL = /[\u0000-\u001f\u007f-\u009f]/;
  const NOTE_CONTROL = /[\u0000-\u0009\u000b-\u001f\u007f-\u009f]/; // 只放行换行
  const TZ_CHARS = /^[A-Za-z0-9_+/-]+$/;
  const LANG_FORM = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2}$/;
  /** 语言的第二段只能是地区：2 个字母或 3 位数字（es-419） */
  const LANG_REGION = /^([A-Za-z]{2}|[0-9]{3})$/;
  const LANG_NO_PACK = '内核没有这个语言的语言包，Intl 会回落到本机区域';
  const LOCAL_PROXY = /^(http|socks5):\/\/127\.0\.0\.1:([1-9][0-9]{0,4})$/;
  // 自己的代理（fp.ps1 Get-FpRemoteProxy）：主机是域名、IPv4 或 [IPv6]；账号密码单独存，地址里不能有
  const REMOTE_PROXY = /^(http|https|socks5):\/\/([^\s/@]+):([1-9][0-9]{0,4})$/;
  const HOST_NAME = /^[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?(\.[A-Za-z0-9_]([A-Za-z0-9_-]{0,61}[A-Za-z0-9_])?)*$/;
  const IPV4 = /^(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])(\.(25[0-5]|2[0-4][0-9]|1[0-9]{2}|[1-9]?[0-9])){3}$/;
  const PROXY_SCHEMES = { http: 'http', https: 'https', socks5: 'socks5', socks5h: 'socks5', socks: 'socks5' };
  /** 启动器认识的内核目录（按自动选择的顺序） */
  const ENGINE_IDS = ['chromium-privacy-150', 'chromium-canvas-font-fixed-150', 'chromium-canvas-fixed-150', 'chromium'];
  /** 新建和修改时允许的品牌；'' 表示不指定 */
  const BRANDS = ['Chrome', 'Edge'];
  /** 这些主语言有按地区拆分的语言包（en-GB、es-419、pt-BR、zh-CN…），带任意地区都能找到 */
  const REGION_PACKS = new Set(['en', 'es', 'pt', 'zh']);
  const isStr = (v) => typeof v === 'string';

  // 名单很少变化：按数组缓存查找表
  const tzCache = new WeakMap();
  function tzIndex(list) {
    let c = tzCache.get(list);
    if (!c) {
      c = { exact: new Set(list), lower: new Map() };
      for (const z of list) if (!c.lower.has(String(z).toLowerCase())) c.lower.set(String(z).toLowerCase(), String(z));
      tzCache.set(list, c);
    }
    return c;
  }
  const localeCache = new WeakMap();
  function localeIndex(locales) {
    let c = localeCache.get(locales);
    if (!c) {
      const all = locales.map((l) => String(l).toLowerCase());
      c = { exact: new Set(locales.map(String)), all: new Set(all), primaries: new Set(all.filter((l) => l.includes('-')).map((l) => l.split('-')[0])) };
      localeCache.set(locales, c);
    }
    return c;
  }

  /** 时区在名单里的正确写法（大小写不同时用来提示）；名单里没有时返回 '' */
  function timezoneFix(v, list) {
    if (!isStr(v) || !Array.isArray(list)) return '';
    const c = tzIndex(list);
    return c.exact.has(v) ? v : c.lower.get(v.toLowerCase()) || '';
  }

  /**
   * 内核有没有这个语言的语言包：locales 为 locales 目录里的语言包名（不含 .pak）。
   * 有 <lang>.pak 或 <主语言>.pak 即可；主语言是 en / es / pt / zh 时有任一 <主语言>-*.pak 也行。
   * 不分大小写（Windows 找文件不分大小写）。只看语言包，不看写法：字段规则用 lang()（见 langProblem）。
   */
  function hasLocale(lang, locales) {
    if (!isStr(lang) || !Array.isArray(locales)) return false;
    const c = localeIndex(locales);
    const l = lang.toLowerCase(), primary = l.split('-')[0];
    return c.all.has(l) || c.all.has(primary) || (REGION_PACKS.has(primary) && c.primaries.has(primary));
  }

  /**
   * --lang 的写法内核能不能按这门语言处理（fp.ps1 Test-FpLang，格式已检查过）：返回 '' 或错误提示。
   *   1) 有完全同名的 <lang>.pak（区分大小写）就通过，例如 en-US、es-419、pt-BR、sr-Latn；
   *   2) 带文字子标签（4 个字母）、三段，或第二段不是地区的写法：内核不按主语言处理，会回落到本机区域；
   *   3) 大小写要规范：语言小写，地区大写或 3 位数字；
   *   4) 只有语言：en、pt 通过（Chromium 映射到 en-US / pt-BR），zh 要写明地区，其余没有同名语言包就不行；
   *   5) 语言-地区：有 <主语言>.pak，或主语言是 en / es / pt / zh 且有这门语言的任一地区包。
   */
  function langProblem(v, locales) {
    const c = localeIndex(locales);
    if (c.exact.has(v)) return '';
    const [lang, region, extra] = v.split('-');
    if (extra !== undefined || (region !== undefined && !LANG_REGION.test(region))) {
      return '内核不按主语言处理这种写法，会回落到本机区域，请写成“语言-地区”，例如 zh-TW';
    }
    const fixed = region === undefined ? lang.toLowerCase() : `${lang.toLowerCase()}-${region.toUpperCase()}`;
    if (fixed !== v) return `大小写不规范（正确写法：${fixed}）`;
    if (region === undefined) {
      if (lang === 'en' || lang === 'pt') return '';
      return lang === 'zh' ? '要写明地区：请写成 zh-CN 或 zh-TW' : LANG_NO_PACK;
    }
    return c.all.has(lang) || (REGION_PACKS.has(lang) && c.primaries.has(lang)) ? '' : LANG_NO_PACK;
  }

  /** 数字或数字文本、是有限数（NaN、Infinity 不算）、在范围内（fp-ui.ps1 Get-UiNumber）；integer 时还要是整数 */
  function numberIn(v, lo, hi, integer = false) {
    const n = typeof v === 'number' ? v : isStr(v) && v.trim() ? Number(v) : NaN;
    return Number.isFinite(n) && n >= lo && n <= hi && (!integer || Number.isInteger(n));
  }

  /** 本机代理地址拆成 { scheme, port }；不合规则时为 null */
  function parseLocalProxy(v) {
    const m = isStr(v) ? LOCAL_PROXY.exec(v) : null;
    if (!m) return null;
    const port = Number(m[2]);
    return port <= 65535 ? { scheme: m[1], port } : null;
  }

  /** 代理的主机：域名、IPv4 或 [IPv6] */
  function proxyHostOk(h) {
    if (!isStr(h)) return false;
    if (h.startsWith('[')) {
      if (!/^\[[0-9A-Fa-f:.]+\]$/.test(h)) return false;
      try { return new URL(`http://${h}/`).hostname.startsWith('['); } catch { return false; }
    }
    return /^[0-9.]+$/.test(h) ? IPV4.test(h) : h.length <= 253 && HOST_NAME.test(h);
  }
  /** 自己的代理地址拆成 { scheme, host, port }；不合规则时为 null */
  function parseRemoteProxy(v) {
    const m = isStr(v) ? REMOTE_PROXY.exec(v) : null;
    return m && Number(m[3]) <= 65535 && proxyHostOk(m[2]) ? { scheme: m[1], host: m[2], port: Number(m[3]) } : null;
  }
  /**
   * 代理商给的一行代理拆成 { scheme, host, port, user, password }，认不出时为 null。没写类型时 scheme 为 ''；主机换成小写。认得的写法：
   *   类型://账号:密码@主机:端口、类型://主机:端口:账号:密码、主机:端口:账号:密码、账号:密码@主机:端口、主机:端口@账号:密码、账号:密码:主机:端口、
   *   主机:端口。分隔符也可以是空白、|、逗号或分号；行尾的 {备注} 和 [刷新链接] 忽略。密码里可以有冒号，账号里不能有。
   *   只有一个 IP（IPv6 里也有冒号）时为 null；没有方括号的 IPv6 后面还跟着别的，分不清哪一段是端口，不猜。
   */
  function parseProxyText(text) {
    let s = String(text ?? '').trim().replace(/\s*(\{[^{}]*\}|\[https?:[^\]]*\])$/i, '');
    let scheme = '';
    const m = /^([a-z][a-z0-9+.-]*):\/\/(.*)$/i.exec(s);
    if (m) {
      scheme = PROXY_SCHEMES[m[1].toLowerCase()] || '';
      if (!scheme) return null;
      s = m[2].replace(/\/$/, '');
    }
    const host = (h) => {
      const x = String(h ?? '').trim().toLowerCase();
      if (proxyHostOk(x)) return x;
      return x.includes(':') && proxyHostOk(`[${x}]`) ? `[${x}]` : '';
    };
    const port = (p) => (/^[1-9][0-9]{0,4}$/.test(p) && Number(p) <= 65535 ? Number(p) : 0);
    const made = (h, p, user = '', password = '') => (h && p ? { scheme, host: h, port: p, user: user.trim(), password } : null);
    /** “主机:端口”（IPv6 要有方括号） */
    const pair = (x) => { const i = x.lastIndexOf(':'); return i > 0 ? [host(x.slice(0, i)), port(x.slice(i + 1).trim())] : ['', 0]; };
    /** 网址写法里的账号密码可能是 %XX 转义过的 */
    const plain = (x) => { if (!m || !/%[0-9a-f]{2}/i.test(x)) return x; try { return decodeURIComponent(x); } catch { return x; } };
    /** 登录部分“账号:密码”（密码里可以有冒号） */
    const login = (h, p, who, read = (x) => x) => { const i = who.indexOf(':'); return made(h, p, read(i < 0 ? who : who.slice(0, i)), i < 0 ? '' : read(who.slice(i + 1))); };
    // 开头就是“主机:端口:”（主机带点号，或是方括号里的 IPv6）：后面都是账号密码，里面可以有 @（邮箱）、分号（有的代理商用它写地区和会话）等符号
    const lead = /^(\[[^\]\s]+\]|[^\s:@[\]]+\.[^\s:@[\]]+):([0-9]+):(\S+)$/.exec(s);
    if (lead && host(lead[1]) && port(lead[2])) return login(host(lead[1]), port(lead[2]), lead[3]);
    const at = s.lastIndexOf('@'), at1 = s.indexOf('@');
    if (at > 0) {
      const cuts = [[s.slice(at + 1), s.slice(0, at)], [s.slice(0, at1), s.slice(at1 + 1)]];
      // 有两个 @（账号是邮箱）时，先看第一个前面是不是“主机:端口”
      for (const [where, who] of at1 === at ? cuts : cuts.reverse()) { const [h, p] = pair(where); if (h && p) return login(h, p, who, plain); }
    }
    const split = (sep) => {
      if (sep === ':' && /^(::|([0-9a-f]{1,4}:){1,7}:|([0-9a-f]{1,4}:){7}[0-9a-f]{1,4}(:|$))/i.test(s)) return null;
      let part = s.split(sep);
      if (sep === ':' && s.startsWith('[') && s.includes(']:')) part = [s.slice(0, s.indexOf(']') + 1), ...s.slice(s.indexOf(']') + 2).split(':')];
      // “主机:端口 账号 密码”“主机:端口 账号:密码”这样混着写的
      if (sep !== ':' && !port((part[1] || '').trim())) {
        const [h, p] = pair(part[0].trim());
        if (h && p) part = [h, String(p), ...(part.length === 2 && part[1].includes(':') ? [part[1].slice(0, part[1].indexOf(':')), part[1].slice(part[1].indexOf(':') + 1)] : part.slice(1))];
      }
      part = part.map((x, i) => (i < 2 || sep !== ':' ? x.trim() : x));
      const n = part.length, join = isStr(sep) ? sep : ' ';
      const first = made(host(part[0]), port(part[1] || ''), part[2], part.slice(3).join(join));
      const last = n >= 4 ? made(host(part[n - 2]), port(part[n - 1]), part[0], part.slice(1, n - 2).join(join)) : null;
      // 两头都像“主机:端口”时（账号正好像主机名、密码正好是数字），取主机里有点号的那个
      return first && last && !/[.:]/.test(first.host) && /[.:]/.test(last.host) ? last : first || last;
    };
    // 没有空白时先按冒号拆：账号密码里可能有分号、逗号、竖线；拆不出来再换别的分隔符
    const spaced = /\s/.test(s);
    return (spaced ? null : split(':')) || (s.includes('|') ? split('|') : spaced || /[,;]/.test(s) ? split(/[\s,;]+/) : null);
  }
  const bytes = (v) => new TextEncoder().encode(v).length;

  /** 备注按启动器的写法归一：\r\n 换成 \n */
  const normalizeNote = (v) => (isStr(v) ? v.replace(/\r\n/g, '\n') : v);

  FP.rules = {
    /**
     * Test-ProfileName，另加不可见字符、特殊空格、NFC 规范化（磁盘名、界面名和重名比较三者一致）、长度、首尾空格、
     * 末尾的点（Windows 会悄悄去掉）、保留名和同名（目录名不分大小写）
     */
    name(v, existing) {
      if (!isStr(v) || !v.trim()) return '请输入环境名称';
      if (INVALID_NAME.test(v)) return '不能包含 \\ / : * ? " < > | 等字符';
      const bad = nameCharError(v);
      if (bad) return bad;
      if (v !== v.normalize('NFC')) return '名称含未规范化的组合字符';
      if (/^\.+$/.test(v)) return '名称不能只由点组成';
      if (v.length > 64) return '最多 64 个字符';
      if (v !== v.trim() || v.endsWith('.')) return '名称不能以空格开头或结尾，也不能以点结尾';
      if (RESERVED_NAME.test(v)) return '不能使用 Windows 保留的名称（CON、NUL、COM1 等）';
      if (existing && existing.some((n) => String(n).toLowerCase() === v.toLowerCase())) return '已有同名环境';
      return '';
    },
    /** 先过字符集（防注入），再在内核的时区名单里区分大小写精确查找（list 为 getChoices().timezones，省略时只查字符集） */
    timezone(v, list) {
      if (!isStr(v) || !TZ_CHARS.test(v)) return '时区格式无效，例如 America/New_York';
      if (!Array.isArray(list) || !list.length) return '';
      const fix = timezoneFix(v, list);
      if (fix === v) return '';
      return fix ? `大小写不对，应写作 ${fix}` : '内核不认识这个时区，会悄悄回落到本机时区';
    },
    /** 语言形如 en-US；locales 为 getChoices().locales（内核语言包），省略时只查格式。规则见 langProblem */
    lang(v, locales) {
      if (!isStr(v) || !LANG_FORM.test(v)) return '语言格式无效，例如 en-US';
      if (!Array.isArray(locales) || !locales.length) return '';
      return langProblem(v, locales);
    },
    /** 数字字段（fp-ui.ps1 Get-UiNumber）：数字或数字文本，NaN、Infinity 一律无效 */
    hardwareConcurrency: (v) => (numberIn(v, 1, 1024, true) ? '' : 'CPU 线程取 1 – 1024 的整数'),
    textContrast: (v) => (numberIn(v, 0, 1) ? '' : 'contrast 取值 0 – 1'),
    textGamma: (v) => (numberIn(v, 1, 2.2) ? '' : 'gamma 取值 1 – 2.2'),
    deviceMemory: (v) => (numberIn(v, 0.25, 32) ? '' : '内存取值 0.25 – 32 GB'),
    /** 新建和修改只接受 Chrome、Edge 或不指定（区分大小写）；缺失或 '' 表示不指定 */
    brand: (v) => (v == null || v === '' || BRANDS.includes(v) ? '' : '品牌只能是 Chrome、Edge 或不指定'),
    /** 启动器对已有配置的品牌只查字符集（不在白名单里的照常传，但会提醒） */
    brandChars: (v) => (v == null || (isStr(v) && /^[A-Za-z0-9._-]{0,32}$/.test(v)) ? '' : '只能由字母、数字和 . _ - 组成，最长 32 个字符'),
    /** 不分大小写；缺失或 '' 表示不指定平台 */
    platform: (v) => (v == null || (isStr(v) && /^(windows|macos|linux)?$/i.test(v)) ? '' : '平台只能是 Windows、macOS、Linux 或不指定'),
    /** Test-Seed：纯数字、不以 0 开头、不超过 [long] 上限；用字符串比较，避免精度丢失 */
    seed(v) {
      const s = typeof v === 'number' ? String(v) : v;
      return isStr(s) && /^[1-9][0-9]{0,18}$/.test(s) && BigInt(s) <= MAX_LONG ? '' : '种子必须是 1 – 9223372036854775807 的整数';
    },
    /** WebGL 显卡：'real' 或 'seed'（缺失 = seed）；macOS / Linux 平台只能缺失或 seed */
    gpu(v, platform) {
      if (v == null) return '';
      if (v !== 'real' && v !== 'seed') return 'WebGL 显卡只能是真实显卡（real）或按种子档案（seed）';
      const pl = isStr(platform) ? platform.toLowerCase() : '';
      return v === 'real' && (pl === 'macos' || pl === 'linux') ? 'macOS / Linux 环境只能用按种子档案' : '';
    },
    /** 完整版本号：'engine'（与内核一致）或 'seed'（缺失 = seed） */
    fullVersion: (v) => (v == null || v === 'engine' || v === 'seed' ? '' : '完整版本号只能是与内核一致（engine）或按种子（seed）'),
    /** 本机代理：http:// 或 socks5:// 加 127.0.0.1:端口（1 – 65535）；'' 或缺失 = 跟随系统 */
    localProxy: (v) => (v == null || v === '' || parseLocalProxy(v) ? '' : '只能是 http:// 或 socks5:// 加 127.0.0.1:端口（1 – 65535）'),
    /** 自己的代理：http / https / socks5 加“主机:端口”；'' 或缺失 = 不用 */
    remoteProxy: (v) => (v == null || v === '' || parseRemoteProxy(v) ? '' : '代理要写成 http://、https:// 或 socks5:// 加“主机:端口”（端口 1 – 65535），账号密码单独填'),
    /** 代理账号：最多 255 个字节，不能有控制字符和冒号（HTTP 的登录格式是“账号:密码”） */
    remoteProxyUser(v) {
      if (v == null || v === '') return '';
      if (!isStr(v)) return '代理账号必须是文字';
      if (CONTROL.test(v)) return '代理账号不能包含控制字符';
      if (v.includes(':')) return '代理账号不能包含冒号';
      return bytes(v) > 255 ? '代理账号最多 255 个字节' : '';
    },
    remoteProxyPassword: (v) => (v == null || v === '' || (isStr(v) && !CONTROL.test(v) && v.isWellFormed?.() !== false && bytes(v) <= 255)
      ? '' : '代理密码最多 255 个字节，不能包含控制字符'),
    /** JSON 布尔；缺失 = false */
    requireProxy: (v) => (v == null || typeof v === 'boolean' ? '' : '只能是 true 或 false'),
    /** '' 或缺失 = 自动；否则必须是已知的内核目录名（区分大小写） */
    engine: (v) => (v == null || v === '' || ENGINE_IDS.includes(v) ? '' : '内核只能是自动或已知的内核目录'),
    /** 去首尾空白后 1 – 32 个字符，不含控制字符；'' 或 null 表示删除 */
    group(v) {
      if (v == null || v === '') return '';
      if (!isStr(v)) return '分组必须是文字';
      const t = v.trim();
      if (!t) return '分组不能只有空白';
      if (t.length > 32) return '分组最多 32 个字符';
      return CONTROL.test(t) ? '分组不能包含控制字符' : '';
    },
    /** 最多 500 个字符（\r\n 算一个换行），控制字符只允许换行；'' 或 null 表示删除 */
    note(v) {
      if (v == null || v === '') return '';
      if (!isStr(v)) return '备注必须是文字';
      const t = normalizeNote(v);
      if (t.length > 500) return '备注最多 500 个字符';
      return NOTE_CONTROL.test(t) ? '备注里只能换行，不能有制表符等控制字符' : '';
    },

    // 规则用到的常量和小工具（不是字段规则）
    ENGINE_IDS, BRANDS, timezoneFix, hasLocale, parseLocalProxy, parseRemoteProxy, proxyHostOk, parseProxyText, normalizeNote,
  };
})();
