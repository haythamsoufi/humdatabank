"""Open the Global Award Final cycle on the Q4 reporting window.

Revision ID: ga_final_cycle_q4_window
Revises: add_user_dashboard_assignment_view
Create Date: 2026-12-24

The last award report covers 21 Jun to 16 Sep 2027. Earlier imports stored
Final with the whole award window, so the round looked open from 17 Sep 2026.
"""

from datetime import date

from alembic import op
import sqlalchemy as sa


revision = "ga_final_cycle_q4_window"
down_revision = "add_user_dashboard_assignment_view"
branch_labels = None
depends_on = None

_AWARD_START = date(2026, 9, 17)
_Q4_START = date(2027, 6, 21)
_AWARD_END = date(2027, 9, 16)


def upgrade():
    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            UPDATE assigned_form AS af
            SET period_start = :q4_start
            FROM project AS p
            WHERE af.project_id = p.id
              AND p.portfolio = 'Global Award'
              AND af.scope = 'project_cycle'
              AND af.period_name LIKE '%Final'
              AND af.period_start = :award_start
              AND af.period_end = :award_end
            """
        ),
        {"q4_start": _Q4_START, "award_start": _AWARD_START, "award_end": _AWARD_END},
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            UPDATE assigned_form AS af
            SET period_start = :award_start
            FROM project AS p
            WHERE af.project_id = p.id
              AND p.portfolio = 'Global Award'
              AND af.scope = 'project_cycle'
              AND af.period_name LIKE '%Final'
              AND af.period_start = :q4_start
              AND af.period_end = :award_end
            """
        ),
        {"q4_start": _Q4_START, "award_start": _AWARD_START, "award_end": _AWARD_END},
    )
