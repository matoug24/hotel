from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import deferred, relationship

from database import Base
from dates import get_current_time


class NotificationSettings(Base):
    __tablename__ = "notification_settings"
    id = Column(Integer, primary_key=True)
    settings = Column(JSON, nullable=False, server_default="{}")


class ExpirationRun(Base):
    __tablename__ = "expiration_run"
    id = Column(Integer, primary_key=True)
    succeeded = Column(DateTime(timezone=True))
    failed = Column(DateTime(timezone=True))


class SiteConfig(Base):
    logo_url = Column(String)
    notification_policy = Column(JSON, nullable=False, server_default="{}")
    options = Column(JSON, nullable=False, server_default="{}")
    billing = Column(JSON, nullable=False, server_default="{}")
    suspended = Column(Boolean, nullable=False, server_default=false())
    __tablename__ = "site_config"
    id = Column(Integer, primary_key=True, index=True)
    extension = Column(String, unique=True, index=True)
    site_type = Column(String, server_default="hotel", nullable=False)
    english = Column(JSON)
    listing_language = Column(String(10), nullable=False, server_default="both_ar")
    custom_domain = Column(String(253), unique=True)
    domain_key = Column(String(64))
    domain_state = Column(String(12))
    currency = Column(String(3), nullable=False, server_default="LYD")
    hotel_name = Column(String, default="Azure Horizon Beach Hotel")
    highlights = Column(String, default="")
    about_description = Column(Text, default="")
    amenities_list = Column(Text, default="")
    rules = Column(Text, default="")
    contact_email = Column(String, default="")
    contact_phone = Column(String, default="")
    address = Column(String, default="")
    map_url = Column(Text, default="")
    facebook = Column(String, default="#")
    instagram = Column(String, default="#")
    youtube = Column(String, default="#")
    is_active = Column(Boolean, default=True)
    theme_id = Column(Integer, default=1)
    booking_expiration_hours = Column(Integer, default=24)
    booking_success_message = Column(
        Text, default="يرجى التواصل مع إدارة المنشأة لتأكيد الطلب."
    )

    max_booking_days = Column(Integer, default=10)
    max_rooms_per_booking = Column(Integer, default=2)

    users = relationship("User", back_populates="config", cascade="all, delete-orphan")
    rooms = relationship(
        "RoomType", back_populates="config", cascade="all, delete-orphan"
    )
    bookings = relationship(
        "Booking", back_populates="config", cascade="all, delete-orphan"
    )
    images = relationship(
        "HeroImage", back_populates="config", cascade="all, delete-orphan"
    )
    seasons = relationship(
        "SeasonalRate", back_populates="config", cascade="all, delete-orphan"
    )
    audit_logs = relationship(
        "AuditLog", back_populates="config", cascade="all, delete-orphan"
    )
    visitors = relationship(
        "Visitor", back_populates="config", cascade="all, delete-orphan"
    )


class User(Base):
    recovery = Column(String)
    mfa = Column(String)
    last_totp = Column(Integer)
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("site_config_id", "username", name="uq_user_tenant_username"),
    )

    id = Column(Integer, primary_key=True, index=True)
    site_config_id = Column(Integer, ForeignKey("site_config.id"))
    session_version = Column(Integer, nullable=False, server_default="1")
    username = Column(String, index=True)
    password_hash = Column(String)
    role = Column(String)
    config = relationship("SiteConfig", back_populates="users")


class HeroImage(Base):
    __tablename__ = "hero_images"
    id = Column(Integer, primary_key=True, index=True)
    site_config_id = Column(Integer, ForeignKey("site_config.id"))
    image_url = Column(String)
    config = relationship("SiteConfig", back_populates="images")


class RoomType(Base):
    timing = Column(JSON, nullable=False, server_default="{}")
    __tablename__ = "room_types"
    id = Column(Integer, primary_key=True, index=True)
    site_config_id = Column(Integer, ForeignKey("site_config.id"))
    name = Column(String, index=True)
    description = Column(Text)
    price_per_night = Column(Numeric(16, 3))
    total_quantity = Column(Integer)
    capacity = Column(Integer, default=2)

    english = Column(JSON)
    session_type = Column(String, nullable=True)
    __table_args__ = (
        UniqueConstraint("site_config_id", "session_type", name="uq_hall_session"),
    )
    is_system_locked = Column(Boolean, server_default=false(), nullable=False)
    is_active = Column(Boolean, server_default=true(), nullable=False)

    config = relationship("SiteConfig", back_populates="rooms")
    images = relationship(
        "RoomImage", back_populates="room", cascade="all, delete-orphan"
    )
    units = relationship(
        "RoomUnit", back_populates="room_type", cascade="all, delete-orphan"
    )
    seasons = relationship(
        "SeasonalRate", back_populates="room", cascade="all, delete-orphan"
    )


class RoomUnit(Base):
    condition = Column(String, nullable=False, server_default="ready")
    __tablename__ = "room_units"
    id = Column(Integer, primary_key=True, index=True)
    room_type_id = Column(Integer, ForeignKey("room_types.id"))
    label = Column(String)
    room_type = relationship("RoomType", back_populates="units")
    bookings = relationship("Booking", back_populates="assigned_unit")


class RoomImage(Base):
    __tablename__ = "room_images"
    id = Column(Integer, primary_key=True, index=True)
    room_id = Column(Integer, ForeignKey("room_types.id"))
    image_url = Column(String)
    room = relationship("RoomType", back_populates="images")


class Booking(Base):
    refund_approved = Column(Numeric(16, 3), nullable=False, server_default="0")
    refund_paid = Column(Numeric(16, 3), nullable=False, server_default="0")
    retained_fee = Column(Numeric(16, 3), nullable=False, server_default="0")

    @property
    def balance_due(self):
        """Use booked amounts. Closed reservations carry no payable guest balance."""
        if self.display_status in ("cancelled", "expired") or (
            self.status == "pending" and not self.hold_until
        ):
            return None
        return self.total_price - self.deposit_amount

    @property
    def refund_due(self):
        return self.refund_approved - self.refund_paid

    @property
    def net_received(self):
        return self.deposit_amount + self.retained_fee + self.refund_due

    @property
    def closure_label(self):
        return (self.terms or {}).get("closure") or self.display_status

    group_code = Column(String, index=True)
    schedule_revision = Column(Integer, nullable=False, server_default="0")

    @property
    def display_status(self):
        if (
            self.status == "pending"
            and self.hold_until
            and self.hold_until <= get_current_time()
        ):
            return "expired"
        if (
            self.status == "cancelled"
            and (self.terms or {}).get("closure") == "expired"
        ):
            return "expired"
        return self.status

    def selection(self):
        return [
            self.check_in.isoformat(),
            self.check_out.isoformat(),
            self.room_type_id,
            self.room_unit_id,
        ]

    terms = Column(JSON, nullable=False, server_default="{}")
    actions = relationship("GuestAction", order_by="GuestAction.id")
    __tablename__ = "bookings"
    __table_args__ = (
        Index(
            "ix_booking_inventory", "room_type_id", "status", "check_in", "check_out"
        ),
        Index("ix_booking_dashboard", "site_config_id", "status", "check_in"),
    )
    id = Column(Integer, primary_key=True, index=True)
    site_config_id = Column(Integer, ForeignKey("site_config.id"))
    booking_code = Column(String, index=True)
    hold_until = Column(DateTime(timezone=True))
    request_key = Column(String, unique=True)
    version = Column(Integer, nullable=False, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    room_type_id = Column(Integer, ForeignKey("room_types.id"))
    room_unit_id = Column(Integer, ForeignKey("room_units.id"), nullable=True)
    guest_name = Column(String)
    guest_email = Column(String, nullable=True)
    guest_phone = Column(String, nullable=True)
    check_in = Column(DateTime)
    check_out = Column(DateTime)
    rooms_booked = Column(Integer, default=1)
    guests_count = Column(Integer, default=1)
    status = Column(String, default="pending")
    created_at = Column(DateTime(timezone=True), default=get_current_time)
    total_price = Column(Numeric(16, 3), default=0.0)
    deposit_amount = Column(Numeric(16, 3), default=0.0)
    notes = Column(Text, default="")
    config = relationship("SiteConfig", back_populates="bookings")
    room = relationship("RoomType")
    assigned_unit = relationship("RoomUnit", back_populates="bookings")


class SeasonalRate(Base):
    __tablename__ = "seasonal_rates"
    id = Column(Integer, primary_key=True, index=True)
    site_config_id = Column(Integer, ForeignKey("site_config.id"))
    room_type_id = Column(Integer, ForeignKey("room_types.id"), nullable=True)
    name = Column(String)
    start_date = Column(Date)
    end_date = Column(Date)
    multiplier = Column(Numeric(9, 4), default=1.0)
    config = relationship("SiteConfig", back_populates="seasons")
    room = relationship("RoomType", back_populates="seasons")


class MaintenanceBlock(Base):
    __tablename__ = "maintenance_blocks"
    id = Column(Integer, primary_key=True, index=True)
    room_type_id = Column(Integer, ForeignKey("room_types.id"))
    room_unit_id = Column(Integer, ForeignKey("room_units.id"), nullable=True)
    start_date = Column(Date)
    end_date = Column(Date)
    reason = Column(String)
    qty_blocked = Column(Integer, default=1)
    room = relationship("RoomType")
    unit = relationship("RoomUnit")


class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True, index=True)
    site_config_id = Column(Integer, ForeignKey("site_config.id"))
    timestamp = Column(DateTime, default=get_current_time)
    user = Column(String)
    action = Column(String)
    target = Column(String)
    details = Column(Text)
    config = relationship("SiteConfig", back_populates="audit_logs")


class Visitor(Base):
    __tablename__ = "visitors"
    id = Column(Integer, primary_key=True, index=True)
    site_config_id = Column(Integer, ForeignKey("site_config.id"))
    ip_address = Column(String)
    user_agent = Column(String)
    path = Column(String)
    timestamp = Column(DateTime, default=get_current_time)

    config = relationship("SiteConfig", back_populates="visitors")


class Inquiry(Base):
    __tablename__ = "inquiries"
    id = Column(Integer, primary_key=True)
    property_name = Column(String(120), nullable=False)
    phone = Column(String(32), nullable=False)
    created_at = Column(
        DateTime(timezone=True), nullable=False, default=get_current_time
    )
    handled = Column(Boolean, nullable=False, server_default=false())


class MobileSession(Base):
    webpush = Column(JSON)
    __tablename__ = "mobile_sessions"
    id = Column(Integer, primary_key=True)
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version = Column(Integer, nullable=False)
    digest = Column(String(64), nullable=False, unique=True)
    expires = Column(DateTime(timezone=True), nullable=False)
    device = Column(String(256), unique=True)
    locale = Column(String(2), nullable=False)
    read_through = Column(Integer, nullable=False, server_default="0")


class Notice(Base):
    schedule_revision = Column(Integer, nullable=False, server_default="0")
    visible = Column(Boolean, nullable=False, server_default=true())
    payment = Column(String(64))
    __tablename__ = "notices"
    __table_args__ = (Index("ix_notices_site", "site_config_id", "id"),)
    id = Column(Integer, primary_key=True)
    site_config_id = Column(
        Integer, ForeignKey("site_config.id", ondelete="CASCADE"), nullable=False
    )
    booking_id = Column(
        Integer, ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False
    )
    kind = Column(String(16), nullable=False)
    created = Column(DateTime(timezone=True), nullable=False, default=get_current_time)


class Delivery(Base):
    __tablename__ = "push_deliveries"
    __table_args__ = (Index("ix_push_due", "due"),)
    id = Column(Integer, primary_key=True)
    notice_id = Column(
        Integer, ForeignKey("notices.id", ondelete="CASCADE"), nullable=False
    )
    session_id = Column(
        Integer, ForeignKey("mobile_sessions.id", ondelete="CASCADE"), nullable=False
    )
    attempts = Column(Integer, nullable=False, server_default="0")
    due = Column(DateTime(timezone=True), nullable=False)


class GuestAction(Base):
    @property
    def previous_selection(self):
        return self.original.get("selection") if isinstance(self.original, dict) else self.original

    @property
    def requested(self):
        return self.original.get("requested") if isinstance(self.original, dict) else None

    def matches_request(self, booking):
        target = self.requested
        return bool(target) and (
            (not target["arrival"] or target["arrival"] == booking.check_in.date().isoformat())
            and (not target["departure"] or target["departure"] == booking.check_out.date().isoformat())
            and (not target["session"] or (
                target["session"] == booking.room.session_type
                and target["session_id"] == booking.room_type_id
            ))
        )

    batch = Column(String)
    original = Column(JSON)
    explanation = Column(Text)
    resolved_version = Column(Integer)
    payment_id = Column(Integer, ForeignKey("payment_entries.id"), unique=True)
    __tablename__ = "guest_actions"
    id = Column(Integer, primary_key=True)
    booking_id = Column(Integer, ForeignKey("bookings.id"), nullable=False, index=True)
    kind = Column(String, nullable=False)
    text = Column(Text, nullable=False)
    image = deferred(Column(LargeBinary))
    result = Column(String, nullable=False, server_default="open")
    created = Column(DateTime(timezone=True), nullable=False, default=get_current_time)
    reviewer = Column(String)


class Payment(Base):
    method = Column(String(24))
    corrects_id = Column(Integer, ForeignKey("payment_entries.id"), index=True)
    correction_reason = Column(Text)
    __tablename__ = "payment_entries"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("site_config.id"), nullable=False, index=True)
    booking_id = Column(Integer, ForeignKey("bookings.id"))
    amount = Column(Numeric(16, 3), nullable=False)
    currency = Column(String, nullable=False)
    actor = Column(String, nullable=False)
    reference = Column(String, nullable=False)
    created = Column(DateTime(timezone=True), nullable=False, default=get_current_time)


class Ticket(Base):
    __tablename__ = "tickets"
    id = Column(Integer, primary_key=True)
    site_id = Column(Integer, ForeignKey("site_config.id"), nullable=False, index=True)
    text = Column(Text, nullable=False)
    answer = Column(Text)
    created = Column(DateTime(timezone=True), nullable=False, default=get_current_time)


class Outbound(Base):
    reason = Column(String)
    follow_up = Column(Text)
    sent_at = Column(DateTime(timezone=True), index=True)
    __tablename__ = "outbound"
    id = Column(Integer, primary_key=True)
    notice_id = Column(
        Integer,
        ForeignKey("notices.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    channel = Column(String, nullable=False)
    recipient = Column(String, nullable=False)
    attempts = Column(Integer, nullable=False, server_default="0")
    due = Column(DateTime(timezone=True), nullable=False, index=True)
    state = Column(String, nullable=False, server_default="queued")


class AccessWindow(Base):
    __tablename__ = "access_windows"
    key = Column(String(64), primary_key=True)
    failures = Column(Integer, nullable=False)
    ends = Column(DateTime(timezone=True), nullable=False, index=True)


class LoginEvent(Base):
    __tablename__ = "login_events"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    token = Column(String, unique=True, nullable=False)
    device = Column(String, nullable=False)
    revoked = Column(Boolean, nullable=False, server_default=false())
    created = Column(DateTime(timezone=True), nullable=False, default=get_current_time)
