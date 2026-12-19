// AVARA phone: shows the "call" notifications. Nothing is cached or stored here.
self.addEventListener('install', () => self.skipWaiting());

self.addEventListener('push', event => {
  const data = event.data ? event.data.json() : {};
  const ring = data.state === 'ring';
  const actions = ring ? [{action: 'answer', title: 'Answer'}, {action: 'decline', title: 'Decline'}]
    : data.state === 'missed' ? [{action: 'snooze', title: 'Snooze 10 min'}, {action: 'answer', title: 'Call me now'}] : [];
  event.waitUntil(Promise.all([
    self.registration.showNotification(data.title || 'AVARA', {
      body: data.body || '', icon: '/phone-icon.png', tag: 'avara-' + data.call, renotify: ring, requireInteraction: ring,
      vibrate: ring ? [600, 300, 600, 300, 600] : [200], actions, data}),
    // an AVARA page that is already open shows the incoming call itself
    ring && clients.matchAll({type: 'window', includeUncontrolled: true}).then(open => open
      .filter(w => new URL(w.url).pathname === '/phone').forEach(w => w.postMessage({call: data.call, do: 'show'})))]));
});

self.addEventListener('notificationclick', event => {
  const data = event.notification.data || {};
  event.notification.close();
  if (data.state === 'plain') return;
  const act = event.action || (data.state === 'ring' ? 'show' : 'missed');
  const url = '/phone#call=' + data.call + '&do=' + act;
  event.waitUntil(clients.matchAll({type: 'window', includeUncontrolled: true}).then(open => {
    const page = open.find(w => new URL(w.url).pathname === '/phone');
    if (!page) return clients.openWindow(url);
    page.postMessage({call: data.call, do: act});
    return page.focus();
  }));
});
