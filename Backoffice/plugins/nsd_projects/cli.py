"""CLI commands owned by the NSD Projects plugin (discovered by app.plugins.cli_discovery)."""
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

    @app.cli.command("nsd-sync-audience")
    @with_appcontext
    def nsd_sync_audience():
        """Apply the NSD Access Groups (focal points, PMs, NSD Team) to every NSD report cycle."""
        from app import db
        from app.models.assignments import AssignedForm
        from app.models.projects import Project
        from app.services.projects.service import parse_cycle_slot
        from plugins.nsd_projects.constants import FINAL_SLOT
        from plugins.nsd_projects.importer import restrictions

        cycles = (
            db.session.query(AssignedForm)
            .join(Project, Project.id == AssignedForm.project_id)
            .filter(AssignedForm.scope == "project_cycle", Project.portfolio == "NSD")
            .all()
        )
        for af in cycles:
            slot = parse_cycle_slot(af.period_name)
            restrictions.sync_nsd_audience_on_assignment(af.id, allow_focal=(slot == FINAL_SLOT), allow_pm=True)
        db.session.commit()
        click.echo(f"cycles: {len(cycles)}; NSD admins added to the NSD Team: {restrictions.add_nsd_admins_to_team()}")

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
