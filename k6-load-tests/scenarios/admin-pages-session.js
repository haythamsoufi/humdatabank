// DB-14 - session-authenticated admin pages + DB connection pool usage.
//
// Why: the existing scenarios only hit unauthenticated health routes and Bearer-key JSON APIs, so the
// server-rendered admin pages (the ones that exhausted the SQLAlchemy pool in the 2026-07 gateway
// incidents) were never load tested. This scenario logs in with a real session, walks the admin list
// pages the way an admin does, and samples pool usage from /health/ready.
//
// Authentication (pick one with K6_AUTH_MODE):
//   dev-act-as  LOCAL ONLY. Uses the dev "Act as" login (POST /login/dev-act-as, preset admin/sys_manager/focal).
//               Refused unless BASE_URL is a loopback host - the endpoint does not exist outside development
//               and must never be pointed at a shared environment.
//   cookie      STAGING. Supply the session cookie of a dedicated, low-privilege-as-possible TEST admin
//               account via K6_SESSION_COOKIE (value of the `session` cookie after a normal login; name
//               overridable with K6_SESSION_COOKIE_NAME). Never use a real person's session or production.
// Default K6_AUTH_MODE: dev-act-as for loopback hosts, cookie otherwise.
//
// Pool usage: set HEALTH_READY_INCLUDE_POOL=true on the target so GET /health/ready reports `db_pool`
// (size / checked_out / overflow). The scenario records db_pool_usage_ratio = checked_out / (size + max_overflow)
// and thresholds it (config.js adminPageThresholds). K6_POOL_MAX_OVERFLOW (default 20, matches
// SQLALCHEMY_MAX_OVERFLOW in azure.env.template) sets the denominator. K6_REQUIRE_POOL_METRICS=true fails the
// run when no pool samples were collected.
//
// Run (local):
//   k6 run k6-load-tests/scenarios/admin-pages-session.js -e BASE_URL=http://127.0.0.1:5000 -e K6_AUTH_MODE=dev-act-as
// Run (staging):
//   k6 run k6-load-tests/scenarios/admin-pages-session.js -e BASE_URL=https://staging-host -e K6_SESSION_COOKIE=<value>
//
// Read-only: GET requests only.

import http from 'k6/http';
import { check, fail, sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';

import {
  baseUrl,
  url,
  envFlag,
  sessionCookie,
  sessionCookieName,
  adminPageThresholds,
  profile,
  logProfile,
} from '../lib/config.js';

const poolUsage = new Trend('db_pool_usage_ratio');
const poolSamples = new Counter('db_pool_samples');

// Same list as Backoffice/tests/integration/test_critical_routes_admin.py - the pages every admin opens.
const ADMIN_PAGES = [
  '/admin/',
  '/admin/assignments',
  '/admin/templates',
  '/admin/users',
  '/admin/access-requests',
  '/admin/organization/',
  '/admin/indicator_bank',
  '/admin/public-submissions',
  '/admin/api-management',
];

function isLoopback() {
  return /^https?:\/\/(localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(:|\/|$)/i.test(baseUrl());
}

function authMode() {
  const explicit = (__ENV.K6_AUTH_MODE || '').trim().toLowerCase();
  if (explicit) return explicit;
  return isLoopback() ? 'dev-act-as' : 'cookie';
}

const thresholds = adminPageThresholds();
if (envFlag('K6_REQUIRE_POOL_METRICS', false)) {
  thresholds.db_pool_samples = ['count>0'];
}

export const options = {
  scenarios: {
    admin_pages: {
      executor: 'ramping-vus',
      startVUs: 1,
      stages: [
        { duration: '30s', target: Number(__ENV.K6_VUS || 5) },
        { duration: __ENV.K6_DURATION || '2m', target: Number(__ENV.K6_VUS || 5) },
        { duration: '15s', target: 0 },
      ],
      gracefulRampDown: '10s',
    },
  },
  thresholds,
};

function loginWithDevActAs() {
  if (!isLoopback()) {
    fail('K6_AUTH_MODE=dev-act-as is only allowed against a loopback BASE_URL. Use K6_AUTH_MODE=cookie for staging.');
  }
  const preset = (__ENV.K6_ACT_AS_PRESET || 'admin').trim();
  const loginPage = http.get(url('/login'), { tags: { name: 'login-page' } });
  const tokenMatch = /name="csrf_token"[^>]*value="([^"]+)"/.exec(loginPage.body || '');
  const csrf = tokenMatch ? tokenMatch[1] : '';
  const res = http.post(
    url('/login/dev-act-as'),
    { preset, csrf_token: csrf },
    { redirects: 5, tags: { name: 'login-dev-act-as' } },
  );
  const ok = check(res, {
    'dev act-as login did not 404 (dev panel enabled)': (r) => r.status !== 404,
    'dev act-as login ended on a non-login page': (r) => !/\/login(\?|$)/.test(r.url),
  });
  if (!ok) {
    fail(`dev act-as login failed (status ${res.status}, url ${res.url}). Is the app running with FLASK_CONFIG=development and DEBUG=true?`);
  }
}

function loginWithCookie() {
  const value = sessionCookie();
  if (!value) {
    fail('K6_SESSION_COOKIE is required for K6_AUTH_MODE=cookie (session cookie of a dedicated staging test account).');
  }
  http.cookieJar().set(baseUrl(), sessionCookieName(), value, { path: '/' });
  // Verify the session works before generating load.
  const res = http.get(url('/admin/'), { redirects: 0, tags: { name: 'session-verify' } });
  if (res.status !== 200) {
    fail(`session cookie was not accepted (GET /admin/ -> ${res.status}). Refresh K6_SESSION_COOKIE.`);
  }
}

export function setup() {
  logProfile();
  const mode = authMode();
  console.log(`[k6] admin-pages-session auth_mode=${mode} profile=${profile()}`);
  if (mode !== 'dev-act-as' && mode !== 'cookie') {
    fail(`Unknown K6_AUTH_MODE '${mode}' (use dev-act-as or cookie).`);
  }
  return { mode };
}

// Each VU establishes its own session once, then reuses the cookie jar.
let loggedIn = false;

function samplePool() {
  const res = http.get(url('/health/ready'), { tags: { name: 'health-ready' } });
  if (res.status !== 200 && res.status !== 503) return;
  let body;
  try {
    body = res.json();
  } catch (_) {
    return;
  }
  const pool = body && body.db_pool;
  if (!pool || typeof pool.size !== 'number' || typeof pool.checked_out !== 'number') return;
  const capacity = pool.size + Number(__ENV.K6_POOL_MAX_OVERFLOW || 20);
  if (capacity <= 0) return;
  poolUsage.add(pool.checked_out / capacity);
  poolSamples.add(1);
}

export default function adminPages(data) {
  if (!loggedIn) {
    if (data.mode === 'dev-act-as') loginWithDevActAs();
    else loginWithCookie();
    loggedIn = true;
  }

  for (const path of ADMIN_PAGES) {
    const res = http.get(url(path), { tags: { name: 'admin-page' } });
    check(res, {
      [`${path} is 200`]: (r) => r.status === 200,
      [`${path} was not bounced to /login`]: (r) => !/\/login(\?|$)/.test(r.url),
    });
    samplePool();
    sleep(Math.random() * 1.5 + 0.5);
  }
}
