"""Add abrp_idle_only_on_change option to car_settings.

Revision ID: 0006_abrp_idle_only_on_change
Revises: 0005_abrp_integration
Create Date: 2026-12-29
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_abrp_idle_only_on_change"
down_revision = "0005_abrp_integration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "car_settings",
        sa.Column(
            "abrp_idle_only_on_change",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("car_settings", "abrp_idle_only_on_change")
