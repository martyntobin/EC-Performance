document.querySelectorAll('[data-meeting-print]').forEach(button => button.addEventListener('click', () => window.print()));

// Include all three sections in print, then restore the reader's choices.
const meetingSections = document.querySelectorAll('details.meeting-section');
if (meetingSections.length) {
  const openedForPrint = new Set();
  window.addEventListener('beforeprint', () => {
    for (const section of meetingSections) {
      if (!section.open) {
        openedForPrint.add(section);
        section.open = true;
      }
    }
  });
  window.addEventListener('afterprint', () => {
    for (const section of openedForPrint) section.open = false;
    openedForPrint.clear();
  });
}

document.querySelectorAll('[data-meeting-schedule]').forEach(form => {
  const forum = form.querySelector('[data-meeting-forum]');
  forum?.addEventListener('change', () => {
    const selected = forum.selectedOptions[0];
    form.elements.chair_contact.value = selected?.dataset.chair || '';
  });
});

document.querySelectorAll('[data-meeting-dates]').forEach(board => {
  const form = board.closest('form');
  const list = board.querySelector('[data-additional-date-list]');
  const add = board.querySelector('[data-add-meeting-date]');
  const submit = form.querySelector('[data-schedule-meetings]');
  const rows = () => [...list.querySelectorAll('[data-additional-date-row]')];
  const validate = () => {
    const seen = new Set();
    [form.elements.meeting_date, ...rows().map(row => row.querySelector('[name=additional_date]'))].forEach(input => {
      input.setCustomValidity(input.value && seen.has(input.value) ? 'Use each meeting date once.' : '');
      if (input.value) seen.add(input.value);
    });
    const count = rows().length + 1;
    submit.textContent = count === 1 ? 'Schedule meeting' : 'Schedule ' + count + ' meetings';
    add.disabled = count >= 24;
  };
  rows().forEach(row => { const period = row.querySelector('select'); if (period.value) period.dataset.manual = 'true'; });
  add.addEventListener('click', () => {
    if (rows().length >= 23) return;
    const row = board.querySelector('[data-meeting-date-template]').content.firstElementChild.cloneNode(true);
    list.append(row);
    validate();
    row.querySelector('input').focus();
  });
  board.addEventListener('click', event => {
    const remove = event.target.closest('[data-remove-meeting-date]');
    if (remove) { remove.closest('[data-additional-date-row]').remove(); validate(); }
  });
  board.addEventListener('change', event => {
    const row = event.target.closest('[data-additional-date-row]');
    if (!row) return;
    const period = row.querySelector('select');
    if (event.target === period) period.dataset.manual = 'true';
    else if (!period.dataset.manual) {
      period.value = [...period.options].find(option => option.dataset.start <= event.target.value && option.dataset.end >= event.target.value)?.value || '';
    }
    validate();
  });
  form.addEventListener('input', event => {
    if (event.target.name === 'additional_date') {
      const period = event.target.closest('[data-additional-date-row]').querySelector('select');
      if (!period.dataset.manual) period.value = [...period.options].find(option => option.dataset.start <= event.target.value && option.dataset.end >= event.target.value)?.value || '';
    }
    if (['meeting_date', 'additional_date'].includes(event.target.name)) validate();
  });
  validate();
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
  const panel = board.closest('.meeting-attendance-panel');
  const counts = panel?.querySelector('[data-attendance-counts]');
  const updateAttendance = () => {
    board.querySelector('[data-attendance-empty]').hidden = rows().length > 0;
    if (!counts) return;
    const present = list.querySelectorAll('[name=attendee]:checked').length;
    const absent = list.querySelectorAll('[name=apology]:checked').length;
    counts.textContent = present + ' attended · ' + absent + (absent === 1 ? ' apology' : ' apologies');
  };
  const fail = message => {
    if (panel) panel.open = true;
    error.textContent = message;
    error.hidden = false;
    input.focus();
    return false;
  };
  updateAttendance();
  const append = person => {
    const row = board.querySelector('[data-attendance-row-template]').content.firstElementChild.cloneNode(true);
    Object.assign(row.dataset, {personId: person.id, personName: person.name, personEmail: person.email});
    row.querySelector('[name=attendance_person]').value = JSON.stringify(person);
    row.querySelector('[data-person-name-text]').textContent = person.name;
    row.querySelector('[data-person-email-text]').textContent = person.email;
    for (const [name, label, marker] of [['attendee','Attended','attended'], ['apology','Apology','apology'], ['expected_attendee','Expected attendee','expected']]) {
      const checkbox = row.querySelector('[name=' + name + ']');
      if (checkbox) {
        checkbox.value = person.id;
        if (name === 'expected_attendee') checkbox.checked = true;
        row.querySelector('[data-' + marker + '-label]').textContent = label + ' · ' + person.name;
      }
    }
    row.querySelector('[data-remove-person]').setAttribute('aria-label', 'Remove ' + person.name + ' from this meeting’s list');
    list.append(row);
    updateAttendance();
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
      return fail('This person is already on the list.');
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
    if (remove) { remove.closest('[data-attendance-person]').remove(); updateAttendance(); }
  });
  board.addEventListener('change', event => {
    if (event.target.matches('[name=attendee]:checked, [name=apology]:checked')) {
      const other = event.target.name === 'attendee' ? 'apology' : 'attendee';
      event.target.closest('[data-attendance-person]').querySelector('[name=' + other + ']').checked = false;
    }
    updateAttendance();
  });
  form.addEventListener('submit', event => { if (!add()) event.preventDefault(); });
  form.querySelector('[data-meeting-forum]')?.addEventListener('change', event => {
    list.replaceChildren();
    (rosters[event.target.value] || []).forEach(append);
    form.elements.attendance_forum.value = event.target.value;
    input.value = '';
    error.hidden = true;
    updateAttendance();
  });
});

// Railway calendars can have a different set of periods in each configured year.
document.querySelectorAll('[data-diary-period-picker]').forEach(form => {
  const calendar = JSON.parse(form.querySelector('[data-diary-period-options]').textContent);
  form.elements.year.addEventListener('change', () => {
    const period = form.elements.period;
    const previous = period.value;
    const choices = calendar.filter(p => String(p.year) === form.elements.year.value).sort((a,b) => a.number-b.number);
    period.replaceChildren(...choices.map(choice => {
      const option = document.createElement('option');
      option.value = String(choice.number);
      option.textContent = 'P' + String(choice.number).padStart(2,'0');
      return option;
    }));
    if (choices.some(choice => String(choice.number) === previous)) period.value = previous;
  });
});
