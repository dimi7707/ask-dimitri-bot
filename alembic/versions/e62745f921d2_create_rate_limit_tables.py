"""create rate limit tables

Revision ID: e62745f921d2
Revises: 23317ecb9ea0
Create Date: 2026-12-17

The daily question limit (adb-010): the cap in force as a one-row table, and one counter row per day.
The Lambda image does not contain `alembic/`, so this is applied from outside (AWS-3) and has to run
*before* the image that reads these tables is deployed. The limiter fails open, so deploying first
would not break the bot: it would silently turn the cap off.
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "e62745f921d2"
down_revision: str | Sequence[str] | None = "23317ecb9ea0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The cap the config row starts with. A literal on purpose: the migration runs from outside the
# Lambda, so reading DAILY_QUESTION_LIMIT here would make its result depend on whoever's shell ran it.
# It must equal that setting's default, which tests/core/test_config.py pins.
SEEDED_DAILY_LIMIT = 50


def upgrade() -> None:
    config_table = op.create_table(
        "question_limit_config",
        # `id` is pinned to true by the CHECK: with it as the primary key, a second row is impossible.
        sa.Column("id", sa.Boolean(), primary_key=True, server_default=sa.true()),
        sa.Column("daily_limit", sa.Integer(), nullable=False),
        sa.CheckConstraint("id", name="ck_question_limit_config_single_row"),
        sa.CheckConstraint("daily_limit > 0", name="ck_question_limit_config_daily_limit_positive"),
    )
    op.bulk_insert(config_table, [{"id": True, "daily_limit": SEEDED_DAILY_LIMIT}])

    op.create_table(
        "daily_question_count",
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.CheckConstraint("count >= 0", name="ck_daily_question_count_count_non_negative"),
    )


def downgrade() -> None:
    op.drop_table("daily_question_count")
    op.drop_table("question_limit_config")
