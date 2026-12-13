(() => {
  const preference = matchMedia('(prefers-reduced-motion: reduce)');
  const sheet = matchMedia('(max-width: 700px)');
  const active = new Set();
  const running = new WeakMap();
  const disclosures = new WeakMap();
  const revealed = new WeakSet();
  const pending = new Map();
  const covers = new Map();
  const easing = 'cubic-bezier(.2,.75,.25,1)';
  const revealSelector = '[data-reveal], [data-line-reveal], .catalogue-heading, .home-intro, .book-card';

  function animate(node, frames, options = {}) {
    if (!node?.isConnected || preference.matches || !node.animate) return null;
    running.get(node)?.cancel();
    const animation = node.animate(frames, {duration: 320, easing, ...options});
    running.set(node, animation);
    active.add(animation);
    const finish = () => {
      active.delete(animation);
      if (running.get(node) === animation) running.delete(node);
    };
    animation.finished.then(finish, finish);
    return animation;
  }
  function reveal(node, index = 0, options = {}) {
    revealed.add(node);
    observer?.unobserve(node);
    pending.delete(node);
    const line = node.matches('[data-line-reveal]');
    const lineGroup = line ? node.closest('h1, h2, h3, [data-line-group]') || node.parentElement : null;
    const siblings = lineGroup ? Array.from(lineGroup.querySelectorAll('[data-line-reveal]')) : [];
    animate(node, line ? [
      {opacity: .15, transform: 'translateY(.65em)', clipPath: 'inset(0 0 100% 0)'},
      {opacity: 1, transform: 'none', clipPath: 'inset(0 0 0% 0)'},
    ] : [
      {opacity: 0, transform: `translateY(${options.distance ?? 14}px)`},
      {opacity: 1, transform: 'translateY(0)'},
    ], {duration: options.duration ?? (line ? 450 : 360), delay: Math.min(line ? Math.max(0, siblings.indexOf(node)) : index, 4) * (options.stagger ?? (line ? 60 : 24)), fill: 'backwards'});
  }
  const observer = 'IntersectionObserver' in window ? new IntersectionObserver(entries => {
    entries.filter(entry => entry.isIntersecting).forEach((entry, index) => {
      if (pending.has(entry.target)) reveal(entry.target, index, pending.get(entry.target));
    });
  }, {threshold: .06, rootMargin: '0px 0px -24px 0px'}) : null;
  function watch(node, options = {}) {
    if (revealed.has(node) || pending.has(node)) return;
    if (preference.matches || !observer) { revealed.add(node); return; }
    pending.set(node, options);
    observer.observe(node);
  }
  function enter(target, options = {}) {
    const nodes = target instanceof Element ? [target] : Array.from(target || []);
    nodes.filter(node => node?.isConnected && !nodes.some(other => other !== node && node.contains(other))).forEach((node, index) => {
      const bounds = node.getBoundingClientRect();
      if (!bounds.width || !bounds.height) return;
      if (bounds.top >= innerHeight || bounds.bottom <= 0) { watch(node, options); return; }
      reveal(node, index, options);
    });
  }
  function observeReveals() {
    for (const node of pending.keys()) {
      if (!node.isConnected) { observer?.unobserve(node); pending.delete(node); }
    }
    for (const node of document.querySelectorAll(revealSelector)) {
      if (!node.querySelector(revealSelector)) watch(node);
    }
  }
  function pulse(node) {
    animate(node, [{transform: 'scale(1)'}, {transform: 'scale(.96)', offset: .3}, {transform: 'scale(1)'}], {duration: 280});
  }
  function swap(container, update) {
    update();
    enter(container.querySelectorAll('.book-card, .empty, .empty-state'));
    observeReveals();
  }
  function cancelCover(dialog) { covers.get(dialog)?.(); }
  function dialogIn(dialog) {
    cancelCover(dialog);
    return animate(dialog, [{opacity: .4, transform: sheet.matches ? 'translateY(100%)' : 'translateX(100%)'}, {opacity: 1, transform: 'none'}], {duration: 360});
  }
  async function dialogOut(dialog) {
    cancelCover(dialog);
    const style = getComputedStyle(dialog);
    const animation = animate(dialog, [{opacity: style.opacity, transform: style.transform}, {opacity: 0, transform: sheet.matches ? 'translateY(100%)' : 'translateX(100%)'}], {duration: 210});
    if (animation) await animation.finished.catch(() => {});
  }
  function usableImage(image) {
    return image && !image.hidden && image.complete && image.naturalWidth >= 8 && image.getBoundingClientRect().width;
  }
  function coverFrom(trigger) {
    if (preference.matches || !trigger) return null;
    const feature = trigger.closest('.desk-feature');
    const card = feature ? feature.querySelector('.desk-book.is-active') : trigger.closest('.book-card, .saved-preview');
    const image = card?.querySelector('.card-jacket img, .external-jacket img, .external-cover img, img');
    const source = usableImage(image) ? image : card?.querySelector('.plain-jacket, .external-cover-fallback');
    if (!source) return null;
    const bounds = source.getBoundingClientRect();
    if (!bounds.width || !bounds.height || bounds.bottom <= 0 || bounds.top >= innerHeight || bounds.right <= 0 || bounds.left >= innerWidth) return null;
    const clone = source.cloneNode(true);
    const styles = getComputedStyle(source);
    for (const property of ['fontFamily', 'fontSize', 'lineHeight', 'color', 'backgroundColor', 'backgroundImage', 'borderRadius', 'boxShadow', 'padding']) clone.style[property] = styles[property];
    return {source: clone, bounds};
  }
  async function coverToPreview(start, dialog) {
    cancelCover(dialog);
    const jacket = dialog.querySelector('.preview-jacket');
    if (!start || !jacket || preference.matches || !dialog.open) return;
    const image = jacket.querySelector('img');
    const destination = usableImage(image) ? image : jacket.querySelector('.plain-jacket, .external-cover-fallback') || jacket;
    const ghost = start.source.cloneNode(true);
    const originalOpacity = destination.style.opacity;
    let animation, hidden = false;
    const finish = () => {
      animation?.cancel();
      ghost.remove();
      if (hidden) { destination.style.opacity = originalOpacity; hidden = false; }
      dialog.removeEventListener('close', finish);
      if (covers.get(dialog) === finish) covers.delete(dialog);
    };
    covers.set(dialog, finish);
    dialog.addEventListener('close', finish, {once: true});
    try {
      const entrances = Array.from(active).filter(item => item.effect?.target?.contains(destination));
      await Promise.allSettled(entrances.map(item => item.finished));
      if (covers.get(dialog) !== finish || !dialog.open || !destination.isConnected || preference.matches) return;
      const end = destination.getBoundingClientRect();
      if (!end.width || !end.height) return;
      for (const node of [ghost, ...ghost.querySelectorAll('[id]')]) node.removeAttribute('id');
      ghost.setAttribute('aria-hidden', 'true');
      ghost.inert = true;
      ghost.dataset.coverGhost = '';
      Object.assign(ghost.style, {position: 'fixed', left: `${end.left}px`, top: `${end.top}px`, width: `${end.width}px`, height: `${end.height}px`, maxWidth: 'none', maxHeight: 'none', margin: '0', objectFit: 'cover', pointerEvents: 'none', transformOrigin: 'top left', zIndex: '9', boxSizing: 'border-box'});
      dialog.append(ghost);
      destination.style.opacity = '0';
      hidden = true;
      animation = animate(ghost, [
        {transform: `translate(${start.bounds.left - end.left}px,${start.bounds.top - end.top}px) scale(${start.bounds.width / end.width},${start.bounds.height / end.height})`, opacity: 1},
        {transform: 'none', opacity: 1, offset: .85},
        {transform: 'none', opacity: 0},
      ], {duration: 380});
      if (animation) await animation.finished.catch(() => {});
    } finally { finish(); }
  }
  function toast(node) {
    animate(node, [{opacity: 0, transform: 'translateY(10px)'}, {opacity: 1, transform: 'translateY(0)'}], {duration: 220});
  }

  document.addEventListener('click', event => {
    const summary = event.target.closest('summary');
    const details = summary?.parentElement;
    if (!details?.matches('.filter-options, .preview-about') || preference.matches || !details.animate) return;
    if (event.target.closest('a, button, input')) return;
    event.preventDefault();
    const old = disclosures.get(details);
    const opening = old ? !old.opening : !details.open;
    const start = details.getBoundingClientRect().height;
    old?.animation.cancel();
    details.style.removeProperty('height');
    details.open = true;
    const expanded = details.getBoundingClientRect().height;
    const styles = getComputedStyle(details);
    const collapsed = summary.getBoundingClientRect().height + parseFloat(styles.paddingTop) + parseFloat(styles.paddingBottom) + parseFloat(styles.borderTopWidth) + parseFloat(styles.borderBottomWidth);
    details.style.overflow = 'hidden';
    const animation = animate(details, [{height: `${start}px`}, {height: `${opening ? expanded : collapsed}px`}], {duration: 240});
    if (!animation) { details.open = opening; details.style.removeProperty('overflow'); return; }
    disclosures.set(details, {animation, opening});
    animation.finished.catch(() => {}).finally(() => {
      if (disclosures.get(details)?.animation !== animation) return;
      details.open = opening;
      details.style.removeProperty('height');
      details.style.removeProperty('overflow');
      disclosures.delete(details);
    });
  });

  const themeToggle = document.querySelector('[data-theme-toggle]');
  let themeTimer;
  function syncThemeButton() {
    const light = document.documentElement.dataset.theme === 'light';
    const label = light ? themeToggle?.dataset.darkLabel : themeToggle?.dataset.lightLabel;
    if (label) { themeToggle.setAttribute('aria-label', label); themeToggle.title = label; }
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content', light ? '#eae7e0' : '#171717');
  }
  themeToggle?.addEventListener('click', () => {
    clearTimeout(themeTimer);
    const root = document.documentElement;
    if (!preference.matches) root.classList.add('theme-changing');
    root.dataset.theme = root.dataset.theme === 'light' ? 'dark' : 'light';
    try { localStorage.setItem('folio-theme', root.dataset.theme); } catch (_) {}
    syncThemeButton();
    pulse(themeToggle);
    themeTimer = setTimeout(() => root.classList.remove('theme-changing'), 350);
  });
  window.addEventListener('storage', event => {
    if (event.key !== 'folio-theme') return;
    document.documentElement.dataset.theme = event.newValue === 'light' ? 'light' : 'dark';
    syncThemeButton();
  });
  function cancelMotion() {
    for (const finish of Array.from(covers.values())) finish();
    for (const animation of active) animation.cancel();
    document.documentElement.classList.remove('theme-changing');
  }
  preference.addEventListener('change', () => {
    if (preference.matches) {
      cancelMotion();
      for (const node of pending.keys()) revealed.add(node);
      observer?.disconnect();
      pending.clear();
    } else observeReveals();
  });
  document.addEventListener('folio:preview-opening', () => {
    for (const dialog of document.querySelectorAll('dialog[open]')) { cancelCover(dialog); running.get(dialog)?.cancel(); }
  });
  document.addEventListener('folio:catalogue-updated', observeReveals);
  window.addEventListener('pagehide', () => { cancelMotion(); observer?.disconnect(); pending.clear(); });
  window.addEventListener('pageshow', observeReveals);
  window.FolioMotion = {enter, swap, pulse, dialogIn, dialogOut, coverFrom, coverToPreview, toast, get reduced() { return preference.matches; }};
  syncThemeButton();
  observeReveals();
})();
