"""CLI commands owned by the NSD Projects plugin (discovered by app.plugins.cli_discovery)."""
import sys

import click
from flask.cli import with_appcontext


def register_cli(app):
    @app.cli.command("nsd-migrate-projects")
    @click.option("--dry-run", is_flag=True, help="Simulate AES remaps without writing them.")
    @with_appcontext
    def nsd_migrate_projects(dry_run):
        """Backfill core projects and remap legacy NSD report AES onto shared slots."""
        from plugins.nsd_projects.migrate import run_migration

        result = run_migration(dry_run=dry_run)
        click.echo(f"dry_run={result['dry_run']}")
        click.echo(f"projects: {result['projects']}")
        click.echo(f"remap: {result['remap']}")

    @app.cli.command("nsd-migrate-slots")
    @click.option("--dry-run", is_flag=True, help="Count remaps without writing them.")
    @with_appcontext
    def nsd_migrate_slots(dry_run):
        """Repoint shared NSD CBF slots onto per-project cycle assignments."""
        from plugins.nsd_projects.migrate_slots import run_slot_migration

        result = run_slot_migration(dry_run=dry_run)
        click.echo(f"dry_run={result['dry_run']}")
        click.echo(f"slots: {result['slots']}")

    @app.cli.command("nsd-refresh")
    @click.option("--skip-command", is_flag=True, help="Import the workbook without running NSD_REFRESH_COMMAND first.")
    @with_appcontext
    def nsd_refresh(skip_command):
        """Run NSD_REFRESH_COMMAND, then import NSD_REFRESH_WORKBOOK (for cron; same lock as the scheduled job).

        Exit code 0 when done or skipped because another import holds the lock, 1 when it failed, 2 when some
        projects failed.
        """
        from plugins.nsd_projects import refresh

        result = refresh.run_refresh(with_command=not skip_command, source=refresh.CLI_SOURCE_LABEL)
        click.echo(f"{result['state']}: {result.get('summary') or result.get('reason') or ''}")
        if result.get("change_log_id"):
            click.echo(f"change log: {result['change_log_id']}")
        if result["state"] == "failed":
            sys.exit(1)
        if result.get("failed"):
            sys.exit(2)

    @app.cli.command("nsd-ensure-templates")
    @click.option("--dry-run", is_flag=True, help="Show what would change without writing it.")
    @click.option("--draft", is_flag=True,
                  help="Apply the NSD structure to each template's existing draft version (deploy it in the Form "
                       "Builder afterwards) instead of the published version.")
    @click.option("--enable-pdf", is_flag=True, help="Turn PDF export on for NSD templates that have it off.")
    @with_appcontext
    def nsd_ensure_templates(dry_run, draft, enable_pdf):
        """Create missing NSD report templates and bring existing ones up to the NSD structure, safely.

        Never publishes a draft and never renames or archives items that hold answers; structural changes to a
        template that reports use are refused unless --draft is given.
        """
        from plugins.nsd_projects.ensure_templates import describe, ensure_cbf_report_templates

        reports = ensure_cbf_report_templates(dry_run=dry_run, draft=draft, enable_pdf=enable_pdf)
        click.echo(f"dry_run={dry_run} draft={draft}")
        for line in describe(reports):
            click.echo(line)
        if any(r.outcome in ("refused", "missing") for r in reports):
            sys.exit(1)

    @app.cli.command("nsd-sync-team")
    @click.option("--dry-run", is_flag=True, help="List the changes without writing them.")
    @with_appcontext
    def nsd_sync_team(dry_run):
        """Make the NSD Team Access Group hold exactly the holders of the role Admin: NSD funds."""
        from plugins.nsd_projects.importer import restrictions

        result = restrictions.sync_nsd_team(dry_run=dry_run)
        click.echo(f"dry_run={dry_run} added={len(result['added'])} removed={len(result['removed'])}")
        for email in result["added"]:
            click.echo(f"  + {email}")
        for email in result["removed"]:
            click.echo(f"  - {email}")

    @app.cli.command("nsd-revoke-country-grants")
    @click.option("--dry-run/--apply", default=True,
                  help="Only list (default), or replace the safe country grants by project grants.")
    @with_appcontext
    def nsd_revoke_country_grants(dry_run):
        """List the country grants the NSD import gave to MOMO contacts; --apply removes the ones nothing else
        explains, after giving access to each of the person's NSD projects."""
        from plugins.nsd_projects.importer.access_cleanup import review_country_grants

        rows = review_country_grants(apply=not dry_run)
        for row in rows:
            click.echo(row.line())
        removed = sum(1 for r in rows if r.remove)
        verb = "removed" if not dry_run else "would be removed"
        click.echo(f"dry_run={dry_run} grants={len(rows)} {verb}={removed} kept={len(rows) - removed}")

    @app.cli.command("nsd-sync-audience")
    @with_appcontext
    def nsd_sync_audience():
        """Apply the NSD Access Groups (focal points, PMs, NSD Team) to every NSD report cycle.

        Overwrites admin changes to the NSD groups of a cycle on purpose; later imports treat the result as MOMO's.
        """
        from app import db
        from app.models.assignments import AssignedForm
        from app.models.projects import Project
        from app.services.projects.service import parse_cycle_slot
        from plugins.nsd_projects.constants import focal_may_report
        from plugins.nsd_projects.importer import restrictions
        from plugins.nsd_projects.importer.lock import ImportBusy, single_import
        from plugins.nsd_projects.importer.ownership import FieldOwnership

        try:
            with single_import():
                rows = (
                    db.session.query(AssignedForm, Project)
                    .join(Project, Project.id == AssignedForm.project_id)
                    .filter(AssignedForm.scope == "project_cycle", Project.portfolio == "NSD")
                    .all()
                )
                ownership = FieldOwnership.load()
                for af, project in rows:
                    slot = parse_cycle_slot(af.period_name) or ""
                    desired = restrictions.sync_nsd_audience_on_assignment(
                        af.id, allow_focal=focal_may_report(project.fund, slot), allow_pm=True
                    )
                    ownership.remember(af.id, "audience", desired)
                ownership.stage()
                db.session.commit()
                ownership.committed()
                team = restrictions.sync_nsd_team()
        except ImportBusy:
            click.echo("Another NSD import or refresh is running; try again later.")
            sys.exit(1)
        click.echo(f"cycles: {len(rows)}; NSD Team: {len(team['added'])} added, {len(team['removed'])} removed")

    @app.cli.command("nsd-clean-empty-outcomes")
    @click.option("--dry-run", is_flag=True, help="Count what would change without writing it.")
    @with_appcontext
    def nsd_clean_empty_outcomes(dry_run):
        """Remove blank outcomes (nothing in them) from NSD project plans and saved outcomes tables."""
        from plugins.nsd_projects.logframe_clean import clean

        click.echo(f"dry_run={dry_run} {clean(dry_run=dry_run)}")

    @app.cli.command("nsd-convert-action-points")
    @click.option("--dry-run", is_flag=True, help="Count conversions without writing them.")
    @with_appcontext
    def nsd_convert_action_points(dry_run):
        """Move the old action point repeat entries of NSD quarterly reports into the follow-up tables."""
        from plugins.nsd_projects.convert_action_points import convert

        click.echo(f"dry_run={dry_run} {convert(dry_run=dry_run)}")

    @app.cli.command("nsd-convert-partner-lists")
    @click.option("--dry-run", is_flag=True, help="Count conversions without writing them.")
    @with_appcontext
    def nsd_convert_partner_lists(dry_run):
        """Turn the legacy partner list fields of NSD final reports into a core matrix, keeping the answers."""
        from plugins.nsd_projects.convert_partner_lists import convert

        click.echo(f"dry_run={dry_run} {convert(dry_run=dry_run)}")
