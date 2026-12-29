"""Property language and domain, admin devices, activity and push delivery."""

import sqlalchemy as sa

from alembic import op

revision = "d814c51746ac"
down_revision = "72c91ad260ef"


def upgrade():
    op.add_column(
        "site_config",
        sa.Column(
            "listing_language", sa.String(10), nullable=False, server_default="both_ar"
        ),
    )
    op.add_column(
        "site_config", sa.Column("custom_domain", sa.String(253), unique=True)
    )
    op.add_column("site_config", sa.Column("domain_key", sa.String(64)))
    op.add_column("site_config", sa.Column("domain_state", sa.String(12)))
    op.create_table(
        "mobile_sessions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("version", sa.Integer, nullable=False),
        sa.Column("digest", sa.String(64), nullable=False, unique=True),
        sa.Column("expires", sa.DateTime(timezone=True), nullable=False),
        sa.Column("device", sa.String(256), unique=True),
        sa.Column("locale", sa.String(2), nullable=False),
        sa.Column("read_through", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_table(
        "notices",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "site_config_id",
            sa.Integer,
            sa.ForeignKey("site_config.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "booking_id",
            sa.Integer,
            sa.ForeignKey("bookings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_notices_site", "notices", ["site_config_id", "id"])
    op.create_table(
        "push_deliveries",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "notice_id",
            sa.Integer,
            sa.ForeignKey("notices.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "session_id",
            sa.Integer,
            sa.ForeignKey("mobile_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("due", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_push_due", "push_deliveries", ["due"])


def downgrade():
    raise RuntimeError(
        "Use a pre-upgrade backup to preserve domain settings and notifications."
    )
