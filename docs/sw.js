// Wishlist service worker: shows price alerts pushed by the GitHub price check, and keeps this
// phone's push subscription registered when Chrome replaces it.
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

// ---------------------------------------------------------------- subscription renewal
// Chrome sometimes swaps a push subscription for a new one. Without this, the old one stops working,
// the price check removes it, and notifications look "turned off". Here we subscribe again and update
// the phone list on GitHub straight away (using the key the app saved on this phone).
function idb(op, key, value) {
  return new Promise((resolve, reject) => {
    const open = indexedDB.open("wishlist", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("kv");
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const tx = open.result.transaction("kv", op === "get" ? "readonly" : "readwrite");
      const req = op === "get" ? tx.objectStore("kv").get(key) : tx.objectStore("kv").put(value, key);
      req.onsuccess = () => resolve(req.result);
      req.onerror = () => reject(req.error);
    };
  });
}
function keyBytes(b64) {
  const s = atob((b64 + "===".slice((b64.length + 3) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(s, c => c.charCodeAt(0));
}
const b64dec = s => new TextDecoder().decode(Uint8Array.from(atob(s.replace(/\s/g, "")), c => c.charCodeAt(0)));
const b64enc = s => { let x = ""; for (const c of new TextEncoder().encode(s)) x += String.fromCharCode(c); return btoa(x); };

async function registerSubscription(sub, oldEndpoint) {
  const [token, cfg] = await Promise.all([idb("get", "token"), fetch("config.json", {cache: "no-store"}).then(r => r.json())]);
  if (!token) return;
  const j = sub.toJSON(), api = `https://api.github.com/repos/${cfg.repo}/contents/data/subscribers.json`;
  const headers = {Authorization: "Bearer " + token, Accept: "application/vnd.github+json", "Content-Type": "application/json"};
  for (let attempt = 0; attempt < 4; attempt++) {
    let data = {}, sha;
    const r = await fetch(api, {headers, cache: "no-store"});
    if (r.ok) { const f = await r.json(); data = JSON.parse(b64dec(f.content)); sha = f.sha; }
    data.subscriptions = (data.subscriptions || []).filter(s => s.endpoint !== j.endpoint && s.endpoint !== oldEndpoint);
    data.subscriptions.push({endpoint: j.endpoint, keys: j.keys, added: new Date().toISOString()});
    const put = await fetch(api, {method: "PUT", headers, body: JSON.stringify({
      message: "Renew a phone's notification subscription", content: b64enc(JSON.stringify(data, null, 1) + "\n"), ...(sha ? {sha} : {})})});
    if (put.ok) { await idb("put", "endpoint", j.endpoint); return; }
    if (![409, 422].includes(put.status)) return;
    await new Promise(res => setTimeout(res, 1500));
  }
}

self.addEventListener("pushsubscriptionchange", event => {
  event.waitUntil((async () => {
    let sub = event.newSubscription;
    if (!sub) {
      const cfg = await fetch("config.json", {cache: "no-store"}).then(r => r.json());
      sub = await self.registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: keyBytes(cfg.vapidPublicKey)});
    }
    await registerSubscription(sub, event.oldSubscription && event.oldSubscription.endpoint);
  })().catch(() => {}));
});
