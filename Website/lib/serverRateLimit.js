// lib/serverRateLimit.js
// Per-client-IP rate limit for the Website's server routes that call the Backoffice with the
// server API key (/api/backoffice/*, /api/data, ...). Without it every anonymous visitor shares
// the one key's Backoffice rate-limit bucket, so a single client can exhaust it for everybody.
//
// In-memory fixed window: per Node process, which is enough to blunt abuse of a single instance.
// Run a shared limiter (CDN/WAF rule) in front for multi-instance deployments.
//
// CommonJS so it can be unit-tested with `node --test` without a bundler.

const DEFAULT_LIMIT_PER_MINUTE = 120;
const WINDOW_MS = 60 * 1000;
const MAX_TRACKED_CLIENTS = 10000;

function limitPerMinute() {
  const configured = parseInt(process.env.WEBSITE_PROXY_RATE_LIMIT_PER_MIN || '', 10);
  return Number.isFinite(configured) && configured > 0 ? configured : DEFAULT_LIMIT_PER_MINUTE;
}

/**
 * Client IP for rate limiting.
 *
 * Forwarded headers (`Fly-Client-IP`, `X-Forwarded-For`) are only honoured when
 * WEBSITE_TRUST_PROXY_HEADERS=true (the app sits behind a proxy that sets them); then the LAST
 * X-Forwarded-For entry (added by the nearest trusted proxy) is used, not the first one, which a
 * client can spoof. Otherwise the socket address is used.
 */
function getClientIp(req) {
  const headers = (req && req.headers) || {};
  if (String(process.env.WEBSITE_TRUST_PROXY_HEADERS || '').toLowerCase() === 'true') {
    const fly = String(headers['fly-client-ip'] || '').trim();
    if (fly) return fly;
    const forwarded = String(headers['x-forwarded-for'] || '').split(',').map((part) => part.trim()).filter(Boolean);
    if (forwarded.length) return forwarded[forwarded.length - 1];
  }
  return (req && req.socket && req.socket.remoteAddress) || 'unknown';
}

const buckets = new Map(); // `${name}|${ip}` -> { count, resetAt }

function prune(now) {
  if (buckets.size < MAX_TRACKED_CLIENTS) return;
  for (const [key, bucket] of buckets) {
    if (bucket.resetAt <= now) buckets.delete(key);
  }
  // Still full of live buckets: drop the oldest entries so memory stays bounded.
  while (buckets.size >= MAX_TRACKED_CLIENTS) {
    buckets.delete(buckets.keys().next().value);
  }
}

/**
 * Count one request for this client.
 * @returns {{ allowed: boolean, limit: number, remaining: number, retryAfter: number }}
 */
function consume(req, name = 'proxy', { limit = limitPerMinute(), now = Date.now() } = {}) {
  const key = `${name}|${getClientIp(req)}`;
  let bucket = buckets.get(key);
  if (!bucket || bucket.resetAt <= now) {
    prune(now);
    bucket = { count: 0, resetAt: now + WINDOW_MS };
    buckets.set(key, bucket);
  }
  bucket.count += 1;
  const retryAfter = Math.max(1, Math.ceil((bucket.resetAt - now) / 1000));
  return {
    allowed: bucket.count <= limit,
    limit,
    remaining: Math.max(0, limit - bucket.count),
    retryAfter,
  };
}

/**
 * Wrap a Next.js API handler. Over the limit it answers 429 with a `Retry-After` header and the
 * same body shape as the Backoffice (`error`, `retry_after`) and never reaches the handler.
 */
function withRateLimit(handler, name = 'proxy', options = {}) {
  return async function rateLimited(req, res) {
    const result = consume(req, name, options);
    res.setHeader('RateLimit-Limit', String(result.limit));
    res.setHeader('RateLimit-Remaining', String(result.remaining));
    if (!result.allowed) {
      res.setHeader('Retry-After', String(result.retryAfter));
      return res.status(429).json({
        error: 'Too many requests. Please slow down.',
        error_code: 'RATE_LIMIT_EXCEEDED',
        retry_after: result.retryAfter,
      });
    }
    return handler(req, res);
  };
}

function resetForTests() {
  buckets.clear();
}

module.exports = { getClientIp, consume, withRateLimit, resetForTests, DEFAULT_LIMIT_PER_MINUTE };
