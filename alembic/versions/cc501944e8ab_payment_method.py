"""Record settlement methods without inferring historical data."""
import sqlalchemy as sa
from alembic import op

revision = "cc501944e8ab"
down_revision = "b6524b190e36"


def upgrade():
    op.add_column("payment_entries", sa.Column("method", sa.String(24)))


def downgrade():
    op.drop_column("payment_entries", "method")
