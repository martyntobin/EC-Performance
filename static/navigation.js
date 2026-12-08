// Restore the source view, rather than treating an arbitrary browser-history entry as Back.
(() => {
  const user = document.querySelector('[data-navigation-user]')?.dataset.navigationUser;
  if (!user) return;
  const storageKey = `planning-navigation:${user}`;
  const keyFor = href => {
    const url = new URL(href, location.href);
    if (url.origin !== location.origin) return null;
    url.searchParams.delete('return_to');
    url.searchParams.sort();
    return url.pathname + url.search;
  };
  const read = () => {
    try { return JSON.parse(sessionStorage.getItem(storageKey)) || {pages: {}}; }
    catch { return {pages: {}}; }
  };
  const write = state => {
    try { sessionStorage.setItem(storageKey, JSON.stringify(state)); } catch { /* Navigation still works. */ }
  };
  const pageKey = keyFor(location.href);
  function save() {
    const state = read();
    state.pages[pageKey] = {
      at: Date.now(), x: scrollX, y: scrollY,
      open: [...document.querySelectorAll('.plan-collapsible')].map(el => el.open),
      charts: [...document.querySelectorAll('.rail-chart-scroll')].map(el => el.scrollLeft),
    };
    const recent = Object.entries(state.pages).sort((a, b) => b[1].at - a[1].at).slice(0, 40);
    state.pages = Object.fromEntries(recent);
    write(state);
  }
  document.addEventListener('click', event => {
    const link = event.target.closest('a[href]');
    if (!link || link.origin !== location.origin) return;
    save();
    if (link.hasAttribute('data-return-link')) {
      const state = read();
      state.returnTo = keyFor(link.href);
      write(state);
    }
  }, true);
  addEventListener('pagehide', save);
  async function restore() {
    const state = read();
    const type = performance.getEntriesByType('navigation')[0]?.type;
    if (state.returnTo !== pageKey && !['back_forward', 'reload'].includes(type)) return;
    const saved = state.pages[pageKey];
    delete state.returnTo;
    write(state);
    if (!saved || Date.now() - saved.at > 2 * 60 * 60 * 1000) return;
    document.querySelectorAll('.plan-collapsible').forEach((el, i) => {
      if (typeof saved.open[i] === 'boolean') el.open = saved.open[i];
    });
    document.querySelectorAll('.rail-chart-scroll').forEach((el, i) => { el.scrollLeft = saved.charts[i] || 0; });
    await document.fonts.ready;
    requestAnimationFrame(() => requestAnimationFrame(() => scrollTo(saved.x, saved.y)));
  }
  addEventListener('pageshow', restore);
})();
