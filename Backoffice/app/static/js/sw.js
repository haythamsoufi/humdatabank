// Cache version - automatically set from ASSET_VERSION via server-side injection
// IMPORTANT: This is replaced server-side with the actual ASSET_VERSION value
// The server route (/sw.js) injects the version when serving this file
// This ensures users get fresh files after deployment. The old cache will be cleaned up automatically.
const CACHE_VERSION = 'ASSET_VERSION_PLACEHOLDER'; // Replaced server-side with actual ASSET_VERSION
const CACHE_NAME = `ifrc-forms-${CACHE_VERSION}`;
const CACHE_PREFIX = 'ifrc-forms-';

// What this worker does (and deliberately does NOT do):
//  - It only caches same-origin static code/assets (/static/..., plugin /<name>/static/...).
//  - It NEVER stores HTML or any user-data response (public submission view/success pages,
//    CSRF-bearing form pages, assignment forms, admin pages, API calls). Those requests are
//    not intercepted at all, so the browser talks to the network directly.
//  - There is no install-time precache: the former install-time asset lists used bare
//    paths while pages request `?v=<deploy>.<content-hash>` URLs, so the entries never
//    matched. Anything a page actually requests is cached at runtime under its exact URL.
//    With STATIC_CDN_URL set, static files are cross-origin and are not intercepted at all.

function toAbsoluteUrl(pathOrUrl) {
  try {
    return new URL(pathOrUrl, self.location.origin);
  } catch (e) {
    return null;
  }
}

function cacheKeyForUrl(u) {
  // Keep ?v= in the Cache API key. Stripping it used to serve a stale
  // ajax-save.js after deploy: the page asked for ?v=<new> and got the
  // pre-WAF body stored under the bare pathname.
  return new Request(`${u.origin}${u.pathname}${u.search}`);
}

function isCodeAsset(pathname) {
  return /\.(m?js|css)$/i.test(pathname);
}

// `?v=<deploy>.<content-hash>` (see static_url() / static_version.py): the URL changes
// whenever the bytes change, so a cached copy under that exact key can never be stale.
function isVersionedUrl(url) {
  return url.searchParams.has('v');
}

// Plugin static routes follow one shape: /<segment>/static/<path> (for example
// /upr/static/js/x.js, /fdrs/static/css/y.css; see app/assets/plugin_static.py).
// Matching the shape instead of plugin names means a new plugin is covered with no
// change here. Only JS/CSS is handled: those must track the server's bytes. Other
// plugin files (login-gated Excel templates, downloads) are left to the browser.
function isPluginStaticCode(pathname) {
  return /^\/(?:[^/]+\/)+static\/.+\.(?:m?js|css)$/i.test(pathname);
}

// Cache only plain same-origin successes (no opaque / error / partial responses).
function isCacheable(response) {
  return !!response && response.ok && response.status === 200 && response.type !== 'opaque';
}

function isStaticPath(pathname) {
  return pathname.startsWith('/static/') ||
    (pathname.startsWith('/plugins/') && pathname.includes('/static/')) ||
    isPluginStaticCode(pathname);
}

async function putInCache(key, response) {
  try {
    const cache = await caches.open(CACHE_NAME);
    await cache.put(key, response);
  } catch (e) {
    // Quota or storage errors must never break the page.
  }
}

// Network fetch that also refreshes the cache. The cache write is tied to the event
// lifetime (waitUntil) so the worker is not terminated before it finishes.
async function fetchAndStore(event, request, key) {
  const response = await fetch(request, { mode: 'same-origin' });
  if (isCacheable(response)) {
    event.waitUntil(putInCache(key, response.clone()));
  }
  return response;
}

async function respondStaticAsset(event, request, url) {
  const cache = await caches.open(CACHE_NAME);
  const key = cacheKeyForUrl(url);

  // Versioned URL: content-addressed, cache-first. No revalidation needed.
  if (isVersionedUrl(url)) {
    const cached = await cache.match(key);
    if (cached) return cached;
    return fetchAndStore(event, request, key);
  }

  // Unversioned JS/CSS must track file bytes: network-first, cache only as offline fallback.
  // (The HTTP cache is not bypassed: the server's cache headers stay authoritative.)
  if (isCodeAsset(url.pathname)) {
    try {
      return await fetchAndStore(event, request, key);
    } catch (e) {
      const cached = await cache.match(key);
      if (cached) return cached;
      throw e;
    }
  }

  // Unversioned non-code assets (logos, icons): stale-while-revalidate.
  const cached = await cache.match(key);
  const refresh = fetchAndStore(event, request, key).catch(() => null);
  if (cached) {
    event.waitUntil(refresh);
    return cached;
  }
  const fresh = await refresh;
  if (fresh) return fresh;
  throw new TypeError('SW: static asset unavailable offline');
}

// Optional warm-up: the page may send the exact versioned same-origin URLs it wants cached
// (e.g. forms modules for offline use). Anything else is ignored.
async function precacheUrls(cache, urls) {
  const results = await Promise.allSettled(
    (urls || []).slice(0, 100).map(async (url) => {
      const abs = toAbsoluteUrl(url);
      if (!abs || abs.origin !== self.location.origin || !isStaticPath(abs.pathname)) {
        throw new Error(`precache refused: ${url}`);
      }
      const key = cacheKeyForUrl(abs);
      if (isVersionedUrl(abs) && (await cache.match(key))) return;
      const res = await fetch(new Request(abs.href));
      if (!isCacheable(res)) {
        throw new Error(`precache failed: ${url} (${res ? res.status : 'no response'})`);
      }
      await cache.put(key, res);
    })
  );

  const failed = results.filter((r) => r.status === 'rejected');
  if (failed.length) {
    // Do not fail on missing assets or flaky networks.
    console.warn(`SW: precache completed with ${failed.length} failures`);
  }
}

// Remove everything that is not a static asset (older workers cached anonymous submission
// view/success HTML). Used on activate and on logout.
async function purgeUserData() {
  const names = (await caches.keys()).filter((k) => k.startsWith(CACHE_PREFIX));
  await Promise.all(
    names.map(async (name) => {
      const cache = await caches.open(name);
      const requests = await cache.keys();
      await Promise.all(
        requests
          .filter((req) => {
            try {
              return !isStaticPath(new URL(req.url).pathname);
            } catch (e) {
              return true;
            }
          })
          .map((req) => cache.delete(req))
      );
    })
  );
}

self.addEventListener('install', (event) => {
  // Nothing to precache (see header). Activate immediately so fixes ship fast.
  event.waitUntil(Promise.resolve().then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys();
      await Promise.all(
        keys.filter((k) => k.startsWith(CACHE_PREFIX) && k !== CACHE_NAME).map((k) => caches.delete(k))
      );
      await purgeUserData();
      await self.clients.claim();
    })()
  );
});

// Pages talk to the worker with postMessage:
//  - SKIP_WAITING: activate a waiting worker immediately.
//  - PRECACHE_FORMS: optional `urls` (same-origin static URLs) to warm for offline use.
//  - CLEAR_USER_DATA: sent on logout (see js/core/sw-session.js); drops any non-static entries.
self.addEventListener('message', (event) => {
  try {
    const data = event.data || {};
    if (data.type === 'SKIP_WAITING') {
      self.skipWaiting();
    }
    if (data.type === 'PRECACHE_FORMS' && Array.isArray(data.urls)) {
      event.waitUntil(
        (async () => {
          try {
            const cache = await caches.open(CACHE_NAME);
            await precacheUrls(cache, data.urls);
          } catch (e) {
            console.warn('SW: PRECACHE_FORMS failed', e);
          }
        })()
      );
    }
    if (data.type === 'CLEAR_USER_DATA') {
      event.waitUntil(purgeUserData().catch(() => {}));
    }
  } catch (e) {
    // no-op
  }
});

self.addEventListener('fetch', (event) => {
  const { request } = event;
  const url = new URL(request.url);

  // Do not intercept cross-origin requests. If we call fetch() from the Service Worker,
  // the request becomes subject to the document's CSP `connect-src`, which can block
  // otherwise-valid <script>/<link> loads (e.g., CDN scripts or Google Fonts).
  // By not calling respondWith(), the browser handles the request normally.
  if (url.origin !== self.location.origin) {
    return;
  }

  // Only GET is ever handled; HTML navigations, APIs, admin pages, public form / submission
  // pages and every other dynamic route fall through to the browser untouched.
  if (request.method !== 'GET') {
    return;
  }

  // Favicon requests can happen very early and should never break the SW pipeline.
  // If offline and not cached, return an empty icon response instead of throwing.
  if (url.pathname === '/favicon.ico') {
    event.respondWith(
      caches.match(request, { ignoreSearch: true })
        // IMPORTANT: 204 responses must not include a body (even an empty string).
        .then((cached) => cached || new Response(null, { status: 204, headers: { 'Content-Type': 'image/x-icon' } }))
    );
    return;
  }

  if (request.mode === 'navigate') {
    return;
  }

  if (isStaticPath(url.pathname)) {
    event.respondWith(respondStaticAsset(event, request, url));
  }
  // All other requests: do not intercept.
});
