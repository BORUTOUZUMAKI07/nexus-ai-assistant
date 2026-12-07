/* Nexus AI service worker (safe/minimal PWA).
 * - Precache offline fallback + core static assets.
 * - Cache-first for versioned/static assets only.
 * - Network-first for navigations with offline fallback.
 * - Network-only for /api/*, non-GET, and dynamic/RSC requests.
 */
const VERSION = "nexus-pwa-v1";
const STATIC_CACHE = `${VERSION}-static`;
const OFFLINE_URL = "/offline";
const PRECACHE_URLS = [
  OFFLINE_URL,
  "/manifest.webmanifest",
  "/icon.svg",
  "/nexus-logo.svg",
  "/icons/icon-192x192.png",
  "/icons/icon-512x512.png",
  "/icons/maskable-192x192.png",
  "/icons/maskable-512x512.png",
  "/icons/apple-touch-icon.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(STATIC_CACHE);
      await cache.addAll(PRECACHE_URLS.map((url) => new Request(url, { cache: "reload" })));
    })()
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys
          .filter((key) => key.startsWith("nexus-pwa-") && key !== STATIC_CACHE)
          .map((key) => caches.delete(key))
      );
      await self.clients.claim();
    })()
  );
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "SKIP_WAITING") {
    self.skipWaiting();
  }
});

function isStaticAsset(url) {
  if (url.origin !== self.location.origin) return false;
  const p = url.pathname;
  return (
    p.startsWith("/_next/static/") ||
    p.startsWith("/icons/") ||
    p === "/nexus-logo.svg" ||
    p === "/icon.svg" ||
    p === "/favicon.ico" ||
    p === "/manifest.webmanifest" ||
    /\.(?:css|js|woff2?|ttf|otf|png|jpg|jpeg|gif|webp|avif|svg|ico)$/i.test(p)
  );
}

function isApiRequest(url) {
  return url.origin === self.location.origin && url.pathname.startsWith("/api/");
}

function isDynamicDataRequest(request, url) {
  if (url.origin !== self.location.origin) return true;
  if (request.method !== "GET") return true;
  if (isApiRequest(url)) return true;
  // Next.js App Router RSC/prefetch/data requests must not be cached.
  if (url.searchParams.has("_rsc")) return true;
  const headers = request.headers;
  if (headers.get("RSC") === "1") return true;
  if (headers.get("Next-Router-Prefetch")) return true;
  if (headers.get("Next-Router-State-Tree")) return true;
  if (headers.get("purpose") === "prefetch") return true;
  return false;
}

async function networkFirstNavigation(request) {
  try {
    const response = await fetch(request);
    // Only cache successful same-origin navigations? No - avoid caching private pages.
    // We intentionally do not cache navigations except offline fallback.
    return response;
  } catch (_err) {
    const cache = await caches.open(STATIC_CACHE);
    const offline = await cache.match(OFFLINE_URL, { ignoreSearch: true });
    if (offline) return offline;
    return new Response("Offline", {
      status: 503,
      headers: { "Content-Type": "text/plain; charset=utf-8" },
    });
  }
}

async function cacheFirstStatic(request) {
  const cache = await caches.open(STATIC_CACHE);
  const cached = await cache.match(request, { ignoreSearch: false });
  if (cached) return cached;
  const response = await fetch(request);
  if (response && response.ok && (response.type === "basic" || response.type === "cors")) {
    cache.put(request, response.clone());
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;

  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (isApiRequest(url)) return;

  if (request.mode === "navigate") {
    event.respondWith(networkFirstNavigation(request));
    return;
  }

  if (isDynamicDataRequest(request, url)) {
    return; // network default
  }

  if (isStaticAsset(url)) {
    event.respondWith(cacheFirstStatic(request));
  }
});
