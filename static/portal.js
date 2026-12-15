document.documentElement.classList.add('portal-js');
const planningMenu = document.querySelector('.planning-menu-toggle');
const planningNav = document.getElementById('planning-navigation');
if (planningMenu && planningNav) {
  planningMenu.addEventListener('click', () => {
    const open=planningMenu.getAttribute('aria-expanded')!=='true';
    planningMenu.setAttribute('aria-expanded',String(open));
    planningNav.classList.toggle('is-open',open);
  });
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape' && planningNav.classList.contains('is-open')){
      planningNav.classList.remove('is-open');
      planningMenu.setAttribute('aria-expanded','false');
      planningMenu.focus();
    }
  });
}
function initialiseResponsiveTables(root) {
  root.querySelectorAll('table.records-table').forEach(table=>{
    const headers=[...table.querySelectorAll('thead th')].map(th=>th.textContent.trim());
    table.querySelectorAll('tbody tr').forEach(row=>{
      [...row.children].forEach((cell,index)=>{
        if(cell.colSpan===1)cell.dataset.label=headers[index] || '';
      });
    });
    table.classList.add('mobile-card-table');
    table.closest('.table-wrap')?.classList.add('has-mobile-cards');
  });
  root.querySelectorAll('.table-wrap:not(.has-mobile-cards)').forEach(wrap=>{
    wrap.tabIndex=0;wrap.setAttribute('role','region');
    if(!wrap.hasAttribute('aria-label'))wrap.setAttribute('aria-label','Data table; scroll horizontally for more columns');
  });
}
initialiseResponsiveTables(document);
function initialiseMilestoneNotes(root) {
  root.querySelectorAll('[data-original-status]').forEach(select => {
    const note = select.form.querySelector('[data-status-note]');
    if (!note) return;
    const input = note.querySelector('textarea');
    function refresh() {
      const period = select.form.querySelector('[data-original-period]');
      const changed = select.value !== select.dataset.originalStatus || (period && period.value !== period.dataset.originalPeriod);
      note.hidden = !changed && !input.value;
      input.required = changed;
    }
    select.addEventListener('change', refresh);
    const period = select.form.querySelector('[data-original-period]');
    if (period) period.addEventListener('change', refresh);
    refresh();
  });
}
initialiseMilestoneNotes(document);
"use strict";
document.querySelectorAll("[data-peek]").forEach(button => button.addEventListener("click", () => {
  const field = document.getElementById("f-" + button.dataset.peek);
  const show = field.type === "password";
  field.type = show ? "text" : "password";
  button.setAttribute("aria-label", (show ? "Hide" : "Show") + " password");
  button.setAttribute("aria-pressed", String(show));
}));
document.querySelectorAll("[data-confirm]").forEach(button => button.addEventListener("click", event => {
  if (!window.confirm(button.dataset.confirm)) event.preventDefault();
}));
const activation = document.querySelector('input[name="token"]');
if (activation && location.hash) {
  activation.value = location.hash.slice(1);
  history.replaceState(null, "", location.pathname);
}
const setupKey = document.querySelector('[data-setup-key] input[name="key"]');
if (setupKey) {
  if (location.hash) {
    setupKey.value = location.hash.slice(1);
    history.replaceState(null, "", location.pathname);
  }
  if (setupKey.value) setupKey.closest('[data-setup-key]').hidden = true;
}
const copy = document.getElementById("copy");
copy?.addEventListener("click", async () => {
  const input = document.getElementById("issued-link");
  try {
    await navigator.clipboard.writeText(input.value);
    document.getElementById("copy-status").textContent = "Link copied.";
  } catch {
    input.select();
    document.getElementById("copy-status").textContent = "Copy the selected link.";
  }
});

function initialiseHierarchy(root = document) {
root.querySelectorAll('[data-hierarchy]').forEach(group => {
  if (group.dataset.hierarchyBound) return;
  group.dataset.hierarchyBound = 'true';
  const org = group.querySelector('[data-level="organisation"]');
  const fn = group.querySelector('[data-level="function"]');
  const sub = group.querySelector('[data-level="subfunction"]');
  function filter(select, parent) {
    if (!select || !parent) return;
    Array.from(select.options).forEach(option => {
      if (!option.value) return;
      option.disabled = option.dataset.parent !== parent.value;
      option.hidden = option.disabled;
    });
    if (select.selectedOptions[0]?.disabled) select.value = '';
    select.disabled = !parent.value;
  }
  function refresh() { filter(fn, org); filter(sub, fn); }
  org.addEventListener('change', () => { if (fn) fn.value = ''; if (sub) sub.value = ''; refresh(); });
  fn?.addEventListener('change', () => { if (sub) sub.value = ''; refresh(); });
  refresh();
});
}
initialiseHierarchy();
document.querySelectorAll('[data-print]').forEach(button => button.addEventListener('click', () => window.print()));
document.querySelectorAll('.app-nav a').forEach(link => { if (link.pathname === location.pathname || (link.pathname === '/workspace' && location.pathname === '/planning')) link.setAttribute('aria-current', 'page'); });

// Native dialog keeps keyboard focus inside the quick view and Escape closes it.
const quickDialog = document.getElementById('quick-view-dialog');
if (quickDialog && typeof quickDialog.showModal === 'function') {
  const quickBody = document.getElementById('quick-view-content');
  const quickHeading = document.getElementById('quick-view-heading');
  let quickRequest;
  let quickOpener;
  let quickSaving = false;
  let quickChanged = false;
  let quickListScroll = 0;
  async function openQuickView(href, opener, restoreScroll = false) {
    const url = new URL(href, location.href);
    if (url.origin !== location.origin) return;
    if (!quickDialog.open) {
      quickOpener = opener;
      quickDialog.showModal();
    }
    quickRequest?.abort();
    const controller = new AbortController();
    quickRequest = controller;
    quickHeading.textContent = 'Loading quick view…';
    quickBody.textContent = 'Loading…';
    quickBody.setAttribute('aria-busy', 'true');
    url.searchParams.set('fragment', '1');
    try {
      const response = await fetch(url, {signal: controller.signal, credentials: 'same-origin'});
      if (!response.ok || response.redirected) throw new Error('Unavailable');
      const documentFragment = new DOMParser().parseFromString(await response.text(), 'text/html');
      const content = documentFragment.querySelector('.quick-view');
      if (!content) throw new Error('Unavailable');
      if (controller.signal.aborted) return;
      quickHeading.textContent = content.dataset.quickTitle;
      quickBody.replaceChildren(content);
      initialiseMilestoneNotes(quickBody);
      initialiseResponsiveTables(quickBody);
      quickBody.scrollTop = restoreScroll ? quickListScroll : 0;
    } catch (error) {
      if (error.name === 'AbortError') return;
      quickHeading.textContent = 'Quick view unavailable';
      const message = document.createElement('p');
      message.textContent = 'The record could not be loaded. Your session may have expired.';
      const link = document.createElement('a');
      url.searchParams.delete('fragment');
      link.href = url.href;
      link.textContent = 'Open this view in a full page';
      quickBody.replaceChildren(message, link);
    } finally {
      if (quickRequest === controller) quickBody.removeAttribute('aria-busy');
    }
  }
  document.addEventListener('click', event => {
    const link = event.target.closest('a[data-quick-view]');
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    if (quickSaving) return;
    if (link.hasAttribute('data-quick-create')) quickListScroll = quickBody.scrollTop;
    openQuickView(link.getAttribute('href'), link, link.hasAttribute('data-quick-cancel'));
  });
  quickDialog.addEventListener('submit', async event => {
    const saveForm = event.target.closest('[data-quick-save]');
    if (saveForm) {
      event.preventDefault();
      if (quickSaving) return;
      quickSaving = true;
      const submit = saveForm.querySelector('button[type="submit"]');
      const close = quickDialog.querySelector('[data-quick-close]');
      submit.disabled = true;
      close.disabled = true;
      const submitLabel = submit.textContent;
      submit.textContent = 'Saving…';
      const error = saveForm.querySelector('[data-save-error]');
      error.hidden = true;
      try {
        const url = new URL(saveForm.action);
        url.searchParams.set('fragment', '1');
        const response = await fetch(url, {method: 'POST', body: new FormData(saveForm), credentials: 'same-origin'});
        if (response.redirected) throw new Error('Your session may have expired. Your entries are still shown; open the system in another tab to sign in before retrying.');
        if (response.ok && response.headers.get('content-type')?.includes('application/json')) {
          const result = await response.json();
          quickChanged = true;
          await openQuickView(result.return_url, undefined, true);
          const notice = document.createElement('p');
          notice.className = 'notice';
          notice.setAttribute('role', 'status');
          notice.textContent = result.message || 'Milestone saved. Existing period and year filters still apply.';
          quickBody.prepend(notice);
        } else if (response.status === 400) {
          const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
          const content = doc.querySelector('.quick-view');
          if (!content) throw new Error('The form has expired. Your entries are still shown; cancel and reopen the form to refresh it.');
          quickBody.replaceChildren(content);
      initialiseMilestoneNotes(quickBody);
      initialiseResponsiveTables(quickBody);
          quickBody.scrollTop = 0;
        } else if (response.status === 409) throw new Error('This record has changed. Copy your comment, close and reopen this view, then try again.');
        else throw new Error('Saving could not be confirmed. Your entries are still shown. Check the record before retrying to avoid a duplicate.');
      } catch (failure) {
        error.textContent = failure.message || 'Saving could not be confirmed. Check the milestone list before retrying.';
        error.hidden = false;
      } finally {
        quickSaving = false;
        submit.disabled = false;
        close.disabled = false;
        submit.textContent = submitLabel;
      }
      return;
    }
    const form = event.target.closest('[data-quick-filter]');
    if (!form) return;
    event.preventDefault();
    const url = new URL(form.action);
    new FormData(form).forEach((value, key) => { if (value) url.searchParams.set(key, value); });
    openQuickView(url.href);
  });
  quickDialog.querySelector('[data-quick-close]').addEventListener('click', () => { if (!quickSaving) quickDialog.close(); });
  quickDialog.addEventListener('cancel', event => { if (quickSaving) event.preventDefault(); });
  quickDialog.addEventListener('click', event => {
    if (event.target === quickDialog && !quickSaving) {
      const rect = quickDialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) quickDialog.close();
    }
  });
  quickDialog.addEventListener('close', async () => {
    quickRequest?.abort();
    quickOpener?.focus({preventScroll: true});
    if (!quickChanged) return;
    quickChanged = false;
    const chart = document.querySelector('.plan-timeline');
    if (!chart) return;
    const openerHref = quickOpener?.getAttribute('href');
    const restoreFocus = chart.contains(document.activeElement);
    try {
      const response = await fetch(location.href, {credentials: 'same-origin'});
      if (!response.ok || response.redirected) throw new Error('Unavailable');
      const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
      const updated = doc.querySelector('.plan-timeline');
      if (!updated) throw new Error('Unavailable');
      chart.replaceWith(updated);
      if (restoreFocus && !quickDialog.open) {
        [...updated.querySelectorAll('a')].find(a => a.getAttribute('href') === openerHref)?.focus({preventScroll: true});
      }
    } catch {
      const notice = document.createElement('p');
      notice.className = 'notice';
      notice.setAttribute('role', 'status');
      notice.textContent = 'Your change was saved. Refresh this page to update the timeline.';
      chart.prepend(notice);
    }
  });
}

document.querySelectorAll('[data-initial-milestones]').forEach(section => {
  const rows = section.querySelector('[data-initial-rows]');
  const add = section.querySelector('[data-add-initial]');
  const refresh = () => { add.disabled = rows.children.length >= 20; };
  add.addEventListener('click', () => {
    if (rows.children.length >= 20) return;
    rows.append(section.querySelector('template').content.cloneNode(true));
    rows.lastElementChild.querySelector('textarea').focus();
    refresh();
  });
  rows.addEventListener('click', event => {
    if (!event.target.closest('[data-remove-initial]')) return;
    event.target.closest('[data-initial-milestone]').remove();
    refresh();
  });
  refresh();
});

const reviewForms = [...document.querySelectorAll('[data-plan-review]')];
async function savePlanReview(form) {
  if (form.dataset.saving === '1') return false;
  if (!form.reportValidity()) return false;
  const result = form.querySelector('[data-review-result]');
  form.dataset.saving = '1';
  form.querySelector('button[type="submit"], button:not([type])').disabled = true;
  result.textContent = 'Saving…';
  try {
    const response = await fetch(form.action, {method:'POST', body:new FormData(form),
      headers:{'X-Requested-With':'XMLHttpRequest'}, credentials:'same-origin'});
    if (!(response.headers.get('Content-Type') || '').includes('application/json')) throw new Error('Save could not be confirmed. Check your sign-in and connection; your entries are retained.');
    const data = await response.json();
    if (!response.ok || !data.saved) throw new Error(data.error || 'Save could not be confirmed. Your entries are retained.');
    form.querySelector('[name="revision"]').value = data.revision;
    form.querySelector('[data-select-review]').checked = false;
    result.textContent = 'Saved · ' + data.reviewed + ' · Delivery RAG: ' + data.rag;
    const card=form.closest('.review-card');
    card.querySelector('[data-review-freshness]').textContent=data.review_state+' · Last reviewed '+data.last_reviewed_date;
    const badge=document.createElement('button');badge.type='button';badge.className='rag explanation-trigger rag-'+(data.rag==='Not scored'?'unscored':data.rag.toLowerCase());badge.textContent=data.rag+' ⓘ';badge.dataset.explanation=data.rag_explanation;badge.setAttribute('aria-label',data.rag+' RAG: show explanation');
    card.querySelector('[data-review-rag]').replaceChildren(badge);
    const attention=card.querySelector('[data-review-attention]');
    attention.hidden=data.attention.length===0;
    attention.querySelector('summary').textContent=data.attention.length+' attention flags';
    attention.querySelector('ul').replaceChildren(...data.attention.map(text=>{const li=document.createElement('li');li.textContent=text;return li;}));

    return true;
  } catch (error) {
    result.textContent = error.message || 'Save failed; your entries are retained. Retry when the connection returns.';
    return false;
  } finally {
    form.dataset.saving = '';
    form.querySelector('button[type="submit"], button:not([type])').disabled = false;
  }
}
reviewForms.forEach(form => {
  const mode=form.querySelector('[name="review_mode"]');
  const refresh=()=>form.querySelectorAll('[data-review-fields] input,[data-review-fields] textarea,[data-review-fields] select').forEach(el=>{el.disabled=mode.value==='no_change';});
  mode.addEventListener('change',refresh); refresh();
  form.addEventListener('submit',event=>{event.preventDefault();savePlanReview(form);});
});
document.querySelector('[data-save-reviews]')?.addEventListener('click',async event=>{
  const button=event.currentTarget;
  const status=document.querySelector('[data-review-batch-status]');
  const selected=reviewForms.filter(form=>form.querySelector('[data-select-review]').checked);
  if(!selected.length){status.textContent='Select at least one plan review.';return;}
  button.disabled=true;let saved=0,processed=0;
  for(const form of selected){status.textContent='Saving '+(++processed)+' of '+selected.length+'…';if(await savePlanReview(form))saved++;}
  status.textContent=saved+' saved; '+(selected.length-saved)+' need attention. Check the message beside each review.';
  button.disabled=false;
});

// One explanation surface for mouse hover, keyboard focus and touch activation.
(() => {
  const tip=document.createElement('div');
  tip.id='record-explanation-tooltip';tip.className='record-explanation-tooltip';
  tip.setAttribute('role','tooltip');tip.hidden=true;
  let active=null,pinned=false,hideTimer;
  const hide=()=>{
    clearTimeout(hideTimer);
    active?.removeAttribute('aria-describedby');
    tip.hidden=true;active=null;pinned=false;
  };
  const show=trigger=>{
    clearTimeout(hideTimer);
    if(active!==trigger){hide();active=trigger;}
    trigger.removeAttribute('title');
    (trigger.closest('dialog[open]') || document.body).append(tip);
    tip.textContent=trigger.dataset.explanation;
    tip.hidden=false;trigger.setAttribute('aria-describedby',tip.id);
    place(trigger);
  };
  const place=trigger=>{
    const rect=trigger.getBoundingClientRect();
    if(rect.bottom<0 || rect.top>innerHeight){hide();return;}
    tip.style.maxHeight=Math.max(100,Math.max(innerHeight-rect.bottom,rect.top)-24)+'px';
    const box=tip.getBoundingClientRect();
    tip.style.left=Math.max(12,Math.min(rect.left,innerWidth-box.width-12))+'px';
    tip.style.top=Math.max(12,Math.min(innerHeight-box.height-12,
      rect.bottom+box.height+12<=innerHeight ? rect.bottom+8 : rect.top-box.height-8))+'px';
  };
  const leave=()=>{
    if(!pinned && document.activeElement!==active) hideTimer=setTimeout(hide,180);
  };
  document.addEventListener('pointerover',event=>{
    const trigger=event.target.closest('[data-explanation]');
    if(trigger)show(trigger);
  });
  document.addEventListener('pointerout',event=>{
    if(event.target.closest('[data-explanation]') && !event.target.closest('[data-explanation]').contains(event.relatedTarget))leave();
  });
  document.addEventListener('focusin',event=>{
    const trigger=event.target.closest('[data-explanation]');if(trigger)show(trigger);
  });
  document.addEventListener('focusout',event=>{if(active?.contains(event.target))hide();});
  document.addEventListener('click',event=>{
    const trigger=event.target.closest('[data-explanation]');
    if(trigger){event.preventDefault();if(active===trigger && pinned)hide();else{show(trigger);pinned=true;}}
    else if(!tip.contains(event.target))hide();
  });
  document.addEventListener('keydown',event=>{
    if(event.key==='Escape' && active){hide();event.preventDefault();event.stopPropagation();}
  },true);
  tip.addEventListener('pointerenter',()=>clearTimeout(hideTimer));
  tip.addEventListener('pointerleave',leave);
  window.addEventListener('resize',hide);
  window.addEventListener('scroll',event=>{if(active && !tip.contains(event.target))place(active);},true);
  document.addEventListener('close',hide,true);
})();

// Print the meeting report using the browser's accessible print/PDF dialog.
document.querySelector('[data-print-report]')?.addEventListener('click', () => window.print());
// Reinforce server-side status-change validation in the edit/create form.
document.querySelectorAll('.planning-form').forEach(form => {
  const status = form.querySelector('select[name="status"]');
  const note = form.querySelector('textarea[name="comment"]');
  if (!status || !note) return;
  const original = status.value;
  const existing = !!form.querySelector('input[name="revision"]');
  const sync = () => { note.required = existing ? status.value !== original : ['Closed','Complete','Completed'].includes(status.value); };
  status.addEventListener('change', sync); sync();
});
