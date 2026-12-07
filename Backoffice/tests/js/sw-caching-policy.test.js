/**
 * Service worker caching policy (FE-12/13/14/25).
 *
 *  - ?v= static URLs are content-addressed: cache-first, no blanket `cache: 'reload'`.
 *  - HTML / user-data pages (public submission view/success, forms, admin) are never
 *    intercepted or stored.
 *  - CLEAR_USER_DATA (sent on logout) removes non-static entries.
 *  - cache writes are tied to event.waitUntil; no production console.log.
 */
import { describe, it, expect } from 'vitest';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const SW_SOURCE = fs.readFileSync(path.join(ROOT, 'app/static/js/sw.js'), 'utf8');
const ORIGIN = 'https://databank.example';
const CACHE = 'ifrc-forms-ASSET_VERSION_PLACEHOLDER';

function loadServiceWorker(fetchImpl) {
  const stores = new Map();
  const keyOf = (request) => (typeof request === 'string' ? request : request.url);
  const bucket = (name) => {
    if (!stores.has(name)) stores.set(name, new Map());
    const store = stores.get(name);
    return {
      async match(request) {
        return store.get(keyOf(request));
      },
      async put(request, response) {
        store.set(keyOf(request), response);
      },
      async delete(request) {
        return store.delete(keyOf(request));
      },
      async keys() {
        return [...store.keys()].map((url) => new Request(url));
      },
    };
  };
  const caches = {
    stores,
    async open(name) {
      return bucket(name);
    },
    async keys() {
      return [...stores.keys()];
    },
    async delete(name) {
      return stores.delete(name);
    },
    async match() {
      return undefined;
    },
  };
  const listeners = {};
  const self = {
    location: { origin: ORIGIN },
    addEventListener(type, handler) {
      (listeners[type] ||= []).push(handler);
    },
    skipWaiting: () => {},
    clients: { claim: async () => {} },
  };
  vm.runInNewContext(
    SW_SOURCE,
    { self, caches, fetch: fetchImpl, URL, Request, Response, console, location: self.location },
    { filename: 'sw.js' },
  );
  return { listeners, caches };
}

async function dispatchFetch(listeners, url, init = {}) {
  let pending;
  const lifetime = [];
  const event = {
    request: new Request(url, { method: 'GET', mode: 'cors', ...init }),
    respondWith(value) {
      pending = Promise.resolve(value);
    },
    waitUntil(value) {
      lifetime.push(Promise.resolve(value));
    },
  };
  for (const handler of listeners.fetch || []) handler(event);
  if (!pending) return { intercepted: false, response: null, lifetime };
  const response = await pending;
  await Promise.all(lifetime);
  return { intercepted: true, response, lifetime };
}

async function dispatchMessage(listeners, data) {
  const lifetime = [];
  const event = { data, waitUntil: (p) => lifetime.push(Promise.resolve(p)) };
  for (const handler of listeners.message || []) handler(event);
  await Promise.all(lifetime);
}

describe('service worker caching policy', () => {
  it('serves a versioned static file from cache without hitting the network', async () => {
    let calls = 0;
    const { listeners, caches } = loadServiceWorker(async () => {
      calls += 1;
      return new Response('NETWORK', { status: 200 });
    });
    const cache = await caches.open(CACHE);
    const url = `${ORIGIN}/static/js/core/layout.js?v=d1.abc`;
    await cache.put(new Request(url), new Response('CACHED', { status: 200 }));
    const { response } = await dispatchFetch(listeners, url);
    expect(await response.text()).toBe('CACHED');
    expect(calls).toBe(0);
  });

  it('stores a versioned miss under its exact ?v= key via waitUntil', async () => {
    const { listeners, caches } = loadServiceWorker(async () => new Response('NEW', { status: 200 }));
    const url = `${ORIGIN}/static/css/layout.css?v=d1.abc`;
    const { response, lifetime } = await dispatchFetch(listeners, url);
    expect(await response.text()).toBe('NEW');
    expect(lifetime.length).toBeGreaterThan(0);
    const cache = await caches.open(CACHE);
    expect(await (await cache.match(url)).text()).toBe('NEW');
  });

  it('does not cache non-200 responses', async () => {
    const { listeners, caches } = loadServiceWorker(async () => new Response('nope', { status: 404 }));
    const url = `${ORIGIN}/static/js/missing.js?v=d1.abc`;
    await dispatchFetch(listeners, url);
    const cache = await caches.open(CACHE);
    expect(await cache.match(url)).toBeUndefined();
  });

  it.each([
    '/forms/public-submission/12/view',
    '/forms/public-submission/12/success',
    '/forms/public-submission/12/edit',
    '/forms/public/0f8fad5b-d9cb-469f-a165-70867728950e',
    '/public_submission_success/12',
    '/forms/assignment/55',
    '/admin/users',
    '/api/v1/csrf-token',
  ])('never intercepts %s', async (pathname) => {
    let calls = 0;
    const { listeners } = loadServiceWorker(async () => {
      calls += 1;
      return new Response('x', { status: 200 });
    });
    const { intercepted } = await dispatchFetch(listeners, `${ORIGIN}${pathname}`);
    expect(intercepted).toBe(false);
    expect(calls).toBe(0);
  });

  it('CLEAR_USER_DATA removes non-static entries and keeps static assets', async () => {
    const { listeners, caches } = loadServiceWorker(async () => new Response('x'));
    const cache = await caches.open(CACHE);
    const html = `${ORIGIN}/forms/public-submission/12/view`;
    const asset = `${ORIGIN}/static/js/core/layout.js?v=d1.abc`;
    await cache.put(new Request(html), new Response('<html>user data</html>'));
    await cache.put(new Request(asset), new Response('js'));
    await dispatchMessage(listeners, { type: 'CLEAR_USER_DATA' });
    expect(await cache.match(html)).toBeUndefined();
    expect(await cache.match(asset)).toBeDefined();
  });

  it('activate purges previously stored HTML', async () => {
    const { listeners, caches } = loadServiceWorker(async () => new Response('x'));
    const cache = await caches.open(CACHE);
    const html = `${ORIGIN}/forms/public-submission/9/success`;
    await cache.put(new Request(html), new Response('<html>old</html>'));
    const lifetime = [];
    for (const h of listeners.activate || []) h({ waitUntil: (p) => lifetime.push(p) });
    await Promise.all(lifetime);
    expect(await cache.match(html)).toBeUndefined();
  });

  it('source has no blanket cache reload, no console.log and no bare cache.put', () => {
    expect(SW_SOURCE).not.toMatch(/cache:\s*['"]reload['"]/);
    expect(SW_SOURCE).not.toMatch(/console\.log\(/);
    expect(SW_SOURCE).not.toMatch(/CORE_ASSETS|FORMS_ASSETS/);
  });
});
