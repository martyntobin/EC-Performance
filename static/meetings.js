document.querySelectorAll('[data-meeting-print]').forEach(button => button.addEventListener('click', () => window.print()));
document.querySelectorAll('[data-meeting-schedule]').forEach(form => {
  const forum = form.querySelector('[data-meeting-forum]');
  forum?.addEventListener('change', () => {
    const selected = forum.selectedOptions[0];
    for (const role of ['chair', 'deputy']) form.elements[role + '_contact'].value = selected?.dataset[role] || '';
  });
});
