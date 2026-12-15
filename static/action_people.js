function initialiseActionPeople(root = document) {
  root.querySelectorAll('[data-action-owner-picker]').forEach(picker => {
    if (picker.dataset.personBound) return;
    picker.dataset.personBound = 'true';
    const form = picker.closest('form'), owner = form.querySelector('[name=owner_contact]');
    const open = picker.querySelector('[data-person-open]'), panel = picker.querySelector('[data-person-fields]');
    const name = picker.querySelector('[data-person-name]'), email = picker.querySelector('[data-person-email]');
    const add = picker.querySelector('[data-person-add]'), cancel = picker.querySelector('[data-person-cancel]');
    const error = picker.querySelector('[data-person-error]'), status = picker.querySelector('[data-person-status]');
    const review = picker.querySelector('[data-person-review]');
    let busy = false;
    open.hidden = false;
    const fail = message => { error.textContent = message; error.hidden = false; };
    function setBusy(value) {
      busy = value;
      [open, add, cancel, name, email].forEach(control => { control.disabled = value; });
      add.textContent = value ? 'Adding…' : 'Add person';
      panel.setAttribute('aria-busy', String(value));
      picker.dispatchEvent(new CustomEvent('action-person-busy', {bubbles: true, detail: {busy: value}}));
    }
    function closePanel() {
      panel.hidden = true; open.setAttribute('aria-expanded', 'false');
      name.value = ''; email.value = ''; error.hidden = true;
      name.setCustomValidity(''); email.setCustomValidity('');
    }
    open.addEventListener('click', () => {
      if (!panel.hidden) { closePanel(); owner.focus(); return; }
      panel.hidden = false; open.setAttribute('aria-expanded', 'true');
      if (owner.value.includes('@')) email.value = owner.value.trim();
      name.focus();
    });
    cancel.addEventListener('click', () => { closePanel(); owner.focus(); });
    name.addEventListener('input', () => name.setCustomValidity(''));
    email.addEventListener('input', () => email.setCustomValidity(''));
    async function addPerson() {
      if (busy) return;
      name.setCustomValidity(name.value.trim() ? '' : 'Enter the person’s name.');
      email.setCustomValidity(email.value.trim() ? '' : 'Enter their email address.');
      if (!name.reportValidity() || !email.reportValidity()) return;
      error.hidden = true;
      const body = new URLSearchParams({name: name.value.trim(), email: email.value.trim(), csrf_token: form.elements.csrf_token.value});
      setBusy(true);
      try {
        const response = await fetch(picker.dataset.personUrl, {method: 'POST', body, credentials: 'same-origin', headers: {Accept: 'application/json'}});
        if (response.status === 429) throw Error('Too many new-person requests. Wait 15 minutes before trying again. Your entries are still here.');
        if (response.redirected || !response.headers.get('content-type')?.includes('application/json')) {
          throw Error('Could not add the person. Check your connection or sign-in, then retry. Your entries are still here.');
        }
        const data = await response.json();
        if (!response.ok) throw Error(data.error || 'Could not add the person. Your entries are still here.');
        const lists = new Set([...document.querySelectorAll('[name=owner_contact][list]')].map(input => input.list).filter(Boolean));
        lists.forEach(list => {
          let option = [...list.options].find(option => option.value.toLowerCase() === data.person.email.toLowerCase());
          if (!option) { option = document.createElement('option'); list.append(option); }
          option.value = data.person.email; option.textContent = data.person.name;
        });
        owner.value = data.person.email;
        owner.dispatchEvent(new Event('input', {bubbles: true}));
        owner.dispatchEvent(new Event('change', {bubbles: true}));
        closePanel();
        status.textContent = data.message; status.hidden = false;
        review.hidden = !data.review_url;
        if (data.review_url) review.href = data.review_url;
        owner.focus();
      } catch (err) { fail(err.message); }
      finally { setBusy(false); }
    }
    add.addEventListener('click', addPerson);
    panel.addEventListener('keydown', event => {
      if (event.key === 'Enter' && event.target.matches('input')) { event.preventDefault(); addPerson(); }
    });
    form.addEventListener('submit', event => {
      if (busy || !panel.hidden && (name.value.trim() || email.value.trim())) {
        event.preventDefault(); event.stopImmediatePropagation();
        fail(busy ? 'The person is still being added. Wait for that to finish before saving the action.' : 'Choose Add person first, or cancel this new-person entry before saving the action.');
      }
    }, true);
    form.addEventListener('reset', () => { closePanel(); status.hidden = true; review.hidden = true; });
  });
}
initialiseActionPeople();
