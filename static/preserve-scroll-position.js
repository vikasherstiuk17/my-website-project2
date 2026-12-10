(() => {
  const storageKey = 'novawork:preserve-scroll-position';
  const forms = document.querySelectorAll('[data-preserve-scroll]');

  const capture = targetId => ({
    path: window.location.pathname,
    x: window.scrollX,
    y: window.scrollY,
    containers: [...document.querySelectorAll('[data-preserve-scroll-container]')].map(element => ({
      id: element.id,
      left: element.scrollLeft,
      top: element.scrollTop,
    })),
    targetId: targetId || '',
  });

  const restore = savedPosition => {
    if (!savedPosition || savedPosition.path !== window.location.pathname) return;

    window.requestAnimationFrame(() => {
      window.scrollTo(savedPosition.x, savedPosition.y);
      (Array.isArray(savedPosition.containers) ? savedPosition.containers : []).forEach(container => {
        const element = document.getElementById(container.id);
        if (!element) return;
        element.scrollLeft = container.left;
        element.scrollTop = container.top;
      });
      const card = savedPosition.targetId && document.getElementById(savedPosition.targetId);
      if (card) card.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    });
  };

  const persist = targetId => {
    try {
      window.sessionStorage.setItem(storageKey, JSON.stringify(capture(targetId)));
    } catch (error) {
      return;
    }
  };

  window.novaWorkScrollPosition = { capture, persist, restore };

  forms.forEach(form => {
    form.addEventListener('submit', event => {
      if (event.defaultPrevented) return;
      const target = form.closest('[data-preserve-scroll-target]');
      persist(target ? target.id : '');
    });
  });

  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target instanceof Element ? event.target.closest('[data-preserve-scroll-link]') : null;
    if (!link || link.hasAttribute('download') || (link.target && link.target !== '_self')) return;

    const destination = new URL(link.href, window.location.href);
    if (destination.origin !== window.location.origin
      || destination.pathname !== window.location.pathname
      || destination.hash !== window.location.hash
      || destination.href === window.location.href) return;

    persist();
  });

  let savedPosition;
  try {
    const saved = window.sessionStorage.getItem(storageKey);
    if (!saved) return;
    window.sessionStorage.removeItem(storageKey);
    savedPosition = JSON.parse(saved);
  } catch (error) {
    return;
  }

  restore(savedPosition);
})();
