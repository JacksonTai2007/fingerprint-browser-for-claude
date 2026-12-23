/*
 * 代理的两个对话框（环境列表的菜单里打开，可以一次选很多个环境）：
 * - 设置代理：代理商给的代理一行一个贴进来，按顺序分给选中的环境；运行中的环境跳过。
 * - 检测代理：经各自的代理看出口 IP、位置和时区，和环境的时区（语言）不符的可以一次改好。
 * 整个界面的检测（这里、编辑页、网络页）都走 FP.proxy.check，一起排队。
 * 解析和字段规则在 rules.js，出口的显示和比较在 util.js，保存走 updateProfile（密码由启动器加密，界面不留）。
 */
(function () {
  'use strict';
  const FP = window.FP;
  const { api, icon, esc } = FP;
  const $ = (s, r = document) => r.querySelector(s);
  const messageOf = (err) => (err instanceof FP.ValidationError ? Object.values(err.fields || {})[0] : '') || err?.message || String(err);
  const hasProxy = (p) => !!p && !p.configError && !!(FP.remoteOf(p) || FP.rules.parseLocalProxy(p.localProxy));

  // ---------- 设置代理 ----------
  /** 贴进来的文字 → { items: [{ line, proxy? , error? }] }，空行跳过；没写类型的用 fallback */
  function parseLines(text, fallback) {
    const R = FP.rules;
    return String(text || '').split(/\r?\n/).map((raw, i) => ({ line: i + 1, raw: raw.trim() })).filter((x) => x.raw).map(({ line, raw }) => {
      const p = R.parseProxyText(raw);
      if (!p) return { line, error: '认不出来，请写成 主机:端口:账号:密码' };
      const proxy = { ...p, scheme: p.scheme || fallback };
      const error = R.remoteProxyUser(proxy.user) || R.remoteProxyPassword(proxy.password) || (proxy.password && !proxy.user ? '有密码但没有账号' : '');
      return error ? { line, error } : { line, proxy, key: `${proxy.scheme}://${proxy.host}:${proxy.port}|${proxy.user}` };
    });
  }
  /** 只有一行时所有环境都用它；否则按顺序一个环境一行，不够的不改 */
  const assignTo = (targets, items) => targets.map((name, i) => ({ name, item: items.length === 1 ? items[0] : items[i] || null }));
  const proxyText = (p) => `${FP.PROXY_LABEL[p.scheme]} ${p.host}:${p.port}${p.user ? ` · ${p.user}` : ''}`;

  function assignDialog(names) {
    const { byName, busyText, openDialog, reloadList, notify, failedNotice, ui } = FP.app;
    const known = names.filter((n) => byName(n) && !byName(n).configError);
    const targets = known.filter((n) => !busyText(byName(n)));
    const skipped = known.length - targets.length;
    if (!targets.length) {
      if (known.length) notify(known.length > 1 ? '选中的环境都在运行' : `「${known[0]}」${busyText(byName(known[0]))}`, { sub: '关闭浏览器窗口后才能改代理', type: 'info' });
      return Promise.resolve();
    }
    let plan = [];
    const read = (root) => parseLines($('#px-text', root).value, $('#px-type', root).value);
    const sync = (dlg) => {
      const items = read(dlg.root);
      const errors = items.filter((x) => x.error);
      const good = items.filter((x) => x.proxy);
      plan = errors.length ? [] : assignTo(targets, good).filter((x) => x.item);
      const notes = [];
      if (errors.length) notes.push(...errors.slice(0, 4).map((x) => `第 ${x.line} 行${x.error}`), ...(errors.length > 4 ? [`另有 ${errors.length - 4} 行`] : []));
      else if (good.length) {
        const used = plan.map((x) => x.item.key);
        const shared = used.length - new Set(used).size;
        if (good.length === 1 && targets.length > 1) notes.push(`只有一行：${targets.length} 个环境共用同一个出口，网站看到的是同一个 IP。`);
        else if (shared) notes.push(`有 ${shared} 个和前面的重复，用同一个代理账号的环境出口相同。`);
        if (good.length > targets.length) notes.push(`多出 ${good.length - targets.length} 行没有用到。`);
        else if (good.length > 1 && good.length < targets.length) notes.push(`只够前 ${good.length} 个环境，其余 ${targets.length - good.length} 个不改。`);
      }
      const err = $('#px-err', dlg.root);
      err.className = errors.length ? 'ferr' : 'fhint fhint--warn';
      err.innerHTML = notes.map(esc).join('<br>');
      $('#px-map', dlg.root).innerHTML = assignTo(targets, errors.length ? [] : good).map(({ name, item }) => `<li><b>${esc(name)}</b><span class="px-to">${
        item ? esc(proxyText(item.proxy)) : good.length || errors.length ? '不改' : '—'}</span></li>`).join('');
      dlg.setPrimaryEnabled(plan.length > 0);
    };
    const body = `<p class="dlg-p">一行一个代理，按下面的顺序分给环境。代理商给的常见写法都认得：主机:端口:账号:密码，或 socks5://账号:密码@主机:端口。</p>
      <textarea class="input px-text" id="px-text" rows="5" spellcheck="false" autocomplete="off" aria-label="代理，一行一个" placeholder="gate.example.com:7000:账号:密码"></textarea>
      <div class="px-line"><span>没写类型的按</span>${ui.combo('px-type', [['http', 'HTTP'], ['socks5', 'SOCKS5'], ['https', 'HTTPS']], 'http')}
        <label class="px-tick"><span class="cbx"><input type="checkbox" id="px-check" checked><i aria-hidden="true"></i></span>保存后检测，并核对时区</label></div>
      <ul class="dlg-names px-map" id="px-map"></ul>
      <div class="fhint" id="px-err" role="alert"></div>
      ${skipped ? `<p class="fhint">另有 ${skipped} 个正在运行，会跳过。</p>` : ''}
      <p class="fhint">会换掉这些环境现在的出口设置。密码用 Windows 加密后只存在本机，导出配置时不带账号密码。</p>`;
    return openDialog({
      title: targets.length > 1 ? `给 ${targets.length} 个环境设置代理` : `给「${targets[0]}」设置代理`, body, primary: '保存', wide: true, primaryDisabled: true, focus: '#px-text',
      onMount(dlg) {
        dlg.el.addEventListener('input', () => sync(dlg));
        dlg.el.addEventListener('change', () => sync(dlg));
        sync(dlg);
      },
      async onAction(action, dlg) {
        const todo = plan.slice(), check = $('#px-check', dlg.root).checked;
        const saved = [], failed = [];
        for (const [i, { name, item: { proxy } }] of todo.entries()) {
          if (todo.length > 1) $('#px-err', dlg.root).textContent = `正在保存第 ${i + 1} / ${todo.length} 个…`;
          try {
            await api.updateProfile(name, {
              remoteProxy: `${proxy.scheme}://${proxy.host}:${proxy.port}`, remoteProxyUser: proxy.user || null, remoteProxyPassword: proxy.password || null,
              localProxy: null, requireProxy: null,
            });
            saved.push(name);
          } catch (err) { failed.push({ name, message: messageOf(err) }); }
        }
        return { saved, failed, check };
      },
    }).then(async (r) => {
      if (r.action !== 'primary' || !r.value) return;
      const { saved, failed, check } = r.value;
      await reloadList();
      if (saved.length) notify(saved.length > 1 ? `已给 ${saved.length} 个环境设好代理` : `已给「${saved[0]}」设好代理`, { sub: check ? '' : '下次打开时生效' });
      if (failed.length) failedNotice(`${failed.length} 个没有改`, failed);
      if (saved.length && check) await checkDialog(saved);
    });
  }

  // ---------- 检测代理 ----------
  // 浏览器对同一个地址最多同时开 6 条连接，一次检测要占住一条，直到代理有结果（连不上的要几十秒）。整个界面一起排队，最多同时 4 个，
  // 读列表、打开、保存这些请求才不用跟着等
  const AT_ONCE = 4;
  const waiting = [];
  let active = 0;
  const advance = () => { while (active < AT_ONCE && waiting.length) { active++; waiting.shift()(); } };
  /** 检测一个代理（参数和结果见 checkProxy）。onStart：排到了、开始检测；signal：不要结果了，马上让出位置（抛 code 为 'ABORTED' 的 Error） */
  async function check(target, { signal, onStart } = {}) {
    await new Promise((go) => { waiting.push(go); advance(); });
    try {
      if (signal?.aborted) throw Object.assign(new Error('已取消'), { code: 'ABORTED' });
      onStart?.();
      return await (signal ? api.checkProxy(target, signal) : api.checkProxy(target));
    } finally { active--; advance(); }
  }
  /** 出口的时区知道，而且内核认识：才能和环境的时区核对 */
  const zoneKnown = (x) => !!x.timezone && !FP.rules.timezone(x.timezone, FP.state.choices?.timezones);
  /** 环境的时区、语言和出口所在地不符时要改成的值；相符、或不知道时为 null */
  function matchPatch(p, x) {
    const out = {};
    if (zoneKnown(x) && (FP.rules.timezone(p.timezone, FP.state.choices?.timezones) || FP.zonesDiffer(p.timezone, x.timezone))) out.timezone = x.timezone;
    const lang = FP.langOfCountry(x.country);
    if (lang && lang !== p.lang) out.lang = lang;
    return out.timezone || out.lang ? out : null;
  }
  function checkDialog(names) {
    const { byName, busyText, openDialog, reloadList, refreshList, notify, failedNotice } = FP.app;
    const list = names.filter((n) => hasProxy(byName(n)));
    if (!list.length) {
      notify(names.length > 1 ? '选中的环境都没有设代理' : `「${names[0]}」没有设代理`, { sub: '用「设置代理…」或在编辑页的「网络」里填写', type: 'info' });
      return Promise.resolve();
    }
    const rows = list.map((name) => ({ name, state: 'wait' }));
    let dlg = null;
    /** 能改的：已经知道要改成什么，而且没在运行 */
    const fixable = (key) => rows.filter((r) => r.patch?.[key] && byName(r.name) && !busyText(byName(r.name)));
    const rowHtml = (r) => {
      const p = byName(r.name);
      let side;
      if (r.state === 'wait') side = '<span class="weak">等待中</span>';
      else if (r.state === 'run') side = '<span class="ring" aria-hidden="true"></span><span class="weak">检测中</span>';
      else if (r.state === 'bad') side = `<span class="fwarn">${esc(r.message)}</span>`;
      else {
        const x = r.exit, tags = [];
        if (r.patch?.timezone) tags.push(['时区不符', `环境是${FP.city(p?.timezone)}，出口在${FP.city(x.timezone)}`]);
        if (!zoneKnown(x)) tags.push(['时区未知', x.timezone ? `内核不认识出口的时区（${x.timezone}），没法和环境的核对` : '没有查到出口的时区，没法和环境的核对']);
        if (x.rotating) tags.push(['每次换 IP', '两条连接看到的 IP 不同：登录账号请在代理账号里加会话（session）参数，或换成固定 IP 的代理']);
        if (x.previous && x.previous.ip !== x.ip) tags.push(['IP 变了', `上次检测是 ${x.previous.ip} ${FP.exitPlace(x.previous)}（${FP.relTime(x.previous.checkedAt)}）`]);
        side = `<span title="${esc([x.org, x.timezone].filter(Boolean).join(' · '))}">${esc([x.ip, FP.exitPlace(x)].filter(Boolean).join(' · '))}</span>${
          tags.map(([t, title]) => `<span class="tag tag--warn" title="${esc(title)}">${esc(t)}</span>`).join('')}`;
      }
      return `<li data-px="${esc(r.name)}"><b>${esc(r.name)}</b><span class="px-out">${side}</span></li>`;
    };
    const paintRow = (r) => { const li = dlg?.el.querySelector(`[data-px="${CSS.escape(r.name)}"]`); if (li) li.outerHTML = rowHtml(r); };
    const count = (s) => rows.filter((r) => r.state === s).length;
    /** 全部检测完：总结，给出「改时区」按钮 */
    const finish = () => {
      const bad = count('bad'), zone = fixable('timezone').length, lang = fixable('lang').length;
      const locked = rows.filter((r) => r.patch?.timezone && busyText(byName(r.name) || {})).length;
      const unknown = rows.filter((r) => r.state === 'ok' && !zoneKnown(r.exit)).length;
      const text = [bad ? `${bad} 个代理不能用。` : '', zone ? `${zone} 个环境的时区和出口所在地不符，网站一比对就能发现。` : '', locked ? `${zone ? '另有 ' : ''}${locked} 个时区不符的正在运行，关闭后才能改。` : '',
        unknown ? `${unknown} 个的代理能用，但不知道出口的时区，没有核对。` : '', !bad && !zone && !locked && !unknown ? '代理都能用，时区和出口所在地一致。' : ''].filter(Boolean).join('');
      dlg.update({
        body: listHtml(text, bad || zone || locked || unknown ? 'warn' : 'ok'), close: '完成', focus: zone ? '[data-dialog="primary"]' : '[data-dialog="close"]',
        primary: zone ? `改 ${zone} 个时区` : undefined, secondary: lang ? (zone ? '时区和语言都改' : `改 ${lang} 个语言`) : undefined,
      });
    };
    const listHtml = (text, tone) => `<div class="infobar infobar--compact infobar--${tone}">${tone === 'info' ? '<span class="ring" aria-hidden="true"></span>' : FP.sevIcon(tone)}<div class="infobar__text" id="px-sum">${esc(text)}</div></div>
      <ul class="dlg-names px-list">${rows.map(rowHtml).join('')}</ul>
      <p class="fhint">经各自的代理查询 ipinfo.io 和 Cloudflare 看到的出口；网站看到的也是这个 IP。</p>`;
    const progress = () => `正在检测 ${list.length > 1 ? `${rows.length - count('wait') - count('run')} / ${rows.length}` : ''}…`;
    // 对话框关掉时中止还没有结果的检测
    const stop = new AbortController();
    async function run() {
      await Promise.all(rows.map(async (r) => {
        try {
          const x = await check({ name: r.name }, { signal: stop.signal, onStart: () => { r.state = 'run'; paintRow(r); } });
          const p = byName(r.name);
          Object.assign(r, { state: 'ok', exit: x, patch: p ? matchPatch(p, x) : null });
        } catch (err) { Object.assign(r, { state: 'bad', message: messageOf(err) }); }
        if (stop.signal.aborted) return;
        paintRow(r);
        $('#px-sum', dlg.root).textContent = progress();
      }));
      // 列表里的出口和提醒跟着更新（对话框还开着，不影响它）
      try { FP.app.setProfiles(await api.listProfiles()); refreshList(); } catch { /* 下次刷新再更新 */ }
      if (!stop.signal.aborted) finish();
    }
    return openDialog({
      title: list.length > 1 ? `检测 ${list.length} 个环境的代理` : `检测「${list[0]}」的代理`, body: listHtml('正在检测…', 'info'), wide: true, close: '取消', focus: '[data-dialog="close"]',
      onMount(d) { const first = !dlg; dlg = d; if (first) setTimeout(run, 0); },
      async onAction(action) {
        const both = action === 'secondary';
        const todo = rows.filter((r) => r.patch && (r.patch.timezone || both) && byName(r.name) && !busyText(byName(r.name)));
        const done = [], failed = [];
        for (const r of todo) {
          try { await api.updateProfile(r.name, both ? r.patch : { timezone: r.patch.timezone }); done.push(r.name); } catch (err) { failed.push({ name: r.name, message: messageOf(err) }); }
        }
        return { done, failed, both };
      },
    }).then(async (r) => {
      stop.abort();
      if (!r.value) return;
      await reloadList();
      const { done, failed, both } = r.value;
      if (done.length) notify(`已改 ${done.length} 个环境的${both ? '时区和语言' : '时区'}`, { sub: '和各自代理的出口一致，下次打开时生效' });
      if (failed.length) failedNotice(`${failed.length} 个没有改`, failed);
    });
  }

  FP.proxy = { assignDialog, checkDialog, check, zoneKnown, hasProxy, parseLines };
})();
