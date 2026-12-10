(() => {
  // Fragments are not sent in access logs or referrers. Clear before redemption.
  const token = window.location.hash.slice(1);
  const form = document.querySelector('[data-feedback-unlock]');
  if (form && /^[a-f0-9]{32}\.[a-f0-9]{64}$/.test(token)) {
    history.replaceState(null, '', window.location.pathname + window.location.search);
    form.querySelector('[name="token"]').value = token;
    form.submit();
  }
})();
