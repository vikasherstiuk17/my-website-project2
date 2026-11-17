const filterForm = document.getElementById('job-search');
const filterPanel = document.getElementById('filters-panel');
const filterToggle = document.getElementById('filters-toggle');

if (filterForm && filterPanel && filterToggle) {
  const minSalaryInput = document.getElementById('min-salary-input');
  const maxSalaryInput = document.getElementById('max-salary-input');
  const minSalaryRange = document.getElementById('min-salary-range');
  const maxSalaryRange = document.getElementById('max-salary-range');
  const rangeMax = Number(minSalaryRange.max);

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
    filterPanel.querySelector('.active-filter-badge').textContent = `${active} active`;
  };

  filterToggle.addEventListener('click', () => {
    const expanded = filterToggle.getAttribute('aria-expanded') === 'true';
    filterToggle.setAttribute('aria-expanded', String(!expanded));
    filterPanel.hidden = expanded;
    if (!expanded) filterPanel.querySelector('input, select, button').focus();
  });
  filterPanel.addEventListener('input', updateActiveCount);
  filterPanel.addEventListener('change', updateActiveCount);
  filterForm.elements.namedItem('location').addEventListener('input', updateActiveCount);
}
