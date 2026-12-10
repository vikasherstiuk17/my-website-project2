(() => {
  const languageForm = document.querySelector('.language-switch');
  if (!languageForm) return;

  const storageKey = `novawork-form-draft:${window.location.pathname}${window.location.search}`;
  const excludedTypes = new Set(['hidden', 'password', 'file', 'submit', 'button', 'reset', 'image']);

  const getControls = () => Array.from(document.querySelectorAll('input, textarea, select')).filter(control =>
    control.name &&
    !control.disabled &&
    !control.readOnly &&
    !control.closest('.language-switch') &&
    !excludedTypes.has((control.type || '').toLowerCase())
  );

  const groupKey = control => `${control.tagName}:${control.type || ''}:${control.name}`;

  const restoreDraft = () => {
    let draft;
    try {
      const saved = window.sessionStorage.getItem(storageKey);
      if (!saved) return;
      window.sessionStorage.removeItem(storageKey);
      draft = JSON.parse(saved);
    } catch (error) {
      return;
    }

    if (!draft || !Array.isArray(draft.fields) || !Number.isFinite(draft.savedAt) ||
        Date.now() - draft.savedAt > 300000) return;
    const groups = new Map();
    for (const control of getControls()) {
      const key = groupKey(control);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(control);
    }

    for (const item of draft.fields) {
      const control = groups.get(item.key)?.[item.index];
      if (!control) continue;
      if (control.type === 'checkbox' || control.type === 'radio') {
        control.checked = item.checked;
      } else if (control instanceof HTMLSelectElement && control.multiple) {
        const selected = new Set(item.value);
        for (const option of control.options) option.selected = selected.has(option.value);
      } else {
        control.value = item.value;
      }
      control.dispatchEvent(new Event('input', { bubbles: true }));
      control.dispatchEvent(new Event('change', { bubbles: true }));
    }
  };

  languageForm.addEventListener('submit', () => {
    const groups = new Map();
    const fields = getControls().map(control => {
      const key = groupKey(control);
      if (!groups.has(key)) groups.set(key, []);
      const index = groups.get(key).length;
      groups.get(key).push(control);
      return {
        key,
        index,
        value: control instanceof HTMLSelectElement && control.multiple
          ? Array.from(control.selectedOptions, option => option.value)
          : control.value,
        checked: control.type === 'checkbox' || control.type === 'radio' ? control.checked : undefined,
      };
    });

    try {
      window.sessionStorage.setItem(storageKey, JSON.stringify({ savedAt: Date.now(), fields }));
    } catch (error) {
      return;
    }
  });

  restoreDraft();
})();
