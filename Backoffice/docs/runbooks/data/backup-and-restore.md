# Backup and Restore

Disaster-recovery procedures for the Backoffice. Adapt schedules, retention, and RTO/RPO targets to your organisational policy — this document focuses on what the application depends on and how to verify a restore.

> **Targets are placeholders until confirmed.** The RPO/RTO numbers in §7 and the retention periods below are *proposed defaults*, not commitments. Values marked **`TBD-OWNER`** must be agreed with the business owner and the infrastructure team and then written into §7 (see "Status of targets").

---

## 1. What Needs to Be Backed Up

| Asset | Where it lives | Criticality |
|-------|---------------|-------------|
| PostgreSQL database | Managed Postgres or self-hosted | **Critical** — all form data, users, submissions, AI documents |
| Uploaded files / document library | Azure Files or local disk | **High** — publications, resources, PDF attachments |
| Translation values | PostgreSQL (`translation_string`) | Covered by the database backup — the `.po`/`.mo` files are rebuilt from it at boot and need no separate backup |
| App Service configuration / env vars | Azure Key Vault / App Service settings | **High** — secrets and keys; back up the *inventory* and *rotation procedures*, not the values themselves |
| Application code | Git repository | Covered by version control — not separately backed up |

---

## 2. PostgreSQL Backup

### Logical backup (pg_dump)

Schedule daily logical backups. Store encrypted and off-server:

```bash
# Full database dump (run as postgres user or with appropriate credentials)
pg_dump \
  --host=<host> \
  --port=5432 \
  --username=<user> \
  --dbname=<dbname> \
  --format=custom \
  --file=backup_$(date +%Y%m%d_%H%M%S).dump

# Compress and encrypt before storing off-server:
gpg --symmetric --cipher-algo AES256 backup_<timestamp>.dump
```

**Retention recommendation:** Daily for 30 days; weekly for 90 days; monthly for 1 year.

### Point-in-time recovery (PITR)

If your hosting provides managed PostgreSQL (Azure Database for PostgreSQL, AWS RDS, etc.), enable PITR / WAL archiving for RPO < 1 hour. This provides granular recovery to any point in the retention window.

**Azure Database for PostgreSQL:** PITR is enabled by default; retention window configurable (7–35 days on General Purpose tier).

### Azure Flexible Server restore and private networking

When you **restore** from an Azure backup (point-in-time restore, geo-redundant restore, or equivalent), Azure provisions a **new** Flexible Server resource — it is not always an in-place repair on the original hostname.

In typical IFRC-style setups the database tier is **not internet-facing**: access is via **private connectivity only** (Virtual Network integration, private DNS, and **private endpoints**).

**Why this matters for every restore:**

1. The **new server** gets new identifiers (FQDN, resource ID). **`DATABASE_URL` in App Service (or Key Vault) must be updated** once the restore completes and credentials/endpoints are known.
2. **Private endpoints are tied to the server instance.** After a restore creates a new server, existing private endpoints **do not automatically move** to it. The **infrastructure team must recreate or reconfigure private endpoints** (and any associated Private DNS zone records / VNet links) so workloads such as App Service (via VNet integration or private endpoint to the DB subnet path your architecture uses) can reach PostgreSQL again.
3. Until networking is fixed, the application will fail with connection errors even if the data restore succeeded — this is **not** an application bug.

**Runbook expectation:** Treat DB restore as a **joint app + infra** change: open an infra ticket early; do not assume the app team can complete DR alone when private endpoints are required.

After infra confirms connectivity from the app subnet, proceed with [§6 Post-restore verification](#6-post-restore-verification-checklist) and update secrets inventory.

### Verifying the backup (quarterly restore drill)

> The restore drill is **mandatory every quarter** - see **§8 Quarterly restore drill** for the owner, procedure, evidence and pass/fail criteria. The commands below are the technical core of it.

Use **`pg_dump` / `pg_restore`** when you manage backups yourself (e.g. logical dumps to blob storage). For **Azure Flexible Server restore scenarios** that provision a **new** server, follow **§2 — Azure Flexible Server restore and private networking** above before relying on connectivity from App Service.

```bash
# 1. Restore to a scratch / staging Postgres instance
pg_restore \
  --host=<staging-host> \
  --port=5432 \
  --username=<user> \
  --dbname=<dbname> \
  --format=custom \
  backup_<timestamp>.dump

# 2. Connect and verify pgvector extension is present
psql -h <staging-host> -U <user> -d <dbname> -c "\dx"
# Should list vector extension

# 3. Run migration check
cd Backoffice
DATABASE_URL=postgresql://<user>:<pass>@<staging-host>/<dbname> python -m flask db current
# Must return the expected revision
```

---

## 3. Uploaded Files and Document Library

If document uploads are stored on **Azure Files** (mounted volume):

- Azure Files: enable Azure Backup vault for the file share. Schedule daily snapshots.
- Alternatively: sync the mount to Azure Blob Storage with `azcopy sync` on a schedule.

```bash
# Example: sync mounted volume to blob storage
azcopy sync \
  "/mnt/backoffice-files" \
  "https://<storage-account>.blob.core.windows.net/<container>" \
  --recursive
```

**If uploads are on ephemeral local disk (not mounted):** Uploads will be lost on any restart or scale-out. This is not suitable for production — configure a persistent mount or Azure Files.

See: [`../../setup/azure-storage.md`](../../setup/azure-storage.md) and [`../../setup/persistent-translations.md`](../../setup/persistent-translations.md).

---

### Blob storage protection (soft delete and versioning)

Uploads, the static-asset containers and AI/P&B outputs live in Azure Blob Storage. Without protection, an accidental or malicious delete/overwrite is permanent. On **every** storage account that holds production or staging data, enable (Azure Portal -> Storage account -> Data protection, or the CLI below):

| Protection | Purpose | Proposed setting |
|---|---|---|
| Blob soft delete | Recover deleted/overwritten blobs | 30 days (**TBD-OWNER** confirm retention) |
| Container soft delete | Recover a deleted container | 30 days (**TBD-OWNER**) |
| Blob versioning | Roll back an overwritten blob to a previous version | On; add a lifecycle rule to delete versions older than 90 days (**TBD-OWNER**) |
| Point-in-time restore for block blobs | Restore containers to a past instant | On, retention shorter than the soft-delete period (7-29 days) - requires versioning, change feed and soft delete |
| Resource lock (`CanNotDelete`) on the account | Prevents deleting the account itself | On |

```bash
# Enable soft delete + versioning (adjust account / resource group / days)
az storage account blob-service-properties update \
  --account-name <storage-account> --resource-group <rg-name> \
  --enable-delete-retention true --delete-retention-days 30 \
  --enable-container-delete-retention true --container-delete-retention-days 30 \
  --enable-versioning true

# Verify
az storage account blob-service-properties show \
  --account-name <storage-account> --resource-group <rg-name> \
  --query "{blobSoftDelete:deleteRetentionPolicy, containerSoftDelete:containerDeleteRetentionPolicy, versioning:isVersioningEnabled}"

# Recover a soft-deleted blob
az storage blob undelete --account-name <storage-account> --container-name <container> --name <blob> --auth-mode login
```

Soft delete and versioning are **not a backup**: they do not protect against deleting the storage account or a region outage. For that, use geo-redundant storage (GRS/GZRS) or a scheduled `azcopy sync` to a second account (see §3). Record in the DR drill (§8) that a deleted test blob was recovered.

---

## 4. Local Development Database

**PostgreSQL is required for all environments including local development** — there is no SQLite fallback. The application uses PostgreSQL-specific features (`JSONB`, `pgvector`, FTS GIN indexes) that are incompatible with SQLite.

Back up your local development database the same way as any PostgreSQL instance:
```bash
pg_dump -h localhost -U app hum_databank > backup_local.sql
```

See [Flask-Migrate & pgvector](flask-migrate-and-pgvector.md) §4 for a Docker quickstart to run PostgreSQL locally.

---

## 5. Secrets and Configuration Inventory

Do not store secret values in git. Back up:

- An **inventory** of which secrets exist and what they configure.
- **Rotation procedures** for each secret (how to generate a new value, where to update it, what downstream systems depend on it).
- Key Vault access policies (who can read/rotate each secret).

**Secrets that, if lost, require coordinated rotation:**
- `SECRET_KEY` — invalidates all browser sessions and JWTs signed with the prior key
- `DATABASE_URL` — app cannot start without this; **after an Azure Flexible Server restore** the hostname often changes — update this only after infra has recreated private endpoints and validated connectivity (see **§2 — Azure Flexible Server restore and private networking**, above)
- `OPENAI_API_KEY` — AI features stop working
- Credentials for outbound notification delivery (if configured) — notification sends fail until updated
- SMTP credentials — email notifications stop

---

## 6. Post-Restore Verification Checklist

Run after any restore operation (full or partial):

```bash
# 1. Confirm migration revision matches expected
python -m flask db current
# Compare with the revision from before the incident

# 2. Confirm single migration head
python -m flask db heads
# Must be exactly ONE head

# 3. Confirm pgvector extension is functional
python -m flask db upgrade  # should report "already up to date" or apply pending migrations safely

# 4. Smoke test: login
# Open browser → login as System Manager → admin dashboard loads

# 5. Smoke test: one read-only admin page
# Admin → User Management (or Countries) → list loads with expected data

# 6. Smoke test: one write path
# Admin → edit an existing record → save → confirm saved

# 7. AI health check
# GET /api/ai/v1/health → { "status": "ok", "rag_enabled": true }

# 8. RAG sanity check
# Send a test chat message that requires document search → confirm a response is returned
```

**After a restore from an older snapshot:**
- Any data entered after the snapshot time is lost — communicate this clearly to focal points.
- Re-open any AES assignments that were in progress at restore time if needed.
- If the restored DB is behind the current code's migration revision: run `flask db upgrade` to apply the forward migrations.

---

## 7. Recovery Point and Recovery Time Objectives (RPO / RTO)

### Status of targets

| Item | Status | Owner |
|------|--------|-------|
| Technical capability (what the platform can achieve) | Documented below | Engineering |
| **Agreed business targets** (the numbers the organisation commits to) | **NEEDS-USER - `TBD-OWNER`** | Business owner + infrastructure team |
| Last verified by a drill | `TBD` (record date and result in §8) | Engineering |

The "proposed" columns are placeholders derived from what the Azure services below can deliver. **Do not quote them externally until the owner has confirmed or replaced them.**

### Recovery Point Objective (data loss tolerance)

| Asset | Mechanism | Technical RPO | Proposed target |
|-------|-----------|---------------|-----------------|
| PostgreSQL (managed, PITR) | Azure PITR / WAL archiving | minutes (to ~5 min) | **TBD-OWNER** (placeholder: <= 1 hour) |
| PostgreSQL (logical dump only) | Daily `pg_dump` | up to 24 hours | **TBD-OWNER** (placeholder: <= 24 hours) |
| Uploaded files / document library (Blob) | Soft delete + versioning (+ GRS/azcopy copy) | near-zero for deletes/overwrites; copy lag for region loss | **TBD-OWNER** (placeholder: <= 24 hours) |
| Application configuration | App Service settings / Key Vault inventory | n/a (inventory kept in §5) | **TBD-OWNER** |
| Application code / images | Git + ACR immutable `:<sha>` tags | zero | zero |

### Recovery Time Objective (time to restore service)

| Scenario | Technical RTO | Proposed target | Approach |
|----------|---------------|-----------------|----------|
| Config change rollback | < 5 min | **TBD-OWNER** (placeholder: 15 min) | Revert App Service setting |
| Code rollback (no migration) | < 10 min | **TBD-OWNER** (placeholder: 30 min) | Redeploy the previous `:<sha>` image ([Azure App Service](../deployment/azure-app-service.md) §7) |
| DB restore from snapshot (same day) | < 30 min | **TBD-OWNER** (placeholder: 2 hours) | pg_restore from daily backup (self-hosted or reachable host) |
| DB restore with PITR | < 1 hr | **TBD-OWNER** (placeholder: 4 hours) | Managed Postgres PITR |
| **Azure Flexible Server restore + private endpoints** | **Hours (plan with infra)** | **TBD-OWNER** (placeholder: 8 hours) | New server instance -> **infra recreates private endpoint / DNS** -> app team updates `DATABASE_URL` -> smoke tests - see **§2 - Azure Flexible Server restore and private networking** |
| Deleted/overwritten blob | minutes | **TBD-OWNER** (placeholder: 1 hour) | Undelete / restore version (see "Blob storage protection") |
| Full disaster recovery (new environment) | 2-4 hrs | **TBD-OWNER** (placeholder: 1 business day) | Provision -> restore DB -> restore files -> configure secrets (often overlaps Flexible Server networking steps above) |

> The technical RTOs above are estimates until a drill (§8) has measured them; replace them with measured times once available.

---

## 8. Quarterly restore drill

A backup that has never been restored is not a backup. Run this drill **every quarter** (calendar quarter end +/- 2 weeks) and after any change to the database tier, backup tooling or storage account.

| Item | Detail |
|------|--------|
| Owner | Engineering lead (**TBD-OWNER** name the person) with the infrastructure team for private-endpoint steps |
| Target environment | **Staging only.** Never restore over production during a drill. |
| Source | Latest production PITR point or the latest `pg_dump` (the same artifact you would use in a real incident) |
| Tooling | Restore to a scratch/staging server with the commands in "Verifying the backup (quarterly restore drill)" under §2. The [Load Database Dump to Staging](../../../../.github/workflows/load-database-dump-to-stage.yml) workflow automates loading a dump into staging. |

**Procedure**

1. Record the start time and the backup/PITR timestamp used (this gives the measured **RPO**).
2. Restore the database into staging (new server if testing Flexible Server PITR - include the private-endpoint/DNS steps from §2 so the infra hand-off is rehearsed).
3. Confirm the pgvector extension, `flask db current` (expected revision) and `flask db heads` (one head).
4. Run the §6 post-restore verification checklist on staging.
5. Blob protection: delete a test blob in the staging uploads container and recover it (undelete or previous version); confirm the app serves it again.
6. Record the end time (this is the measured **RTO**) and any manual steps that were slow or unclear.
7. Tear down scratch resources and remove restored personal data from staging if it contains production data (follow your data-handling policy).

**Pass criteria:** restore completes, app logs in and reads/writes on the restored data, measured RPO/RTO are within the agreed targets in §7 (once the owner has confirmed them), and every gap is filed as a ticket.

**Evidence log** (append one row per drill; keep detailed notes in the ticket):

| Date | Performed by | Backup / PITR timestamp | Measured RPO | Measured RTO | Result | Ticket |
|------|--------------|-------------------------|--------------|--------------|--------|--------|
| `TBD` (first drill not yet recorded) | | | | | | |

