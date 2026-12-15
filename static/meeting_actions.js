// Keep the meeting's live forms (including unfinished minutes) in place.
(() => {
  const record = document.querySelector('[data-meeting-record]');
  const dialog = document.querySelector('[data-meeting-action-dialog]');
  if (!record || !dialog || typeof dialog.showModal !== 'function') return;
  const content = dialog.querySelector('[data-meeting-action-content]');
  const close = dialog.querySelector('[data-meeting-action-close]');
  const status = record.querySelector('[data-meeting-action-status]');
  let opener, controller, saving = false, personBusy = false, actionUrl;

  function announce(message, conflict = false) {
    status.textContent = message;
    status.hidden = false;
    status.classList.toggle('alert', conflict);
    // Retain draft fields if a concurrent change is detected; never advance their versions.
    if (conflict) record.dataset.meetingStale = 'true';
  }
  function showError(message) {
    let error = content.querySelector('[data-meeting-action-error]');
    if (!error) {
      error = document.createElement('p');
      error.className = 'alert';
      error.dataset.meetingActionError = '';
      error.setAttribute('role', 'alert');
      error.tabIndex = -1;
      content.prepend(error);
    }
    error.textContent = message;
    error.hidden = false;
    error.focus();
  }
  function busy(value) {
    saving = value;
    close.disabled = value || personBusy;
    content.setAttribute('aria-busy', String(value));
    content.querySelectorAll('[data-action-save], [data-action-cancel]').forEach(button => { button.disabled = value; });
    const button = content.querySelector('[data-action-save]');
    if (button) button.textContent = value ? 'Saving…' : 'Create action';
  }
  function mount(html) {
    const doc = new DOMParser().parseFromString(html, 'text/html');
    const form = doc.querySelector('.planning-form');
    if (!form) throw new Error('The action form could not be loaded. Close this pop-up and try again.');
    form.action = actionUrl;
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'secondary';
    cancel.textContent = 'Cancel';
    cancel.dataset.actionCancel = '';
    cancel.addEventListener('click', () => dialog.close());
    form.querySelector('[data-return-link]').replaceWith(cancel);
    form.querySelector('.form-actions .primary').dataset.actionSave = '';
    content.replaceChildren(form);
    window.initialiseHierarchy?.(form);
    window.initialiseHeadcodes?.(form);
    window.initialiseRailMaps?.(form);
    window.initialiseActionPeople?.(form);
    form.addEventListener('submit', save);
    const error = doc.querySelector('.alert[role="alert"]');
    if (error) showError(error.textContent.trim());
    else form.elements.title.focus();
  }
  async function save(event) {
    event.preventDefault();
    if (saving) return;
    const form = event.currentTarget;
    const data = new FormData(form);
    const existingError = content.querySelector('[data-meeting-action-error]');
    if (existingError) existingError.hidden = true;
    busy(true);
    try {
      const response = await fetch(actionUrl, {method: 'POST', body: data, credentials: 'same-origin', headers: {'Accept': 'application/json'}});
      if (response.redirected) throw new Error('Your session changed. Keep this page open and sign in again in another tab before retrying.');
      const json = response.headers.get('Content-Type')?.includes('application/json');
      if (response.status === 400 && !json) {
        const html = await response.text();
        // Validation uses the same fields and rules as the shared Actions tracker.
        if (new DOMParser().parseFromString(html, 'text/html').querySelector('.planning-form')) { mount(html); return; }
      }
      if (!json) throw new Error('The action could not be saved. Your entries are still here. Retry, or check your access if this continues.');
      const result = await response.json();
      if (!response.ok) {
        if (result.conflict) announce(result.error, true);
        throw new Error(result.error || 'The action could not be saved. Your entries are still here.');
      }
      const current = Number(record.dataset.meetingRevision);
      const conflict = result.conflict || current !== result.previous_revision;
      const updates = new DOMParser().parseFromString(result.html, 'text/html');
      for (const selector of ['[data-meeting-actions-list]', '[data-meeting-governance-gaps]', '[data-meeting-history]']) {
        const target = record.querySelector(selector), update = updates.querySelector(selector);
        if (target && update) target.replaceChildren(...update.childNodes);
      }
      if (!conflict) {
        record.dataset.meetingRevision = String(result.revision);
        record.querySelector('[data-meeting-revision-label]').textContent = 'Revision ' + result.revision;
        record.querySelectorAll('input[name="revision"]').forEach(input => { input.value = String(result.revision); });
        const reviewed = record.querySelector('[name="actions_reviewed"]');
        if (reviewed) reviewed.checked = false;
      }
      announce(result.message + (conflict ? ' The meeting has also changed. Copy any unfinished notes before refreshing.' : ''), conflict);
      busy(false);
      dialog.close();
    } catch (error) {
      showError(error instanceof TypeError ? 'The connection was interrupted. Your entries are still here. Retry to check or finish this save safely.' : error.message);
    } finally { busy(false); }
  }
  document.addEventListener('click', async event => {
    const link = event.target.closest('a[data-meeting-add-action]');
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (record.dataset.meetingResourceBusy === 'true') {
      announce('A recording or document save is finishing. Wait before adding an action.');
      return;
    }
    if (dialog.open) return;
    opener = link;
    const url = new URL(link.href);
    url.searchParams.set('modal', '1');
    url.searchParams.set('meeting_revision', record.dataset.meetingRevision);
    actionUrl = url.href;
    content.replaceChildren();
    const loading = document.createElement('p');
    loading.textContent = 'Loading action form…';
    loading.setAttribute('role', 'status');
    content.append(loading);
    dialog.showModal();
    controller = new AbortController();
    try {
      const response = await fetch(actionUrl, {credentials: 'same-origin', signal: controller.signal});
      if (!dialog.open) return;
      if (!response.ok || response.redirected) {
        if (response.status === 409) {
          const result = await response.json();
          announce(result.error, true);
          throw new Error(result.error);
        }
        throw new Error('The action form could not be loaded. Check your sign-in and meeting access, then try again.');
      }
      mount(await response.text());
    } catch (error) { if (error.name !== 'AbortError') showError(error.message); }
  });
  dialog.addEventListener('action-person-busy', event => {
    personBusy = event.detail.busy;
    close.disabled = saving || personBusy;
  });
  close.addEventListener('click', () => { if (!saving && !personBusy) dialog.close(); });
  dialog.addEventListener('cancel', event => { if (saving || personBusy) event.preventDefault(); });
  dialog.addEventListener('click', event => {
    if (event.target !== dialog || saving || personBusy) return;
    const box = dialog.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
  });
  dialog.addEventListener('close', () => {
    controller?.abort();
    content.replaceChildren();
    opener?.focus({preventScroll: true});
  });
  record.addEventListener('submit', event => {
    if (record.dataset.meetingStale !== 'true') return;
    event.preventDefault();
    announce('This meeting changed while you were editing. Copy any unfinished notes before refreshing the meeting.', true);
    status.scrollIntoView({block: 'nearest'});
  });
})();
