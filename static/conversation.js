(() => {
  const list = document.querySelector('[data-chat-messages]');
  if (!list) return;

  let lastId = Number(list.dataset.lastId || 0);
  const render = (message) => {
    const item = document.createElement('article');
    item.className = `chat-message${message.is_mine ? ' mine' : ''}`;
    item.dataset.messageId = String(message.id);

    const sender = document.createElement('p');
    sender.className = 'chat-sender';
    sender.textContent = message.sender;
    const body = document.createElement('p');
    body.className = 'chat-message-body';
    body.textContent = message.body;
    const time = document.createElement('time');
    time.textContent = message.created_at;
    item.append(sender, body, time);
    list.querySelector('[data-chat-empty]')?.remove();
    list.append(item);
  };

  const poll = async () => {
    try {
      const response = await fetch(`${list.dataset.updatesUrl}?after=${lastId}`, {
        headers: { Accept: 'application/json' },
        cache: 'no-store',
      });
      if (!response.ok) return;
      const payload = await response.json();
      for (const message of payload.messages) {
        render(message);
        lastId = Math.max(lastId, message.id);
      }
    } catch (error) {
      console.error('Unable to refresh chat messages:', error);
    }
  };

  window.setInterval(poll, 5000);
})();
