// tachi offline support.
// - The app itself (page, icons) is cached so it opens with no connection.
// - Downloaded chapters (their page list and images) live in the "dl" cache, written by the app.
// - Library, title and chapter data are network-first, falling back to the last copy seen.
// Cache keys never include the access key, so a new link or device doesn't break them.
const SHELL = "shell-v3", API = "api-v1", COVERS = "covers-v2", DL = "dl";
const SHELL_FILES = ["/", "/manifest.webmanifest", "/icon.svg", "/apple-touch-icon.png"];
const API_CACHED = ["/api/home", "/api/manga", "/api/chapter", "/api/feed", "/api/bookmarks", "/api/details"];

function cacheKey(url) {
  const u = new URL(url, self.location.origin);
  u.searchParams.delete("key");
  u.searchParams.delete("r");
  if (u.pathname === "/api/chapter") u.searchParams.delete("resume");
  if (u.pathname === "/api/manga") u.searchParams.delete("fresh");
  u.searchParams.sort();
  return u.pathname + (u.searchParams.toString() ? "?" + u.searchParams : "");
}

self.addEventListener("install", e => {
  e.waitUntil(caches.open(SHELL).then(c => c.addAll(SHELL_FILES)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(
    keys.filter(k => (k.startsWith("shell-") && k !== SHELL) || (k.startsWith("covers-") && k !== COVERS)).map(k => caches.delete(k)))).then(() => self.clients.claim()));
});

const offlineJson = () => new Response(JSON.stringify({ error: "offline", offline: true }),
  { status: 503, headers: { "Content-Type": "application/json" } });

// away from home the computer's address can hang for a minute before failing: give up early when
// there's a saved copy to show instead
function fetchWithin(req, ms) {
  if (!ms) return fetch(req);
  return Promise.race([fetch(req), new Promise((_, no) => setTimeout(() => no(new Error("timeout")), ms))]);
}
function fromCache(hit) {
  const headers = new Headers(hit.headers);
  headers.set("X-Tachi-Cache", "1");  // tells the app it's looking at saved data
  return hit.blob().then(b => new Response(b, { status: hit.status, headers }));
}

async function networkFirst(req, cacheName) {
  const key = cacheKey(req.url);
  const hit = await caches.match(key);  // any cache: downloads included
  try {
    // title and chapter lists can take a few seconds to come from the site, so wait longer for those
    const slow = /^\/api\/(manga|chapter)$/.test(new URL(req.url).pathname);
    const res = await fetchWithin(req, hit ? (slow ? 9000 : 4000) : 0);
    if (res.ok) (await caches.open(cacheName)).put(key, res.clone());
    return res;
  } catch (err) {
    return hit ? fromCache(hit) : offlineJson();
  }
}

async function cacheFirst(req, storeIn) {
  const key = cacheKey(req.url);
  const hit = await caches.match(key);
  if (hit) return hit;
  const res = await fetch(req);
  if (res.ok && storeIn) (await caches.open(storeIn)).put(key, res.clone());
  return res;
}

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (req.mode === "navigate") {
    e.respondWith(fetchWithin(req, 4000).then(res => {
      if (res.ok) { const copy = res.clone(); caches.open(SHELL).then(c => c.put("/", copy)); }
      return res;
    }).catch(async () => (await caches.match("/")) || Response.error()));
    return;
  }
  if (SHELL_FILES.includes(url.pathname) && url.pathname !== "/") return e.respondWith(cacheFirst(req, SHELL));
  if (url.pathname.startsWith("/img/")) return e.respondWith(cacheFirst(req, null));
  if (url.pathname === "/cover") return e.respondWith(cacheFirst(req, COVERS));
  if (API_CACHED.includes(url.pathname)) return e.respondWith(networkFirst(req, API));
});
