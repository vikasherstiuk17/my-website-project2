const filterForm = document.getElementById('job-search');
const filterPanel = document.getElementById('filters-panel');
const filterToggle = document.getElementById('filters-toggle');
const filterClose = document.getElementById('filters-close');
const filterBackdrop = document.getElementById('filters-backdrop');
const searchLayout = document.querySelector('.search-layout');

if (filterForm && filterPanel && filterToggle) {
  const minSalaryInput = document.getElementById('min-salary-input');
  const maxSalaryInput = document.getElementById('max-salary-input');
  const minSalaryRange = document.getElementById('min-salary-range');
  const maxSalaryRange = document.getElementById('max-salary-range');
  const rangeMax = Number(minSalaryRange.max);
  const mobileFilters = window.matchMedia('(max-width: 800px)');
  const filterPanelStateKey = 'novawork:filters-panel-open';
  let filterTimer;
  let activeRequestController;

  const storedPanelOpen = () => {
    try {
      return window.sessionStorage.getItem(filterPanelStateKey) === 'true';
    } catch (error) {
      return false;
    }
  };

  const setFilterPanelOpen = open => {
    filterToggle.setAttribute('aria-expanded', String(open));
    filterPanel.hidden = !open;
    if (searchLayout) searchLayout.classList.toggle('filters-collapsed', !open);
    const showModal = open && mobileFilters.matches;
    filterPanel.classList.toggle('filters-mobile-open', showModal);
    if (filterBackdrop) filterBackdrop.hidden = !showModal;
    document.body.classList.toggle('filter-modal-open', showModal);
    try {
      window.sessionStorage.setItem(filterPanelStateKey, String(open));
    } catch (error) {
      return;
    }
  };

  setFilterPanelOpen(storedPanelOpen());

  const syncRangeFromInput = (input, range) => {
    if (!input.value) {
      range.value = range === minSalaryRange ? '0' : String(rangeMax);
      return;
    }
    range.value = String(Math.min(Number(input.value), rangeMax));
  };

  const syncInputFromRange = (range, input, otherRange, otherInput, isMinimum) => {
    input.value = range.value;
    if (isMinimum && Number(range.value) > Number(otherRange.value)) {
      otherRange.value = range.value;
      otherInput.value = range.value;
    } else if (!isMinimum && Number(range.value) < Number(otherRange.value)) {
      otherRange.value = range.value;
      otherInput.value = range.value;
    }
  };

  syncRangeFromInput(minSalaryInput, minSalaryRange);
  syncRangeFromInput(maxSalaryInput, maxSalaryRange);
  minSalaryInput.addEventListener('input', () => syncRangeFromInput(minSalaryInput, minSalaryRange));
  maxSalaryInput.addEventListener('input', () => syncRangeFromInput(maxSalaryInput, maxSalaryRange));
  minSalaryRange.addEventListener('input', () => syncInputFromRange(minSalaryRange, minSalaryInput, maxSalaryRange, maxSalaryInput, true));
  maxSalaryRange.addEventListener('input', () => syncInputFromRange(maxSalaryRange, maxSalaryInput, minSalaryRange, minSalaryInput, false));

  const updateActiveCount = () => {
    const active = [
      Boolean(minSalaryInput.value || maxSalaryInput.value),
      filterPanel.querySelector('input[name="skill"]:checked') !== null,
      filterPanel.querySelector('input[name="experience"]:checked') !== null,
      filterPanel.querySelector('input[name="workplace"]:checked') !== null,
      Boolean(filterForm.elements.namedItem('location').value),
      Boolean(filterPanel.querySelector('[name="schedule"]').value),
      Boolean(filterPanel.querySelector('[name="date"]').value),
      filterPanel.querySelector('[name="salary_disclosed"]').checked,
    ].filter(Boolean).length;
    document.getElementById('active-filter-count').textContent = String(active);
    const activeBadge = filterPanel.querySelector('.active-filter-badge');
    activeBadge.textContent = `${active} ${activeBadge.dataset.activeLabel}`;
  };

  const applyFilters = async () => {
    const url = new URL(filterForm.action, window.location.href);
    const scrollPosition = window.novaWorkScrollPosition;
    const savedScroll = scrollPosition ? scrollPosition.capture() : null;
    for (const [name, value] of new FormData(filterForm)) {
      if (value) url.searchParams.append(name, value);
    }

    const navigateToFilteredResults = () => {
      if (scrollPosition) scrollPosition.persist();
      window.location.assign(url);
    };

    if (activeRequestController) activeRequestController.abort();
    const requestController = new AbortController();
    activeRequestController = requestController;
    try {
      const response = await fetch(url, {
        headers: { 'X-Requested-With': 'XMLHttpRequest' },
        signal: requestController.signal,
      });
      if (activeRequestController !== requestController) return;
      if (!response.ok) {
        navigateToFilteredResults();
        return;
      }
      const documentFromResponse = new DOMParser().parseFromString(await response.text(), 'text/html');
      const updatedResults = documentFromResponse.querySelector('.split-catalog');
      const currentResults = document.querySelector('.split-catalog');
      if (!updatedResults || !currentResults) {
        navigateToFilteredResults();
        return;
      }
      currentResults.replaceWith(updatedResults);
      window.history.replaceState(null, '', url);
      if (scrollPosition && savedScroll) scrollPosition.restore(savedScroll);
    } catch (error) {
      if (error.name !== 'AbortError') navigateToFilteredResults();
    }
  };

  const scheduleFilterUpdate = () => {
    window.clearTimeout(filterTimer);
    filterTimer = window.setTimeout(applyFilters, 250);
  };

  filterToggle.addEventListener('click', () => {
    const expanded = filterToggle.getAttribute('aria-expanded') === 'true';
    setFilterPanelOpen(!expanded);
    if (!expanded) {
      const firstSection = filterPanel.querySelector('[data-filter-accordion] summary');
      (firstSection || filterPanel.querySelector('input, select, button')).focus({ preventScroll: true });
    }
  });
  if (filterClose) filterClose.addEventListener('click', () => {
    setFilterPanelOpen(false);
    filterToggle.focus({ preventScroll: true });
  });
  if (filterBackdrop) filterBackdrop.addEventListener('click', () => {
    setFilterPanelOpen(false);
    filterToggle.focus({ preventScroll: true });
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && filterToggle.getAttribute('aria-expanded') === 'true') {
      setFilterPanelOpen(false);
      filterToggle.focus({ preventScroll: true });
    }
  });
  mobileFilters.addEventListener
    ? mobileFilters.addEventListener('change', () => setFilterPanelOpen(filterToggle.getAttribute('aria-expanded') === 'true'))
    : mobileFilters.addListener(() => setFilterPanelOpen(filterToggle.getAttribute('aria-expanded') === 'true'));
  filterPanel.addEventListener('input', updateActiveCount);
  filterPanel.addEventListener('change', updateActiveCount);
  filterForm.addEventListener('input', () => {
    updateActiveCount();
    scheduleFilterUpdate();
  });
  filterForm.addEventListener('change', scheduleFilterUpdate);
  filterPanel.addEventListener('input', scheduleFilterUpdate);
  filterPanel.addEventListener('change', scheduleFilterUpdate);
  filterForm.addEventListener('submit', event => {
    event.preventDefault();
    window.clearTimeout(filterTimer);
    applyFilters();
  });
}
