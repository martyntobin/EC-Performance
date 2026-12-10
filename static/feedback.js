(() => {
  const filesInput = document.querySelector('[data-feedback-files]');
  if (filesInput) {
    const list = document.querySelector('[data-feedback-file-list]');
    const clear = document.querySelector('[data-clear-feedback-files]');
    function updateFiles() {
      const files = Array.from(filesInput.files);
      let error = '';
      if (files.length > 5) error = 'Choose no more than 5 files.';
      else if (files.some(file => file.size > 10 * 1024 * 1024)) error = 'Each attachment must be 10 MB or smaller.';
      else if (files.reduce((total, file) => total + file.size, 0) > 20 * 1024 * 1024) error = 'Attachments must total 20 MB or less.';
      filesInput.setCustomValidity(error);
      list.replaceChildren();
      files.forEach(file => {
        const item = document.createElement('li');
        item.textContent = file.name + ' · ' + (file.size < 1024 * 1024 ? Math.max(1, Math.ceil(file.size / 1024)) + ' KB' : (file.size / (1024 * 1024)).toFixed(1) + ' MB');
        list.appendChild(item);
      });
      clear.hidden = files.length === 0;
      if (error) filesInput.reportValidity();
    }
    filesInput.addEventListener('change', updateFiles);
    clear.addEventListener('click', () => { filesInput.value = ''; updateFiles(); });
  }
  document.querySelector('[data-feedback-back]')?.addEventListener('click', () => history.back());
  const statusForm = document.querySelector('[data-feedback-status-form]')?.form;
  if (statusForm) {
    const button = statusForm.querySelector('button');
    const currentStatus = statusForm.elements.status.value;
    function updateStatusButton() {
      button.textContent = statusForm.elements.status.value !== currentStatus && ['Reviewed', 'Closed'].includes(statusForm.elements.status.value)
        ? 'Continue to review' : 'Save status and owner';
    }
    statusForm.elements.status.addEventListener('change', updateStatusButton);
  }
  const investigation = document.querySelector('[data-feedback-investigation]');
  if (investigation) {
    function updateInvestigation() {
      const closing = investigation.elements.disposition.value === 'close';
      const response = investigation.querySelector('[data-review-response]');
      if (response) {
        response.hidden = !closing;
        response.disabled = !closing;
        response.querySelector('[name=response]').required = closing;
      }
    }
    investigation.elements.disposition.addEventListener('change', updateInvestigation);
    updateInvestigation();
  }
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
