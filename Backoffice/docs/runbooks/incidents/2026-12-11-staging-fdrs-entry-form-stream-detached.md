# Staging FDRS entry form never finishes loading — `stream_template` + detached ORM (2026-12-11)

**Status:** Code fix in Backoffice; deploy to staging/prod still required for older FDRS years  
**Environment:** Staging (`databank-stage.ifrc.org`, App Service `ifrc-databank-staging-2`)  
**Reporter symptom:** `/assignment/<id>` for the FDRS template starts then never shows the form. 2025 rows began to load after the first patch; older years (e.g. `/assignment/5732`) still did not.  
**Not this issue:** Missing KPI data, a bad network-support lookup list, or a need to re-run FDRS sync.

---

## 1. What the user sees

The browser navigates to `/assignment/<aes_id>` (title may already say e.g. “Afghanistan - FDRS – 2025”) then:

- hangs on a blank/partial page, or
- fails with `net::ERR_HTTP2_PROTOCOL_ERROR` / `ERR_CONNECTION_RESET`.

The HTTP status on the assignment GET is **200**. Only the first ~22 KB of HTML is sent (layout/head). The rest of the streamed body never arrives.

This is **not** a login loop, a 404, or a lookup-list 404 on `/api/forms/lookup-lists/.../options`. Those would still deliver a full page.

---

## 2. Root cause

The entry form is rendered with Flask `stream_template` (`app/routes/forms/entry.py`). Flask pops the app context (and Flask-SQLAlchemy removes the scoped session) **before** Jinja finishes iterating. Loaded columns stay readable; **unloaded relationships raise `DetachedInstanceError`**.

Staging docker log (assignment **2942**, 11 Dec 2026):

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

Gunicorn has already logged **200** because streaming started. The generator then dies; the client sees a truncated body / connection reset.

A second landmine on the same card (edit button, only when `can_edit`):

```jinja
data-document-type="{{ doc.document_label or '' }}"
```

`SubmittedDocument.document_label` lazy-loads `form_item`. Older FDRS years have more catalog files and are more likely to hit both paths.

---

## 3. Why it looked like “only FDRS” / “only old years”

| Observation | Why |
|-------------|-----|
| Only FDRS | FDRS assignments have document fields **and** a large catalog of `SubmittedDocument` rows from data sync. Templates without uploaded files never enter the document-card loop. |
| 2025 loads, older year (5732) does not | All years use the **same published template**. The difference is **data volume** (more files on historical years) and whether the edit controls run (`document_label` → `form_item`). AES **5732 > 2942**: later historical import, older reporting year — not a different template. |
| Re-running FDRS sync | Does **not** fix this. Sync writes form data / document **records**. The crash is render-time ORM after session teardown. The network-support matrix repair during sync is template-wide; if 2025 already opens, that repair is already in place. Extra syncs add more documents and can make the page **worse**. |

---

## 4. How to confirm (read-only)

1. Reproduce `/assignment/<aes_id>` while logged in.
2. Download App Service docker logs (`az webapp log download` on the staging/prod web app).
3. Grep the AES id. Pattern:

   - access line `GET /assignment/<id> ... 200` with a ~22k body and a gunicorn time of a few hundred ms to ~2 s
   - immediately followed by `Error handling request` and `DetachedInstanceError` on `SubmittedDocument`

Do **not** treat a 200 as “the page rendered”. For this bug the 200 is the streamed prefix.

---

## 5. Fix (code)

Do not lazy-load relationships from Jinja after `stream_template` starts.

1. **Eager-load** `uploaded_by_user` and `form_item` when collecting documents for the entry form (`SubmittedDocument.entry_stream_load_options()`).
2. **Copy display fields** onto the instance while the session is bound (`SubmittedDocument.hydrate_for_entry_stream`): `_entry_uploader_name`, `_entry_document_type`.
3. **Template** `_entry_form_document_field.html` reads those copies, not `doc.uploaded_by_user` / `doc.document_label`. The edit button uses the stored `document_type` column (what the document-type modal actually needs).

Call sites:

- `build_submitted_documents_dict` / `_prepare_submitted_documents_for_template` in `app/routes/forms/helpers.py`
- carryover queries in `app/utils/documents/assignment_document_carryover.py`

First patch (uploader only): commit `94315e8e`. Follow-up (hydrate + stop using `document_label` in the card) is the remaining working-tree change — deploy both before expecting older FDRS years to load.

---

## 6. What not to do

- Do **not** re-run FDRS data sync to “repair” a blank assignment URL.
- Do **not** republish the FDRS template solely for this symptom (all years already share the published version).
- Do **not** add page-local CSS/JS workarounds; the HTML never finishes.

When adding entry-form markup that touches ORM objects, load or copy every relationship **in the view** (same pattern as `measurement_unit` / assignment year). Jinja after `stream_template` is not a live session.

---

## 7. Verify after deploy

1. Open a **2025** FDRS assignment that has at least one submitted/catalog file — form body and document cards appear.
2. Open an **older** FDRS assignment that previously hung (staging example: `/assignment/5732`) — same.
3. Confirm docker logs for those GETs have **no** `DetachedInstanceError` after the 200.

Related: [FDRS sync coverage](../fdrs-sync-coverage.md) (template 21 field mapping — a different class of bug), [Logging & health](../observability/logging-and-health.md).
