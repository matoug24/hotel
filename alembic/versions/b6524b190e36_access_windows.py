"""Temporary shared failure counters."""
from alembic import op
import sqlalchemy as sa

revision = "b6524b190e36"
down_revision = "aa8c418a83d1"


def upgrade():
    op.create_table(
        "access_windows",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("failures", sa.Integer(), nullable=False),
        sa.Column("ends", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_access_windows_ends", "access_windows", ["ends"])


def downgrade():
    op.drop_table("access_windows")
