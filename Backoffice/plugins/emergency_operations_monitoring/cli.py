"""CLI: flask emergency-operations-sync"""

from __future__ import annotations

import click
from flask.cli import with_appcontext


def register_cli(app):
    @app.cli.command("emergency-operations-sync")
    @click.option(
        "--include-closed",
        is_flag=True,
        expose_value=False,
        help="Accepted for compatibility. Closed operations are always included.",
    )
    @with_appcontext
    def emergency_operations_monitoring_sync():
        """Pull every approved DREF stage from the public GO dref3 API."""
        from plugins.emergency_operations_monitoring.services.go_sync import GoSyncBusy, sync_from_go

        try:
            summary = sync_from_go()
        except GoSyncBusy:
            click.echo("A GO sync is already running.")
            return
        click.echo(
            f"created={summary['created']} updated={summary['updated']} appeals={summary['appeals']}"
        )

    @app.cli.command("emergency-operations-seed-demo")
    @click.option("--appeal-code", default=None, help="Operation to fill: MDRNP022 (Emergency Appeal, the default) or MDRBD041 (DREF).")
    @with_appcontext
    def emergency_operations_monitoring_seed_demo(appeal_code):
        """Fill a stored appeal with invented monitoring data for a presentation. Staging only."""
        from plugins.emergency_operations_monitoring.services.demo_seed import (
            DEMO_APPEAL_CODE,
            DemoSeedError,
            seed_demo_monitoring,
        )

        try:
            summary = seed_demo_monitoring(appeal_code or DEMO_APPEAL_CODE)
        except DemoSeedError as exc:
            raise click.ClickException(str(exc))
        click.echo(
            f"{summary['appeal_code']}: plan v{summary['plan_version']}, {summary['activities']} activities, "
            f"{summary['indicators']} indicators, {summary['reports']} reports, "
            f"{summary['cycles_opened']} cycles opened"
        )

    @app.cli.command("emergency-operations-backfill-projects")
    @with_appcontext
    def emergency_operations_monitoring_backfill_projects():
        """Create a project for every synced operation, and cycles where the plan is validated."""
        from plugins.emergency_operations_monitoring.services.project_link import backfill_projects

        summary = backfill_projects()
        click.echo(
            f"projects={summary['projects']} cycles={summary['cycles']} skipped={summary['skipped']}"
        )
