/* Claqo — service worker della postazione firma (v3.5.0-alpha.172.319).
   Servito da /public/sign-station/sw.js (scope /public/sign-station/).
   Riceve la notifica "bolla da firmare" e, al tocco, apre la pagina di firma. */
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));

self.addEventListener('push', e => {
  let d = {};
  try { d = e.data ? e.data.json() : {}; } catch (_) { d = { title: e.data && e.data.text() }; }
  const url = d.url || '/public/sign-station/';
  e.waitUntil((async () => {
    // pagina già aperta: la avvisa subito (polling più rapido)
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    wins.forEach(w => w.postMessage({ type: 'sign-request', url }));
    await self.registration.showNotification(d.title || 'Claqo', {
      body: d.body || '', tag: d.tag || 'claqo-sign', renotify: true, requireInteraction: true,
      icon: '/static/icons/icon-192.png', badge: '/static/icons/icon-192.png', data: { url },
    });
  })());
});

self.addEventListener('notificationclick', e => {
  e.notification.close();
  const url = (e.notification.data && e.notification.data.url) || '/public/sign-station/';
  e.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const w of wins) {
      if (new URL(w.url).pathname.startsWith('/public/sign-station/')) {
        try { await w.navigate(url); } catch (_) {}
        return w.focus();
      }
    }
    return self.clients.openWindow(url);
  })());
});
