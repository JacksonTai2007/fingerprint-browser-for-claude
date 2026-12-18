/*
 * 环境自检页：在环境里以 file:// 打开，采集网页能看到的值，与启动器给的预期值（#e=<base64url UTF-8 JSON>）逐项比对。
 * 不发任何网络请求（CSP 也不允许）；页面上的文字一律用 textContent 写入。
 *
 *   FPCheck.collect()                    异步采集，返回可 JSON 序列化的 observed
 *   FPCheck.evaluate(observed, expected) 纯函数，返回 [{ id, section, status: 'ok'|'warn'|'info'|'na', title, detail }]
 *   FPCheck.decodeExpected(hash)         解析 location.hash，返回 { expected, error }
 *
 * 完成后设 window.__fpCheck = { done: true, report, observed }。
 * 没有预期值（或解不开）时只显示采集结果，所有比对项一律为 na：连只看采集结果自身的项（WebGL 与 WebGPU、WebRTC、定位权限、
 * 字体大小写、窗口）也不判定，因为不知道这个窗口是不是启动器按设置打开的。
 */
(function () {
  'use strict';

  // ---------- 规则表（顺序即报告顺序） ----------
  const SECTIONS = {
    region: '区域与语言',
    ident: '浏览器标识',
    hw: '硬件与屏幕',
    gpu: '显卡',
    render: 'Canvas、音频与 ClientRects',
    net: '网络与权限',
    font: '字体',
  };
  const RULES = [
    ['tz.fallback', 'region', '时区'],
    ['intl.locale', 'region', '日期与数字区域（Intl）'],
    ['lang.languages', 'region', '语言列表'],
    ['hw.concurrency', 'hw', 'CPU 线程数'],
    ['hw.memory', 'hw', '内存'],
    ['ua.brand', 'ident', '品牌'],
    ['ua.fullVersion', 'ident', '完整版本号'],
    ['ua.platform', 'ident', '操作系统'],
    ['gpu.vendorMatch', 'gpu', 'WebGL 与 WebGPU 的显卡'],
    ['gpu.expected', 'gpu', 'WebGL 显卡档案'],
    ['canvas.trap', 'render', 'Canvas 像素读回'],
    ['canvas.measureText', 'render', '文字宽度（measureText）'],
    ['audio.passthrough', 'render', '音频直通'],
    ['rects.grid', 'render', 'ClientRects 坐标'],
    ['webrtc.leak', 'net', 'WebRTC 本机地址'],
    ['perm.geolocation', 'net', '定位权限'],
    ['touch.platform', 'hw', '触控'],
    ['fonts.case', 'font', '字体名大小写'],
    ['fonts.cjkLang', 'font', '语言包字体'],
    ['voices.lang', 'region', '语音'],
    ['screen.window', 'hw', '窗口与屏幕'],
  ];

  // 时区比对用的固定时刻（UTC 正午），覆盖南北半球夏令时；采集时另加当前时刻。
  const TZ_SAMPLE_TIMES = [
    Date.UTC(2025, 0, 15, 12), Date.UTC(2025, 2, 20, 12), Date.UTC(2025, 3, 15, 12), Date.UTC(2025, 6, 15, 12),
    Date.UTC(2025, 9, 15, 12), Date.UTC(2025, 10, 15, 12), Date.UTC(2026, 0, 15, 12), Date.UTC(2026, 6, 15, 12),
  ];

  // 常见 Office / 第三方字体：内核的种子随机隐藏只作用于这类字体（Windows 自带字体不隐藏）。
  const CASE_FONTS = [
    'Agency FB', 'Algerian', 'Bauhaus 93', 'Bell MT', 'Bodoni MT', 'Book Antiqua', 'Bookman Old Style', 'Britannic Bold',
    'Broadway', 'Brush Script MT', 'Castellar', 'Century', 'Century Gothic', 'Chiller', 'Colonna MT', 'Cooper Black',
    'Elephant', 'Footlight MT Light', 'Forte', 'Franklin Gothic Book', 'Garamond', 'Gigi', 'Gill Sans MT', 'Goudy Old Style',
    'Haettenschweiler', 'High Tower Text', 'Jokerman', 'Lucida Bright', 'Lucida Sans', 'Magneto', 'Mistral',
    'Monotype Corsiva', 'MS Reference Sans Serif', 'Onyx', 'Papyrus', 'Perpetua', 'Ravie', 'Rockwell', 'Stencil',
    'Tw Cen MT', 'Vivaldi', 'Wide Latin',
  ];
  // 各语言的“补充字体”（随 Windows 语言包安装，基础系统里没有）。
  const CJK_PACK_FONTS = {
    'zh-Hans': ['SimHei', 'DengXian', 'KaiTi', 'FangSong'],
    'zh-Hant': ['MingLiU', 'PMingLiU', 'MingLiU_HKSCS', 'DFKai-SB'],
    ja: ['Meiryo', 'MS Mincho', 'Yu Mincho', 'BIZ UDGothic'],
    ko: ['Batang', 'Dotum', 'Gulim', 'Gungsuh'],
  };
  const CJK_LABEL = { 'zh-Hans': '简体中文', 'zh-Hant': '繁体中文', ja: '日文', ko: '韩文' };

  // measureText 样本：每段宽度都在 256px 以内，未加噪时宽度是 1/65536 的整数倍（HarfBuzz 16.16 定点）。
  const TEXT_SAMPLES = [
    ['16px Arial', 'Hello world'], ['17px Arial', 'Hello rects world'], ['15px "Times New Roman"', 'Sphinx of black quartz'],
    ['13px "Segoe UI"', 'The quick brown fox'], ['21px Georgia', 'Pack my box 0123'], ['16px Verdana', 'Mmmm lli 0123'],
    ['14px Tahoma', 'abcdefghij'],
  ];
  const RECT_SAMPLES = [
    ['17px Arial', 'Hello rects world'], ['15.5px "Times New Roman"', 'Sphinx of black quartz'],
    ['13px "Segoe UI"', 'The quick brown fox jumps'], ['21px Georgia', 'Pack my box 0123'],
  ];

  const PLATFORMS = {
    windows: { label: 'Windows', ua: /\(Windows NT 10\.0; Win64; x64\)/, nav: /^Win32$/, ch: 'Windows' },
    macos: { label: 'macOS', ua: /\(Macintosh; Intel Mac OS X [0-9_]+\)/, nav: /^MacIntel$/, ch: 'macOS' },
    linux: { label: 'Linux', ua: /\(X11; Linux x86_64\)/, nav: /^Linux/, ch: 'Linux' },
  };

  const PCI_VENDORS = {
    '0x10de': 'nvidia', '0x8086': 'intel', '0x1002': 'amd', '0x1022': 'amd', '0x106b': 'apple',
    '0x5143': 'qualcomm', '0x13b5': 'arm', '0x1ae0': 'google', '0x1414': 'microsoft',
  };
  // NVIDIA 设备号高字节 → 架构（与 Dawn 的 WebGPU architecture 名一致）。
  const NVIDIA_ARCH = {
    0x13: 'maxwell', 0x14: 'maxwell', 0x16: 'maxwell', 0x17: 'maxwell',
    0x15: 'pascal', 0x1b: 'pascal', 0x1c: 'pascal', 0x1d: 'pascal',
    0x1e: 'turing', 0x1f: 'turing', 0x21: 'turing',
    0x20: 'ampere', 0x22: 'ampere', 0x24: 'ampere', 0x25: 'ampere', 0x23: 'hopper',
    0x26: 'lovelace', 0x27: 'lovelace', 0x28: 'lovelace',
    0x29: 'blackwell', 0x2b: 'blackwell', 0x2c: 'blackwell', 0x2d: 'blackwell', 0x2f: 'blackwell',
  };

  // ---------- 小工具 ----------
  const isObj = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
  const str = (v) => (typeof v === 'string' ? v : '');
  const num = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : null);
  const arr = (v) => (Array.isArray(v) ? v : null);
  const primaryLang = (tag) => str(tag).split('-')[0].toLowerCase();
  const uniq = (a) => Array.from(new Set(a));
  const joinList = (a) => a.join('、');
  const sameList = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);
  const GREASE = /^\s*Not.*Brand\s*$/;

  function fmtOffset(min) {
    if (num(min) === null) return '?';
    const sign = min < 0 ? '−' : '+';
    const abs = Math.abs(min);
    return `UTC${sign}${String(Math.floor(abs / 60)).padStart(2, '0')}:${String(abs % 60).padStart(2, '0')}`;
  }

  function zoneFormatter(zone) {
    try {
      return new Intl.DateTimeFormat('en-US', {
        timeZone: zone, hourCycle: 'h23', year: 'numeric', month: 'numeric', day: 'numeric',
        hour: 'numeric', minute: 'numeric', second: 'numeric',
      });
    } catch (err) {
      return null;
    }
  }

  function zoneOffsetAt(fmt, t) {
    const p = {};
    for (const part of fmt.formatToParts(new Date(t))) p[part.type] = part.value;
    const base = Math.floor(t / 1000) * 1000;
    const wall = Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), Number(p.hour) % 24, Number(p.minute), Number(p.second));
    return Math.round((wall - base) / 60000);
  }

  // 某个时区在给定时刻的偏移（分钟，东正西负）；内核不认识这个时区时返回 null。
  function zoneOffsets(zone, times) {
    const fmt = zoneFormatter(zone);
    if (!fmt) return null;
    return (times || TZ_SAMPLE_TIMES).map((t) => ({ t, off: zoneOffsetAt(fmt, t) }));
  }

  function canonicalZone(zone) {
    const fmt = zoneFormatter(zone);
    return fmt ? fmt.resolvedOptions().timeZone : null;
  }

  function gpuFamily(text) {
    const s = str(text).trim().toLowerCase();
    if (!s) return '';
    if (PCI_VENDORS[s]) return PCI_VENDORS[s];
    if (/nvidia|geforce|quadro/.test(s)) return 'nvidia';
    if (s.includes('intel')) return 'intel';
    if (/\bamd\b|\bati\b|radeon|advanced micro devices/.test(s)) return 'amd';
    if (s.includes('apple')) return 'apple';
    if (/qualcomm|adreno/.test(s)) return 'qualcomm';
    if (/\barm\b|mali/.test(s)) return 'arm';
    if (/swiftshader|google/.test(s)) return 'google';
    if (s.includes('microsoft')) return 'microsoft';
    return s;
  }

  // WebGL 厂商族：优先取 ANGLE 渲染器串里的厂商，其次 “Google Inc. (X)”。
  function webglFamily(gl) {
    const angle = /^ANGLE \(([^,]+),/.exec(str(gl.unmaskedRenderer));
    if (angle) return gpuFamily(angle[1]);
    const inner = /\(([^)]+)\)\s*$/.exec(str(gl.unmaskedVendor));
    return gpuFamily(inner ? inner[1] : (gl.unmaskedVendor || gl.unmaskedRenderer));
  }

  function nvidiaArch(renderer) {
    const m = /\(0x([0-9a-f]{4,8})\)/i.exec(str(renderer));
    if (!m) return '';
    const id = parseInt(m[1], 16) & 0xffff;
    return NVIDIA_ARCH[id >> 8] || '';
  }

  // ICE 候选里的地址：去掉 IPv6 的方括号和 %网卡后缀
  const bareAddress = (s) => str(s).replace(/^\[|\]$/g, '').replace(/%.*$/, '');

  function isIpLiteral(s) {
    const a = bareAddress(s);
    return /^\d{1,3}(\.\d{1,3}){3}$/.test(a) || (/^[0-9a-f:.]+$/i.test(a) && a.includes(':'));
  }

  function isQuietIp(s) {
    // 未指定地址和回环地址不暴露网卡信息
    const a = bareAddress(s);
    return a === '0.0.0.0' || a === '::' || a === '::1' || /^127\./.test(a);
  }

  function isPrivateIp(s) {
    const a = bareAddress(s);
    const v4 = /^(\d+)\.(\d+)\.\d+\.\d+$/.exec(a);
    if (v4) {
      const x = Number(v4[1]); const y = Number(v4[2]);
      return x === 10 || (x === 172 && y >= 16 && y <= 31) || (x === 192 && y === 168) || (x === 169 && y === 254) ||
        (x === 100 && y >= 64 && y <= 127);
    }
    return /^f[cd]/i.test(a) || /^fe[89ab]/i.test(a);
  }

  function platformKey(e) {
    const p = str(e && e.platform).toLowerCase();
    return p || 'windows'; // 空 = 本机；启动器只在 Windows 上运行
  }

  function workerOf(o) {
    return isObj(o.worker) ? o.worker : null;
  }

  function cjkVariant(lang) {
    const p = primaryLang(lang);
    if (p === 'zh') return /^zh-(tw|hk|mo|hant)\b/i.test(str(lang)) ? 'zh-Hant' : 'zh-Hans';
    return p === 'ja' || p === 'ko' ? p : '';
  }

  function hashBytes(data) {
    let h = 0x811c9dc5;
    for (let i = 0; i < data.length; i++) {
      h ^= data[i];
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h;
  }

  // ---------- 判定（纯函数） ----------
  const result = (status, detail) => ({ status, detail });
  const ok = (d) => result('ok', d);
  const warn = (d) => result('warn', d);
  const info = (d) => result('info', d);
  const na = (d) => result('na', d);
  const NO_EXPECTED = '没有预期值，无法比对';

  function ruleTimezone(o, e) {
    if (!e) return na(NO_EXPECTED);
    const want = str(e.timezone);
    if (!want) return na('预期值里没有时区');
    const intl = isObj(o.intl) ? o.intl : {};
    const got = str(intl.timeZone);
    if (!got) return na('读不到 Intl 时区');
    const samples = (arr(intl.offsets) || []).filter((s) => isObj(s) && num(s.t) !== null && num(s.off) !== null);
    const times = samples.map((s) => s.t);
    const nowOff = samples.length ? samples[samples.length - 1].off : null;
    const gotOffsets = zoneOffsets(got, times);
    if (gotOffsets) {
      const i = samples.findIndex((s, k) => s.off !== gotOffsets[k].off);
      if (i >= 0) {
        return warn(`Intl 时区是 ${got}，但 Date 在 ${new Date(samples[i].t).toISOString().slice(0, 10)} 的偏移是 ` +
          `${fmtOffset(samples[i].off)}（该时区应为 ${fmtOffset(gotOffsets[i].off)}）：两者不一致`);
      }
    }
    if (got === want) return ok(`时区 ${got} 已生效（当前 ${fmtOffset(nowOff)}）`);
    const canon = canonicalZone(want);
    if (canon === null) {
      return warn(`内核不认识预期时区「${want}」，网页看到的是 ${got}（${fmtOffset(nowOff)}）：时区悄悄回落到了本机`);
    }
    // 只认别名：两个名字由浏览器规范化（canonicalZone）后相同。偏移相同但名字不同的时区（上海与新加坡、柏林与巴黎）
    // 网页直接读 resolvedOptions().timeZone 就能看出来，不能按同一时区处理
    if (canon === got || canonicalZone(got) === canon) return ok(`时区 ${want} 已生效（内核写作 ${got}，是同一时区的别名）`);
    const wantOffsets = zoneOffsets(want, times);
    const wantNow = wantOffsets && wantOffsets.length ? wantOffsets[wantOffsets.length - 1].off : null;
    if (samples.length && wantOffsets && samples.every((s, k) => s.off === wantOffsets[k].off)) {
      return warn(`网页读到的时区名是 ${got}，与设置的 ${want} 不同（偏移相同，但网页能读到名字）：时区可能没有生效，回落到了本机`);
    }
    return warn(`网页看到的时区是 ${got}（${fmtOffset(nowOff)}），预期 ${want}（${fmtOffset(wantNow)}）：时区没有生效，可能回落到了本机`);
  }

  function ruleIntlLocale(o, e) {
    if (!e) return na(NO_EXPECTED);
    const lang = str(e.lang);
    if (!lang) return na('预期值里没有语言');
    const loc = str(isObj(o.intl) && o.intl.locale);
    if (!loc) return na('读不到 Intl 区域');
    if (primaryLang(loc) === primaryLang(lang)) {
      return ok(loc === lang ? `Intl 区域 ${loc}` : `Intl 区域 ${loc}（语言 ${lang} 按内核语言包映射，属正常）`);
    }
    return warn(`Intl 区域是 ${loc}，预期语言 ${lang}：内核没有对应的语言包，日期和数字格式回落到了本机区域`);
  }

  function ruleLanguages(o, e) {
    if (!e) return na(NO_EXPECTED);
    const accept = (arr(e.acceptLanguage) || []).filter((x) => typeof x === 'string' && x);
    const lang = str(e.lang);
    if (!accept.length && !lang) return na('预期值里没有语言');
    const nav = isObj(o.navigator) ? o.navigator : {};
    const got = arr(nav.languages);
    if (!got) return na('读不到 navigator.languages');
    const shown = `[${got.join(', ')}]`;
    if (accept.length && !sameList(got, accept)) return warn(`navigator.languages 是 ${shown}，预期 [${accept.join(', ')}]`);
    const first = accept.length ? accept[0] : lang;
    if (!accept.length && got[0] !== first) return warn(`navigator.languages 是 ${shown}，首项应为 ${first}`);
    if (str(nav.language) && nav.language !== first) return warn(`navigator.language 是 ${nav.language}，与语言列表首项 ${first} 不同`);
    const w = workerOf(o);
    if (w && arr(w.languages) && !sameList(w.languages, got)) return warn(`Worker 里的语言列表 [${w.languages.join(', ')}] 与页面 ${shown} 不同`);
    return ok(shown);
  }

  function ruleNavigatorNumber(o, e, key, label, unit) {
    if (!e) return na(NO_EXPECTED);
    const nav = isObj(o.navigator) ? o.navigator : {};
    const got = num(nav[key]);
    const w = workerOf(o);
    if (w && num(w[key]) !== null && got !== null && w[key] !== got) {
      return warn(`Worker 里的 ${label} 是 ${w[key]}${unit}，页面是 ${got}${unit}：两者不一致`);
    }
    const want = num(e[key]);
    if (want === null) return na(got === null ? '预期值没有指定' : `预期值没有指定（由内核决定）；网页看到 ${got}${unit}`);
    if (got === null) return na(`读不到 navigator.${key}`);
    return got === want ? ok(`${got}${unit}`) : warn(`网页看到 ${got}${unit}，预期 ${want}${unit}`);
  }

  function uaMajor(ua) {
    const m = / Chrome\/(\d+)\./.exec(str(ua));
    return m ? m[1] : '';
  }

  function ruleBrand(o, e) {
    if (!e) return na(NO_EXPECTED);
    const ua = str(isObj(o.navigator) && o.navigator.userAgent);
    const brands = isObj(o.uaData) ? arr(o.uaData.brands) : null;
    if (!ua || !brands) return na('读不到 userAgentData');
    const names = brands.map((b) => str(isObj(b) && b.brand)).filter((n) => n && !GREASE.test(n));
    const major = uaMajor(ua);
    const chromium = brands.find((b) => isObj(b) && b.brand === 'Chromium');
    if (major && chromium && String(chromium.version) !== major) {
      return warn(`UA 主版本 ${major} 与 userAgentData（Sec-CH-UA）里的 Chromium ${chromium.version} 不同`);
    }
    const engineVersion = str(isObj(e.engine) && e.engine.version);
    if (major && engineVersion && engineVersion.split('.')[0] !== major) {
      return warn(`UA 主版本 ${major} 与内核版本 ${engineVersion} 不同`);
    }
    const tail = (/Safari\/537\.36(.*)$/.exec(ua) || ['', ''])[1].trim();
    const edg = /(^|\s)Edg\//.test(tail);
    const extra = tail.split(/\s+/).filter((t) => t && !/^Edg\//.test(t));
    if (extra.length) return warn(`UA 末尾多出「${extra.join(' ')}」：内核不认识的品牌会被原样写进 UA`);
    const shown = names.filter((n) => n !== 'Chromium');
    const shownText = shown.length ? joinList(shown) : '只有 Chromium';
    const want = str(e.brand);
    if (want === 'Chrome') {
      return names.includes('Google Chrome') && !names.includes('Microsoft Edge') && !edg
        ? ok('Google Chrome') : warn(`预期 Chrome，网页看到的品牌是 ${shownText}${edg ? '，UA 带 Edg/' : ''}`);
    }
    if (want === 'Edge') {
      return names.includes('Microsoft Edge') && edg && !names.includes('Google Chrome')
        ? ok('Microsoft Edge（UA 带 Edg/）') : warn(`预期 Edge，网页看到的品牌是 ${shownText}${edg ? '' : '，UA 没有 Edg/'}`);
    }
    if (!want) return !shown.length && !edg ? ok('不指定品牌：只有 Chromium') : warn(`预期不指定品牌，网页看到 ${shownText}`);
    if (names.some((n) => n.toLowerCase() === want.toLowerCase())) return ok(want);
    return warn(`内核不识别品牌「${want}」，网页看到的是 ${shownText}，效果等同不指定`);
  }

  function ruleFullVersion(o, e) {
    if (!e) return na(NO_EXPECTED);
    const high = isObj(o.uaData) && isObj(o.uaData.high) ? o.uaData.high : null;
    if (!high) return na('读不到高熵 UA 值');
    const versions = (arr(high.fullVersionList) || []).filter((b) => isObj(b) && str(b.brand) && !GREASE.test(b.brand));
    const full = str(high.uaFullVersion);
    const describe = versions.map((b) => `${b.brand} ${b.version}`).join('、') || '空';
    const want = str(e.fullVersion);
    if (want) {
      const targets = versions.filter((b) => b.brand === 'Chromium' || b.brand === 'Google Chrome');
      if (!targets.length) return warn(`fullVersionList 里没有 Chromium / Google Chrome：${describe}`);
      if (targets.some((b) => b.version !== want) || (full && full !== want)) {
        return warn(`预期完整版本 ${want}（与内核一致），网页看到 ${describe}${full ? `，uaFullVersion ${full}` : ''}`);
      }
      return ok(`${want}（与内核一致）`);
    }
    const major = uaMajor(str(isObj(o.navigator) && o.navigator.userAgent));
    const majors = versions.map((b) => str(b.version).split('.')[0]).concat(full ? [full.split('.')[0]] : []);
    if (major && majors.some((m) => m !== major)) return warn(`完整版本的主版本与 UA 的 ${major} 不同：${describe}`);
    const engineVersion = str(isObj(e.engine) && e.engine.version);
    const chromium = versions.find((b) => b.brand === 'Chromium');
    if (engineVersion && chromium && chromium.version !== engineVersion) {
      // “与内核一致”只对 Chrome 品牌生效（启动器只在品牌为 Chrome 时传 --fingerprint-brand-version）
      return info(str(e.brand) === 'Chrome'
        ? `完整版本 ${chromium.version} 不是内核的真实版本 ${engineVersion}（按种子生成）；可在编辑页改为“与内核一致”`
        : `完整版本 ${chromium.version} 不是内核的真实版本 ${engineVersion}：品牌不是 Chrome 时完整版本号由内核按种子生成，启动参数改不了`);
    }
    return ok(describe);
  }

  function osToken(ua) {
    const m = /\(([^)]*)\)/.exec(str(ua));
    return m ? m[1] : str(ua);
  }

  function ruleUaPlatform(o, e) {
    if (!e) return na(NO_EXPECTED);
    const key = platformKey(e);
    const p = PLATFORMS[key];
    if (!p) return na(`预期平台「${e.platform}」无法比对`);
    const nav = isObj(o.navigator) ? o.navigator : {};
    if (!str(nav.userAgent)) return na('读不到 UA');
    const problems = [];
    if (!p.ua.test(nav.userAgent)) problems.push(`UA 系统段是「${osToken(nav.userAgent)}」`);
    if (!p.nav.test(str(nav.platform))) problems.push(`navigator.platform 是 ${str(nav.platform) || '空'}`);
    const ch = str(isObj(o.uaData) && o.uaData.platform);
    if (ch && ch !== p.ch) problems.push(`userAgentData.platform 是 ${ch}`);
    const w = workerOf(o);
    if (w && str(w.userAgent) && w.userAgent !== nav.userAgent) problems.push('Worker 里的 UA 与页面不同');
    if (w && str(w.platform) && w.platform !== nav.platform) problems.push(`Worker 里的 platform 是 ${w.platform}`);
    if (problems.length) return warn(`预期 ${p.label}：${problems.join('；')}`);
    const pv = str(isObj(o.uaData) && isObj(o.uaData.high) && o.uaData.high.platformVersion);
    return ok(`${p.label}${pv ? `（platformVersion ${pv}）` : ''}`);
  }

  function ruleGpuVendor(o) {
    const gl = isObj(o.webgl) ? o.webgl : null;
    if (!gl || !(str(gl.unmaskedRenderer) || str(gl.unmaskedVendor))) return na('读不到 WebGL 渲染器');
    const gpu = isObj(o.webgpu) ? o.webgpu : null;
    if (!gpu || gpu.available !== true) return na('浏览器没有 WebGPU，无法比对');
    const adapters = [['默认', gpu.default], ['高性能', gpu.highPerformance], ['省电', gpu.lowPower]].filter(([, a]) => isObj(a));
    if (!adapters.length) return na('没有 WebGPU 适配器，无法比对');
    const glFamily = webglFamily(gl);
    const glArch = glFamily === 'nvidia' ? nvidiaArch(gl.unmaskedRenderer) : '';
    const glName = str(gl.unmaskedRenderer) || str(gl.unmaskedVendor);
    const describe = (a) => [str(a.vendor) || '?', str(a.architecture)].filter(Boolean).join(' / ');
    const familyOf = (a) => gpuFamily(str(a.vendor) || str(a.description));
    const archMismatch = (a) => glArch && familyOf(a) === 'nvidia' && str(a.architecture) && a.architecture.toLowerCase() !== glArch;
    const matches = (a) => familyOf(a) === glFamily && !archMismatch(a);
    const [firstLabel, first] = adapters[0];
    if (matches(first)) return ok(`WebGL ${glFamily}${glArch ? ` / ${glArch}` : ''} 与 WebGPU ${describe(first)} 一致`);
    const alt = adapters.find(([, a]) => matches(a));
    if (alt) {
      return info(`${firstLabel} WebGPU 适配器是 ${describe(first)}，WebGL 是 ${glFamily}；${alt[0]}适配器与 WebGL 一致（双显卡机器上常见）`);
    }
    const reason = familyOf(first) !== glFamily ? '厂商不同' : `架构不同（WebGL 的设备号属于 ${glArch}）`;
    return warn(`WebGL 报 ${glName}，WebGPU 报 ${describe(first)}：${reason}，检测脚本对比两者即可识破。改用“真实显卡”可消除`);
  }

  function ruleGpuExpected(o, e) {
    if (!e) return na(NO_EXPECTED);
    const gl = isObj(o.webgl) ? o.webgl : null;
    const renderer = gl ? str(gl.unmaskedRenderer) : '';
    if (!renderer) return na('读不到 WebGL 渲染器');
    const key = platformKey(e);
    const profile = isObj(e.webgl) && str(e.webgl.renderer) ? e.webgl : null;
    if (profile) {
      if (renderer === profile.renderer && (!str(profile.vendor) || str(gl.unmaskedVendor) === profile.vendor)) {
        return ok(`按种子档案：${renderer}`);
      }
      return warn(`预期种子档案 ${profile.renderer}，网页看到 ${renderer}`);
    }
    if (key !== 'windows' && /direct3d|d3d1\d/i.test(renderer)) {
      return warn(`声明 ${PLATFORMS[key] ? PLATFORMS[key].label : key}，WebGL 渲染器却带 Direct3D（Windows 专有）：${renderer}`);
    }
    if (e.gpu === 'real') return ok(`真实显卡：${renderer}`);
    // Windows / macOS 按种子却没有预期档案：显卡档案表缺失或读不了（启动器照常启动并提醒），内核仍按种子伪装，只是没法比对
    if (key === 'windows' || key === 'macos') {
      return na(`没有预期的显卡档案（data\\gpu_profiles_150.json 缺失或读不了），无法比对；内核仍按种子伪装 WebGL，网页看到 ${renderer}`);
    }
    return ok(`没有种子档案，WebGL 不伪装：${renderer}`);
  }

  function naturalGate(e) {
    if (!e) return na(NO_EXPECTED);
    if (!(isObj(e.engine) && e.engine.naturalMode === true)) return na('只在隐私内核的自然模式下判定');
    if (e.canvas !== 'natural') {
      return na(`canvas=${str(e.canvas) || '未指定'}：噪声模式下 Canvas、音频、ClientRects 本来就会被改动，检测脚本能识破`);
    }
    return null;
  }

  function ruleCanvasTrap(o, e) {
    const gate = naturalGate(e);
    if (gate) return gate;
    const c = isObj(o.canvas) ? o.canvas : null;
    if (!c || num(c.trapMods) === null) return na('Canvas 不可用');
    const white = arr(c.white);
    const whiteOk = !!white && white.length === 4 && white.every((v) => v === 255);
    if (c.trapMods > 0 || !whiteOk) {
      return warn(`${c.trapMods} 个颜色通道被改动${whiteOk ? '' : '，纯白读回不是 255'}：Canvas 读回带噪声，检测脚本画几个像素就能识破`);
    }
    return ok(`${num(c.trapTotal) || 64} 个 1px 像素与纯色读回都原样`);
  }

  function ruleMeasureText(o, e) {
    const gate = naturalGate(e);
    if (gate) return gate;
    const samples = (arr(o.measureText) || []).filter((s) => isObj(s) && num(s.canvas) !== null && num(s.dom) !== null);
    if (!samples.length) return na('没有 measureText 样本');
    const noisy = samples.find((s) => !Number.isInteger(s.canvas * 65536));
    if (noisy) {
      return warn(`${str(noisy.font)} 的 measureText 宽度 ${noisy.canvas} 带有字形定点网格之外的小数（DOM 宽 ${noisy.dom}）：文字度量被加了噪声`);
    }
    const dpr = num(isObj(o.screen) && o.screen.devicePixelRatio);
    if (dpr === 1) {
      const off = samples.find((s) => Math.ceil(s.canvas * 64) / 64 !== s.dom);
      if (off) return warn(`${str(off.font)} 的 measureText 宽度 ${off.canvas} 与 DOM 宽度 ${off.dom} 对不上：Canvas 与网页排版用的不是同一个字体`);
    }
    return ok(`${samples.length} 段文字的 measureText 与 DOM 宽度一致${dpr === 1 ? '' : `（缩放 ${dpr}，只查定点网格）`}`);
  }

  function ruleAudio(o, e) {
    const gate = naturalGate(e);
    if (gate) return gate;
    const a = isObj(o.audio) ? o.audio : null;
    if (!a || typeof a.passthroughChanged !== 'boolean') return na('音频不可用');
    if (a.passthroughChanged || a.readBackChanged) {
      const where = [a.readBackChanged && '写入后读回', a.passthroughChanged && '穿过 OfflineAudioContext'].filter(Boolean).join('、');
      return warn(`已知信号${where}后被改动：音频带噪声`);
    }
    return ok('已知信号原样穿过 OfflineAudioContext');
  }

  function ruleRects(o, e) {
    const gate = naturalGate(e);
    if (gate) return gate;
    const r = isObj(o.rects) ? o.rects : null;
    if (!r || num(r.values) === null || num(r.offGrid) === null || num(r.mismatch) === null) return na('没有 ClientRects 样本');
    if (r.mismatch > 0) return warn(`${r.mismatch} 段文字的 Range 矩形与元素矩形不同：ClientRects 带噪声`);
    const dpr = num(r.dpr);
    if (dpr === 1 && r.offGrid > 0) return warn(`${r.offGrid}/${r.values} 个坐标不在 1/64 像素网格上：ClientRects 带噪声`);
    return ok(dpr === 1 ? `${r.values} 个坐标都在 1/64 像素网格上，Range 与元素矩形一致`
      : `Range 与元素矩形一致（缩放 ${dpr}，不查 1/64 网格）`);
  }

  function ruleWebRTC(o) {
    const r = isObj(o.webrtc) ? o.webrtc : null;
    if (!r || r.available !== true) return na('浏览器没有 WebRTC');
    const addrs = (arr(r.addresses) || []).filter((a) => typeof a === 'string');
    const ips = uniq(addrs.filter((a) => isIpLiteral(a) && !isQuietIp(a)).map(bareAddress));
    if (ips.length) {
      const priv = ips.filter(isPrivateIp);
      return warn(`ICE 候选里出现裸 IP：${joinList(ips)}${priv.length ? `（${priv.length} 个私网地址）` : ''}。网页不用 STUN 就能看到本机网卡地址`);
    }
    const mdns = addrs.filter((a) => /\.local$/i.test(a));
    if (mdns.length) return ok(`只有 mDNS 主机名（${mdns.length} 个），没有裸 IP`);
    return ok('没有收集到候选（非代理 UDP 已禁用）');
  }

  function ruleGeolocation(o) {
    const st = str(isObj(o.permissions) && o.permissions.geolocation);
    if (!st) return na('读不到定位权限状态');
    if (st === 'denied') return ok('denied（已拒绝）');
    return warn(`定位权限是 ${st}，启动器本应设为拒绝：可能首选项被改过，或这个窗口不是由启动器打开的`);
  }

  function ruleTouch(o, e) {
    if (!e) return na(NO_EXPECTED);
    const mtp = num(isObj(o.navigator) && o.navigator.maxTouchPoints);
    if (mtp === null) return na('读不到 maxTouchPoints');
    const coarse = isObj(o.pointer) && o.pointer.anyCoarse === true;
    if (platformKey(e) === 'macos') {
      return mtp > 0 || coarse
        ? warn(`声明 macOS，却有 ${mtp} 个触点${coarse ? '、触屏指针' : ''}：Mac 没有触屏，这是本机的真实值`) : ok('没有触点');
    }
    return ok(mtp > 0 ? `${mtp} 个触点（本机真实值，所有环境相同）` : '没有触点');
  }

  function caseDesc(v) {
    return ['原样', '大写', '小写'].map((k, i) => `${k}${v[i] ? '可见' : '隐藏'}`).join('、');
  }

  function ruleFontCase(o) {
    const probe = isObj(o.fonts) && isObj(o.fonts.caseProbe) ? o.fonts.caseProbe : null;
    if (!probe) return na('没有字体探测结果');
    const names = Object.keys(probe).filter((n) => Array.isArray(probe[n]) && probe[n].length === 3);
    const seen = names.filter((n) => probe[n].some(Boolean));
    if (!seen.length) return na(`探测的 ${names.length} 个字体本机都没有，无法比对`);
    const odd = seen.filter((n) => new Set(probe[n].map(Boolean)).size > 1);
    if (odd.length) {
      const shown = odd.slice(0, 5).map((n) => `${n}（${caseDesc(probe[n])}）`).join('；');
      return info(`同一字体换大小写后可见性不同：${shown}${odd.length > 5 ? ` 等 ${odd.length} 个` : ''}。` +
        '真实 Windows 的字体名不分大小写；根因在内核的随机隐藏字体，启动参数改不了');
    }
    return ok(`探测 ${names.length} 个字体（本机有 ${seen.length} 个），可见性与大小写无关`);
  }

  function ruleCjkFonts(o, e) {
    if (!e) return na(NO_EXPECTED);
    const lang = str(e.lang);
    if (!lang) return na('预期值里没有语言');
    const variant = cjkVariant(lang);
    if (!variant) return na(`语言 ${lang} 不是中文、日文或韩文`);
    const probe = isObj(o.fonts) && isObj(o.fonts.cjk) ? o.fonts.cjk : null;
    const names = CJK_PACK_FONTS[variant];
    if (!probe || names.some((n) => typeof probe[n] !== 'boolean')) return na('没有语言包字体的探测结果');
    const seen = names.filter((n) => probe[n]);
    if (seen.length) return ok(`能看到 ${joinList(seen)}`);
    return info(`语言是 ${lang}，却看不到 ${joinList(names)} 这些${CJK_LABEL[variant]}语言包字体，真实的同语言 Windows 一般都有。` +
      '可能是内核隐藏了它们（根因在内核），也可能本机没装该语言的补充字体');
  }

  function ruleVoices(o, e) {
    if (!e) return na(NO_EXPECTED);
    const lang = str(e.lang);
    if (!lang) return na('预期值里没有语言');
    const voices = arr(o.voices);
    if (!voices) return na('读不到语音列表');
    const want = primaryLang(lang);
    if (!voices.length) return info(`没有任何语音：本机没有 ${lang} 语音（内核只保留与语言一致的语音），真实 Chrome 一般至少有系统语音`);
    const local = voices.filter((v) => isObj(v) && v.localService !== false);
    const match = local.filter((v) => primaryLang(v.lang) === want);
    const otherLangs = uniq(local.filter((v) => primaryLang(v.lang) !== want).map((v) => str(v.lang) || '?'));
    if (local.length && !match.length) return warn(`语言是 ${lang}，系统语音却全是 ${joinList(otherLangs)}：暴露了本机的系统语言`);
    if (otherLangs.length) return info(`除 ${want} 外还有 ${joinList(otherLangs)} 的系统语音`);
    if (!local.length) return info(`只有 ${voices.length} 个在线语音，没有系统语音`);
    return ok(`${match.length} 个 ${want} 系统语音`);
  }

  function ruleScreen(o) {
    const s = isObj(o.screen) ? o.screen : null;
    if (!s) return na('读不到屏幕信息');
    const v = {};
    for (const k of ['width', 'height', 'availWidth', 'availHeight', 'outerWidth', 'outerHeight']) {
      v[k] = num(s[k]);
      if (v[k] === null) return na(`读不到 ${k}`);
    }
    // 最大化窗口在 Windows 上会带不可见边框、小数缩放会有 1–2px 舍入，各留一点余量
    const problems = [];
    if (v.outerWidth > v.width + 16 || v.outerHeight > v.height + 16) {
      problems.push(`窗口 ${v.outerWidth}×${v.outerHeight} 比屏幕 ${v.width}×${v.height} 大`);
    }
    if (v.availWidth > v.width + 1 || v.availHeight > v.height + 1) {
      problems.push(`可用区域 ${v.availWidth}×${v.availHeight} 比屏幕 ${v.width}×${v.height} 大（缩放可能被算了两次）`);
    }
    if (problems.length) return warn(problems.join('；'));
    const dpr = num(s.devicePixelRatio);
    return ok(`屏幕 ${v.width}×${v.height}，可用 ${v.availWidth}×${v.availHeight}，窗口 ${v.outerWidth}×${v.outerHeight}` +
      `${dpr !== null ? `，缩放 ${dpr}` : ''}`);
  }

  const RULE_FUNCS = {
    'tz.fallback': ruleTimezone,
    'intl.locale': ruleIntlLocale,
    'lang.languages': ruleLanguages,
    'hw.concurrency': (o, e) => ruleNavigatorNumber(o, e, 'hardwareConcurrency', 'CPU 线程数', ''),
    'hw.memory': (o, e) => ruleNavigatorNumber(o, e, 'deviceMemory', '内存', ' GB'),
    'ua.brand': ruleBrand,
    'ua.fullVersion': ruleFullVersion,
    'ua.platform': ruleUaPlatform,
    'gpu.vendorMatch': ruleGpuVendor,
    'gpu.expected': ruleGpuExpected,
    'canvas.trap': ruleCanvasTrap,
    'canvas.measureText': ruleMeasureText,
    'audio.passthrough': ruleAudio,
    'rects.grid': ruleRects,
    'webrtc.leak': ruleWebRTC,
    'perm.geolocation': ruleGeolocation,
    'touch.platform': ruleTouch,
    'fonts.case': ruleFontCase,
    'fonts.cjkLang': ruleCjkFonts,
    'voices.lang': ruleVoices,
    'screen.window': ruleScreen,
  };

  function evaluate(observed, expected) {
    const o = isObj(observed) ? observed : {};
    const e = isObj(expected) ? expected : null;
    return RULES.map(([id, section, title]) => {
      let r;
      if (!e) {
        r = na(NO_EXPECTED);
      } else {
        try {
          r = RULE_FUNCS[id](o, e);
        } catch (err) {
          r = na(`判定出错：${err && err.message ? err.message : err}`);
        }
      }
      return { id, section: SECTIONS[section], status: r.status, title, detail: r.detail };
    });
  }

  // ---------- 预期值 ----------
  function decodeExpected(hash) {
    const m = /(?:^#|&)e=([^&]*)/.exec(str(hash));
    if (!m) return { expected: null, error: '' };
    try {
      const b64 = m[1].replace(/-/g, '+').replace(/_/g, '/').replace(/=+$/, '');
      if (!/^[A-Za-z0-9+/]*$/.test(b64) || b64.length % 4 === 1) throw new Error('不是 base64url');
      const bin = atob(b64 + '==='.slice((b64.length + 3) % 4));
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const value = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes));
      if (!isObj(value)) throw new Error('不是 JSON 对象');
      if (value.v !== 1) throw new Error(`版本 ${JSON.stringify(value.v)} 不支持`);
      return { expected: value, error: '' };
    } catch (err) {
      return { expected: null, error: `预期值解不开（${err && err.message ? err.message : err}）` };
    }
  }

  // ---------- 采集 ----------
  function withTimeout(promise, ms, label) {
    let timer;
    const limit = new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(new Error(`${label}：超时（${ms} ms）`)), ms);
    });
    return Promise.race([Promise.resolve(promise), limit]).finally(() => clearTimeout(timer));
  }

  function makeProbeHost() {
    const host = document.createElement('div');
    const s = host.style;
    s.position = 'absolute';
    s.left = '0';
    s.top = '0';
    s.width = '1200px';
    s.visibility = 'hidden';
    s.pointerEvents = 'none';
    s.letterSpacing = 'normal';
    s.wordSpacing = 'normal';
    s.textTransform = 'none';
    s.fontKerning = 'auto';
    s.fontFeatureSettings = 'normal';
    s.fontVariantLigatures = 'normal';
    s.textRendering = 'auto';
    s.whiteSpace = 'nowrap';
    host.setAttribute('aria-hidden', 'true');
    (document.body || document.documentElement).appendChild(host);
    return host;
  }

  function collectNavigator() {
    const n = navigator;
    return {
      userAgent: n.userAgent, appVersion: n.appVersion, platform: n.platform, vendor: n.vendor,
      language: n.language, languages: Array.from(n.languages || []),
      hardwareConcurrency: num(n.hardwareConcurrency), deviceMemory: num(n.deviceMemory),
      maxTouchPoints: num(n.maxTouchPoints), webdriver: n.webdriver === true, pdfViewerEnabled: n.pdfViewerEnabled === true,
      cookieEnabled: n.cookieEnabled === true,
    };
  }

  function collectPointer() {
    const mq = (q) => window.matchMedia(q).matches;
    return { anyCoarse: mq('(any-pointer: coarse)'), anyFine: mq('(any-pointer: fine)'), hover: mq('(hover: hover)') };
  }

  function collectScreen() {
    const s = window.screen;
    return {
      width: s.width, height: s.height, availWidth: s.availWidth, availHeight: s.availHeight,
      availLeft: num(s.availLeft), availTop: num(s.availTop), colorDepth: s.colorDepth, pixelDepth: s.pixelDepth,
      devicePixelRatio: window.devicePixelRatio, outerWidth: window.outerWidth, outerHeight: window.outerHeight,
      innerWidth: window.innerWidth, innerHeight: window.innerHeight, screenX: window.screenX, screenY: window.screenY,
      isExtended: typeof s.isExtended === 'boolean' ? s.isExtended : null,
    };
  }

  function collectIntl() {
    const ro = Intl.DateTimeFormat().resolvedOptions();
    const times = TZ_SAMPLE_TIMES.concat([Date.now()]);
    return {
      timeZone: ro.timeZone, locale: ro.locale, calendar: ro.calendar, numberingSystem: ro.numberingSystem,
      numberLocale: new Intl.NumberFormat().resolvedOptions().locale,
      offsets: times.map((t) => ({ t, off: -new Date(t).getTimezoneOffset() })),
      dateString: new Date(TZ_SAMPLE_TIMES[0]).toString(),
    };
  }

  async function collectUaData() {
    const d = navigator.userAgentData;
    if (!d) return null;
    const out = { brands: Array.from(d.brands || []).map((b) => ({ brand: b.brand, version: b.version })), mobile: d.mobile, platform: d.platform, high: null };
    const hints = ['architecture', 'bitness', 'model', 'platformVersion', 'uaFullVersion', 'fullVersionList', 'wow64', 'formFactors'];
    out.high = JSON.parse(JSON.stringify(await withTimeout(d.getHighEntropyValues(hints), 10000, '高熵 UA 值')));
    return out;
  }

  const WORKER_SOURCE = 'self.onmessage=function(){var n=self.navigator||{};var tz="";' +
    'try{tz=Intl.DateTimeFormat().resolvedOptions().timeZone}catch(e){}' +
    'postMessage({userAgent:n.userAgent||"",platform:n.platform||"",language:n.language||"",' +
    'languages:Array.prototype.slice.call(n.languages||[]),' +
    'hardwareConcurrency:typeof n.hardwareConcurrency==="number"?n.hardwareConcurrency:null,' +
    'deviceMemory:typeof n.deviceMemory==="number"?n.deviceMemory:null,timeZone:tz})};';

  async function collectWorker() {
    if (typeof Worker !== 'function') return null;
    const url = URL.createObjectURL(new Blob([WORKER_SOURCE], { type: 'text/javascript' }));
    let worker = null;
    try {
      worker = new Worker(url);
      const reply = new Promise((resolve, reject) => {
        worker.onmessage = (ev) => resolve(ev.data);
        worker.onerror = (ev) => reject(new Error(ev.message || 'Worker 出错'));
      });
      worker.postMessage(0);
      return await withTimeout(reply, 10000, 'Worker');
    } finally {
      if (worker) worker.terminate();
      URL.revokeObjectURL(url);
    }
  }

  function collectCanvas() {
    const t = document.createElement('canvas');
    t.width = 8;
    t.height = 8;
    const tx = t.getContext('2d');
    const cols = [];
    for (let i = 0; i < 64; i++) {
      const c = [(i * 37 + 11) % 256, (i * 91 + 7) % 256, (i * 53 + 3) % 256];
      cols.push(c);
      tx.fillStyle = `rgb(${c[0]},${c[1]},${c[2]})`;
      tx.fillRect(i % 8, (i / 8) | 0, 1, 1);
    }
    const td = tx.getImageData(0, 0, 8, 8).data;
    let mods = 0;
    for (let i = 0; i < 64; i++) for (let k = 0; k < 3; k++) if (td[i * 4 + k] !== cols[i][k]) mods++;
    const s = document.createElement('canvas');
    s.width = 4;
    s.height = 4;
    const sx = s.getContext('2d');
    sx.fillStyle = '#ffffff';
    sx.fillRect(0, 0, 4, 4);
    const white = Array.from(sx.getImageData(1, 1, 1, 1).data);
    // 只用于展示：几何图形（所有环境相同）与文字（随文字渲染参数不同）的哈希
    const g = document.createElement('canvas');
    g.width = 240;
    g.height = 60;
    const gx = g.getContext('2d');
    gx.fillStyle = '#f60';
    gx.fillRect(10, 10, 90, 30);
    gx.strokeStyle = '#069';
    gx.lineWidth = 3;
    gx.beginPath();
    gx.arc(150, 30, 20, 0, Math.PI * 2);
    gx.stroke();
    const geometryHash = hashBytes(gx.getImageData(0, 0, 240, 60).data);
    gx.clearRect(0, 0, 240, 60);
    gx.fillStyle = '#123';
    gx.font = '18px Arial';
    gx.fillText('Cwm fjordbank glyphs 0123', 4, 36);
    const textHash = hashBytes(gx.getImageData(0, 0, 240, 60).data);
    return { trapMods: mods, trapTotal: 64, white, geometryHash, textHash };
  }

  function collectMeasureText(host) {
    const ctx = document.createElement('canvas').getContext('2d');
    return TEXT_SAMPLES.map(([font, text]) => {
      const span = document.createElement('span');
      span.style.font = font;
      span.textContent = text;
      host.appendChild(span);
      const dom = span.getBoundingClientRect().width;
      span.remove();
      ctx.font = font;
      return { font, text, canvas: ctx.measureText(text).width, dom };
    });
  }

  function collectRects(host) {
    const box = document.createElement('div');
    box.style.position = 'absolute';
    box.style.left = '13.3px';
    box.style.top = '7.7px';
    box.style.width = '600px';
    host.appendChild(box);
    const onGrid = (v) => Math.abs(v * 64 - Math.round(v * 64)) < 1e-6;
    const flat = (rects) => Array.from(rects).map((r) => [r.x, r.y, r.width, r.height]);
    let values = 0;
    let offGrid = 0;
    let mismatch = 0;
    for (const [font, text] of RECT_SAMPLES) {
      const span = document.createElement('span');
      span.style.font = font;
      span.textContent = text;
      box.appendChild(span);
      box.appendChild(document.createElement('br'));
      const range = document.createRange();
      range.selectNodeContents(span);
      const el = flat(span.getClientRects());
      const rg = flat(range.getClientRects());
      const boxes = flat([span.getBoundingClientRect(), range.getBoundingClientRect()]);
      for (const v of [].concat(...el, ...rg, ...boxes)) {
        values++;
        if (!onGrid(v)) offGrid++;
      }
      if (JSON.stringify(el) !== JSON.stringify(rg)) mismatch++;
    }
    box.remove();
    return { values, offGrid, mismatch, dpr: window.devicePixelRatio };
  }

  function fontDetector() {
    const ctx = document.createElement('canvas').getContext('2d');
    const bases = ['monospace', 'sans-serif', 'serif'];
    const samples = ['mmmmmmmmmmlli', 'BESbswy 0123', '中文字体 漢字 あいう 한국어'];
    const base = {};
    for (const b of bases) {
      base[b] = samples.map((t) => {
        ctx.font = `72px ${b}`;
        return ctx.measureText(t).width;
      });
    }
    return (name) => bases.some((b) => samples.some((t, i) => {
      ctx.font = `72px "${name}", ${b}`;
      return ctx.measureText(t).width !== base[b][i];
    }));
  }

  function collectFonts() {
    const has = fontDetector();
    const caseProbe = {};
    for (const n of CASE_FONTS) caseProbe[n] = [has(n), has(n.toUpperCase()), has(n.toLowerCase())];
    const cjk = {};
    for (const names of Object.values(CJK_PACK_FONTS)) for (const n of names) cjk[n] = has(n);
    return { caseProbe, cjk };
  }

  function collectSystemFonts(host) {
    const el = document.createElement('div');
    host.appendChild(el);
    const out = {};
    for (const k of ['caption', 'icon', 'menu', 'message-box', 'small-caption', 'status-bar']) {
      el.style.font = k;
      out[k] = getComputedStyle(el).fontFamily;
    }
    el.remove();
    return out;
  }

  function collectWebGL() {
    const canvas = document.createElement('canvas');
    canvas.width = 64;
    canvas.height = 64;
    const gl = canvas.getContext('webgl', { preserveDrawingBuffer: true });
    if (!gl) return null;
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const out = {
      vendor: gl.getParameter(gl.VENDOR), renderer: gl.getParameter(gl.RENDERER), version: gl.getParameter(gl.VERSION),
      unmaskedVendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : null,
      unmaskedRenderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : null,
      maxVertexUniformVectors: gl.getParameter(gl.MAX_VERTEX_UNIFORM_VECTORS),
      maxTextureSize: gl.getParameter(gl.MAX_TEXTURE_SIZE),
      imageHash: null,
    };
    // 只用于展示：画一个渐变三角形，读回像素的哈希（所有环境相同）
    const shader = (type, src) => {
      const sh = gl.createShader(type);
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      return sh;
    };
    const prog = gl.createProgram();
    gl.attachShader(prog, shader(gl.VERTEX_SHADER, 'attribute vec2 p;varying vec2 v;void main(){v=p;gl_Position=vec4(p,0.,1.);}'));
    gl.attachShader(prog, shader(gl.FRAGMENT_SHADER, 'precision mediump float;varying vec2 v;void main(){gl_FragColor=vec4(v*.5+.5,.3,1.);}'));
    gl.linkProgram(prog);
    if (gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      gl.useProgram(prog);
      const buf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-0.9, -0.8, 0.85, -0.6, -0.1, 0.9]), gl.STATIC_DRAW);
      const loc = gl.getAttribLocation(prog, 'p');
      gl.enableVertexAttribArray(loc);
      gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
      gl.clearColor(0, 0, 0, 1);
      gl.clear(gl.COLOR_BUFFER_BIT);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      const px = new Uint8Array(64 * 64 * 4);
      gl.readPixels(0, 0, 64, 64, gl.RGBA, gl.UNSIGNED_BYTE, px);
      out.imageHash = hashBytes(px);
    }
    const lose = gl.getExtension('WEBGL_lose_context');
    if (lose) lose.loseContext();
    return out;
  }

  async function collectWebGPU() {
    if (!navigator.gpu) return { available: false };
    const describe = async (opts) => {
      const adapter = await withTimeout(navigator.gpu.requestAdapter(opts), 10000, 'WebGPU');
      if (!adapter) return null;
      const i = adapter.info || {};
      return {
        vendor: str(i.vendor), architecture: str(i.architecture), device: str(i.device), description: str(i.description),
        isFallbackAdapter: i.isFallbackAdapter === true || adapter.isFallbackAdapter === true,
      };
    };
    return {
      available: true,
      default: await describe(undefined),
      highPerformance: await describe({ powerPreference: 'high-performance' }),
      lowPower: await describe({ powerPreference: 'low-power' }),
    };
  }

  async function collectAudio() {
    if (typeof OfflineAudioContext !== 'function') return null;
    const known = new Float32Array(256).map((_, i) => Math.sin(i * 0.37) * 0.5);
    const ctx = new OfflineAudioContext(1, 256, 44100);
    const buf = ctx.createBuffer(1, 256, 44100);
    buf.copyToChannel(known, 0);
    const back = new Float32Array(256);
    buf.copyFromChannel(back, 0);
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(ctx.destination);
    src.start(0);
    const out = (await withTimeout(ctx.startRendering(), 10000, '音频渲染')).getChannelData(0);
    return { readBackChanged: back.some((v, i) => v !== known[i]), passthroughChanged: out.some((v, i) => v !== known[i]) };
  }

  async function collectWebRTC() {
    if (typeof RTCPeerConnection !== 'function') return { available: false };
    // 不加 STUN / TURN：只看浏览器自己愿意给网页的本机候选，不向外发任何请求
    const pc = new RTCPeerConnection({ iceServers: [] });
    const candidates = [];
    try {
      pc.createDataChannel('fp-check');
      const gathered = new Promise((resolve) => {
        pc.onicecandidate = (ev) => {
          if (!ev.candidate) resolve(false);
          else if (ev.candidate.candidate) candidates.push(ev.candidate.candidate);
        };
        setTimeout(() => resolve(true), 3000);
      });
      await pc.setLocalDescription(await pc.createOffer());
      const timedOut = await gathered;
      const sdp = pc.localDescription ? pc.localDescription.sdp : '';
      for (const line of sdp.split(/\r?\n/)) if (line.startsWith('a=candidate:')) candidates.push(line.slice(2));
      const list = uniq(candidates);
      const addresses = uniq(list.map((c) => c.split(/\s+/)[4]).filter(Boolean));
      return { available: true, timedOut, candidates: list, addresses };
    } finally {
      pc.close();
    }
  }

  async function collectPermissions() {
    if (!navigator.permissions) return null;
    const query = async (name) => {
      try {
        return (await withTimeout(navigator.permissions.query({ name }), 5000, '权限查询')).state;
      } catch (err) {
        return null;
      }
    };
    return { geolocation: await query('geolocation'), localFonts: await query('local-fonts') };
  }

  function collectVoices() {
    if (!('speechSynthesis' in window)) return Promise.resolve(null);
    const read = () => speechSynthesis.getVoices().map((v) => ({ name: v.name, lang: v.lang, localService: v.localService, default: v.default }));
    return new Promise((resolve) => {
      let last = -1;
      let ticks = 0;
      const timer = setInterval(() => {
        const n = speechSynthesis.getVoices().length;
        ticks++;
        if ((n > 0 && n === last) || ticks >= 10) {
          clearInterval(timer);
          resolve(read());
        }
        last = n;
      }, 250);
    });
  }

  async function collectExtras() {
    const out = { storageQuota: null, battery: null, mediaDevices: null };
    try {
      if (navigator.storage && navigator.storage.estimate) out.storageQuota = num((await withTimeout(navigator.storage.estimate(), 5000, '存储配额')).quota);
    } catch (err) { /* 拿不到就留空 */ }
    try {
      if (navigator.getBattery) {
        const b = await withTimeout(navigator.getBattery(), 5000, '电池');
        out.battery = { charging: b.charging, level: b.level };
      }
    } catch (err) { /* 拿不到就留空 */ }
    try {
      if (navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {
        const counts = {};
        for (const d of await withTimeout(navigator.mediaDevices.enumerateDevices(), 5000, '媒体设备')) counts[d.kind] = (counts[d.kind] || 0) + 1;
        out.mediaDevices = counts;
      }
    } catch (err) { /* 拿不到就留空 */ }
    return out;
  }

  async function collect() {
    const errors = {};
    const timings = {};
    const run = async (name, fn) => {
      const t0 = performance.now();
      try {
        return await fn();
      } catch (err) {
        errors[name] = String(err && err.message ? err.message : err);
        return null;
      } finally {
        timings[name] = Math.round(performance.now() - t0);
      }
    };
    const observed = { v: 1, collectedAt: Date.now(), protocol: location.protocol, errors, timings };
    const host = makeProbeHost();
    try {
      // 先做同步的布局与绘制测量，再并行等待各个异步接口
      observed.navigator = await run('navigator', collectNavigator);
      observed.pointer = await run('pointer', collectPointer);
      observed.screen = await run('screen', collectScreen);
      observed.intl = await run('intl', collectIntl);
      observed.canvas = await run('canvas', collectCanvas);
      observed.measureText = await run('measureText', () => collectMeasureText(host));
      observed.rects = await run('rects', () => collectRects(host));
      observed.fonts = await run('fonts', collectFonts);
      observed.systemFonts = await run('systemFonts', () => collectSystemFonts(host));
      observed.webgl = await run('webgl', collectWebGL);
    } finally {
      host.remove();
    }
    const tasks = {
      uaData: collectUaData, worker: collectWorker, webgpu: collectWebGPU, audio: collectAudio, webrtc: collectWebRTC,
      permissions: collectPermissions, voices: collectVoices, extras: collectExtras,
    };
    const names = Object.keys(tasks);
    const values = await Promise.all(names.map((n) => run(n, tasks[n])));
    names.forEach((n, i) => { observed[n] = values[i]; });
    return observed;
  }

  // ---------- 页面 ----------
  const STATUS_META = {
    warn: { label: '矛盾', glyph: '', hint: '检测脚本能看出来的矛盾' },
    info: { label: '提醒', glyph: '', hint: '本机共有或已知的限制，不一定能被识破' },
    ok: { label: '正常', glyph: '', hint: '' },
    na: { label: '不适用', glyph: '', hint: '没有预期值或条件不满足，未判定' },
  };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined && text !== null) n.textContent = String(text);
    return n;
  }

  function sevIcon(status) {
    const n = el('span', `sev sev--${status}`, STATUS_META[status].glyph);
    n.setAttribute('aria-hidden', 'true');
    return n;
  }

  function infobar(kind, title, text) {
    const bar = el('div', `infobar infobar--${kind}`);
    bar.appendChild(sevIcon(kind === 'error' ? 'warn' : kind));
    const body = el('div', 'infobar__text');
    body.appendChild(el('b', '', title));
    body.appendChild(el('span', '', text));
    bar.appendChild(body);
    return bar;
  }

  function renderSummary(report) {
    const box = document.getElementById('fp-summary');
    if (!box) return;
    box.textContent = '';
    for (const st of ['warn', 'info', 'ok', 'na']) {
      const n = report.filter((r) => r.status === st).length;
      const chip = el('span', `chip chip--${st}`);
      chip.appendChild(el('span', `dot dot--${st}`));
      chip.appendChild(el('span', '', `${n} 项${STATUS_META[st].label}`));
      box.appendChild(chip);
    }
  }

  function renderItem(r) {
    const item = el('div', 'item');
    item.appendChild(sevIcon(r.status));
    const body = el('div', 'item__body');
    const head = el('div', 'item__head');
    head.appendChild(el('span', 'item__title', r.title));
    head.appendChild(el('span', 'item__section', r.section));
    body.appendChild(head);
    body.appendChild(el('div', 'item__detail', r.detail));
    item.appendChild(body);
    item.appendChild(el('code', 'item__id', r.id));
    return item;
  }

  function renderGroups(report) {
    const root = document.getElementById('fp-groups');
    if (!root) return;
    root.textContent = '';
    for (const st of ['warn', 'info', 'ok', 'na']) {
      const items = report.filter((r) => r.status === st);
      if (!items.length) continue;
      const group = el('details', `group group--${st}`);
      if (st !== 'na') group.open = true;
      const summary = el('summary', 'group__title');
      summary.appendChild(el('span', '', STATUS_META[st].label));
      summary.appendChild(el('small', '', `${items.length} 项${STATUS_META[st].hint ? ` · ${STATUS_META[st].hint}` : ''}`));
      group.appendChild(summary);
      const list = el('div', 'items');
      for (const r of items) list.appendChild(renderItem(r));
      group.appendChild(list);
      root.appendChild(group);
    }
  }

  function observedRows(o) {
    const nav = o.navigator || {};
    const ud = o.uaData || {};
    const high = ud.high || {};
    const s = o.screen || {};
    const gl = o.webgl || {};
    const gpu = o.webgpu || {};
    const intl = o.intl || {};
    const ex = o.extras || {};
    const offs = arr(intl.offsets) || [];
    const fmtList = (a) => (arr(a) ? a.map((b) => `${b.brand} ${b.version}`).join('，') : '');
    const adapter = isObj(gpu.default) ? `${gpu.default.vendor || '?'} / ${gpu.default.architecture || '?'}` : (gpu.available ? '没有适配器' : '不支持');
    const voices = arr(o.voices);
    return [
      ['User-Agent', nav.userAgent],
      ['品牌', fmtList(ud.brands)],
      ['完整版本', fmtList(high.fullVersionList) || high.uaFullVersion],
      ['平台', [nav.platform, ud.platform, high.platformVersion].filter(Boolean).join(' · ')],
      ['语言', `${(nav.languages || []).join(', ')}（Intl ${intl.locale || '?'}）`],
      ['时区', intl.timeZone ? `${intl.timeZone}（${fmtOffset(offs.length ? offs[offs.length - 1].off : null)}）` : ''],
      ['CPU / 内存', `${nav.hardwareConcurrency ?? '?'} 线程 / ${nav.deviceMemory ?? '?'} GB`],
      ['屏幕', s.width ? `${s.width}×${s.height}，可用 ${s.availWidth}×${s.availHeight}，缩放 ${s.devicePixelRatio}，色深 ${s.colorDepth}` : ''],
      ['窗口', s.outerWidth ? `${s.outerWidth}×${s.outerHeight}（内容 ${s.innerWidth}×${s.innerHeight}）` : ''],
      ['触控', `${nav.maxTouchPoints ?? '?'} 个触点${o.pointer && o.pointer.anyCoarse ? '，有触屏指针' : ''}`],
      ['WebGL', gl.unmaskedRenderer || ''],
      ['WebGPU', adapter],
      ['语音', voices ? (voices.length ? `${voices.length} 个：${uniq(voices.map((v) => v.lang)).join(', ')}` : '没有') : ''],
      ['系统字体（menu）', o.systemFonts ? o.systemFonts.menu : ''],
      ['存储配额', num(ex.storageQuota) !== null ? `${Math.round(ex.storageQuota / 1048576)} MB` : ''],
      ['媒体设备', isObj(ex.mediaDevices) ? Object.entries(ex.mediaDevices).map(([k, v]) => `${k} ${v}`).join('，') || '没有' : ''],
      ['图像哈希', `Canvas 几何 ${o.canvas ? o.canvas.geometryHash : '?'} · 文字 ${o.canvas ? o.canvas.textHash : '?'} · WebGL ${gl.imageHash ?? '?'}`],
    ].filter(([, v]) => v !== undefined && v !== null && v !== '');
  }

  function renderObserved(observed, expected) {
    const root = document.getElementById('fp-observed');
    if (!root) return;
    root.textContent = '';
    root.appendChild(el('h2', 'section-title', '采集结果'));
    root.appendChild(el('p', 'section-desc', '网页实际能读到的值。屏幕、触控、WebGPU、图像哈希等本机值在所有环境里相同。'));
    const card = el('dl', 'kv');
    for (const [k, v] of observedRows(observed)) {
      const row = el('div', 'kv__row');
      row.appendChild(el('dt', '', k));
      row.appendChild(el('dd', '', v));
      card.appendChild(row);
    }
    root.appendChild(card);
    const raw = el('details', 'raw');
    raw.appendChild(el('summary', '', '完整采集数据（JSON）'));
    raw.appendChild(el('pre', 'json', JSON.stringify(observed, null, 2)));
    root.appendChild(raw);
    if (expected) {
      const exp = el('details', 'raw');
      exp.appendChild(el('summary', '', '预期值（JSON）'));
      exp.appendChild(el('pre', 'json', JSON.stringify(expected, null, 2)));
      root.appendChild(exp);
    }
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (err) {
      const area = el('textarea', 'clip');
      area.value = text;
      document.body.appendChild(area);
      area.select();
      let done = false;
      try { done = document.execCommand('copy'); } catch (err2) { done = false; }
      area.remove();
      return done;
    }
  }

  function setStatus(text) {
    const n = document.getElementById('fp-status');
    if (n) n.textContent = text;
  }

  async function start() {
    window.__fpCheck = { done: false };
    if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) {
      document.body.classList.remove('body--light');
      document.body.classList.add('body--dark');
    }
    const { expected, error } = decodeExpected(location.hash);
    const banner = document.getElementById('fp-banner');
    const sub = document.getElementById('fp-sub');
    if (sub && expected && isObj(expected.engine)) {
      const eng = expected.engine;
      sub.textContent = `内核 ${str(eng.id) || '?'}${str(eng.version) ? ` ${eng.version}` : ''}${eng.naturalMode ? '（自然模式）' : ''}` +
        ' · 只在本机比对，不联网、不上传';
    }
    if (banner) {
      if (error) banner.appendChild(infobar('error', '预期值有误', `${error}。下面只显示采集结果，所有比对项都标为不适用。`));
      else if (!expected) banner.appendChild(infobar('info', '没有预期值', '请从启动器的「体检」打开本页。下面只显示采集结果，所有比对项都标为不适用。'));
    }
    let observed = null;
    let report = [];
    try {
      observed = await collect();
      report = evaluate(observed, expected);
    } catch (err) {
      observed = observed || { errors: { collect: String(err && err.message ? err.message : err) } };
      report = evaluate(observed, expected);
    }
    const failed = Object.entries(isObj(observed.errors) ? observed.errors : {});
    if (banner && failed.length) {
      banner.appendChild(infobar('info', '部分项目没采集到', `${failed.map(([k, v]) => `${k}（${v}）`).join('；')}。相关比对项标为不适用，可点「重新检测」再试。`));
    }
    try {
      renderSummary(report);
      renderGroups(report);
      renderObserved(observed, expected);
    } catch (err) {
      // 显示出错也要交出结果：window.__fpCheck 照常设置，复制报告照常可用
      if (banner) banner.appendChild(infobar('error', '页面显示出错', String(err && err.message ? err.message : err)));
    }
    const main = document.getElementById('fp-check');
    if (main) main.setAttribute('aria-busy', 'false');
    setStatus('');
    const copy = document.getElementById('fp-copy');
    if (copy) {
      copy.disabled = false;
      copy.addEventListener('click', async () => {
        const text = JSON.stringify({ format: 'fingerprint-browser.selfcheck', version: 1, generatedAt: new Date().toISOString(), expected, report, observed }, null, 2);
        setStatus((await copyText(text)) ? '报告已复制到剪贴板' : '复制失败：请展开“完整采集数据”手动复制');
      });
    }
    const rerun = document.getElementById('fp-rerun');
    if (rerun) {
      rerun.disabled = false;
      rerun.addEventListener('click', () => location.reload());
    }
    window.__fpCheck = { done: true, report, observed, expected };
  }

  window.FPCheck = Object.freeze({
    collect, evaluate, decodeExpected, zoneOffsets, canonicalZone,
    rules: RULES.map(([id, section, title]) => ({ id, section: SECTIONS[section], title })),
    sampleTimes: TZ_SAMPLE_TIMES.slice(),
    cjkPackFonts: CJK_PACK_FONTS,
    caseFonts: CASE_FONTS.slice(),
  });

  // 只有在自检页里才自动运行；单独加载本脚本（测试）时只提供 FPCheck。
  if (document.getElementById('fp-check')) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
  }
}());
