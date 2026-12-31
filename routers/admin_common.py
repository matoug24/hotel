from fastapi import HTTPException


def require_admin(context: dict):
    if context["user"].role != "admin":
        raise HTTPException(status_code=403, detail="Admin permission required")
