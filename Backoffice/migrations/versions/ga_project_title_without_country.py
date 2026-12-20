"""Store Global Award project titles without the country name.

Revision ID: ga_project_title_without_country
Revises: add_scheduled_assignment_create
Create Date: 2026-12-20

Country is already on ``project.country_id``. Titles such as
``Global Award — Bangladesh`` become ``Global Award``. The downgrade
rebuilds the old suffix from the country row.
"""

from alembic import op
import sqlalchemy as sa


revision = "ga_project_title_without_country"
down_revision = "add_scheduled_assignment_create"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            UPDATE project
            SET title = 'Global Award'
            WHERE portfolio = 'Global Award'
              AND title LIKE 'Global Award — %'
            """
        )
    )


def downgrade():
    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            UPDATE project AS p
            SET title = 'Global Award — ' || c.name
            FROM country AS c
            WHERE p.country_id = c.id
              AND p.portfolio = 'Global Award'
              AND p.title = 'Global Award'
            """
        )
    )
