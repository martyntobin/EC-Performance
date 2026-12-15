(() => {
  const unlock = document.querySelector('[data-ilr-unlock]');
  if (unlock) {
    function openInvitation() {
      const token = location.hash.slice(1);
      if (!token || token === 'content') return;
      history.replaceState(null, '', location.pathname);
      if (!/^[a-f0-9]{32}\.[a-f0-9]{32}\.[a-f0-9]{64}$/.test(token)) {
        document.querySelector('[data-ilr-instructions]').textContent = 'This link is incomplete. Open the full link from your invitation.';
        return;
      }
      unlock.elements.token.value = token;
      unlock.submit();
    }
    addEventListener('hashchange', openInvitation);
    openInvitation();
  }
  document.querySelectorAll('[data-person-picker]').forEach(picker => {
    const input = picker.querySelector('[data-person-search]');
    input.addEventListener('input', () => {
      const value = input.value.toLocaleLowerCase().trim();
      picker.querySelectorAll('.ilr-people label').forEach(label => {
        label.hidden = !!value && !label.textContent.toLocaleLowerCase().includes(value);
      });
    });
  });
  const creator = document.querySelector('[data-ilr-create]');
  if (creator) {
    const list = creator.querySelector('[data-question-list]'), add = creator.querySelector('[data-add-question]');
    function updateQuestions() {
      const rows = [...list.children];
      rows.forEach((row, i) => {
        row.querySelector('[data-question-number]').textContent = i + 1;
        row.querySelector('[name=question_required]').value = i;
        const remove = row.querySelector('[data-remove-question]');
        remove.hidden = false; remove.disabled = rows.length === 1;
      });
      add.disabled = rows.length >= 12;
    }
    add.hidden = false;
    add.addEventListener('click', () => {
      if (list.children.length >= 12) return;
      const row = list.firstElementChild.cloneNode(true);
      row.querySelector('textarea').value = '';
      row.querySelector('[type=checkbox]').checked = false;
      list.append(row); updateQuestions(); row.querySelector('textarea').focus();
    });
    list.addEventListener('click', event => {
      const remove = event.target.closest('[data-remove-question]');
      if (remove && list.children.length > 1) {remove.closest('.ilr-question-row').remove(); updateQuestions();}
    });
    updateQuestions();
  }
  document.querySelectorAll('[data-copy-link]').forEach(button => {
    button.hidden = false;
    button.setAttribute('aria-label', 'Copy link for ' + button.dataset.recipient);
    button.addEventListener('click', async () => {
      const row = button.closest('.ilr-participant');
      const input = row.querySelector('[data-ilr-link]');
      const status = row.querySelector('.ilr-copy-status');
      document.querySelectorAll('.ilr-copy-status').forEach(label => {label.textContent = '';});
      try {
        await navigator.clipboard.writeText(input.value);
        status.textContent = 'Copied link for ' + button.dataset.recipient;
      } catch (_) {
        input.focus(); input.select();
        status.textContent = 'Copy the selected link for ' + button.dataset.recipient;
      }
    });
  });
  const meeting = document.querySelector('[data-ilr-meeting]');
  if (meeting) {
    meeting.hidden = false;
    meeting.addEventListener('click', () => {
      const enabled = document.body.classList.toggle('ilr-meeting');
      meeting.textContent = enabled ? 'Exit meeting view' : 'Meeting view';
      meeting.setAttribute('aria-pressed', String(enabled));
    });
  }
  const print = document.querySelector('[data-ilr-print]');
  if (print) {print.hidden = false; print.addEventListener('click', () => window.print());}
  const board = document.querySelector('[data-ilr-board]');
  if (!board) return;
  const dirty = new Set();
  const questionFilter = board.querySelector('[data-question-filter]');
  const responseFilter = board.querySelector('[data-response-filter]');
  responseFilter.querySelector('[data-question-apply]').hidden = true;
  let selectedTheme = '', busy = false;
  document.addEventListener('input', event => {
    const form = event.target.closest('form[data-ilr-save], form[data-ilr-create-action]');
    if (form) dirty.add(form);
  });
  addEventListener('beforeunload', event => {
    if (dirty.size) {event.preventDefault(); event.returnValue = '';}
  });
  const all = document.querySelector('[data-theme-filter=""]');
  all.hidden = false;
  function filter() {
    document.querySelectorAll('[data-theme-filter]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.themeFilter === selectedTheme)));
    const selectedQuestion = questionFilter.value;
    board.querySelectorAll('[data-themes]').forEach(card => {
      const themeMismatch = !!selectedTheme && !card.dataset.themes.split(' ').includes(selectedTheme);
      const questionMismatch = card.classList.contains('ilr-answer') && !!selectedQuestion && card.dataset.question !== selectedQuestion;
      card.hidden = themeMismatch || questionMismatch;
    });
    const answers = [...board.querySelectorAll('.ilr-answer')];
    const visible = answers.filter(card => !card.hidden).length;
    board.querySelector('[data-response-count]').textContent = 'Showing '+visible+' of '+answers.length+' answers';
    const questionLabel = board.querySelector('[data-selected-question]');
    questionLabel.hidden = !selectedQuestion;
    questionLabel.textContent = selectedQuestion ? 'Question '+questionFilter.selectedOptions[0].textContent : '';
    const active = [...board.querySelectorAll('[data-theme-filter]')].find(button => button.dataset.themeFilter === selectedTheme);
    document.querySelector('[data-filter-label]').textContent = active ? 'Showing: '+active.textContent : '';
    for (const kind of ['answer', 'recommendation']) {
      const list = board.querySelector('[data-card-list="'+kind+'"]');
      let empty = list.querySelector('[data-no-matches]');
      if (!empty) {empty = document.createElement('p'); empty.dataset.noMatches = ''; empty.className = 'ilr-empty'; list.append(empty);}
      const filtered = !!selectedTheme || (kind === 'answer' && !!selectedQuestion);
      empty.textContent = kind === 'answer' && selectedQuestion
        ? (selectedTheme ? 'No answers to this question are assigned to the selected theme.' : 'No submitted answers to this question yet.')
        : 'Nothing assigned to this theme yet.';
      empty.hidden = !filtered || !![...list.querySelectorAll('[data-card]')].find(card => !card.hidden);
      const initialEmpty = list.querySelector('[data-empty]');
      if (initialEmpty) initialEmpty.hidden = filtered;
    }
  }
  questionFilter.addEventListener('change', () => {
    filter(); board.querySelector('[data-card-list="answer"]').scrollTop = 0;
  });
  responseFilter.addEventListener('submit', event => {event.preventDefault(); filter();});
  filter();
  document.addEventListener('click', event => {
    const button = event.target.closest('[data-theme-filter]');
    if (button) {selectedTheme = button.dataset.themeFilter; filter();}
  });
  function updateThemes(themes) {
    const ids = new Set(themes.map(t => t.id));
    if (selectedTheme && !ids.has(selectedTheme)) selectedTheme = '';
    document.querySelectorAll('[data-ilr-themes]').forEach(choices => {
      const selected = new Set([...choices.querySelectorAll('input:checked')].map(input => input.value));
      choices.replaceChildren(...themes.map(t => {
        const label = document.createElement('label'); label.className = 'check';
        const input = document.createElement('input'); input.type = 'checkbox'; input.name = 'theme_ids';
        input.value = t.id; input.checked = selected.has(t.id);
        label.append(input, document.createTextNode(t.title)); return label;
      }));
      if (!themes.length) {const empty = document.createElement('small');empty.textContent = 'Add a theme first.';choices.append(empty);}
    });
    board.querySelectorAll('[data-themes]').forEach(card => {
      const assigned = card.dataset.themes.split(' ');
      const tags = card.querySelector('[data-theme-tags]');
      if (!tags) return;
      tags.replaceChildren(...themes.filter(t => assigned.includes(t.id)).map(t => {const tag = document.createElement('span');tag.textContent = t.title;return tag;}));
    });
    document.querySelector('[data-theme-count]').textContent = themes.length;
    document.querySelector('[data-rec-count]').textContent = board.querySelectorAll('.ilr-recommendation').length;
    filter();
  }
  document.addEventListener('submit', async event => {
    const form = event.target.closest('[data-ilr-save], [data-ilr-create-action]');
    if (!form) return;
    event.preventDefault();
    const status = form.querySelector('[data-save-status]');
    if (busy) {status.textContent = 'Another save is finishing. Please try again in a moment.'; return;}
    busy = true; status.textContent = 'Saving…';
    const button = event.submitter;
    if (button) button.disabled = true;
    try {
      const response = await fetch(form.getAttribute('action'), {method:'POST', body:new FormData(form), credentials:'same-origin', headers:{Accept:'application/json'}});
      if (!response.headers.get('content-type')?.includes('application/json')) throw Error('Could not save. Check your connection or sign-in, then try again. Your text is still here.');
      const data = await response.json();
      if (!response.ok) throw Error(data.error || 'Could not save. Your text is still here.');
      dirty.delete(form);
      if (data.actions_html !== undefined) {
        const recommendation = form.closest('.ilr-recommendation');
        recommendation.querySelector('[data-recommendation-actions]').innerHTML = data.actions_html;
        form.reset();
        const token = form.elements.ilr_creation_token;
        token.value = data.creation_token; token.defaultValue = data.creation_token;
        status.textContent = 'Action created and linked.';
        form.closest('details').open = false;
        recommendation.querySelector('[data-recommendation-actions] a:last-child')?.focus();
      } else if (data.kind) {
        const key = data.kind+'-'+data.id, old = [...board.querySelectorAll('[data-card]')].find(card => card.dataset.card === key);
        if (data.remove) old?.remove();
        else {
          const template = document.createElement('template'); template.innerHTML = data.html.trim();
          const card = template.content.firstElementChild;
          if (old) {
            // Editing a recommendation must not discard an action being drafted inside it.
            const actionDraft = old.querySelector('[data-ilr-create-action]');
            if (actionDraft && dirty.has(actionDraft)) {
              card.querySelector('.ilr-add-action')?.replaceWith(actionDraft.closest('.ilr-add-action'));
            }
            old.replaceWith(card);
          }
          else {
            const list = board.querySelector('[data-card-list="'+data.kind+'"]');
            list.querySelector('[data-empty]')?.remove(); list.append(card);
            form.reset(); form.closest('details').open = false;
          }
        }
      } else status.textContent = 'Saved';
      document.querySelectorAll('input[name=revision]').forEach(input => {input.value = data.revision;input.defaultValue = data.revision;});
      window.initialiseActionPeople?.(board);
      if (data.themes) updateThemes(data.themes);
      document.querySelector('[data-board-status]').textContent = data.actions_html !== undefined ? 'Action created and linked.' : 'Saved';
    } catch (error) {status.textContent = error.message;status.setAttribute('role','alert');}
    finally {busy = false;if (button) button.disabled = false;}
  });
})();
