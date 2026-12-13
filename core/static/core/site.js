(() => {
  const homeSearch = document.querySelector('form.home-search');
  homeSearch?.addEventListener('submit', event => {
    homeSearch.querySelector('input[name="progressive"]')?.remove();
    if (!window.fetch || !window.AbortController) return;
    if (!homeSearch.elements.q.value.trim()) return;
    const progressive = document.createElement('input');
    progressive.type = 'hidden';
    progressive.name = 'progressive';
    progressive.value = '1';
    homeSearch.append(progressive);
    const button = event.submitter || homeSearch.querySelector('button[type="submit"], button:not([type])');
    if (button) {
      button.dataset.label = button.innerHTML;
      button.disabled = true;
      button.setAttribute('aria-busy', 'true');
    }
  });
  document.addEventListener('submit', event => {
    if (event.defaultPrevented) return;
    const form = event.target;
    const message = form.dataset.confirm;
    if (message && !window.confirm(message)) {
      event.preventDefault();
      return;
    }
    const button = event.submitter;
    if (!button?.dataset.pending || event.defaultPrevented) return;
    if (button.name) {
      const value = document.createElement('input');
      value.type = 'hidden';
      value.name = button.name;
      value.value = button.value;
      value.dataset.submitValue = 'true';
      form.append(value);
    }
    button.dataset.label = button.innerHTML;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    button.textContent = button.dataset.pending;
  });
  window.addEventListener('pageshow', () => {
    for (const button of document.querySelectorAll('button[data-label]')) {
      button.innerHTML = button.dataset.label;
      button.disabled = false;
      button.removeAttribute('aria-busy');
      delete button.dataset.label;
    }
    for (const value of document.querySelectorAll('input[data-submit-value]')) value.remove();
  });
  document.addEventListener('keydown', event => {
    if (event.key !== '/' || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.target.matches('input, textarea, select, button, [contenteditable]')) return;
    const search = document.querySelector('main input[type="search"]');
    if (search) {
      event.preventDefault();
      search.focus();
    }
  });
  for (const form of document.querySelectorAll('.request-decision')) {
    const update = () => { form.elements.matched_book_id.required = form.elements.status.value === 'fulfilled'; };
    form.elements.status.addEventListener('change', update);
    update();
  }
  for (const select of document.querySelectorAll('.settlement select[name="kind"]')) {
    const note = select.form.elements.note;
    const update = () => { note.required = select.value === 'waived'; };
    select.addEventListener('change', update);
    update();
  }
})();
