/*
 * 真实数据层：通过启动器的本机服务（fp.ps1 -Ui，见 fp-ui.ps1）读写环境。函数名、参数、返回结构和出错方式
 * 与 mock-api.js 开头的接口说明完全相同，界面代码不用区分两者。
 *
 * 传输：只请求同源（http://127.0.0.1:<随机端口>）的 /api/<函数名>，方法 POST，Content-Type: application/json，
 * 请求体 { args: [...] }，请求头 X-FP-Token 带令牌。启动器把令牌放在界面地址的 # 片段里（片段不会发给服务器）；
 * 这里读出后立即用 history.replaceState 从地址里去掉，再放进 sessionStorage，只为刷新页面后还能用。
 * 界面窗口的浏览器可能把地址和会话存储写进 ui-data 的会话记录，进程命令行里也有这个地址：
 * 令牌只在本次界面服务运行期间有效，能读到这些的人本来也能直接改 profiles，所以不另作防护。
 * 出错：非 2xx 时响应体为 { error: { code, message, fields? } }；有 fields 时抛 FP.ValidationError，否则抛带 code 的 Error。
 * 2xx 但响应体不是合法 JSON 时抛 code 为 'BAD_RESPONSE' 的 Error（启动器返回了无法解析的数据），不返回 null。
 * 最后一个参数是 AbortSignal 时只用来中止请求（抛 code 为 'ABORTED' 的 Error），不发给启动器。
 */
(function () {
  'use strict';
  const FP = (window.FP = window.FP || {});
  const KEY = 'fp.token';
  const fail = (code, message) => Object.assign(new Error(message), { code });

  let token = '';
  const found = /(?:^#|&)token=([A-Za-z0-9_-]{20,})(?:&|$)/.exec(location.hash);
  if (found) {
    token = found[1];
    try { sessionStorage.setItem(KEY, token); } catch { /* 存不了时只是刷新后要从启动器重新打开 */ }
    history.replaceState(null, '', location.pathname + location.search);
  } else {
    try { token = sessionStorage.getItem(KEY) || ''; } catch { token = ''; }
  }

  async function call(method, args, signal) {
    if (!token) throw fail('NO_TOKEN', '界面缺少启动器的令牌：请关闭这个窗口，从启动器重新打开界面。');
    let res;
    try {
      res = await fetch(`/api/${method}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-FP-Token': token },
        body: JSON.stringify({ args }),
        cache: 'no-store',
        credentials: 'omit',
        redirect: 'error',
        signal,
      });
    } catch {
      if (signal?.aborted) throw fail('ABORTED', '已取消');
      throw fail('DISCONNECTED', '连不上启动器的界面服务，它可能已经退出：请关闭这个窗口，从启动器重新打开界面。');
    }
    let data = null, parsed = true;
    try { data = await res.json(); } catch { data = null; parsed = false; }
    // 成功的响应读不出来（例如配置里有 NaN，PowerShell 写出了不合法的 JSON）：报错，不能当成空结果（列表会显示成“没有环境”）
    if (res.ok) {
      if (!parsed) throw fail('BAD_RESPONSE', '启动器返回了无法解析的数据');
      return data;
    }
    const err = (data && data.error) || {};
    if (err.fields && typeof err.fields === 'object' && Object.keys(err.fields).length) throw new FP.ValidationError(err.fields);
    throw fail(err.code || `HTTP_${res.status}`, err.message || `启动器返回了错误（HTTP ${res.status}）`);
  }
  const method = (name) => (...args) => (args.at(-1) instanceof AbortSignal ? call(name, args.slice(0, -1), args.at(-1)) : call(name, args));

  // 与 mock-api.js 开头的函数表一一对应
  FP.api = {
    getOverview: method('getOverview'),
    listProfiles: method('listProfiles'),
    listRunning: method('listRunning'),
    getChoices: method('getChoices'),
    createProfile: method('createProfile'),
    updateProfile: method('updateProfile'),
    renameProfile: method('renameProfile'),
    updateProfiles: method('updateProfiles'),
    createProfiles: method('createProfiles'),
    recycleProfiles: method('recycleProfiles'),
    closeProfiles: method('closeProfiles'),
    pinProfiles: method('pinProfiles'),
    exportProfiles: method('exportProfiles'),
    importProfiles: method('importProfiles'),
    launchProfile: method('launchProfile'),
    checkLocalProxy: method('checkLocalProxy'),
    checkProxy: method('checkProxy'),
    openProfileFolder: method('openProfileFolder'),
    openProfilesFolder: method('openProfilesFolder'),
    openInstallFolder: method('openInstallFolder'),
    randomSeed: method('randomSeed'),
    suggestIdentity: method('suggestIdentity'),
    runNetworkCheck: method('runNetworkCheck'),
    listEngines: method('listEngines'),
    buildEngine: method('buildEngine'),
    openReleasePage: method('openReleasePage'),
    getSettings: method('getSettings'),
    saveSettings: method('saveSettings'),
  };
})();
