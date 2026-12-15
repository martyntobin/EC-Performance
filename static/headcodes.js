function initialiseHeadcodes(root = document) {
/* Native selects retain full operator names for keyboard and mobile pickers. */
root.querySelectorAll('[data-headcode-editor]').forEach(editor => {
  if (editor.dataset.headcodesBound) return;
  editor.dataset.headcodesBound = 'true';
  const rows = editor.querySelector('[data-service-rows]');
  const add = editor.querySelector('[data-add-service]');
  const announce = editor.querySelector('[data-service-announcement]');
  function refresh() {
    const entries = [...rows.querySelectorAll('[data-service-row]')];
    entries.forEach((row, index) => {
      const input = row.querySelector('[data-headcode-input]');
      const select = row.querySelector('[data-service-operator]');
      const option = select.selectedOptions[0];
      const label = row.querySelector('[data-operator-code]');
      label.textContent = option?.dataset.tocCode || option?.textContent.trim() || 'Select operator';
      select.title = option?.textContent.trim() || 'Select operator';
      input.setAttribute('aria-label', `Headcode ${index + 1}`);
      select.setAttribute('aria-label', `Operator for headcode ${input.value.trim().toUpperCase() || index + 1}`);
      row.querySelector('[data-remove-service]').setAttribute('aria-label', `Remove headcode ${input.value.trim().toUpperCase() || index + 1}`);
      row.querySelector('[data-remove-service]').hidden = false;
      input.required = Boolean(select.value);
      row.classList.add('headcode-enhanced');
    });
    add.disabled = entries.length >= 30;
    add.hidden = false;
  }
  editor.addEventListener('input', refresh);
  editor.addEventListener('change', refresh);
  editor.addEventListener('click', event => {
    const remove = event.target.closest('[data-remove-service]');
    if (!remove) return;
    const row = remove.closest('[data-service-row]');
    const index = [...rows.children].indexOf(row);
    if (rows.children.length === 1) {
      row.querySelector('input').value = '';
      row.querySelector('select').value = '';
    } else row.remove();
    refresh();
    rows.children[Math.min(index, rows.children.length - 1)].querySelector('input').focus();
    announce.textContent = 'Headcode removed.';
  });
  add.addEventListener('click', () => {
    if (rows.children.length >= 30) return;
    rows.append(editor.querySelector('[data-service-template]').content.cloneNode(true));
    refresh();
    rows.lastElementChild.querySelector('input').focus();
    announce.textContent = `Headcode row ${rows.children.length} added.`;
  });
  refresh();
});
}
initialiseHeadcodes();
