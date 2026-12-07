"""
CLI commands for AI regression testing.

Usage:
    flask ai-regression validate-fixtures            # schema check, no DB / no LLM (CI-safe)
    flask ai-regression run --suite fixtures         # drive the real engine (DB + OPENAI_API_KEY)
    flask ai-regression run --suite all --output report.json
    flask ai-regression report
    flask ai-regression golden-pairs

Exit codes for ``run``: 0 ran with pass rate >= ``--min-pass-rate`` (default 1.0), 1 pass rate
below it, 2 errors or nothing ran.
"""

import click
import json
from flask.cli import with_appcontext


@click.group("ai-regression")
def ai_regression_cli():
    """AI regression testing commands."""
    pass


@ai_regression_cli.command("validate-fixtures")
@click.option("--fixtures", default=None, help="Fixture JSON path (default: committed golden_regression.json).")
def validate_fixtures(fixtures):
    """Validate the committed regression fixtures (no database, no LLM calls)."""
    from app.services.ai.quality.regression_test import DEFAULT_FIXTURE_PATH, load_fixture_cases

    path = fixtures or DEFAULT_FIXTURE_PATH
    try:
        cases = load_fixture_cases(path)
    except (OSError, ValueError) as exc:
        click.echo(f"INVALID fixtures ({path}): {exc}", err=True)
        raise SystemExit(2)
    by_cat = {}
    for c in cases:
        by_cat[c["category"]] = by_cat.get(c["category"], 0) + 1
    click.echo(f"OK: {len(cases)} fixture case(s) in {path} {by_cat}")


@ai_regression_cli.command("run")
@click.option("--suite", type=click.Choice(["fixtures", "golden", "all"]), default="fixtures", show_default=True,
              help="fixtures = committed cases; golden = reviewed DB pairs; all = both.")
@click.option("--limit", default=50, show_default=True, help="Max golden pairs to run.")
@click.option("--fixtures", default=None, help="Fixture JSON path (default: committed golden_regression.json).")
@click.option("--user", "user_override", default=None,
              help="Run every case as this user (admin|sys|focal|email) instead of the per-case user.")
@click.option("--min-pass-rate", default=1.0, show_default=True, type=float,
              help="Minimum pass ratio required for exit 0 (1.0 = every case must pass).")
@click.option("--output", default=None, help="Write JSON report to this file path.")
@with_appcontext
def run_regression(suite: str, limit: int, fixtures, user_override, min_pass_rate: float, output):
    """Run regression cases through the real chat engine and print a report."""
    from app.services.ai.quality.regression_test import AIRegressionTestRunner, ChatDebugEngine

    click.echo(f"Running AI regression (suite={suite}, limit={limit})...")
    runner = AIRegressionTestRunner(engine=ChatDebugEngine(user_override=user_override))
    try:
        report = runner.run_all(limit=limit, suite=suite, fixture_path=fixtures)
    except (OSError, ValueError) as exc:
        click.echo(f"Could not load cases: {exc}", err=True)
        raise SystemExit(2)
    runner.print_report(report)

    if output:
        import os
        with open(output, "w", encoding="utf-8") as f:
            json.dump(report.to_dict(), f, indent=2, ensure_ascii=False)
        click.echo(f"Report written to {os.path.abspath(output)}")

    # Meaningful exit code for CI: 0 pass, 1 below --min-pass-rate, 2 errors / nothing ran.
    code = report.exit_code(min_pass_rate=min_pass_rate)
    if code:
        raise SystemExit(code)


@ai_regression_cli.command("golden-pairs")
@with_appcontext
def list_golden_pairs():
    """List all available golden Q&A pairs."""
    from app.services.ai.quality.regression_test import AIRegressionTestRunner

    runner = AIRegressionTestRunner()
    pairs = runner.load_golden_pairs(limit=500)
    if not pairs:
        click.echo("No golden pairs found. Complete some trace reviews with ground_truth_answer.")
        return

    click.echo(f"\nFound {len(pairs)} golden pair(s):\n")
    for p in pairs:
        q = (p["query"][:70] + "...") if len(p["query"]) > 73 else p["query"]
        click.echo(f"  Review #{p['review_id']:>4}: {q}")
    click.echo()


@ai_regression_cli.command("report")
@click.option("--last", default=20, show_default=True, help="Show last N regression results from DB.")
@with_appcontext
def show_report(last: int):
    """Show a summary of recent AI quality metrics from stored traces."""
    from app.extensions import db
    from app.models.embeddings import AIReasoningTrace
    from sqlalchemy import func

    traces = (
        db.session.query(AIReasoningTrace)
        .filter(AIReasoningTrace.grounding_score.isnot(None))
        .order_by(AIReasoningTrace.created_at.desc())
        .limit(last)
        .all()
    )

    if not traces:
        click.echo("No grounded traces found yet. Run some queries to populate.")
        return

    avg_grounding = sum(t.grounding_score for t in traces) / len(traces)
    high = sum(1 for t in traces if t.confidence_level == "high")
    medium = sum(1 for t in traces if t.confidence_level == "medium")
    low = sum(1 for t in traces if t.confidence_level == "low")
    likes = sum(1 for t in traces if t.user_rating == "like")
    dislikes = sum(1 for t in traces if t.user_rating == "dislike")

    click.echo(f"\nAI Quality Report (last {last} grounded traces)")
    click.echo("=" * 50)
    click.echo(f"  Avg grounding score : {avg_grounding:.2%}")
    click.echo(f"  Confidence — High   : {high}")
    click.echo(f"  Confidence — Medium : {medium}")
    click.echo(f"  Confidence — Low    : {low}")
    click.echo(f"  User likes          : {likes}")
    click.echo(f"  User dislikes       : {dislikes}")
    click.echo()
