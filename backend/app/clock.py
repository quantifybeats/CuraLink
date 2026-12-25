"""The hospital's local time. Servers run in UTC; patients do not."""
import datetime
import logging
import os
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = "Asia/Kolkata"


def utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def hospital_now() -> datetime.datetime:
    """Current wall-clock time at the hospital, without time zone (appointments are stored that way)."""
    name = (os.getenv("HOSPITAL_TIMEZONE") or "").strip() or DEFAULT_TIMEZONE
    try:
        zone = ZoneInfo(name)
    except Exception:
        logger.warning("Unknown HOSPITAL_TIMEZONE; using %s.", DEFAULT_TIMEZONE)
        zone = ZoneInfo(DEFAULT_TIMEZONE)
    return utc_now().astimezone(zone).replace(tzinfo=None)
