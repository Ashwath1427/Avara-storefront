// AVARA phone during the pause: a notification that was already on its way shows no private text, and a tap opens the pause page.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('push', event => event.waitUntil(self.registration.showNotification('AVARA',
  {body: 'Phone calls and phone notifications are paused for now.', icon: '/phone-icon.png', tag: 'avara-paused'})));
self.addEventListener('notificationclick', event => { event.notification.close(); event.waitUntil(clients.openWindow('/phone')); });
