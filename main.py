"""Entry point for the Vercel-hosted private workspace."""

from app import COOKIE_SECURE, DATABASE_URL, DEMO, OWNER_TOKEN, app as app

# Functions must always use durable storage and private mode.
if not DATABASE_URL or not COOKIE_SECURE or DEMO or len(OWNER_TOKEN) < 24:
    raise RuntimeError(
        "Set DESK_DATABASE_URL, DESK_SECURE_COOKIE=1, and a strong DESK_OWNER_TOKEN. "
        "Leave DESK_DEMO unset."
    )
