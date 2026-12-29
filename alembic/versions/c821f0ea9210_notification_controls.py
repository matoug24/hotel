"""Owner-controlled booking notifications."""

import sqlalchemy as sa
from alembic import op

revision = "c821f0ea9210"
down_revision = "be912c019fa3"


def upgrade():
    settings = op.create_table(
        "notification_settings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("settings", sa.JSON, nullable=False, server_default="{}"),
    )
    op.bulk_insert(settings, [{"id": 1}])
    op.add_column(
        "site_config",
        sa.Column("notification_policy", sa.JSON, nullable=False, server_default="{}"),
    )
    op.add_column(
        "notices",
        sa.Column("visible", sa.Boolean, nullable=False, server_default=sa.true()),
    )
    op.add_column("notices", sa.Column("payment", sa.String(64)))
    op.add_column("outbound", sa.Column("sent_at", sa.DateTime(timezone=True)))
    op.create_index("ix_outbound_sent_at", "outbound", ["sent_at"])


def downgrade():
    op.drop_column("outbound", "sent_at")
    op.drop_column("notices", "payment")
    op.drop_column("notices", "visible")
    op.drop_column("site_config", "notification_policy")
    op.drop_table("notification_settings")
