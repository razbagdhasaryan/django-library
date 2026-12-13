(() => {
  const form = document.getElementById('filterForm');
  const grid = document.getElementById('catalogueGrid');
  if (!form || !grid || !window.fetch || !window.AbortController) return;
  document.documentElement.classList.add('catalogue-ready');
  const byId = id => document.getElementById(id);
  const input = byId('searchInput');
  const source = byId('filterSource')?.value || 'all';
  const motion = window.FolioMotion;
  const scopeLinks = document.querySelectorAll('[data-search-scope]');
  const pills = byId('genrePills');
  const suggestions = byId('searchSuggestions');
  const clearButton = form.querySelector('[data-clear-search]');
  const externalSection = byId('externalResults');
  const viewButtons = document.querySelectorAll('[data-catalogue-view]');
  const main = {grid, count: byId('filterCount'), next: byId('loadMoreBtn'), loading: byId('catalogueLoading'), progress: byId('catalogueProgress'), error: byId('catalogueError'), retry: byId('catalogueRetry'), fallback: byId('catalogueFallback'), notice: byId('providerNotice')};
  const external = externalSection ? {grid: byId('externalGrid'), count: byId('externalCount'), next: byId('externalLoadMore'), loading: byId('externalLoading'), error: byId('externalError'), retry: byId('externalRetry'), fallback: byId('externalFallback'), notice: byId('externalNotice')} : null;
  const defaultError = main.error.querySelector('p').textContent;
  let timer, suggestionTimer, suggestionRequest, activeSuggestion = -1, suggestionItems = [], suggestionVersion = 0;
  let currentView = 'list';

  function safeURL(value) {
    try { const url = new URL(value, location.href); return url.origin === location.origin ? url : null; } catch (_) { return null; }
  }
  function pageURL(value) {
    const url = safeURL(value);
    if (url) { url.searchParams.delete('partial'); url.searchParams.delete('first'); }
    return url;
  }
  function filtersURL() {
    const url = new URL(form.getAttribute('action'), location.href);
    for (const [key, value] of new FormData(form)) {
      if (typeof value === 'string' && value.trim() && !(key === 'sort' && value === 'default')) url.searchParams.set(key, value.trim());
    }
    return url;
  }
  function syncScopeLinks() {
    const query = input.value.trim();
    const language = form.elements.language?.value || '';
    for (const link of scopeLinks) {
      const url = new URL(form.getAttribute('action'), location.href);
      url.searchParams.set('source', link.dataset.searchScope);
      if (query) url.searchParams.set('q', query);
      if (language) url.searchParams.set('language', language);
      if (link.dataset.searchScope === 'world') url.searchParams.set('readable', '1');
      link.href = url.href;
    }
    if (clearButton) clearButton.hidden = !input.value;
  }
  function setView(view) {
    currentView = view === 'grid' ? 'grid' : 'list';
    for (const target of [main, external]) target?.grid.classList.toggle('list-view', currentView === 'list');
    for (const button of viewButtons) button.setAttribute('aria-pressed', String(button.dataset.catalogueView === currentView));
    try { localStorage.setItem('folio-catalogue-view', currentView); } catch (_) {}
  }
  try { setView(localStorage.getItem('folio-catalogue-view')); } catch (_) {}
  for (const button of viewButtons) button.addEventListener('click', () => {
    if (currentView === button.dataset.catalogueView) return;
    setView(button.dataset.catalogueView);
    motion?.enter(grid.querySelectorAll('.book-card'), {distance: 8, duration: 220, stagger: 12});
  });
  function busy(target, value) {
    target.grid.setAttribute('aria-busy', String(value));
    target.grid.classList.toggle('is-updating', value);
    if (target.progress) target.progress.hidden = !value;
    if (target === external) target.loading.hidden = !value;
    else target.loading.textContent = value ? target.loading.dataset.label : '';
    if (value) target.next.setAttribute('aria-disabled', 'true');
    else target.next.removeAttribute('aria-disabled');
  }
  function abort(target) {
    if (!target) return;
    target.request?.abort();
    target.request = null;
    busy(target, false);
  }
  function updatePills(data) {
    for (const pill of data.pills || []) {
      const link = Array.from(pills?.children || []).find(node => node.dataset.genre === pill.genre);
      if (!link) continue;
      link.href = pill.url;
      link.classList.toggle('active', pill.active);
      if (pill.active) link.setAttribute('aria-current', 'true');
      else link.removeAttribute('aria-current');
    }
    const selected = pills?.querySelector('[aria-current]');
    if (selected && byId('genreSelection')) byId('genreSelection').textContent = selected.textContent.trim();
  }
  function showError(target, url, append, error) {
    target.failed = {url, append};
    target.error.querySelector('p').textContent = error.userMessage || defaultError;
    target.fallback.href = pageURL(url).href;
    target.error.hidden = false;
    motion?.enter(target.error, {distance: 6, duration: 180});
  }
  async function load(target, value, append = false, keepSuggestions = false) {
    const url = pageURL(value);
    if (!url) return;
    if (target === main) { clearTimeout(timer); if (!keepSuggestions) closeSuggestions(); if (!append) abort(external); }
    abort(target);
    const controller = new AbortController();
    target.request = controller;
    const previousCount = target.grid.querySelectorAll('.book-card').length;
    const focusNext = document.activeElement === target.next;
    target.error.hidden = true;
    busy(target, true);
    const endpoint = new URL(url);
    endpoint.searchParams.set('partial', '1');
    if (append && target.grid.dataset.first) endpoint.searchParams.set('first', target.grid.dataset.first);
    const timeout = setTimeout(() => controller.abort('timeout'), 22000);
    try {
      const response = await fetch(endpoint, {signal: controller.signal, headers: {'Accept': 'application/json'}});
      const data = await response.json();
      if (controller !== target.request || controller.signal.aborted) return;
      if (!response.ok || ['busy', 'unavailable', 'disabled', 'invalid'].includes(data.provider_status)) {
        const error = new Error('Catalogue request failed');
        error.userMessage = data.message || defaultError;
        throw error;
      }
      if (append) target.grid.insertAdjacentHTML('beforeend', data.html);
      else { target.grid.innerHTML = data.html; target.grid.dataset.first = data.first; }
      const cards = target.grid.querySelectorAll('.book-card');
      motion?.enter(append ? Array.from(cards).slice(previousCount) : cards);
      motion?.enter(target.grid.querySelector('.empty, .empty-state, .catalogue-empty'));
      target.count.textContent = data.summary;
      target.next.hidden = !data.next;
      if (data.next) target.next.href = data.next;
      if (target.notice && data.provider_status) {
        target.notice.hidden = data.provider_status !== 'stale';
        if (data.provider_status === 'stale' && data.message) target.notice.textContent = data.message;
      }
      if (target === main) {
        const sort = byId('sortSelect');
        const defaultSort = sort?.querySelector('option[value="default"]');
        if (defaultSort) defaultSort.textContent = url.searchParams.get('q') ? sort.dataset.relevanceLabel : sort.dataset.shelfOrderLabel;
        if (!append) {
          byId('prevPageLink').hidden = true;
          if (location.href !== url.href) history.pushState({folioCatalogue: true}, '', url);
          const localHeading = byId('localHeading');
          if (localHeading) localHeading.hidden = !url.searchParams.get('q');
          if (external) {
            external.failed = null;
            external.error.hidden = true;
            external.notice.hidden = true;
            external.grid.replaceChildren();
            external.count.textContent = '';
            external.next.hidden = true;
            externalSection.hidden = !data.remote_url;
            externalSection.dataset.remoteUrl = data.remote_url || '';
            if (data.remote_url) load(external, data.remote_url);
          }
        }
        updatePills(data);
      }
      if (append && focusNext) cards[previousCount]?.focus({preventScroll: true});
      target.failed = null;
      document.dispatchEvent(new CustomEvent('folio:catalogue-updated', {detail: {source: target === external ? 'world' : source, append}}));
    } catch (error) {
      if (controller === target.request && (!controller.signal.aborted || controller.signal.reason === 'timeout')) showError(target, url, append, error);
    } finally {
      clearTimeout(timeout);
      if (controller === target.request) { busy(target, false); target.request = null; }
    }
  }
  for (const target of [main, external].filter(Boolean)) {
    target.next.addEventListener('click', event => {
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (!target.next.hasAttribute('aria-disabled') && !target.next.hidden) load(target, target.next.href, true);
    });
    target.retry.addEventListener('click', () => {
      const failed = target.failed;
      if (failed) load(target, failed.url, failed.append);
      else if (target === external && externalSection.dataset.remoteUrl) load(target, externalSection.dataset.remoteUrl);
    });
  }

  function closeSuggestions() {
    clearTimeout(suggestionTimer);
    suggestionRequest?.abort();
    suggestionRequest = null;
    ++suggestionVersion;
    activeSuggestion = -1;
    suggestionItems = [];
    if (suggestions) { suggestions.hidden = true; suggestions.replaceChildren(); }
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  }
  function selectSuggestion(index) {
    const item = suggestionItems[index];
    if (!item || !safeURL(item.url)) return;
    clearTimeout(timer);
    abort(main);
    closeSuggestions();
    document.dispatchEvent(new CustomEvent('folio:open-preview', {detail: {url: item.url, trigger: input}}));
  }
  function highlight(index) {
    activeSuggestion = index;
    const options = suggestions.querySelectorAll('[role="option"]');
    options.forEach((option, i) => option.setAttribute('aria-selected', String(i === index)));
    if (options[index]) {
      input.setAttribute('aria-activedescendant', options[index].id);
      options[index].scrollIntoView({block: 'nearest'});
    } else input.removeAttribute('aria-activedescendant');
  }
  async function suggest() {
    const query = input.value.trim();
    if (!suggestions || query.length < 2 || document.activeElement !== input) return;
    const version = ++suggestionVersion;
    const controller = new AbortController();
    suggestionRequest?.abort();
    suggestionRequest = controller;
    const url = new URL(form.getAttribute('action'), location.href);
    url.searchParams.set('suggest', '1');
    url.searchParams.set('q', query);
    try {
      const response = await fetch(url, {signal: controller.signal, headers: {'Accept': 'application/json'}});
      if (!response.ok) return;
      const data = await response.json();
      if (controller.signal.aborted || version !== suggestionVersion || query !== input.value.trim() || document.activeElement !== input) return;
      suggestionItems = (data.suggestions || []).filter(item => typeof item.title === 'string' && safeURL(item.url)).slice(0, 6);
      suggestions.replaceChildren();
      activeSuggestion = -1;
      input.removeAttribute('aria-activedescendant');
      if (suggestionItems.length) {
        const heading = document.createElement('li');
        heading.className = 'suggestion-heading';
        heading.setAttribute('role', 'presentation');
        heading.textContent = form.dataset.suggestionsLabel;
        suggestions.append(heading);
      }
      for (const [index, item] of suggestionItems.entries()) {
        const option = document.createElement('li');
        option.id = `suggestion-${index}`;
        option.className = 'search-suggestion';
        option.setAttribute('role', 'option');
        option.setAttribute('aria-selected', 'false');
        const title = document.createElement('strong');
        title.className = 'title';
        title.textContent = item.title;
        const author = document.createElement('span');
        author.className = 'author';
        author.textContent = item.author;
        const copy = document.createElement('span');
        copy.className = 'suggestion-copy';
        copy.append(title, author);
        option.append(copy);
        option.addEventListener('pointerdown', event => event.preventDefault());
        option.addEventListener('click', () => selectSuggestion(index));
        suggestions.append(option);
      }
      suggestions.hidden = !suggestionItems.length;
      input.setAttribute('aria-expanded', String(Boolean(suggestionItems.length)));
      if (suggestionItems.length) motion?.enter(suggestions, {distance: 5, duration: 150});
    } catch (_) {}
  }
  input.addEventListener('keydown', event => {
    if (event.isComposing) return;
    if (suggestions?.hidden) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      const count = suggestionItems.length;
      if (count) highlight(activeSuggestion < 0 ? (event.key === 'ArrowDown' ? 0 : count - 1) : (activeSuggestion + (event.key === 'ArrowDown' ? 1 : count - 1) + count) % count);
    } else if (event.key === 'Enter' && activeSuggestion >= 0) {
      event.preventDefault();
      selectSuggestion(activeSuggestion);
    } else if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      closeSuggestions();
    }
  });
  input.addEventListener('input', event => {
    closeSuggestions();
    syncScopeLinks();
    clearTimeout(timer);
    abort(main);
    abort(external);
    main.error.hidden = true;
    if (event.isComposing) return;
    if (source === 'local') timer = setTimeout(() => load(main, filtersURL(), false, true), 280);
    suggestionTimer = setTimeout(suggest, 180);
  });
  input.addEventListener('focus', () => { if (input.value.trim().length >= 2) suggestionTimer = setTimeout(suggest, 180); });
  input.addEventListener('blur', closeSuggestions);
  clearButton?.addEventListener('click', () => {
    input.value = '';
    syncScopeLinks();
    closeSuggestions();
    input.focus();
    load(main, filtersURL());
  });
  form.addEventListener('submit', event => { event.preventDefault(); syncScopeLinks(); load(main, filtersURL()); });
  form.addEventListener('change', event => {
    syncScopeLinks();
    if (source === 'local' && event.target !== input) load(main, filtersURL());
  });
  pills?.addEventListener('click', event => {
    const link = event.target.closest('[data-genre]');
    if (!link || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    form.elements.genre.value = link.dataset.genre;
    const picker = link.closest('.genre-picker');
    if (picker) picker.open = false;
    load(main, filtersURL());
  });
  for (const link of scopeLinks) link.addEventListener('pointerdown', syncScopeLinks);
  document.addEventListener('folio:preview-opening', () => { clearTimeout(timer); abort(main); closeSuggestions(); });
  window.addEventListener('popstate', event => { if (!event.folioPreviewHandled) location.reload(); });
  window.addEventListener('pagehide', () => { abort(main); abort(external); closeSuggestions(); });
  syncScopeLinks();
  const initialURL = new URL(location.href);
  if (initialURL.searchParams.has('progressive')) {
    initialURL.searchParams.delete('progressive');
    history.replaceState(history.state, '', initialURL);
  }
  if (external && externalSection.dataset.providerStatus === 'pending' && externalSection.dataset.remoteUrl) load(external, externalSection.dataset.remoteUrl);
})();
