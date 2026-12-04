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
