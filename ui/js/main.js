/* 启动：读取界面设置，先画外框和骨架，再加载数据。任何一步失败都要给出可见的状态，不能停在骨架上。 */
(async function () {
  'use strict';
  const FP = window.FP;
  const { api, app } = FP;
  const st = app.state;
  let s = {};
  try { s = (await api.getSettings()) || {}; } catch { s = {}; }
  st.settings = s;
  if (['light', 'dark', 'system'].includes(s.theme)) st.theme = s.theme;
  st.navMini = !!s.navMini;
  if (Array.isArray(s.columns)) st.columns = app.COLUMNS.map((c) => c.id).filter((id) => s.columns.includes(id));
  if (typeof s.showPane === 'boolean') st.showPane = s.showPane;
  app.applyTheme();
  app.renderHeader();
  app.renderPage();

  // 概览（内核、网络）只读一次：先到先画标题栏和侧栏
  const overview = api.getOverview().then((o) => {
    st.overview = o;
    st.overviewError = '';
    app.renderHeader();
    app.renderNav();
  }, (err) => {
    st.overviewError = err?.message || String(err);
    app.renderHeader();
    app.notify('无法读取内核与网络状态', { sub: st.overviewError, type: 'error', ms: 6000 });
  });
  // 时区 / 语言名单（getChoices）和内核目录（listEngines）：列表里的时区、语言、固定内核提醒要用。
  // 不挡列表：先到的话列表第一次画就带上；后到的话到了再重算一次。读不到时只少这几项检查，由启动器在打开时把关。
  let listed = false;
  const redraw = () => {
    if (!listed) return;
    if (st.page === 'profiles') app.refreshList();
    else if (st.page === 'edit') app.renderNav();
    else app.renderPage();
  };
  FP.loadChoices().then(redraw, () => {});
  FP.loadEngines().then(redraw, () => {});
  try {
    const [profiles] = await Promise.all([api.listProfiles(), overview]);
    app.setProfiles(profiles);
    st.loadError = '';
  } catch (err) {
    st.loadError = err?.message || String(err);
  }
  st.loading = false;
  listed = true;
  app.renderHeader();
  // 编辑页正在填写时只更新侧栏，不重画表单（会丢焦点和滚动位置）
  if (st.page === 'edit') app.renderNav(); else app.renderPage();
})();
