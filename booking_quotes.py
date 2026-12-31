"""Reservations are written only against a matching server-generated comparison."""

from jose import jwt, JWTError
from core import SECRET_KEY
from dates import booking_nights, payment_cutoff
from inventory import payment_terms, minimum_payment, service_charge, online_quote


def sign(snapshot):
    return jwt.encode(snapshot, SECRET_KEY + ":reservation-review", algorithm="HS256")


def read(token):
    if not token:
        return None
    try:
        return jwt.decode(
            token, SECRET_KEY + ":reservation-review", algorithms=["HS256"]
        )
    except JWTError:
        return None


def guest_quote(db, site, room, start, end, count, services):
    rate, discount = online_quote(db, site.id, room.id, start, end, 1)
    extras = service_charge(site, services)
    amount = rate + extras
    nights = booking_nights(start, end)
    regular = room.price_per_night * max(1, nights)
    terms = payment_terms(site)
    snapshot = dict(
        kind="guest",
        cutoff=payment_cutoff(site, start).isoformat(),
        hours=site.booking_expiration_hours,
        site=site.id,
        room=room.id,
        start=start.isoformat(),
        end=end.isoformat(),
        count=count,
        currency=site.currency,
        nights=nights,
        services={key: site.options["catalog"][key] for key in services},
        total=str(amount * count),
        base=str(regular * count),
        discount=str(discount * count),
        adjustment=str((rate + discount - regular) * count),
        extras=str(extras * count),
        mode=terms["mode"],
        required=str(minimum_payment(terms, amount, site.currency) * count),
    )
    return snapshot, rate, discount, amount
