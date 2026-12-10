(() => {
  const responseChoice = document.querySelector('[data-response-requested]');
  if (responseChoice) {
    function updateContactFields() {
      document.querySelectorAll('[data-feedback-contact]').forEach(field => {
        field.querySelector('input').required = responseChoice.checked;
        const label = field.querySelector('[data-contact-label]');
        label.textContent = label.dataset.contactLabel + (responseChoice.checked ? ' *' : ' (optional)');
      });
    }
    responseChoice.addEventListener('change', updateContactFields);
    updateContactFields();
  }
  // Fragments are not sent in access logs or referrers. Clear before redemption.
  const token = window.location.hash.slice(1);
  const form = document.querySelector('[data-feedback-unlock]');
  if (form && /^[a-f0-9]{32}\.[a-f0-9]{64}$/.test(token)) {
    history.replaceState(null, '', window.location.pathname + window.location.search);
    form.querySelector('[name="token"]').value = token;
    form.submit();
  }
})();
