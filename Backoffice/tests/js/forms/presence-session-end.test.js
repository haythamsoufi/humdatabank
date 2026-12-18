/**
 * presence.js stops polling once the session is gone instead of posting forever.
 *
 * Seen locally: a tab left open past session expiry sent
 * POST /api/forms/presence/assignment/<id>/sync every few seconds, each one rejected
 * with a CSRF 400 while the CSRF refresh itself got a 401.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';

const SYNC_URL = '/api/forms/presence/assignment/4771/sync';

function response({ status = 200, body = '' } = {}) {
  const make = () => ({
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => null },
    text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
    json: async () => (typeof body === 'string' ? JSON.parse(body || '{}') : body),
  });
  const res = make();
  res.clone = make;
  return res;
}

function syncCalls() {
  return fetch.mock.calls.filter(([url]) => url === SYNC_URL).length;
}

async function loadPresence() {
  window.__ifrcPresenceInit = {};
  vi.resetModules();
  await import('../../../app/static/js/forms/modules/presence.js');
  // Let the first sync() and its response handling finish (the next poll is 30 s away).
  await vi.advanceTimersByTimeAsync(100);
}

describe('presence session end', () => {
  // Each test loads a fresh presence.js; drop the previous instance's document listeners so a
  // still-polling instance from an earlier test cannot react to this test's events.
  const documentListeners = [];

  beforeEach(() => {
    const addListener = document.addEventListener.bind(document);
    vi.spyOn(document, 'addEventListener').mockImplementation((type, listener, options) => {
      documentListeners.push([type, listener, options]);
      addListener(type, listener, options);
    });
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-01-01T12:00:00.000Z'));
    document.head.innerHTML = '<meta name="csrf-token" content="tok">';
    document.body.innerHTML = '<div id="presence-bar" data-aes-id="4771"></div>';
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    vi.stubGlobal('fetch', vi.fn());
    window.getFetch = undefined;
    window.getCSRFToken = undefined;
  });

  afterEach(() => {
    vi.restoreAllMocks();
    documentListeners.splice(0).forEach(([type, listener, options]) => {
      document.removeEventListener(type, listener, options);
    });
    vi.useRealTimers();
    vi.unstubAllGlobals();
    delete window.refreshCSRFToken;
    delete window.__ifrcPresenceInit;
    document.body.innerHTML = '';
    document.head.innerHTML = '';
  });

  it('stops after a 401 and never polls again', async () => {
    fetch.mockResolvedValue(response({ status: 401 }));

    await loadPresence();
    expect(syncCalls()).toBe(1);

    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);

    expect(syncCalls()).toBe(1);
    expect(document.getElementById('presence-bar').style.display).toBe('none');
  });

  it('stops when a CSRF rejection cannot be refreshed (session expired)', async () => {
    fetch.mockResolvedValue(response({ status: 400, body: 'The CSRF session token is missing.' }));
    window.refreshCSRFToken = vi.fn().mockResolvedValue(null);

    await loadPresence();
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);

    expect(window.refreshCSRFToken).toHaveBeenCalledTimes(1);
    expect(syncCalls()).toBe(1);
  });

  it('gives up after repeated CSRF rejections even when the refresh returns a token', async () => {
    fetch.mockResolvedValue(response({ status: 400, body: 'The CSRF tokens do not match.' }));
    window.refreshCSRFToken = vi.fn().mockResolvedValue('fresh');

    await loadPresence();
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);

    expect(syncCalls()).toBe(3);
  });

  it('keeps polling after one stale-token rejection that a refresh fixes', async () => {
    fetch
      .mockResolvedValueOnce(response({ status: 400, body: 'The CSRF tokens do not match.' }))
      .mockResolvedValue(response({ status: 200, body: { users: [] } }));
    window.refreshCSRFToken = vi.fn().mockResolvedValue('fresh');

    await loadPresence();
    await vi.advanceTimersByTimeAsync(2 * 60 * 1000);

    expect(syncCalls()).toBeGreaterThan(1);
  });

  it('does not restart when the tab becomes visible again after the session ended', async () => {
    fetch.mockResolvedValue(response({ status: 401 }));

    await loadPresence();
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(10 * 60 * 1000);

    expect(syncCalls()).toBe(1);
  });
});
