document.querySelectorAll('[data-meeting-print]').forEach(button => button.addEventListener('click', () => window.print()));
document.querySelectorAll('[data-meeting-schedule]').forEach(form => {
  const forum = form.querySelector('[data-meeting-forum]');
  forum?.addEventListener('change', () => {
    const selected = forum.selectedOptions[0];
    form.elements.chair_contact.value = selected?.dataset.chair || '';
  });
});

document.querySelectorAll('[data-meeting-attendance]').forEach(board => {
  const form = board.closest('form');
  const list = board.querySelector('[data-attendance-list]');
  const input = board.querySelector('[data-attendance-add-input]');
  const error = board.querySelector('[data-attendance-error]');
  const directory = JSON.parse(board.querySelector('[data-attendance-directory]').textContent);
  const rosters = JSON.parse(board.querySelector('[data-attendance-rosters]')?.textContent || '{}');
  const rows = () => [...list.querySelectorAll('[data-attendance-person]')];
  const normal = value => value.trim().toLocaleLowerCase('en-GB');
  const emptyState = () => { board.querySelector('[data-attendance-empty]').hidden = rows().length > 0; };
  const fail = message => { error.textContent = message; error.hidden = false; input.focus(); return false; };
  const append = person => {
    const row = board.querySelector('[data-attendance-row-template]').content.firstElementChild.cloneNode(true);
    Object.assign(row.dataset, {personId: person.id, personName: person.name, personEmail: person.email});
    row.querySelector('[name=attendance_person]').value = JSON.stringify(person);
    row.querySelector('[data-person-name-text]').textContent = person.name;
    row.querySelector('[data-person-email-text]').textContent = person.email;
    row.querySelector('[name=attendee]').value = person.id;
    row.querySelector('[name=apology]').value = person.id;
    row.querySelector('[data-attended-label]').textContent = 'Attended · ' + person.name;
    row.querySelector('[data-apology-label]').textContent = 'Apology · ' + person.name;
    row.querySelector('[data-remove-person]').setAttribute('aria-label', 'Remove ' + person.name + ' from this meeting’s list');
    list.append(row);
    emptyState();
  };
  const add = () => {
    const value = input.value.trim();
    if (!value) return true;
    if (value.length > 200 || /[\r\n]/.test(value)) return fail('Use a person’s name up to 200 characters.');
    const matches = directory.filter(p => normal(p.email) === normal(value) || normal(p.name) === normal(value));
    if (matches.length > 1) return fail('More than one person has that name. Choose their email from the list.');
    const person = matches[0] || {id: crypto.randomUUID().replaceAll('-', ''), name: value, email: ''};
    if (rows().some(row => (person.email && normal(row.dataset.personEmail) === normal(person.email)) ||
        ((!person.email || !row.dataset.personEmail) && normal(row.dataset.personName) === normal(person.name)))) {
      return fail('This person is already on the list. Tick their attendance above.');
    }
    if (rows().length >= 80) return fail('A meeting can have up to 80 people on its list.');
    append(person);
    input.value = '';
    error.hidden = true;
    input.focus();
    return true;
  };
  board.querySelector('[data-add-person]').addEventListener('click', add);
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter') { event.preventDefault(); add(); }
  });
  board.addEventListener('click', event => {
    const remove = event.target.closest('[data-remove-person]');
    if (remove) { remove.closest('[data-attendance-person]').remove(); emptyState(); }
  });
  board.addEventListener('change', event => {
    if (event.target.matches('[name=attendee]:checked, [name=apology]:checked')) {
      const other = event.target.name === 'attendee' ? 'apology' : 'attendee';
      event.target.closest('[data-attendance-person]').querySelector('[name=' + other + ']').checked = false;
    }
  });
  form.addEventListener('submit', event => { if (!add()) event.preventDefault(); });
  form.querySelector('[data-meeting-forum]')?.addEventListener('change', event => {
    list.replaceChildren();
    (rosters[event.target.value] || []).forEach(append);
    form.elements.attendance_forum.value = event.target.value;
    input.value = '';
    error.hidden = true;
    emptyState();
  });
});
