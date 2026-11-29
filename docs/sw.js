// Wishlist service worker: shows price alerts pushed by the GitHub price check.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", e => e.waitUntil(self.clients.claim()));

self.addEventListener("push", event => {
  let msg = {};
  try { msg = event.data ? event.data.json() : {}; } catch { msg = {body: event.data && event.data.text()}; }
  const title = msg.title || "Wishlist";
  event.waitUntil(self.registration.showNotification(title, {
    body: msg.body || "",
    icon: "icon-192.png",
    badge: "badge.png",
    tag: title,            // same game again replaces the old alert instead of stacking
    renotify: true,
    data: {url: msg.url || "./"},
    actions: msg.url ? [{action: "open", title: "Open store page"}] : [],
  }));
});

self.addEventListener("notificationclick", event => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || "./";
  event.waitUntil(self.clients.openWindow(url));
});
