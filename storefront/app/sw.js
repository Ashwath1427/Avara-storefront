// The app's own screens open without internet. Nothing personal is ever kept here: /api/ always goes to the server.
const CACHE = 'avara-app-1';
const SHELL = ['/app/', '/app/app.css', '/app/app.js', '/app/manifest.webmanifest', '/site3d/theme.css?v=1',
  '/site3d/avara-assets/avara-doomsday-192.png', '/site3d/avara-assets/avara-wordmark.svg'];
self.addEventListener('install', event => event.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting())));
self.addEventListener('activate', event => event.waitUntil(caches.keys()
  .then(keys => Promise.all(keys.filter(k => k.startsWith('avara-app-') && k !== CACHE).map(k => caches.delete(k))))
  .then(() => self.clients.claim())));
self.addEventListener('fetch', event => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET' || url.origin !== location.origin || !SHELL.includes(url.pathname + url.search)) return;
  event.respondWith(fetch(event.request).then(fresh => {   // newest first, so an update never needs a reinstall
    if (fresh.ok) { const copy = fresh.clone(); event.waitUntil(caches.open(CACHE).then(c => c.put(event.request, copy))); }
    return fresh;
  }).catch(() => caches.match(event.request)));
});
