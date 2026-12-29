"""Reconcile hall defaults, local booking times, amounts and session identity."""

import sqlalchemy as sa

from alembic import op

revision = "72c91ad260ef"
down_revision = "01015c050c18"


def upgrade():
    op.alter_column("room_types", "is_system_locked", server_default=sa.false())
    op.alter_column("room_types", "is_active", server_default=sa.true())
    op.alter_column("site_config", "site_type", server_default="hotel")
    op.add_column("site_config", sa.Column("english", sa.JSON()))
    op.add_column("room_types", sa.Column("english", sa.JSON()))
    # Retain the former dollar display for existing properties.
    op.add_column(
        "site_config",
        sa.Column("currency", sa.String(3), nullable=False, server_default="USD"),
    )
    op.alter_column("site_config", "currency", server_default="LYD")
    op.add_column(
        "users",
        sa.Column("session_version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column(
        "bookings",
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
    )
    op.add_column("bookings", sa.Column("request_key", sa.String(), unique=True))
    op.add_column("room_types", sa.Column("session_type", sa.String()))
    op.execute("""
        UPDATE room_types r SET session_type = split_part(r.name, ' ', 1)
        FROM site_config c WHERE c.id=r.site_config_id AND c.site_type='hall'
        AND r.name IN ('Morning Venue', 'Evening Venue')
    """)
    op.execute("""
        DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM room_types r JOIN site_config c ON c.id=r.site_config_id
                   WHERE c.site_type='hall' AND r.session_type IS NULL) THEN
          RAISE EXCEPTION 'Unrecognized hall room names. Map legacy sessions before migration.';
        END IF;
        IF EXISTS (SELECT 1 FROM bookings b JOIN room_types r ON b.room_type_id=r.id
                   WHERE b.status IN ('pending','confirmed','checked_in')
                   AND r.session_type IS NOT NULL AND
                   (b.check_in::date <> b.check_out::date OR
                    (r.session_type='Morning' AND (b.check_in::time <> '09:00' OR b.check_out::time <> '14:00')) OR
                    (r.session_type='Evening' AND (b.check_in::time <> '16:00' OR b.check_out::time <> '23:59:59')))) THEN
          RAISE EXCEPTION 'Review active hall reservations with inconsistent session times before upgrading.';
        END IF;
        END $$;
    """)
    op.create_unique_constraint(
        "uq_hall_session", "room_types", ["site_config_id", "session_type"]
    )
    op.execute("""
        DO $$ BEGIN
        IF EXISTS (SELECT FROM information_schema.columns WHERE table_schema=current_schema()
          AND table_name='bookings' AND column_name='created_at' AND data_type='timestamp without time zone') THEN
          ALTER TABLE bookings ALTER COLUMN created_at TYPE timestamptz USING created_at AT TIME ZONE 'Africa/Tripoli';
        END IF;
        END $$;
    """)
    op.add_column("bookings", sa.Column("hold_until", sa.DateTime(timezone=True)))
    op.execute("""UPDATE bookings b SET hold_until=b.created_at + coalesce(c.booking_expiration_hours,24)*interval '1 hour'
                FROM site_config c WHERE b.site_config_id=c.id AND b.status='pending'""")
    op.execute("""
        DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM bookings WHERE status='pending'
            AND (hold_until IS NULL OR hold_until<=created_at OR coalesce(deposit_amount,0)<>0)) THEN
          RAISE EXCEPTION 'Reconcile pending reservations with payments or missing/invalid deadlines before migration.';
        END IF;
        END $$;
    """)
    for table, column in [
        ("bookings", "deposit_amount"),
        ("bookings", "total_price"),
        ("room_types", "price_per_night"),
    ]:
        op.alter_column(table, column, type_=sa.Numeric(16, 3))
    op.alter_column("seasonal_rates", "multiplier", type_=sa.Numeric(9, 4))
    op.create_index(
        "ix_booking_inventory",
        "bookings",
        ["room_type_id", "status", "check_in", "check_out"],
    )
    op.create_index(
        "ix_booking_dashboard", "bookings", ["site_config_id", "status", "check_in"]
    )
    op.create_table(
        "inquiries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("property_name", sa.String(120), nullable=False),
        sa.Column("phone", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("handled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade():
    raise RuntimeError(
        "Restore the pre-upgrade backup to preserve currency and session data."
    )
