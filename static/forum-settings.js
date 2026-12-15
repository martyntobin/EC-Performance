document.querySelectorAll('[data-forum-managers]').forEach(picker => {
  picker.querySelector('[data-manager-search]').addEventListener('input', event => {
    const term = event.target.value.trim().toLocaleLowerCase('en-GB');
    picker.querySelectorAll('[data-manager-person]').forEach(row => {
      row.hidden = !row.dataset.managerName.includes(term);
    });
  });
});
