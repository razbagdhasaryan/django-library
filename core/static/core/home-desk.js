(() => {
  const scene = document.querySelector('[data-book-scene]');
  if (!scene) return;
  const books = Array.from(scene.querySelectorAll('[data-desk-select]'));
  const captions = Array.from(scene.querySelectorAll('[data-desk-caption]'));
  const controls = scene.querySelector('[data-desk-controls]');
  const counter = scene.querySelector('[data-desk-position]');
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const finePointer = matchMedia('(hover: hover) and (pointer: fine)');
  let selected = 0;
  let captionAnimation;
  let entrance;
  let frame;

  function resetTilt() {
    cancelAnimationFrame(frame);
    scene.style.removeProperty('--desk-rx');
    scene.style.removeProperty('--desk-ry');
  }
  function select(index, focus = false) {
    const next = (index + books.length) % books.length;
    if (next === selected) { if (focus) books[next].focus(); return; }
    captionAnimation?.cancel();
    entrance?.cancel();
    resetTilt();
    selected = next;
    for (const [i, book] of books.entries()) {
      const position = (i - selected + books.length) % books.length;
      book.dataset.slot = position === 0 ? 'front' : position === 1 ? 'right' : 'left';
      book.classList.toggle('is-active', i === selected);
      book.setAttribute('aria-pressed', String(i === selected));
      book.setAttribute('aria-label', i === selected ? book.dataset.openLabel : book.dataset.selectLabel);
      if (i === selected) book.setAttribute('aria-haspopup', 'dialog');
      else book.removeAttribute('aria-haspopup');
      captions[i].hidden = i !== selected;
    }
    counter.textContent = String(selected + 1).padStart(2, '0');
    if (!reduced.matches && captions[selected].animate) {
      captionAnimation = captions[selected].animate([
        {opacity: 0, transform: 'translateY(8px)'},
        {opacity: 1, transform: 'translateY(0)'},
      ], {duration: 340, easing: 'cubic-bezier(.2,.75,.2,1)'});
    }
    if (focus) books[selected].focus({preventScroll: true});
  }
  books.forEach((book, index) => {
    book.dataset.selectLabel = book.getAttribute('aria-label');
    if (index === selected) { book.setAttribute('aria-label', book.dataset.openLabel); book.setAttribute('aria-haspopup', 'dialog'); }
    book.disabled = false;
    book.addEventListener('click', () => {
      if (index !== selected) { select(index); return; }
      const link = captions[index].querySelector('a[data-book-preview]');
      if (!link) return;
      if (window.fetch && typeof document.getElementById('bookPreview')?.showModal === 'function') {
        document.dispatchEvent(new CustomEvent('folio:open-preview', {detail: {url: link.href, trigger: book}}));
      } else link.click();
    });
    book.addEventListener('keydown', event => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      select(event.key === 'Home' ? 0 : event.key === 'End' ? books.length - 1 : selected + (event.key === 'ArrowRight' ? 1 : -1), true);
    });
  });
  for (const button of scene.querySelectorAll('[data-desk-step]')) {
    button.addEventListener('click', () => select(selected + Number(button.dataset.deskStep)));
  }
  if (controls) controls.hidden = books.length < 2;
  scene.addEventListener('pointermove', event => {
    if (reduced.matches || !finePointer.matches || event.pointerType === 'touch') return;
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      const rect = scene.getBoundingClientRect();
      scene.style.setProperty('--desk-ry', `${((event.clientX - rect.left) / rect.width - .5) * 9}deg`);
      scene.style.setProperty('--desk-rx', `${((event.clientY - rect.top) / rect.height - .5) * -6}deg`);
    });
  });
  scene.addEventListener('pointerleave', resetTilt);
  scene.addEventListener('focusout', event => { if (!scene.contains(event.relatedTarget)) resetTilt(); });
  reduced.addEventListener('change', () => {
    if (reduced.matches) { captionAnimation?.cancel(); entrance?.cancel(); resetTilt(); }
  });
  if (!reduced.matches && scene.animate) {
    entrance = scene.querySelector('.desk-stage').animate([
      {opacity: 0, transform: 'translateY(25px) rotate(4deg)'},
      {opacity: 1, transform: 'translateY(0) rotate(0deg)'},
    ], {duration: 780, easing: 'cubic-bezier(.16,.8,.2,1)', fill: 'backwards'});
  }
})();
