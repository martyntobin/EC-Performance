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
