# Assistant / IDE pointer

Coding-agent instructions for this repository live in **[`AGENTS.md`](AGENTS.md)** (open [agents.md](https://agents.md/) format). Plugin work also follows **[`Backoffice/plugins/AGENTS.md`](Backoffice/plugins/AGENTS.md)**. The closest `AGENTS.md` to the file being edited wins.

Canonical **tracked** engineering documentation is **[`docs/DEVELOPER-HANDBOOK.md`](docs/DEVELOPER-HANDBOOK.md)** — architecture, local setup (Backoffice, Website, Mobile), migrations policy, AI/RAG, mobile API surface, template/CSS conventions, and troubleshooting.

Do **not** grow long-lived duplicates here; edit `AGENTS.md` for agent commands and the handbook for engineering reference so clones and reviewers stay aligned.

**Creating or changing a plugin (`Backoffice/plugins/**`)?** Follow [`Backoffice/plugins/AGENTS.md`](Backoffice/plugins/AGENTS.md) and the CI-enforced contract in [`Backoffice/plugins/README.md`](Backoffice/plugins/README.md#plugin-contract-enforced) (rules in `.cursor/rules/plugin-development.mdc`). Every plugin needs a guarded `/admin/plugins/<plugin_id>/settings` page, `plugin.json`, README and tests; start from `Backoffice/app/sample_plugin_package/`. The `Plugin contract` GitHub workflow blocks PRs and pushes to `main` otherwise.

**Checking whether a revision is ready to deploy to production?** Run `python scripts/ops/check_deploy_readiness.py --from-prod --candidate origin/main` from `Backoffice/` (rules in `.cursor/rules/deploy-readiness.mdc`). Do not invent a one-off prod restore, snapshot, or migrate. `NOT READY` is a blocker. The check never writes to production.

Other entry points:

- **[`CONTRIBUTING.md`](CONTRIBUTING.md)** — branches, PRs, CI, collaboration  
- **[`docs/README.md`](docs/README.md)** — documentation index  
- **[`Backoffice/docs/README.md`](Backoffice/docs/README.md)** — Backoffice user & setup docs  
- **[`Backoffice/docs/runbooks/README.md`](Backoffice/docs/runbooks/README.md)** — operations & incidents  
