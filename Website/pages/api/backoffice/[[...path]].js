// pages/api/backoffice/[[...path]].js
// Same-origin proxy to selected Backoffice /api/v1/* read endpoints (avoids CORS for form-items,
// indicator-bank, etc.).
//
// This route is reachable by anyone who can reach the Website, and it adds the server's API key.
// Only the read-only paths below are forwarded; everything else is refused, so the key's other
// permissions (submissions, users, suggestions, ...) are never reachable through the proxy.

import { backofficeAuthHeaders } from '../../../lib/serverApiKey';
import { withRateLimit } from '../../../lib/serverRateLimit';

// Per-client-IP limit (WEBSITE_PROXY_RATE_LIMIT_PER_MIN, default 120/min): every visitor shares this
// route's one server API key, so without it one client can exhaust the key's Backoffice bucket.

const BACKOFFICE_URL = (process.env.NEXT_PUBLIC_API_URL || process.env.INTERNAL_API_URL || 'http://localhost:5000').replace(/\/$/, '');
// The key is server-only (BACKOFFICE_API_KEY, no fallback); a missing key fails the request loudly.

// First path segment -> may be followed by an id / sub-path.
const ALLOWED_PREFIXES = new Set([
  'data', // includes data/tables
  'public', // public/submissions/coverage
  'form-items',
  'indicator-bank',
  'templates',
  'periods',
  'countrymap',
  'nationalsocietymap',
  'sectors',
  'subsectors',
  'sectors-subsectors',
  'common-words',
  'resources',
  'embed-content',
  'submitted-documents',
  'fdrs',
]);

function isSafeSegments(parts) {
  return parts.every((part) => part && part !== '.' && part !== '..' && !/[\\\x00-\x1f]/.test(part));
}

async function handler(req, res) {
  if (req.method !== 'GET') {
    return res.status(405).json({ error: 'Method not allowed' });
  }

  try {
    const pathParts = Array.isArray(req.query.path) ? req.query.path : (req.query.path ? [req.query.path] : []);
    if (!pathParts.length || !isSafeSegments(pathParts) || !ALLOWED_PREFIXES.has(pathParts[0])) {
      return res.status(404).json({ error: 'Not found' });
    }
    // `fdrs` is only proxied for the published (public) feed.
    if (pathParts[0] === 'fdrs' && pathParts[1] !== 'published-data') {
      return res.status(404).json({ error: 'Not found' });
    }
    // Templates: the per-template data export is not a public Website feature.
    if (pathParts[0] === 'templates' && pathParts.includes('data')) {
      return res.status(404).json({ error: 'Not found' });
    }

    const { path: _p, ...rest } = req.query;
    const params = new URLSearchParams();
    for (const [name, value] of Object.entries(rest)) {
      if (['api_key', 'apikey', 'apiKey', 'access_token', 'token', 'key'].includes(name)) continue;
      (Array.isArray(value) ? value : [value]).forEach((v) => params.append(name, v));
    }
    if (pathParts[0] === 'submitted-documents') {
      // Only published documents, whatever the key could otherwise list.
      params.set('is_public', 'true');
      params.set('status', 'approved');
    }
    const query = params.toString();
    const url = `${BACKOFFICE_URL}/api/v1/${pathParts.map(encodeURIComponent).join('/')}${query ? `?${query}` : ''}`;
    const response = await fetch(url, {
      method: 'GET',
      headers: backofficeAuthHeaders(),
      signal: AbortSignal.timeout(60000),
    });
    const data = await response.json().catch(() => ({}));
    const retryAfter = response.headers.get('retry-after');
    if (response.status === 429 && retryAfter) res.setHeader('Retry-After', retryAfter);
    res.status(response.status).json(data);
  } catch (error) {
    console.warn('[api/backoffice] Proxy failed:', error?.message);
    res.status(502).json({ error: 'Backoffice proxy failed' });
  }
}

export default withRateLimit(handler, 'backoffice-proxy');
