// Trench pump service worker: shows push alerts, nothing is cached so the dashboard is always live.
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', () => {});
self.addEventListener('push', e => {
  let d = {title: 'Trench pump', body: ''};
  try { d = Object.assign(d, e.data.json()); } catch (_) {}
  e.waitUntil(self.registration.showNotification(d.title, {body: d.body, icon: '/pwa/icon-192.png', badge: '/pwa/icon-192.png', tag: d.tag || 'pump', renotify: true, data: {url: '/'}}));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({type: 'window', includeUncontrolled: true}).then(l => l.length ? l[0].focus() : self.clients.openWindow('/')));
});
