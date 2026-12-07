# Repository hygiene: tracked files that should not be tracked (OPS-18)

> **Audience:** whoever merges the remediation branch. The remediation agent is not allowed to run git writes, so
> the index changes below are **commands for the coordinator**, not something already done.

## 1. Tableau workbook at the repo root

`UPR Visuals.twb` (repo root) is a Tableau authoring file. It is not read by any code. It is already listed in
`.gitignore` for new copies; the committed copy still needs to leave the index (the file stays on disk):

```bash
git rm --cached "UPR Visuals.twb"
```

If the workbook is still needed, keep it in the team's shared drive, not the repository.

## 2. `pb_progress` debug figures

`Backoffice/plugins/ifrc/pb_progress/visuals/_debug_figures/` holds generated HTML/PNG output from local debugging of
the PB progress visuals (`SP1.html`, `SP1.png`, `ws*/report/figures/...`). Nothing imports them. The directory is now
in `.gitignore`; remove the tracked copies from the index (files stay on disk):

```bash
git rm -r --cached Backoffice/plugins/ifrc/pb_progress/visuals/_debug_figures
```

Then commit both changes together with the `.gitignore` update:

```bash
git add .gitignore
git commit --trailer "Co-authored-by: Cursor <cursoragent@cursor.com>" -m "chore: untrack Tableau workbook and pb_progress debug figures"
```

Permanently shrinking history (e.g. `git filter-repo`) is **not** recommended: the files are small and rewriting
history would invalidate every clone and open PR.

## 3. `Website/data/data.json` (about 22 MB) - DEFERRED (P3)

`Website/data/data.json` is **generated** by `Website/scripts/sync-data.js` (`npm run sync:data`), which pulls the
dataset from the Backoffice API. The `Website/Dockerfile` already regenerates it at image build time (with the
`backoffice_api_key` build secret) and falls back to the committed copy if the sync fails. That fallback is the only
reason the file is tracked, which makes it:

- a 22 MB blob re-committed whenever the data changes (repository growth, noisy diffs),
- a stale-data risk if the build-time sync silently fails (the Dockerfile only warns).

Proposed plan (not done - it needs a product decision on whether the website may ever build without the API):

1. Decide the failure policy: **fail the Docker build** when the sync fails (preferred) vs. keep a fallback.
2. If failing the build: add `Website/data/data.json` (and `metadata.json`) to `Website/.gitignore`, run
   `git rm --cached Website/data/data.json`, and change the `|| echo ...` in `Website/Dockerfile` to a hard failure.
3. If a fallback is required: store a small, trimmed seed dataset instead of the full export, or publish the export
   as a build artifact / blob and download it in the Dockerfile.
4. Document the local workflow (`npm run sync:data` before `npm run dev`) in `Website/README.md`.

## 4. Preventing recurrence

- `.pre-commit-config.yaml` includes `check-added-large-files` (2 MB limit) and `detect-private-key`.
- Generated output belongs under a gitignored path; add the pattern to `.gitignore` in the same change that starts
  generating it.
