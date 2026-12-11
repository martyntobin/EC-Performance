(() => {
  const form = document.querySelector('[data-pbr-form]');
  if (!form) return;
  const activities = [...form.querySelectorAll('[data-pbr-achievement]')];
  const add = form.querySelector('[data-add-achievement]');
  const activityCount = form.querySelector('[data-achievement-count]');
  const lastFilled = activities.reduce((last, row, i) => row.querySelector('textarea').value.trim() ? i : last, 0);
  activities.forEach((row, i) => {
    row.hidden = i > lastFilled;
    const remove = row.querySelector('[data-remove-achievement]');
    if (remove) {
      remove.hidden = false;
      remove.addEventListener('click', () => {
        if (row.querySelector('textarea').value.trim() && !window.confirm('Remove this achieved activity and its text?')) return;
        row.querySelector('textarea').value = '';
        row.hidden = true;
        countActivities();
        add.focus();
      });
    }
  });
  function countActivities() {
    const count = activities.filter(row => !row.hidden).length;
    add.disabled = count >= 4;
    activityCount.textContent = `${count} of 4 entries`;
  }
  add.hidden = false;
  add.addEventListener('click', () => {
    const next = activities.find(row => row.hidden);
    if (!next) return;
    next.hidden = false;
    next.querySelector('textarea').focus();
    countActivities();
  });
  countActivities();

  const picker = form.querySelector('[data-pbr-risk-picker]');
  const selectedBox = picker.querySelector('[data-selected-risks]');
  const resultBox = picker.querySelector('[data-risk-results]');
  const search = picker.querySelector('[data-risk-search]');
  const more = picker.querySelector('[data-more-risks]');
  const status = picker.querySelector('[data-risk-status]');
  const scope = picker.querySelector('[data-risk-scope]');
  const count = picker.querySelector('[data-risk-count]');
  const selected = new Map();
  let results = [], message = status.textContent, wider = false, controller, timer;
  picker.querySelectorAll('[data-pbr-risk]').forEach(input => {
    const record = JSON.parse(input.dataset.pbrRisk);
    if (input.checked) selected.set(record._id, record);
    else results.push(record);
  });
  function option(record, checked) {
    const label = document.createElement('label'); label.className = 'pbr-risk-option';
    const input = document.createElement('input'); input.type = 'checkbox'; input.name = 'risks'; input.value = record._id;
    input.checked = checked; input.disabled = !checked && selected.size >= 4;
    const detail = document.createElement('span'), title = document.createElement('strong'), meta = document.createElement('small');
    title.textContent = [record.reference, record.title].filter(Boolean).join(' · ');
    meta.textContent = [record.org, record.function, record.status].filter(Boolean).join(' / ');
    detail.append(title, meta); label.append(input, detail);
    input.addEventListener('change', () => {
      if (input.checked && selected.size < 4) selected.set(record._id, record);
      else selected.delete(record._id);
      draw();
      const same = [...picker.querySelectorAll('input[name=risks]')].find(el => el.value === record._id);
      (same || search).focus();
    });
    return label;
  }
  function draw() {
    selectedBox.replaceChildren(...[...selected.values()].map(r => option(r, true)));
    resultBox.replaceChildren(...results.filter(r => !selected.has(r._id)).map(r => option(r, false)));
    count.textContent = `${selected.size} of 4 risks selected`;
    status.textContent = selected.size >= 4 ? 'Four risks selected. Remove a selection to choose another.' : message;
  }
  async function load() {
    clearTimeout(timer);
    controller?.abort(); controller = new AbortController();
    const active = controller;
    const url = new URL(picker.dataset.searchUrl, location.origin);
    url.searchParams.set('org_id', form.elements.org_id.value);
    url.searchParams.set('function_id', form.elements.function_id.value);
    url.searchParams.set('q', search.value);
    if (wider) url.searchParams.set('more', '1');
    status.textContent = 'Searching risks…';
    try {
      const response = await fetch(url, {credentials:'same-origin', signal:active.signal});
      if (!response.ok || response.redirected) throw Error();
      const data = await response.json();
      if (active !== controller) return;
      results = data.risks; message = data.message; draw();
    } catch (error) {
      if (error.name === 'AbortError' || active !== controller) return;
      results = []; message = 'Could not load risks. Your selections are kept; try searching again.'; draw();
    }
  }
  search.addEventListener('input', () => { clearTimeout(timer); controller?.abort(); timer = setTimeout(load, 250); });
  search.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); load(); } });
  more.addEventListener('click', () => {
    wider = !wider;
    more.setAttribute('aria-pressed', String(wider));
    more.textContent = wider ? 'Back to business area' : 'Show more';
    scope.textContent = wider ? 'Search across all business areas. Existing selections are kept.' : 'Risks in the selected business and business area.';
    load(); search.focus();
  });
  form.elements.org_id.addEventListener('change', load);
  form.elements.function_id.addEventListener('change', load);
  picker.querySelector('[data-risk-controls]').hidden = false;
  draw();
})();
