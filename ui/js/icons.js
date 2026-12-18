/*
 * 图标：Windows 11 自带的 Segoe Fluent Icons 字形（Windows 10 退回 Segoe MDL2 Assets），不打包图标文件。
 * 另有按种子生成的指纹纹样（每个环境一个），用 <symbol> 存进页面里的 #print-sprite，行里只放 <use>。
 */
(function () {
  'use strict';
  const G = {
    logo: 'E928', profiles: 'E7C4', shield: 'EA18', network: 'F6FA', chip: 'E950', settings: 'E713',
    plus: 'E710', search: 'E721', more: 'E712', folder: 'E838', edit: 'E70F', x: 'E711', check: 'E73E',
    warning: 'E7BA', info: 'E946', error: 'E783', shuffle: 'E8B1', sun: 'E706', moon: 'E708', palette: 'E790',
    monitor: 'E7F4', chevronDown: 'E70D', chevronRight: 'E76C', chevronLeft: 'E76B', chevronUp: 'E70E',
    refresh: 'E72C', copy: 'E8C8', min: 'E921', max: 'E922', close: 'E8BB', lock: 'E72E', world: 'E909',
    terminal: 'E756', repair: 'E90F', play: 'E768', sort: 'E8CB', back: 'E72B', view: 'E890', clock: 'E823',
    selectAll: 'E8B3', clearSelection: 'E8E6', font: 'E8D2', mic: 'E720', menu: 'E700', vpn: 'E705',
    code: 'E943', list: 'E71D', pane: 'E8A0', key: 'E8D7', speaker: 'E767', keyboard: 'E765', save: 'E74E', tag: 'E8EC',
    stop: 'E71A', restart: 'E777', rename: 'E8AC', clone: 'EBC6', recycle: 'E74D', import: 'E8B5', export: 'EDE1',
    health: 'E95E', note: 'E70B', pin: 'E718', filter: 'E71C', history: 'E81C',
    // 信息栏用的小字形，叠在彩色圆点上
    sevWarn: 'F13C', sevError: 'F13D', sevOk: 'F13E', sevInfo: 'F13F',
  };
  const missing = new Set();
  const FP = (window.FP = window.FP || {});
  FP.icon = (name, cls) => {
    if (!G[name] && !missing.has(name)) { missing.add(name); console.warn(`[icons] 没有名为「${name}」的图标`); }
    return `<i class="ic${cls ? ' ' + cls : ''}" aria-hidden="true">${G[name] ? `&#x${G[name]};` : ''}</i>`;
  };
  /** 信息栏 / 状态的严重程度图标：彩色圆点 + 白色字形。tone：info | ok | warn | error */
  FP.sevIcon = (tone) => `<i class="sev sev--${tone}" aria-hidden="true">&#x${G[{ info: 'sevInfo', ok: 'sevOk', warn: 'sevWarn', error: 'sevError' }[tone] || 'sevInfo']};</i>`;

  // ---------- 指纹纹样 ----------
  // 同一个种子永远画出同一枚纹样：箕型 / 斗型 / 弓型脊线，裁进指腹轮廓。只是辨认用的标记，与真实指纹参数无关。
  function hash(text) {
    let h = 0x811c9dc5;
    for (let i = 0; i < text.length; i++) { h ^= text.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
    return h || 1;
  }
  function rng(seed) { let a = seed >>> 0 || 1; return () => ((a = (Math.imul(a, 1664525) + 1013904223) >>> 0) / 4294967296); }
  function ridges(seed, o) {
    const r = rng(seed), TAU = Math.PI * 2;
    const u = r(), type = u < 0.55 ? 'loop' : u < 0.88 ? 'whorl' : 'arch';
    const cx = 50 + (r() - 0.5) * 12, cy = 50 + (r() - 0.5) * 12, rot = (r() - 0.5) * 0.8, ecc = 1.15 + r() * 0.3;
    const open = r() < 0.5 ? 0.35 : Math.PI - 1.75;
    const paths = [];
    if (type === 'arch') {
      const n = o.rings + 4;
      for (let i = 0; i < n; i++) {
        const y0 = 16 + i * (74 / n), hump = o.step * 2.4 * (1 - i / (n + 2)), ph = r() * TAU;
        let d = '';
        for (let x = 0; x <= 100; x += 4) {
          const y = y0 - hump * Math.exp(-(((x - cx) / 24) ** 2)) + 0.8 * Math.sin(x / 9 + ph);
          d += `${x ? 'L' : 'M'}${x} ${y.toFixed(1)}`;
        }
        paths.push(d);
      }
      return paths;
    }
    for (let i = 0; i < o.rings; i++) {
      const base = 3 + i * o.step, ph = r() * TAU, wob = 0.025 + r() * 0.04;
      const gaps = type === 'loop' ? [[open + (r() - 0.5) * 0.3, 1.1 + r() * 0.5]] : [[r() * TAU, 0.3 + r() * 0.7]];
      if (r() < 0.35) gaps.push([r() * TAU, 0.25 + r() * 0.25]);
      let d = '', pen = false;
      for (let k = 0; k <= o.points; k++) {
        const t = (k / o.points) * TAU;
        if (gaps.some(([g, l]) => ((t - g + TAU * 2) % TAU) < l)) { pen = false; continue; }
        const rr = base * (1 + wob * Math.sin(3 * t + ph));
        const x0 = rr * Math.cos(t), y0 = rr * ecc * Math.sin(t);
        const x = cx + x0 * Math.cos(rot) - y0 * Math.sin(rot), y = cy + x0 * Math.sin(rot) + y0 * Math.cos(rot);
        d += `${pen ? 'L' : 'M'}${x.toFixed(1)} ${y.toFixed(1)}`;
        pen = true;
      }
      paths.push(d);
    }
    return paths;
  }
  const SIZES = {
    s: { rings: 6, step: 7, sw: 4.6, points: 56 },   // 列表行（24px）
    l: { rings: 9, step: 4.6, sw: 3, points: 96 },   // 详情窗格（48px）
  };
  const made = new Set();
  /** 返回一枚纹样的 <svg>；size：'s' | 'l'。key 一般是种子，种子缺失时用环境名 */
  FP.print = (key, size = 's', cls = '') => {
    const id = `fpp-${size}-${hash(String(key ?? '')).toString(36)}`;
    if (!made.has(id)) {
      let sprite = document.getElementById('print-sprite');
      if (!sprite) {
        sprite = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        sprite.id = 'print-sprite';
        sprite.setAttribute('aria-hidden', 'true');
        sprite.style.cssText = 'position:absolute;width:0;height:0;overflow:hidden';
        document.body.appendChild(sprite);
      }
      const o = SIZES[size] || SIZES.s;
      const sym = document.createElementNS('http://www.w3.org/2000/svg', 'symbol');
      sym.id = id;
      sym.setAttribute('viewBox', '0 0 100 100');
      sym.innerHTML = `<clipPath id="${id}-c"><ellipse cx="50" cy="50" rx="36" ry="42"/></clipPath>
        <g clip-path="url(#${id}-c)" fill="none" stroke="currentColor" stroke-width="${o.sw}" stroke-linecap="round" stroke-linejoin="round">
        ${ridges(hash(String(key ?? '')), o).map((d) => `<path d="${d}"/>`).join('')}</g>`;
      sprite.appendChild(sym);
      made.add(id);
    }
    return `<svg class="print print--${size}${cls ? ' ' + cls : ''}" aria-hidden="true" focusable="false"><use href="#${id}"/></svg>`;
  };
})();
