# Global Award entry form sits on the loading skeleton (local, 2026-12-18)

**Status:** Root cause of the permanent hang found and fixed (section 0). The slow-but-loading case in sections 1 to 3 is a separate, still open load-time problem. Findings 4.1 and 4.2 are fixed.  
**Environment:** Local dev server (`python run.py`, `http://127.0.0.1:5000`, Flask dev server with the stat reloader on Windows), signed in with **Act as Admin**.  
**Page:** `/assignment/4771` (GA-PAN, Global Award, Panama, Y1Q1).  
**Reporter symptom:** `/assignment/4771` "gets stuck": the header card renders, the form body stays on grey skeleton bars.  
**Not this issue:** The 2026-12-11 stream/`DetachedInstanceError` failure ([entry form stream incident](2026-12-11-staging-fdrs-entry-form-stream-detached.md)). That one returns 200 with a truncated body. Here the full page arrives and the entry form then initialises late.

---

## 0. Permanent hang after saving an activation (fixed)

**Symptom:** A form that loaded normally stopped loading on reload once a Global Award assignment had a saved activation (seen on `/assignment/4791`). The page stayed on "Preparing components".

**Cause, two parts:**

1. `plugins/global_award/static/js/activations.js` removed the activation name field from the Activations repeat section before `repeat-sections.js` had moved it into Entry #1. Entry #1 is created from that field, so there was nothing to build it from.
2. `ensureRepeatEntryForInstance` (restore of saved repeat data) was `while (entryCount < savedInstance) createRepeatEntry(...)`. A create that adds nothing leaves the count unchanged, so the loop never ended and `formInitialized` was never set. Any repeat section whose entry cannot be created could do this, not only Global Award.

**Fix:**

- The activation script does nothing until the repeat section has an entry.
- Saved entries are created by their saved instance number, once, with no loop. Gaps left by deleted entries are no longer refilled with blank entries.
- New entries take the highest existing number plus one. Counting entries handed out a number already in use after deleting a middle entry (delete #2 of 3, add: two entries numbered 3, same ids and field names).

**Check:** Saved data for 4791 is one `repeat_group_instance` (section 537, instance 1) with one `repeat_group_data` row (item 1810, value `qwe`). Reload `/assignment/<id>` for an assignment with saved repeat entries; the form body must appear within the normal load time.

**Prevention:** Tests in `tests/js/plugins/activations.test.js` cover the script running before entries exist, gaps after a delete, and a slice whose matrix restore never finishes.

---

## 0.1 Slow load, measured

`/assignment/4791` with nothing else running on the machine (dev server, one browser tab, Bangladesh Y1Q1, 22 activation tables): first byte 1.3 s, DOM ready 2.4 s, load 3.8 s, form initialised. The 8 to 19 s loads in sections 1 to 3 were taken while pytest and the dev reloader were running against the same database (the server logged `[SLOW_REQUEST] Completed in 19.48s` with `db_pool_out=1/20` at that moment). The page is therefore not slow by itself. It is sensitive to a busy local database, because core renders every section server-side. If it is slow with nothing else running, take the `[SLOW_REQUEST]` line from the server log and profile that request.

---

## 1. What was observed

| Check | Result |
|-------|--------|
| First visit, screenshot taken right after navigation | Header card plus skeleton (`#entry-form-loading` visible) |
| Same page after load | `#entry-form-loading` has `display:none`, 17 sections rendered, form usable |
| Navigation timing, visit 1 | HTML first byte 6.1 s, `domInteractive` 12.4 s, load 14.0 s |
| Navigation timing, visit 2 | HTML first byte 1.8 s, `domInteractive` 6.3 s, load 6.4 s |
| `GET /api/forms/assignment/4771/entry-bootstrap` | 0.4 to 1.1 s |
| Slowest sub-resources | `/global-award/static/js/activations.js` 3.6 to 4.3 s, `/global-award/static/css/activations.css` 2.4 to 6.1 s. The same URLs fetched unauthenticated with `Invoke-WebRequest` took about 0.2 s. |
| Host load while measuring | About 75% CPU total (Docker backend, Teams, Cursor, the dev server's `python` at 3,800 CPU-seconds) |

The skeleton stays up until the form JS signals `formInitialized`. That waits on the head scripts and styles, the module graph and `entry-bootstrap`, so a slow load looks like a stuck page.

A tab left open on this assignment kept polling after its session expired:

```
CSRF validation failed: The CSRF session token is missing. | POST /api/forms/presence/assignment/4771/sync   (400, twice every ~7 s)
GET /api/v1/csrf-token 401
POST /api/forms/presence/assignment/4771/leave 401
```

That produced the log noise but is a result of the expired session, not the cause of the slow load.

---

## 2. What was ruled out

- **Server error or exception:** none in the Flask log for `/assignment/4771`; the page returned 200 and rendered fully.
- **Infinite loop in the form JS:** the `layout.js` `MutationObserver` was the first suspect (its repeat-section handling was being edited). After load the page was responsive and showed the correct section count. It was not confirmed as a loop.
- **Slow `entry-bootstrap`:** about 1 s at worst.
- **Static files themselves:** about 0.2 s when requested on their own.

---

## 3. Likely contributors (not individually proven)

1. **Render-blocking plugin assets.** `GlobalAwardPlugin.get_entry_form_assets` adds `activations.css` and `activations.js` to the entry form. Both are slow in the browser and both sit on the path to first interaction. They arrive through `/global-award/static/<path>` behind `permission_required(...)` (a permission lookup per asset request).
2. **A busy dev host.** The Windows stat reloader polls the whole tree, and the machine was already near 75% CPU. This inflates every request, including the HTML first byte (1.8 to 6.1 s).
3. **Cold first visit.** The 14 s visit was the first load after a long idle period. The second visit took 6.4 s.

---

## 4. Findings that need follow-up

### 4.1 Entry-form assets are gated by a Data Explorer permission (fixed)

Fixed in `7929517f3`: the route is now `@login_required`, and `test_plugin_entry_form_asset_access.py` checks that entry-form asset routes carry no permission. The text below is the original finding.

`plugins/global_award/routes.py`:

```python
@bp.route("/global-award/static/<path:filename>", methods=["GET"])
@permission_required(EXPLORE_PERMISSION)
def static_file(filename: str):
```

`EXPLORE_PERMISSION` (`admin.data_explore.global_award`) is granted only by the two Global Award admin roles. The same route serves `activations.css` and `activations.js`, which every user who opens a Global Award entry form (focal points included) must load. A user without the permission would get 403 for both files and an entry form without the activation split. This was not tested with the **Act as Focal Point** preset; check it before release.

Direction: the entry-form assets need a route guarded by assignment access (or a plain `login_required`), not by the explorer permission.

### 4.2 Orphaned tab keeps polling after the session expires (fixed)

After the session was gone the form kept sending presence sync every few seconds with a missing CSRF token (400). The CSRF refresh got a 401 and marked the session expired, but `presence.js` ignored that and posted again.

Fixed in `7929517f3` (`app/static/js/forms/modules/presence.js`): a 401, a CSRF rejection whose token refresh returns nothing, or three CSRF rejections in a row ends presence for that page. It stops polling, hides the presence bar, and stays stopped when the tab becomes visible again. One stale-token rejection that a refresh fixes still carries on as before. Presence stays best-effort: the next save or navigation takes the user to login. Covered by `tests/js/forms/presence-session-end.test.js`.

---

## 5. How to investigate further

1. Restart the dev server with `FLASK_USE_RELOADER=false` and reload `/assignment/4771` twice. If the first byte drops well below 1 s, the stat reloader and host load explain most of the delay.
2. In DevTools > Network, filter by `activations`; compare timings as **Act as Admin** and **Act as Focal Point** (status and time).
3. If the page really freezes (no scrolling, DevTools unresponsive), capture a Performance profile while it is stuck; look for a repeating `refreshSectionLayout` / `applyFlexibleLayoutToSection` call from `setupRepeatObserver` in `app/static/js/forms/modules/layout.js`.
4. Use short, synchronous `Runtime.evaluate` expressions when driving the browser by CDP. An `awaitPromise` call that waits several seconds can exceed the tool limit and abort the session (this happened twice during this investigation, once for about 3.5 minutes).

---

## 6. Checklist

- [ ] Reproduce with the reloader off and record first-byte time.
- [x] Permanent hang on reload with saved repeat data (section 0).
- [x] Focal point 403 on `/global-award/static/js/activations.js` (4.1): route is login-only.
- [x] Stop the presence poll on a 401/CSRF 400 (4.2).
- [x] Contract: entry-form asset routes are login-only for every plugin (`test_plugin_entry_form_asset_access.py`, plugin README rule 14).
- [x] Slow load explained (see "Slow load, measured" below).
- [ ] Close this report once 4.2 is done.
