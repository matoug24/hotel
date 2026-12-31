"""Register staff endpoints and preserve the shared API used by mobile and operations."""

from fastapi import APIRouter

from routers import (
    admin_bookings,
    admin_dashboard,
    admin_inventory,
    admin_payments,
    admin_settings,
)
from routers.admin_bookings import save_changes as save_changes
from routers.admin_common import require_admin as require_admin
from routers.admin_payments import validate_payment as validate_payment

router = APIRouter()
for module in (
    admin_dashboard,
    admin_inventory,
    admin_bookings,
    admin_settings,
    admin_payments,
):
    router.include_router(module.router)
