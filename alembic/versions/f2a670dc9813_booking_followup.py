"""Guest follow-up, payment evidence and reminder revisions."""

from alembic import op
import sqlalchemy as sa

revision = "f2a670dc9813"
down_revision = "c821f0ea9210"


def upgrade():
    for col in ("refund_approved", "refund_paid", "retained_fee"):
        op.add_column(
            "bookings",
            sa.Column(col, sa.Numeric(16, 3), nullable=False, server_default="0"),
        )
    op.execute("""UPDATE bookings SET terms=jsonb_set(terms::jsonb,'{closure}','"expired"'::jsonb)::json
        WHERE status='cancelled' AND EXISTS(SELECT 1 FROM notices WHERE notices.booking_id=bookings.id AND kind='expired')""")
    op.add_column("bookings", sa.Column("group_code", sa.String()))
    op.create_index("ix_bookings_group_code", "bookings", ["group_code"])
    for table in ("bookings", "notices"):
        op.add_column(
            table,
            sa.Column(
                "schedule_revision", sa.Integer(), nullable=False, server_default="0"
            ),
        )
    for key, kind in [
        ("batch", sa.String),
        ("original", sa.JSON),
        ("explanation", sa.Text),
        ("resolved_version", sa.Integer),
        ("payment_id", sa.Integer),
    ]:
        op.add_column("guest_actions", sa.Column(key, kind()))
    op.create_foreign_key(
        "fk_action_payment", "guest_actions", "payment_entries", ["payment_id"], ["id"]
    )
    op.create_unique_constraint("uq_action_payment", "guest_actions", ["payment_id"])
    op.add_column("outbound", sa.Column("reason", sa.String()))
    op.add_column("outbound", sa.Column("follow_up", sa.Text()))


def downgrade():
    for col in ("refund_approved", "refund_paid", "retained_fee"):
        op.drop_column("bookings", col)
    for col in ("reason", "follow_up"):
        op.drop_column("outbound", col)
    op.drop_constraint("uq_action_payment", "guest_actions", type_="unique")
    op.drop_constraint("fk_action_payment", "guest_actions", type_="foreignkey")
    for col in ("batch", "original", "explanation", "resolved_version", "payment_id"):
        op.drop_column("guest_actions", col)
    for table in ("bookings", "notices"):
        op.drop_column(table, "schedule_revision")
    op.drop_index("ix_bookings_group_code", table_name="bookings")
    op.drop_column("bookings", "group_code")
