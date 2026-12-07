// Offline tests for the server-only API key helper and the per-IP rate limiter.
// Run: node --test lib/serverSecurity.test.js
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const {
  ENV_NAME,
  peekBackofficeApiKey,
  getBackofficeApiKey,
  backofficeAuthHeaders,
} = require('./serverApiKey');
const { consume, getClientIp, withRateLimit, resetForTests } = require('./serverRateLimit');

function withEnv(vars, fn) {
  const saved = {};
  for (const name of Object.keys(vars)) {
    saved[name] = process.env[name];
    if (vars[name] === undefined) delete process.env[name];
    else process.env[name] = vars[name];
  }
  try {
    return fn();
  } finally {
    for (const name of Object.keys(saved)) {
      if (saved[name] === undefined) delete process.env[name];
      else process.env[name] = saved[name];
    }
  }
}

test('missing key throws and has no fallback value', () => {
  withEnv({ [ENV_NAME]: undefined, NEXT_PUBLIC_API_KEY: 'leaked', API_KEY: 'leaked' }, () => {
    assert.equal(peekBackofficeApiKey(), '');
    assert.throws(() => getBackofficeApiKey(), /BACKOFFICE_API_KEY is not set/);
    assert.throws(() => backofficeAuthHeaders(), /BACKOFFICE_API_KEY is not set/);
  });
});

test('key is read only from BACKOFFICE_API_KEY and a Bearer prefix is stripped', () => {
  withEnv({ [ENV_NAME]: 'Bearer abc123 ' }, () => {
    assert.equal(getBackofficeApiKey(), 'abc123');
    assert.equal(backofficeAuthHeaders().Authorization, 'Bearer abc123');
  });
});

test('no source file reads the key from a NEXT_PUBLIC variable or hard-codes the old default', () => {
  const root = path.join(__dirname, '..');
  const skipDirs = new Set(['node_modules', '.next', 'data', 'public']);
  const offenders = [];
  const self = path.join(__dirname, 'serverSecurity.test.js');
  (function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (skipDirs.has(entry.name)) continue;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) walk(full);
      else if (/\.(js|mjs|jsx|ts|tsx)$/.test(entry.name) && full !== self) {
        const text = fs.readFileSync(full, 'utf8');
        if (/NEXT_PUBLIC_API_KEY|databank2026/.test(text)) offenders.push(path.relative(root, full));
      }
    }
  })(root);
  assert.deepEqual(offenders, []);
});

test('rate limiter blocks after the limit and resets in the next window', () => {
  resetForTests();
  const req = { headers: {}, socket: { remoteAddress: '10.0.0.1' } };
  const now = 1_000_000;
  for (let i = 0; i < 3; i += 1) {
    assert.equal(consume(req, 't', { limit: 3, now }).allowed, true);
  }
  const blocked = consume(req, 't', { limit: 3, now });
  assert.equal(blocked.allowed, false);
  assert.ok(blocked.retryAfter >= 1);
  assert.equal(consume(req, 't', { limit: 3, now: now + 61_000 }).allowed, true);
});

test('rate limiter is per client IP', () => {
  resetForTests();
  const a = { headers: {}, socket: { remoteAddress: '10.0.0.1' } };
  const b = { headers: {}, socket: { remoteAddress: '10.0.0.2' } };
  assert.equal(consume(a, 't', { limit: 1, now: 5 }).allowed, true);
  assert.equal(consume(a, 't', { limit: 1, now: 5 }).allowed, false);
  assert.equal(consume(b, 't', { limit: 1, now: 5 }).allowed, true);
});

test('forwarded headers are ignored unless proxy headers are trusted', () => {
  const req = {
    headers: { 'x-forwarded-for': '1.1.1.1, 2.2.2.2', 'fly-client-ip': '9.9.9.9' },
    socket: { remoteAddress: '10.0.0.1' },
  };
  withEnv({ WEBSITE_TRUST_PROXY_HEADERS: undefined }, () => {
    assert.equal(getClientIp(req), '10.0.0.1');
  });
  withEnv({ WEBSITE_TRUST_PROXY_HEADERS: 'true' }, () => {
    assert.equal(getClientIp(req), '9.9.9.9');
    assert.equal(getClientIp({ headers: { 'x-forwarded-for': '1.1.1.1, 2.2.2.2' } }), '2.2.2.2');
  });
});

test('withRateLimit answers 429 with Retry-After and skips the handler', async () => {
  resetForTests();
  const headers = {};
  const res = {
    setHeader: (k, v) => { headers[k] = v; },
    status(code) { this.statusCode = code; return this; },
    json(body) { this.body = body; return this; },
  };
  let calls = 0;
  const handler = withRateLimit(async () => { calls += 1; }, 'wrap', { limit: 1 });
  const req = { headers: {}, socket: { remoteAddress: '10.0.0.9' } };
  await handler(req, res);
  await handler(req, res);
  assert.equal(calls, 1);
  assert.equal(res.statusCode, 429);
  assert.ok(Number(headers['Retry-After']) >= 1);
  assert.equal(res.body.error_code, 'RATE_LIMIT_EXCEEDED');
  assert.equal(res.body.retry_after, Number(headers['Retry-After']));
});
