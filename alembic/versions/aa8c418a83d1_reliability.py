"""Track expiration health, versioned logos and linked payment corrections."""

from alembic import op
import sqlalchemy as sa

revision = "aa8c418a83d1"
down_revision = "f2a670dc9813"


def upgrade():
    op.create_table(
        "expiration_run",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("succeeded", sa.DateTime(timezone=True)),
        sa.Column("failed", sa.DateTime(timezone=True)),
    )
    op.add_column("site_config", sa.Column("logo_url", sa.String()))
    op.add_column("payment_entries", sa.Column("corrects_id", sa.Integer()))
    op.add_column("payment_entries", sa.Column("correction_reason", sa.Text()))
    op.create_foreign_key(
        "fk_payment_correction", "payment_entries", "payment_entries",
        ["corrects_id"], ["id"],
    )
    op.create_index("ix_payment_entries_corrects_id", "payment_entries", ["corrects_id"])


def downgrade():
    if op.get_bind().execute(sa.text(
        "SELECT EXISTS(SELECT FROM payment_entries WHERE corrects_id IS NOT NULL) "
        "OR EXISTS(SELECT FROM site_config WHERE logo_url IS NOT NULL)"
    )).scalar():
        raise RuntimeError("Preserve payment corrections and logo references before downgrade")
    op.drop_index("ix_payment_entries_corrects_id", table_name="payment_entries")
    op.drop_constraint("fk_payment_correction", "payment_entries", type_="foreignkey")
    op.drop_column("payment_entries", "correction_reason")
    op.drop_column("payment_entries", "corrects_id")
    op.drop_column("site_config", "logo_url")
    op.drop_table("expiration_run")
