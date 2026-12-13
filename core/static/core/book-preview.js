(() => {
  const dialog = document.getElementById('bookPreview');
  const body = document.getElementById('bookPreviewBody');
  const labels = document.getElementById('interactionLabels')?.dataset;
  const toast = document.getElementById('actionToast');
  if (!dialog || !body || !labels || !window.fetch) return;
  let opener, request, previewHistory = false, closing = false, toastTimer, cycle = 0;
  const motion = window.FolioMotion;
  const pendingSaves = new Set();
  const savedStates = new Map();
  const removedRows = new Map();
  const canPreview = typeof dialog.showModal === 'function';

  function announce(message) {
    clearTimeout(toastTimer);
    (dialog.open ? dialog : document.body).append(toast);
    toast.textContent = message;
    toast.hidden = false;
    motion?.toast(toast);
    toastTimer = setTimeout(() => { toast.hidden = true; }, 7000);
  }
  function element(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function internalURL(value) {
    try { const url = new URL(value, location.href); return url.origin === location.origin ? url : null; } catch (_) { return null; }
  }
  async function finishClose() {
    const version = ++cycle;
    request?.abort();
    request = null;
    if (dialog.open) await motion?.dialogOut(dialog);
    if (version !== cycle) return;
    if (dialog.open) dialog.close();
    document.body.append(toast);
    document.documentElement.classList.remove('preview-open');
    closing = false;
    const returnFocus = opener?.isConnected ? opener : (document.querySelector('.library-nav [aria-current]') || document.getElementById('searchInput') || document.getElementById('content'));
    returnFocus?.focus({preventScroll: true});
  }
  function close() {
    if (closing) return;
    if (previewHistory) { closing = true; history.back(); }
    else finishClose();
  }
  function loading() {
    body.replaceChildren(element('p', labels.loading, 'preview-loading'));
    body.setAttribute('aria-busy', 'true');
  }
  async function open(url, trigger, focus = '', push = true) {
    const destination = internalURL(url);
    if (!destination || !canPreview) return;
    document.dispatchEvent(new CustomEvent('folio:preview-opening'));
    destination.searchParams.delete('preview');
    ++cycle;
    closing = false;
    request?.abort();
    const controller = new AbortController();
    request = controller;
    if (trigger && !dialog.contains(trigger)) opener = trigger;
    const cover = motion?.coverFrom(trigger);
    if (!dialog.open) { dialog.showModal(); motion?.dialogIn(dialog); }
    document.documentElement.classList.add('preview-open');
    if (push && !previewHistory) {
      history.pushState({...history.state, folioPreview: {url: destination.href, focus}}, '', location.href);
      previewHistory = true;
    } else if (push && previewHistory) {
      history.replaceState({...history.state, folioPreview: {url: destination.href, focus}}, '', location.href);
    }
    loading();
    const endpoint = new URL(destination);
    endpoint.searchParams.set('preview', '1');
    const timeout = setTimeout(() => controller.abort('timeout'), 18000);
    try {
      const response = await fetch(endpoint, {signal: controller.signal, headers: {'Accept': 'text/html'}});
      if (!response.ok) throw new Error('Preview unavailable');
      const html = await response.text();
      if (controller !== request || !dialog.open) return;
      body.innerHTML = html;
      for (const [action, saved] of savedStates) updateSaved(action, saved, false);
      for (const action of pendingSaves) setSavePending(action, true);
      body.removeAttribute('aria-busy');
      const target = focus === 'reservation' ? body.querySelector('.reserve-confirm, .reservation-panel .btn') : body.querySelector('.preview-title');
      target?.focus({preventScroll: true});
      dialog.scrollTop = 0;
      motion?.enter(body.querySelector('.preview-book'), {distance: 8, duration: 260});
      motion?.coverToPreview(cover, dialog);
    } catch (error) {
      if (controller !== request || !dialog.open) return;
      if (error.name === 'AbortError' && controller.signal.reason !== 'timeout') return;
      const box = element('div', '', 'preview-failure');
      box.append(element('h2', labels.error));
      const retry = element('button', labels.retry, 'btn btn-dark');
      retry.type = 'button';
      retry.addEventListener('click', () => open(destination, opener, focus, false));
      const full = element('a', labels.open, 'btn btn-line');
      full.href = destination.href;
      const actions = element('div', '', 'actions');
      actions.append(retry, full);
      box.append(actions);
      body.replaceChildren(box);
      body.removeAttribute('aria-busy');
      motion?.enter(box, {distance: 8});
      retry.focus();
    } finally { clearTimeout(timeout); }
  }

  document.addEventListener('click', event => {
    const link = event.target.closest('a[data-book-preview]');
    if (!link || !canPreview || event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
    open(link.dataset.previewUrl || link.href, link, link.dataset.previewFocus || '');
  });
  document.addEventListener('folio:open-preview', event => {
    const {url, trigger, focus} = event.detail || {};
    if (!internalURL(url)) return;
    if (canPreview) open(url, trigger, focus || '');
    else location.assign(url);
  });
  dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
  dialog.addEventListener('click', event => {
    if (event.target.closest('[data-close-preview]')) close();
    else if (event.target === dialog) {
      const bounds = dialog.getBoundingClientRect();
      if (event.clientX < bounds.left || event.clientX > bounds.right || event.clientY < bounds.top || event.clientY > bounds.bottom) close();
    }
  });
  window.addEventListener('popstate', event => {
    closing = false;
    if (event.state?.folioPreview) {
      event.folioPreviewHandled = true;
      previewHistory = true;
      open(event.state.folioPreview.url, null, event.state.folioPreview.focus, false);
    } else if (previewHistory || dialog.open) {
      event.folioPreviewHandled = true;
      previewHistory = false;
      finishClose();
    }
  });
  window.addEventListener('pagehide', () => request?.abort());
  if (history.state?.folioPreview) {
    previewHistory = true;
    opener = document.getElementById('searchInput');
    open(history.state.folioPreview.url, null, history.state.folioPreview.focus, false);
  }

  function formError(form, message, errors = {}, loginURL = '') {
    for (const old of form.querySelectorAll('[data-async-error]')) old.remove();
    const alert = element('div', message || labels.error, 'error-msg');
    alert.setAttribute('role', 'alert');
    alert.tabIndex = -1;
    alert.dataset.asyncError = 'true';
    const details = [];
    for (const [name, messages] of Object.entries(errors)) {
      const field = form.elements.namedItem(name);
      if (field?.setAttribute) field.setAttribute('aria-invalid', 'true');
      const text = Array.isArray(messages) ? messages.map(item => typeof item === 'object' ? item.message || '' : String(item)).join(' ') : String(messages);
      if (text) details.push(text);
    }
    if (details.length) alert.append(element('p', details.join(' ')));
    if (loginURL && internalURL(loginURL)) {
      const login = element('a', labels.loginLabel, 'btn btn-line btn-sm');
      login.href = loginURL;
      alert.append(login);
    }
    form.prepend(alert);
    for (const disclosure of form.querySelectorAll('details')) disclosure.open = true;
    alert.focus({preventScroll: true});
    alert.scrollIntoView({block: 'nearest', behavior: motion?.reduced ? 'instant' : 'smooth'});
  }
  function saveForms(action) {
    return Array.from(document.querySelectorAll('form[data-async-action="save"]')).filter(form => internalURL(form.getAttribute('action') || location.href)?.href === action);
  }
  function setSavePending(action, pending) {
    for (const form of saveForms(action)) {
      const button = form.querySelector('button[name="state"], button[name="action"]');
      if (!button) continue;
      if (pending) {
        if (!('saveWasDisabled' in button.dataset)) button.dataset.saveWasDisabled = String(button.disabled);
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
      } else if ('saveWasDisabled' in button.dataset) {
        button.disabled = button.dataset.saveWasDisabled === 'true';
        button.removeAttribute('aria-busy');
        delete button.dataset.saveWasDisabled;
      }
    }
  }
  function updateSaved(action, saved, animate = true) {
    if (saved && removedRows.has(action)) {
      for (const {row, group, before} of removedRows.get(action)) {
        if (group.isConnected) {
          group.insertBefore(row, before?.isConnected ? before : null);
          group.querySelector('[data-saved-empty]')?.remove();
        }
      }
      removedRows.delete(action);
    }
    for (const form of saveForms(action)) {
      const button = form.querySelector('button[name="state"], button[name="action"]');
      if (!button) continue;
      button.value = saved ? 'remove' : 'save';
      button.setAttribute('aria-pressed', String(saved));
      button.classList.toggle('is-saved', saved);
      const label = button.querySelector('[data-save-label]');
      if (label) label.textContent = saved ? labels.saved : labels.save;
      if (saved && animate) motion?.pulse(button);
      if (!saved && form.hasAttribute('data-remove-on-unsave')) {
        const group = form.closest('.saved-group');
        const row = form.closest('[data-saved-item]');
        if (row && group) {
          const lostFocus = row.contains(document.activeElement);
          const entries = removedRows.get(action) || [];
          entries.push({row, group, before: row.nextSibling});
          removedRows.set(action, entries);
          row.remove();
          if (lostFocus && !dialog.open) (group.querySelector('[data-saved-item] a') || document.querySelector('.library-nav [aria-current]'))?.focus({preventScroll: true});
        }
        if (group && !group.querySelector('[data-saved-item]') && !group.querySelector('[data-saved-empty]')) {
          const empty = element('p', labels.emptySaved, 'note');
          empty.dataset.savedEmpty = 'true';
          group.append(empty);
        }
      }
    }
  }
  document.addEventListener('folio:catalogue-updated', () => {
    for (const [action, saved] of savedStates) updateSaved(action, saved, false);
    for (const action of pendingSaves) setSavePending(action, true);
  });
  function reservationSuccess(form, data) {
    const panel = form.closest('[data-reservation-panel]');
    const result = element('div', '', 'reservation-success');
    result.append(element('span', '✓', 'reservation-check'));
    const heading = element('h3', data.queued ? data.message : labels.reserved);
    heading.tabIndex = -1;
    result.append(heading);
    if (data.message && !data.queued) result.append(element('p', data.message));
    if ((data.pickup_deadline || data.pickup_deadline_iso) && !data.queued) {
      const date = new Date(data.pickup_deadline_iso || '');
      const deadline = data.pickup_deadline || (Number.isNaN(date.getTime()) ? '' : new Intl.DateTimeFormat(document.documentElement.lang, {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}).format(date));
      result.append(element('p', `${labels.pickup} ${deadline}`, 'pickup-deadline'));
    }
    const actions = element('div', '', 'actions');
    const destination = internalURL(data.slip_url || labels.account);
    const link = element('a', data.slip_url ? labels.slip : labels.accountLabel, 'btn btn-dark');
    link.href = destination?.href || labels.account;
    actions.append(link);
    if (dialog.contains(form)) {
      const keepBrowsing = element('button', labels.continue, 'btn btn-line');
      keepBrowsing.type = 'button';
      keepBrowsing.addEventListener('click', close);
      actions.append(keepBrowsing);
    }
    result.append(actions);
    if (panel?.isConnected) { panel.replaceChildren(result); heading.focus({preventScroll: true}); motion?.enter(result); motion?.pulse(result.querySelector('.reservation-check')); }
    if (form.dataset.bookId && data.slip_url) {
      for (const card of document.querySelectorAll('[data-book-id]')) {
        if (card.dataset.bookId !== form.dataset.bookId) continue;
        const primary = card.querySelector('.card-primary');
        if (primary) { primary.textContent = labels.slip; primary.href = link.href; primary.removeAttribute('data-book-preview'); }
        const stock = card.querySelector('.stock');
        if (stock) stock.textContent = labels.reserved;
      }
    }
    document.dispatchEvent(new CustomEvent('folio:reservation', {detail: data}));
  }
  document.addEventListener('submit', async event => {
    const form = event.target;
    const kind = form.dataset.asyncAction;
    const action = internalURL(form.getAttribute('action') || location.href)?.href;
    if (!kind || event.defaultPrevented || !action) return;
    event.preventDefault();
    if (form.dataset.busy === 'true') return;
    if (kind === 'save' && pendingSaves.has(action)) return;
    if (form.dataset.confirm && !window.confirm(form.dataset.confirm)) return;
    const button = event.submitter || form.querySelector('button');
    const data = new FormData(form);
    if (button?.name) data.set(button.name, button.value);
    const original = button?.innerHTML;
    const wasSaved = button?.value === 'remove';
    if (kind === 'save') { pendingSaves.add(action); setSavePending(action, true); }
    for (const old of form.querySelectorAll('[data-async-error]')) old.remove();
    for (const field of form.querySelectorAll('[aria-invalid]')) field.removeAttribute('aria-invalid');
    form.dataset.busy = 'true';
    if (button) { button.disabled = true; button.setAttribute('aria-busy', 'true'); button.textContent = button.dataset.pending || labels.saving; }
    let result;
    try {
      const response = await fetch(action, {method: 'POST', body: data, headers: {'Accept': 'application/json', 'X-Requested-With': 'XMLHttpRequest'}});
      if (response.redirected && !response.headers.get('content-type')?.includes('application/json')) { location.assign(response.url); return; }
      result = await response.json();
      if (!response.ok || !result.ok) { formError(form, result.message || labels.error, result.errors, result.login_url); return; }
      announce(result.message || labels.saved);
      if (kind === 'reserve') reservationSuccess(form, result);
      if (kind === 'request' && button) {
        button.textContent = labels.requested;
        const link = element('a', labels.accountLabel, 'text-link');
        link.href = `${labels.account}?tab=requests`;
        form.append(link);
      }
    } catch (_) {
      if (form.isConnected) formError(form, labels.uncertain);
      else announce(labels.uncertain);
    } finally {
      delete form.dataset.busy;
      if (button) {
        button.removeAttribute('aria-busy');
        if (!(kind === 'request' && result?.ok)) { button.disabled = false; button.innerHTML = original; }
      }
      if (kind === 'save' && result?.ok) {
        savedStates.set(action, result.saved);
        updateSaved(action, result.saved);
        if (wasSaved !== result.saved) for (const count of document.querySelectorAll('[data-saved-count]')) count.textContent = Math.max(0, Number(count.textContent) + (result.saved ? 1 : -1));
      }
      if (kind === 'save') { pendingSaves.delete(action); setSavePending(action, false); }
    }
  }, true);
  function coverFallback(event) {
    const image = event.target;
    if (!image.matches?.('img[data-cover-image]')) return;
    if (event.type === 'error' || image.naturalWidth < 8) image.hidden = true;
  }
  document.addEventListener('error', coverFallback, true);
  document.addEventListener('load', coverFallback, true);
})();
