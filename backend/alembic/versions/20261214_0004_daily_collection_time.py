"""collect a category once a day at a set time

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-14 19:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('collection_schedules', sa.Column('daily_at', sa.String(length=5), nullable=True))
    # Trend component versions: once a day at 10:00 instead of every six hours. A cleared next run time
    # makes the scheduler wait for the next 10:00 instead of collecting as soon as it starts.
    op.execute("""
        update collection_schedules s
           set daily_at = '10:00', interval_minutes = 1440, next_run_at = null
          from integration_instances i
         where i.id = s.instance_id and i.type_key = 'trend_vision_one' and s.category = 'component_versions'
    """)


def downgrade() -> None:
    op.execute("update collection_schedules set interval_minutes = 360 where daily_at is not null")
    op.drop_column('collection_schedules', 'daily_at')
