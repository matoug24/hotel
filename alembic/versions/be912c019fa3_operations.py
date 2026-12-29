"""Listing controls, subscription billing, guest services and account protection."""

import sqlalchemy as sa

from alembic import op

revision = "be912c019fa3"
down_revision = "d814c51746ac"


def upgrade():
    op.add_column("mobile_sessions", sa.Column("webpush", sa.JSON))
    op.add_column("users", sa.Column("recovery", sa.String))
    op.add_column(
        "site_config",
        sa.Column("options", sa.JSON, nullable=False, server_default="{}"),
    )
    op.add_column(
        "site_config",
        sa.Column("billing", sa.JSON, nullable=False, server_default="{}"),
    )
    op.add_column(
        "site_config",
        sa.Column("suspended", sa.Boolean, nullable=False, server_default=sa.false()),
    )
    op.add_column("users", sa.Column("mfa", sa.String))
    op.add_column("users", sa.Column("last_totp", sa.Integer))
    op.add_column(
        "room_types", sa.Column("timing", sa.JSON, nullable=False, server_default="{}")
    )
    op.add_column(
        "room_units",
        sa.Column("condition", sa.String, nullable=False, server_default="ready"),
    )
    op.add_column(
        "bookings", sa.Column("terms", sa.JSON, nullable=False, server_default="{}")
    )
    op.create_table(
        "guest_actions",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "booking_id",
            sa.Integer,
            sa.ForeignKey("bookings.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("kind", sa.String, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("image", sa.LargeBinary),
        sa.Column("result", sa.String, nullable=False, server_default="open"),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewer", sa.String),
    )
    op.create_table(
        "payment_entries",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "site_id",
            sa.Integer,
            sa.ForeignKey("site_config.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("booking_id", sa.Integer, sa.ForeignKey("bookings.id")),
        sa.Column("amount", sa.Numeric(16, 3), nullable=False),
        sa.Column("currency", sa.String, nullable=False),
        sa.Column("actor", sa.String, nullable=False),
        sa.Column("reference", sa.String, nullable=False),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "tickets",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "site_id",
            sa.Integer,
            sa.ForeignKey("site_config.id"),
            nullable=False,
            index=True,
        ),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("answer", sa.Text),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "outbound",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "notice_id",
            sa.Integer,
            sa.ForeignKey("notices.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("channel", sa.String, nullable=False),
        sa.Column("recipient", sa.String, nullable=False),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("due", sa.DateTime(timezone=True), nullable=False, index=True),
        sa.Column("state", sa.String, nullable=False, server_default="queued"),
    )
    op.create_table(
        "login_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            index=True,
        ),
        sa.Column("token", sa.String, unique=True, nullable=False),
        sa.Column("device", sa.String, nullable=False),
        sa.Column("revoked", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute("""INSERT INTO payment_entries(site_id,booking_id,amount,currency,actor,reference,created)
        SELECT b.site_config_id,b.id,b.deposit_amount,s.currency,'Migration','Opening balance',now()
        FROM bookings b JOIN site_config s ON s.id=b.site_config_id WHERE b.deposit_amount>0""")


def downgrade():
    raise RuntimeError(
        "Restore the pre-release snapshot to preserve the ledger and guest requests."
    )
