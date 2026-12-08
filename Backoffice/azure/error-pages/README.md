## Azure custom error pages

These files are **standalone HTML** shown when a request is blocked or fails *before* Flask
handles it. They are the only way to learn about a WAF 403 on a full page load: the Backoffice
JavaScript never runs on a page the gateway replaced, so `platform-error-reporter.js` cannot
report it.

Azure requires:
- ASCII HTML
- Max file size: **10 KB**

Files provided:
- `403.html` (Forbidden, including WAF blocks)
- `502.html` (Bad Gateway)
- `503.html` (Service Unavailable)

### Where to install them (both are needed)

Two different Azure components generate these errors, and each has its own setting:

| Component | Generates | Setting |
|---|---|---|
| **Application Gateway (WAF)** | The WAF `403` block, gateway `502`/`503` | Application Gateway -> **Listeners** -> the production HTTPS listener -> **Error pages**: set **403** (WAF block) and **502** to the HTTPS URL where the page is hosted (a publicly readable blob). |
| **App Service** | Platform errors raised by App Service itself | App Service -> **Configuration** -> **Error pages** |

`Server: Microsoft-Azure-Application-Gateway/v2` on a 403 means the gateway produced it, so the
Application Gateway listener setting is the one that matters for WAF blocks. The page is returned
as the response to the original request, so `window.location` is still the blocked URL and the
relative `/api/v1/platform-error` beacon goes to the Backoffice host.

Re-upload the file whenever it changes. The listener keeps serving the old copy until you do.

### What each page does

Each page posts a small JSON beacon to `/api/v1/platform-error` with `sendBeacon`:
error code, URL, referrer, user agent, timestamp and `reporter: "azure_error_page"`. URLs are
sanitised server-side. Failures are silent and never affect the page.

### Security events you will see

| Event type | Severity | Meaning |
|---|---|---|
| `platform_403_forbidden` | medium | One blocked client. Each client gets its own event per page per 5 minutes (capped at 20 per 5 minutes across all clients). |
| `platform_502_bad_gateway`, `platform_503_service_unavailable`, `platform_504_gateway_timeout` | medium | One per page per 5 minutes. |
| `platform_403_burst` | **high**, emails system managers | At least 3 distinct clients reported a 403 within one 10-minute window. Raised once per hour at most. |

Every 403 report is counted per distinct client *before* deduplication, so the burst alert still
fires when individual events are suppressed or over budget. Reports come from unauthenticated
browsers, so treat them as a pointer to the WAF log, not as proof.

Tuning (environment variables, defaults shown):

- `PLATFORM_403_BURST_DISTINCT_CLIENTS=3`
- `PLATFORM_403_BURST_WINDOW_SECONDS=600`
- `PLATFORM_403_BURST_ALERT_COOLDOWN_SECONDS=3600`

### Verify the error page is deployed

`context_data.reporter` tells you which path delivered an event:

- `azure_error_page`: the custom error page is live and reporting.
- `client_reporter`: only the in-page reporter (blocked saves / API calls) has reported.

If a WAF block has happened and you have never seen `reporter = "azure_error_page"`, the gateway
is still serving its default 403 page. Check the listener's Error pages setting above.

To test without waiting for a real block, open the hosted page URL directly in a browser (it
beacons to whichever host it is on), then look for the event:

```sql
select timestamp, event_type, severity, ip_address,
       context_data->>'reporter' as reporter, context_data->>'url' as url, description
from security_event
where event_type in ('platform_403_forbidden', 'platform_403_burst')
order by timestamp desc
limit 50;
```

### Notes

- These pages are for **platform-generated** errors (requests that fail before the Flask app handles them).
- Backoffice already renders custom in-app errors via Flask handlers in `app/__init__.py` using `app/templates/errors/error.html`. A 403 raised by the app itself is logged as `http_403_forbidden`.
- Events are stored in the `SecurityEvent` table via `SecurityMonitor.log_security_event()`.
- A block that also rejects the beacon (for example an IP or geo rule) cannot be reported from the browser. Use the Application Gateway WAF log for those: export `AGWFirewallLogs` to CSV and run `python scripts/ops/summarize_agw_waf_blocks.py <file.csv>` from `Backoffice/` to see which rules blocked what.
