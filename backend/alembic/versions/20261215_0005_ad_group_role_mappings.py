"""role mappings can name an Active Directory group

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-15 10:00:00.000000
"""
import sqlalchemy as sa
from alembic import op


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # room for an AD group's distinguished name
    op.alter_column('role_mappings', 'claim_value', existing_type=sa.String(length=128), type_=sa.String(length=512),
                    existing_nullable=False)


def downgrade() -> None:
    op.execute("delete from role_mappings where claim_type = 'ad_group' and length(claim_value) > 128")
    op.alter_column('role_mappings', 'claim_value', existing_type=sa.String(length=512), type_=sa.String(length=128),
                    existing_nullable=False)
