/*
 * 首帧前套用上次的主题，避免深色用户每次启动先闪一下浅色。在 <head> 同步加载。
 * 启动器提供界面时把保存的主题写在 <html data-theme>（每次端口不同，localStorage 留不住）；浏览器预览读本机缓存。
 */
(function () {
  'use strict';
  var theme = 'light';
  try {
    var saved = document.documentElement.getAttribute('data-theme') || localStorage.getItem('fp.theme');
    if (!saved) saved = (JSON.parse(localStorage.getItem('fp.settings') || '{}') || {}).theme;
    if (saved === 'dark' || saved === 'system') theme = saved;
  } catch (e) { /* 存储不可用时用浅色 */ }
  if (theme === 'system') theme = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  var cls = 'body--' + theme;
  function apply(body) {
    body.classList.remove('body--light', 'body--dark');
    body.classList.add(cls);
  }
  if (document.body) { apply(document.body); return; }
  // <body> 由解析器创建后立即换上类名；回调是微任务，一定早于第一次渲染
  var mo = new MutationObserver(function () {
    if (!document.body) return;
    mo.disconnect();
    apply(document.body);
  });
  mo.observe(document.documentElement, { childList: true });
})();
