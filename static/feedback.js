(() => {
  const statusPicker = document.querySelector('[data-feedback-status-picker]');
  if (statusPicker) {
    statusPicker.addEventListener('keydown', event => {
      if (event.key === 'Escape' && statusPicker.open) {
        event.preventDefault(); statusPicker.open = false;
        statusPicker.querySelector('summary').focus({preventScroll:true});
      }
    });
    document.addEventListener('click', event => {
      if (!statusPicker.contains(event.target)) statusPicker.open = false;
    });
  }
  const composer = document.querySelector('[data-feedback-compose]');
  if (composer) {
    composer.open = composer.dataset.keepOpen === '1' || location.hash === '#feedback-reply';
    document.querySelectorAll('[data-feedback-reply]').forEach(button => {
      button.addEventListener('click', event => {
        event.preventDefault();
        composer.open = true;
        const body = composer.querySelector('textarea[name=body]');
        body.focus({preventScroll:true});
        body.scrollIntoView({block:'center', behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
      });
    });
  }
  const conversation = document.getElementById('feedback-conversation');
  const conversationOpener = document.querySelector('[data-open-feedback-conversation]');
  if (conversation && conversationOpener && typeof HTMLDialogElement !== 'undefined' && typeof HTMLDialogElement.prototype.showModal === 'function') {
    // Keep the inline conversation as a fallback; enhance it without replacing
    // its form, so closing and reopening retains text and selected attachments.
    const dialog = document.createElement('dialog');
    dialog.id = 'feedback-conversation-dialog';
    dialog.className = 'feedback-conversation-dialog';
    dialog.setAttribute('aria-labelledby', 'feedback-conversation-title');
    conversation.before(dialog);
    dialog.append(conversation);
    const close = conversation.querySelector('[data-close-feedback-conversation]');
    close.hidden = false;
    conversationOpener.hidden = false;
    const readForm = conversation.querySelector('[data-feedback-read]');
    let reading = false, acknowledged = false;
    if (readForm) readForm.hidden = true;
    async function markRead() {
      if (!readForm || reading || acknowledged) return;
      reading = true;
      try {
        const response = await fetch(readForm.action, {method:'POST', body:new FormData(readForm),
          credentials:'same-origin', headers:{Accept:'application/json'}});
        if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) throw Error('Read status not saved');
        const data = await response.json();
        acknowledged = true; readForm.hidden = true;
        if (!data.unread) document.querySelectorAll('[data-feedback-unread]').forEach(badge => badge.remove());
        conversation.querySelector('[data-feedback-new-arrival]').hidden = !data.unread;
      } catch (_) {
        readForm.hidden = false;
        readForm.querySelector('[data-feedback-read-error]').hidden = false;
      } finally { reading = false; }
    }
    readForm?.addEventListener('submit', event => {event.preventDefault(); markRead();});
    function openConversation() {
      dialog.showModal();
      conversation.querySelector('h2').focus({preventScroll:true});
      markRead();
    }
    conversationOpener.addEventListener('click', openConversation);
    if (new URLSearchParams(location.search).get('conversation') === '1' || location.hash === '#feedback-conversation') openConversation();
    close.addEventListener('click', () => dialog.close());
    dialog.addEventListener('keydown', event => {
      if (event.key !== 'Tab') return;
      const controls = [...dialog.querySelectorAll('button,a[href],input,select,textarea,[tabindex]')]
        .filter(el => !el.disabled && el.tabIndex >= 0 && el.getClientRects().length);
      const first = controls[0], last = controls.at(-1);
      if (!first) return;
      if (!controls.includes(document.activeElement) || (event.shiftKey && document.activeElement === first) || (!event.shiftKey && document.activeElement === last)) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    });
    dialog.addEventListener('close', () => conversationOpener.focus({preventScroll:true}));
  }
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
  const investigation = document.querySelector('[data-feedback-investigation]');
  const links = document.querySelector('[data-feedback-links]');
  if (links && investigation) {
    const kind = links.querySelector('[data-work-kind]');
    const query = links.querySelector('[data-work-search]');
    const results = links.querySelector('[data-work-results]');
    const selected = links.querySelector('[data-linked-work]');
    const message = links.querySelector('[data-work-status]');
    const create = links.querySelector('[data-create-work]');
    let linkedIds = new Set(), matches = [], serial = 0, timer, busy = false;
    function row(record) {
      const li = document.createElement('li'), detail = document.createElement('div');
      const a = document.createElement('a'); a.href = record.url;
      a.textContent = (record.reference || record._id) + ' · ' + record.title;
      const small = document.createElement('small');
      small.textContent = record.label + (record.status ? ' · ' + record.status : '') + (record.archived ? ' · Archived' : '');
      detail.append(a, small); li.append(detail); return li;
    }
    function renderMatches() {
      results.replaceChildren();
      if (!matches.length) return;
      const list = document.createElement('ul'); list.className = 'feedback-linked-list';
      matches.forEach(record => {
        const li = row(record), button = document.createElement('button');
        button.type = 'button'; button.className = 'secondary small';
        button.textContent = linkedIds.has(record._id) ? 'Linked' : '+ Link';
        button.disabled = busy || linkedIds.has(record._id);
        button.setAttribute('aria-label', (linkedIds.has(record._id) ? 'Already linked ' : 'Link ') + (record.reference || record.title));
        button.addEventListener('click', () => changeLink(record, 'link'));
        li.append(button); list.append(li);
      }); results.append(list);
    }
    function renderLinks(data) {
      linkedIds = new Set(data.records.map(record => record._id));
      investigation.elements.revision.value = data.revision;
      selected.replaceChildren();
      if (!data.records.length) { const li = document.createElement('li'); li.textContent = 'No work linked yet.'; selected.append(li); }
      data.records.forEach(record => {
        const li = row(record);
        if (record.removable) {
          const button = document.createElement('button'); button.type = 'button';
          button.className = 'secondary small'; button.textContent = 'Remove link';
          button.setAttribute('aria-label','Remove link to '+(record.reference || record.title));
          button.addEventListener('click', () => changeLink(record, 'unlink')); li.append(button);
        }
        selected.append(li);
      }); renderMatches();
    }
    async function json(url, options = {}) {
      const response = await fetch(url, {...options, credentials:'same-origin', headers:{Accept:'application/json', ...(options.headers || {})}});
      if (!response.headers.get('content-type')?.includes('application/json')) throw Error('The page could not be updated. Reload and check your sign-in.');
      const data = await response.json();
      if (!response.ok) throw Error(data.error || 'The change could not be saved. Refresh and try again.');
      return data;
    }
    async function changeLink(record, action) {
      if (busy) return; busy = true; create.disabled = true; renderMatches();
      message.textContent = action==='link' ? 'Linking record…' : 'Removing link…';
      try {
        const body = new URLSearchParams({csrf_token:investigation.elements.csrf_token.value,record_id:record._id,action});
        renderLinks(await json(links.dataset.linksUrl,{method:'POST',body}));
        message.textContent = (record.reference || record.title) + (action==='link' ? ' linked.' : ' unlinked.');
      } catch (error) { message.textContent = error.message; }
      finally { busy = false; create.disabled = false; renderMatches(); }
    }
    async function search() {
      const current = ++serial, url = new URL(links.dataset.searchUrl,location.origin);
      url.searchParams.set('kind',kind.value); url.searchParams.set('q',query.value);
      message.textContent = 'Searching…';
      try {
        const data = await json(url);
        if (current !== serial) return;
        matches = data.records; renderMatches();
        message.textContent = data.more ? 'Showing 20 matches. Refine your search to see others.' : matches.length ? 'Select + Link to associate a record.' : 'No matching records. Refine your search or create a new record.';
      } catch (error) { if (current===serial) message.textContent=error.message; }
    }
    links.querySelector('[data-search-work]').addEventListener('click',search);
    query.addEventListener('keydown', event => { if (event.key==='Enter') {event.preventDefault();search();} });
    query.addEventListener('input', () => {clearTimeout(timer);timer=setTimeout(search,300);});
    kind.addEventListener('change', () => {create.value=kind.value;create.textContent='+ Create new '+kind.selectedOptions[0].textContent.toLowerCase();search();});
    json(links.dataset.linksUrl).then(renderLinks).catch(error=>{message.textContent=error.message;});
  }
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
