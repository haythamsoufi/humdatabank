// lib/serverApiKey.js
// The Backoffice API key is a SERVER-ONLY secret (`BACKOFFICE_API_KEY`).
//
// - Never read it from a NEXT_PUBLIC_* variable: Next.js compiles those into browser bundles.
// - There is no fallback value. A missing key is a configuration error that must stop the build
//   or boot (see next.config.js), not a silent default that anyone can read from the repo.
// - Browser code never needs the key: it calls the same-origin proxy (/api/backoffice/*).
//
// CommonJS on purpose so next.config.js, the sync scripts and ESM pages can all load it.

const ENV_NAME = 'BACKOFFICE_API_KEY';

function normalize(raw) {
  return String(raw == null ? '' : raw).replace(/^Bearer\s+/i, '').trim();
}

/** The key, or '' when unset. Never throws; use in code that must degrade at import time. */
function peekBackofficeApiKey() {
  return normalize(process.env[ENV_NAME]);
}

/** The key; throws when it is not configured. */
function getBackofficeApiKey() {
  const key = peekBackofficeApiKey();
  if (!key) {
    throw new Error(
      `${ENV_NAME} is not set. Configure the Backoffice API key as a server-side environment variable ` +
      `(not NEXT_PUBLIC_*). See Website/config.env.example.`
    );
  }
  return key;
}

/** `Authorization` header object for server-side calls to Backoffice /api/v1 (throws if no key). */
function backofficeAuthHeaders(extra = {}) {
  return { Accept: 'application/json', ...extra, Authorization: `Bearer ${getBackofficeApiKey()}` };
}

module.exports = {
  ENV_NAME,
  peekBackofficeApiKey,
  getBackofficeApiKey,
  backofficeAuthHeaders,
};
