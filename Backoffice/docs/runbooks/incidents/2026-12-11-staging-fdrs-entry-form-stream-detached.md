# Entry form stops loading partway — streamed render after the ORM session closed (2026-12-11)

**Status:** Fixed in code: the entry form renders with `render_template` again, on top of the attribute fixes in `94315e8e` and `be9e5211`. Deploy to staging, then prod.  
**Environment:** Staging (`databank-stage.ifrc.org`, App Service `ifrc-databank-staging-2`). Prod is affected whenever it runs `3911e9f8`; deploy this fix with it.  
**Trigger:** Dependabot bump of Flask-Compress from 1.14 to 1.26 (`3911e9f8`, 2026-12-09).  
**Reporter symptom:** FDRS `/assignment/<id>` starts loading and never shows the form. After `94315e8e`, 2025 assignments loaded but older years (e.g. `/assignment/5732`) did not.  
**Not this issue:** Missing KPI data, a lookup-list 404, or anything FDRS sync can repair.

---

## 1. What the user sees

The browser navigates to `/assignment/<aes_id>` (the title may already show, e.g. “Afghanistan - FDRS – 2025”) and then:

- hangs on a blank or partial page, or
- fails with `net::ERR_HTTP2_PROTOCOL_ERROR` / `ERR_CONNECTION_RESET`.

The access log records **200** because the response had already started; the rest of the body never arrives. A login loop, a 404 or a lookup-list 404 on `/api/forms/lookup-lists/.../options` would still deliver a full page.

---

## 2. Root cause

### 2.1 Streamed templates render after the session is removed

Flask 3.1.3's `stream_with_context`, which `stream_template` uses, saves the request contexts but re-enters them only when the body starts iterating. The context pop at the end of the request runs first, and Flask-SQLAlchemy's `teardown_appcontext` calls `session.remove()`. Every ORM object handed to a streamed template is detached before the first byte of body HTML renders: loaded columns stay readable, and any relationship that was not loaded raises `DetachedInstanceError` when Jinja touches it. Gunicorn has already logged the 200; the generator dies and the client gets a truncated body.

The transaction middleware's "defer session removal to response close" for streamed responses does not prevent this, because Flask-SQLAlchemy removes the session at the context pop regardless.

### 2.2 Why it started on Dec 9

The entry form has used `stream_template` since 2026-06-23 (`9ba25194`, together with `COMPRESS_STREAMS=True`), but browsers never received a streamed body until Dec 9:

| Flask-Compress | `COMPRESS_STREAMS=True` on a browser request | Entry form |
|----------------|-----------------------------------------------|------------|
| 1.14 (until Dec 9) | `after_request` calls `response.get_data()`: the whole template renders, is compressed, and gets a `Content-Length` | Renders while the session is open; lazy loads work |
| 1.26 (`3911e9f8`) | Wraps the body in a chunk-by-chunk compressing generator | Renders after the session is removed; the first unloaded relationship kills the page |

Requests without `br`/`gzip` in `Accept-Encoding` always streamed for real, which is likely how earlier one-off fixes of the same kind surfaced (June, July and November).

### 2.3 Staging evidence

Docker log for assignment **2942**, 11 Dec 2026:

```
GET /assignment/2942 HTTP/1.1" 200 22073 ... 1681979
[ERROR] Error handling request
...
File ".../templates/forms/entry_form/partials/_entry_form_document_field.html", line 54
    {{ doc.uploaded_by_user.name if doc.uploaded_by_user else _('Unknown') }}
sqlalchemy.orm.exc.DetachedInstanceError: Parent instance <SubmittedDocument ...>
is not bound to a Session; lazy load operation of attribute 'uploaded_by_user'
cannot proceed
```

---

## 3. Scope

Nothing here is FDRS-specific. Any entry form with a document card was affected:

- **Before `94315e8e`:** every user, at the uploader line (`doc.uploaded_by_user`).
- **Between `94315e8e` and `be9e5211`:** any user with `can_edit`, at the card's edit button (`doc.document_label` lazy-loads `form_item`). That includes a focal point on an open non-FDRS assignment with one uploaded file.

Any other relationship read in `entry_form.html` or its partials was the same latent failure. FDRS surfaced it first because data sync writes many document rows.

Other streamed responses are unaffected. The AI and validation-summary streams are `text/event-stream`, which is not in `COMPRESS_MIMETYPES`, so they always streamed. The MCP proxy, the FDRS public-compat proxy and blob downloads stream bytes without touching the ORM.

---

## 4. Why 2025 loaded and older years did not

The number of files does not matter; one card is enough. `_group_documents_by_field` only reads `form_item_id`, so `document_label` lazy-loads `form_item` whenever the edit button renders, and that needs `can_edit`. FDRS sync closes the years it assigns (`504a24d8`, Dec 10), and on a closed round only system managers and `admin.assignments.edit` holders can edit. So 2942 (2025, closed) showed the reporter no edit button, while 5732 (older, still open) did.

This is inferred from the code: the only captured traceback is the 2942 uploader one from before `94315e8e`. All years use the same published template; AES 5732 > 2942 only reflects import order.

---

## 5. How to confirm

1. Reproduce `/assignment/<aes_id>` while logged in.
2. Download App Service docker logs (`az webapp log download` on the staging/prod web app).
3. Grep the AES id: an access line `GET /assignment/<id> ... 200` immediately followed by `Error handling request` and `DetachedInstanceError`. The byte count depends on where the first failing read sits, so don't use it as a signature.
4. To see whether a build streams the page: in browser devtools, a streamed `/assignment/<id>` document has `Content-Encoding: br` and **no** `Content-Length`. After the fix it always has a `Content-Length`.

Do **not** treat a 200 as “the page rendered”.

**Local reproduction.** An environment with Flask-Compress 1.14 installed takes the buffered path and hides the bug, so install `requirements.txt` first (or request the page without `Accept-Encoding`, e.g. `curl` without `--compressed`). The plain `client` fixture cannot reproduce it: the session-scoped `app` fixture keeps an app context pushed, so Flask-SQLAlchemy's teardown never runs for its requests. The `production_client` fixture ends requests the way production does, and `tests/integration/test_production_teardown.py` reproduces the failure in miniature.

---

## 6. Fix

1. **`handle_assignment_form` renders with `render_template`** (`app/routes/forms/entry.py`). The template renders inside the request with the session open, and Flask-Compress compresses the finished page, which is what browsers got from June to Dec 9. A template error is now a normal 500 (rollback, error page, traceback in the app log) instead of a truncated 200.
2. **The attribute fixes stay** as hardening (`94315e8e`, `be9e5211`): `SubmittedDocument.entry_card_load_options()` eager-loads the uploader and `hydrate_for_entry_card()` copies the card's display fields. The edit button now sends the stored `document_type`, which is what `document-upload.js` puts into the `#modal-document-type` select; the old `document_label` (a form-item label) could never match an option.
3. **Regression test:** `tests/integration/test_entry_form.py::TestEntryFormRoutes::test_handle_assignment_form_renders_document_card_buffered` renders a document card with edit controls through `production_client` and asserts a `Content-Length`. Content checks alone cannot catch a switch back to streaming: the hardened card no longer lazy-loads, so a streamed page still renders in the test.
4. **Production teardown in tests:** the `production_client` fixture (`tests/shared_fixtures.py`) runs each request in its own application context, so Flask-SQLAlchemy removes the session before the body is read, as in production. The entry-form GET tests and the validation-summary overview stream tests use it.

Do not reintroduce `stream_template` for a template that reads ORM objects. Streaming is only safe when the template context is plain data.

---

## 7. What not to do

- Do **not** re-run FDRS data sync to repair a blank assignment URL. Sync writes form data and document records; the failure was in rendering.
- Do **not** republish the FDRS template for this symptom; all years already share the published version.
- Do **not** add page-local CSS/JS workarounds; the HTML never finished.
- Do **not** pin Flask-Compress back to 1.14 as a fix. Its buffering only hid the problem.

---

## 8. Verify after deploy

1. Log in as a **system manager**, who can edit closed rounds, so the edit button renders. Open a 2025 FDRS assignment with at least one document: the form body and document cards appear.
2. Same user: open an older FDRS assignment that previously hung (staging: `/assignment/5732`). `6cbae59c` closes every FDRS year during sync, so users without closed-round edit rights no longer get the edit button there, and testing as them does not exercise the fix.
3. As a focal point, open an **open, non-FDRS** assignment with an uploaded file.
4. In devtools, the document response has a `Content-Length`. Docker logs show no `DetachedInstanceError` after these GETs.

---

## 9. Timeline (2026)

| When | What |
|------|------|
| Jun 23 | `9ba25194`: entry form moves to `stream_template` with `COMPRESS_STREAMS=True`. Flask-Compress 1.14 buffers compressed responses, so browsers still get a fully rendered page. |
| Dec 9 | `3911e9f8`: Dependabot bumps Flask-Compress to 1.26, which compresses streamed responses chunk by chunk. |
| Dec 10 | `504a24d8`: FDRS sync closes the years it assigns. |
| Dec 11 | Staging report: FDRS `/assignment/<id>` never finishes loading. |
| Dec 11 12:05 | `94315e8e`: eager-load the document uploader. 2025 assignments load; older years still hang. |
| Dec 11 23:37 | `be9e5211`: copy card fields; the edit button uses `document_type`. `6cbae59c`: sync closes every FDRS year. |
| Dec 11 | Entry form back on `render_template`, with a regression test. |

---

## 10. Follow-ups

- **Prod:** deploy this together with `3911e9f8`, never the Dependabot bump alone.
- **Local environments:** install from `requirements.txt`. A stale Flask-Compress 1.14 hides streaming behavior locally.
- **Dependency bumps that touch response handling** (compression, streaming, WSGI): smoke-test the entry form on staging before prod.

Related: [FDRS sync coverage](../fdrs-sync-coverage.md) (template 21 field mapping — a different class of bug), [Logging & health](../observability/logging-and-health.md).
