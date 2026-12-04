"use strict";
document.querySelectorAll("[data-peek]").forEach(button => button.addEventListener("click", () => {
  const field = document.getElementById("f-" + button.dataset.peek);
  const show = field.type === "password";
  field.type = show ? "text" : "password";
  button.setAttribute("aria-label", (show ? "Hide" : "Show") + " password");
  button.setAttribute("aria-pressed", String(show));
}));
document.querySelectorAll("[data-confirm]").forEach(button => button.addEventListener("click", event => {
  if (!window.confirm(button.dataset.confirm)) event.preventDefault();
}));
const activation = document.querySelector('input[name="token"]');
if (activation && location.hash) {
  activation.value = location.hash.slice(1);
  history.replaceState(null, "", location.pathname);
}
const setupKey = document.querySelector('[data-setup-key] input[name="key"]');
if (setupKey) {
  if (location.hash) {
    setupKey.value = location.hash.slice(1);
    history.replaceState(null, "", location.pathname);
  }
  if (setupKey.value) setupKey.closest('[data-setup-key]').hidden = true;
}
const copy = document.getElementById("copy");
copy?.addEventListener("click", async () => {
  const input = document.getElementById("issued-link");
  try {
    await navigator.clipboard.writeText(input.value);
    document.getElementById("copy-status").textContent = "Link copied.";
  } catch {
    input.select();
    document.getElementById("copy-status").textContent = "Copy the selected link.";
  }
});

document.querySelectorAll('[data-hierarchy]').forEach(group => {
  const org = group.querySelector('[data-level="organisation"]');
  const fn = group.querySelector('[data-level="function"]');
  const sub = group.querySelector('[data-level="subfunction"]');
  function filter(select, parent) {
    if (!select || !parent) return;
    Array.from(select.options).forEach(option => {
      if (!option.value) return;
      option.disabled = option.dataset.parent !== parent.value;
      option.hidden = option.disabled;
    });
    if (select.selectedOptions[0]?.disabled) select.value = '';
    select.disabled = !parent.value;
  }
  function refresh() { filter(fn, org); filter(sub, fn); }
  org.addEventListener('change', () => { if (fn) fn.value = ''; if (sub) sub.value = ''; refresh(); });
  fn?.addEventListener('change', () => { if (sub) sub.value = ''; refresh(); });
  refresh();
});
document.querySelectorAll('[data-print]').forEach(button => button.addEventListener('click', () => window.print()));
document.querySelectorAll('.app-nav a').forEach(link => { if (link.pathname === location.pathname || (link.pathname === '/workspace' && location.pathname === '/planning')) link.setAttribute('aria-current', 'page'); });

// Native dialog keeps keyboard focus inside the quick view and Escape closes it.
const quickDialog = document.getElementById('quick-view-dialog');
if (quickDialog && typeof quickDialog.showModal === 'function') {
  const quickBody = document.getElementById('quick-view-content');
  const quickHeading = document.getElementById('quick-view-heading');
  let quickRequest;
  let quickOpener;
  async function openQuickView(href, opener) {
    const url = new URL(href, location.href);
    if (url.origin !== location.origin) return;
    if (!quickDialog.open) {
      quickOpener = opener;
      quickDialog.showModal();
    }
    quickRequest?.abort();
    const controller = new AbortController();
    quickRequest = controller;
    quickHeading.textContent = 'Loading quick view…';
    quickBody.textContent = 'Loading…';
    quickBody.setAttribute('aria-busy', 'true');
    url.searchParams.set('fragment', '1');
    try {
      const response = await fetch(url, {signal: controller.signal, credentials: 'same-origin'});
      if (!response.ok || response.redirected) throw new Error('Unavailable');
      const documentFragment = new DOMParser().parseFromString(await response.text(), 'text/html');
      const content = documentFragment.querySelector('.quick-view');
      if (!content) throw new Error('Unavailable');
      if (controller.signal.aborted) return;
      quickHeading.textContent = content.dataset.quickTitle;
      quickBody.replaceChildren(content);
      quickBody.scrollTop = 0;
    } catch (error) {
      if (error.name === 'AbortError') return;
      quickHeading.textContent = 'Quick view unavailable';
      const message = document.createElement('p');
      message.textContent = 'The record could not be loaded. Your session may have expired.';
      const link = document.createElement('a');
      url.searchParams.delete('fragment');
      link.href = url.href;
      link.textContent = 'Open this view in a full page';
      quickBody.replaceChildren(message, link);
    } finally {
      if (quickRequest === controller) quickBody.removeAttribute('aria-busy');
    }
  }
  document.addEventListener('click', event => {
    const link = event.target.closest('a[data-quick-view]');
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    openQuickView(link.href, link);
  });
  quickDialog.addEventListener('submit', event => {
    const form = event.target.closest('[data-quick-filter]');
    if (!form) return;
    event.preventDefault();
    const url = new URL(form.action);
    new FormData(form).forEach((value, key) => { if (value) url.searchParams.set(key, value); });
    openQuickView(url.href);
  });
  quickDialog.querySelector('[data-quick-close]').addEventListener('click', () => quickDialog.close());
  quickDialog.addEventListener('click', event => {
    if (event.target === quickDialog) {
      const rect = quickDialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) quickDialog.close();
    }
  });
  quickDialog.addEventListener('close', () => {
    quickRequest?.abort();
    quickOpener?.focus({preventScroll: true});
  });
}
