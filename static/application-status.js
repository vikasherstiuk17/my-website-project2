const applicationStatusElements = document.querySelectorAll('.candidate-application-status[data-application-id]');
const statusSyncNotice = document.querySelector('[data-status-sync-error]');

if (applicationStatusElements.length && statusSyncNotice) {
  let syncing = false;

  const refreshApplicationStatuses = async () => {
    if (syncing || document.hidden) return;
    syncing = true;
    try {
      const response = await fetch('/applications/statuses', {
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) throw new Error(`Status refresh failed with ${response.status}.`);
      const payload = await response.json();
      if (!Array.isArray(payload.applications)) throw new Error('Status refresh returned an invalid response.');

      const applications = new Map(payload.applications.map(application => [String(application.id), application]));
      applicationStatusElements.forEach(element => {
        const application = applications.get(element.dataset.applicationId);
        if (!application) return;
        const status = element.querySelector('[data-application-status]');
        const updated = element.querySelector('[data-application-updated]');
        status.textContent = application.status;
        updated.textContent = `${element.dataset.updatedLabel} ${application.updated}`;
      });
      statusSyncNotice.hidden = true;
    } catch (error) {
      statusSyncNotice.hidden = false;
      console.error(error);
    } finally {
      syncing = false;
    }
  };

  window.setInterval(refreshApplicationStatuses, 15000);
  document.addEventListener('visibilitychange', refreshApplicationStatuses);
}
