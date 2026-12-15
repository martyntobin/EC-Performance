// Resource saves update their own results without replacing unfinished meeting forms.
(() => {
  const record = document.querySelector('[data-meeting-record]');
  if (!record) return;
  const forms = [...record.querySelectorAll('[data-meeting-resource]')];
  if (!forms.length) return;
  const notice = record.querySelector('[data-meeting-action-status]');
  let saving = false;
  function report(message, stale = false) {
    notice.textContent = message; notice.hidden = false;
    notice.classList.toggle('alert', stale);
    if (stale) record.dataset.meetingStale = 'true';
  }
  record.addEventListener('submit', event => {
    if (!saving && record.dataset.meetingStale !== 'true') return;
    event.preventDefault(); event.stopImmediatePropagation();
    report(saving ? 'A recording or document save is finishing. Your notes are still here; wait before saving another change.' : 'This meeting changed while you were editing. Copy unfinished notes before refreshing.', record.dataset.meetingStale === 'true');
    notice.scrollIntoView({block: 'nearest'});
  }, true);
  forms.forEach(form => form.addEventListener('submit', async event => {
    event.preventDefault();
    const body = new FormData(form), previous = Number(body.get('revision'));
    const status = form.querySelector('[data-resource-status]');
    const buttons = [...form.querySelectorAll('button, input[type=file]')];
    saving = true; record.dataset.meetingResourceBusy = 'true';
    buttons.forEach(control => { control.disabled = true; });
    status.hidden = false; status.textContent = form.dataset.meetingResource === 'attachments' ? 'Uploading documents…' : 'Saving recording link…';
    status.setAttribute('role', 'status'); form.setAttribute('aria-busy', 'true');
    try {
      const response = await fetch(form.action, {method: 'POST', body, credentials: 'same-origin', headers: {Accept: 'application/json'}});
      if (response.status === 429) throw Error('Too many upload requests. Wait 15 minutes before trying again. Your notes are still here.');
      if (response.redirected || !response.headers.get('content-type')?.includes('application/json')) {
        throw Error('Could not save. Check your connection, sign-in and meeting access, then retry. Your notes and selected files are still here.');
      }
      const data = await response.json();
      if (!response.ok) {
        if (data.conflict) report(data.error, true);
        throw Error(data.error || 'Could not save. Your notes are still here.');
      }
      const conflict = data.conflict || Number(record.dataset.meetingRevision) !== previous || data.previous_revision !== previous;
      const updates = new DOMParser().parseFromString(data.html, 'text/html');
      for (const selector of ['[data-meeting-recording-view]', '[data-meeting-documents-list]', '[data-meeting-governance-gaps]', '[data-meeting-history]']) {
        const target = record.querySelector(selector), update = updates.querySelector(selector);
        if (target && update) target.replaceChildren(...update.childNodes);
      }
      if (!conflict) {
        record.dataset.meetingRevision = String(data.revision);
        record.querySelector('[data-meeting-revision-label]').textContent = 'Revision ' + data.revision;
        record.querySelectorAll('input[name=revision]').forEach(input => { input.value = String(data.revision); });
        record.querySelector('[name=upload_token]').value = data.upload_token;
        if (form.dataset.meetingResource === 'attachments') form.elements.attachments.value = '';
        else if (form.elements.recording_url.value === body.get('recording_url')) form.elements.recording_url.value = data.recording_url;
      }
      const unsavedLink = form.dataset.meetingResource === 'recording' && form.elements.recording_url.value !== data.recording_url;
      status.textContent = data.message + (unsavedLink ? ' You have further unsaved changes to this link.' : '');
      report(data.message + (conflict ? ' The meeting has also changed. Copy unfinished notes before refreshing.' : ''), conflict);
    } catch (error) {
      const section = form.closest('details.meeting-section');
      if (section) section.open = true;
      status.textContent = error instanceof TypeError ? 'The connection was interrupted. Your notes and selected files are still here. Retry safely to check or finish this save.' : error.message;
      status.setAttribute('role', 'alert');
    } finally {
      saving = false; delete record.dataset.meetingResourceBusy;
      buttons.forEach(control => { control.disabled = false; }); form.setAttribute('aria-busy', 'false');
    }
  }));
  forms.forEach(form => form.addEventListener('input', () => {
    if (form.getAttribute('aria-busy') !== 'true') form.querySelector('[data-resource-status]').hidden = true;
  }));
})();
