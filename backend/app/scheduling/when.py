"""Turn "next Tuesday evening" into a date range and hours. Plain code, so it works with AI off."""
import datetime as dt
import re
from dataclasses import dataclass

OPEN_HOUR, CLOSE_HOUR = 9, 18
SEARCH_DAYS = 14

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_PERIODS = {"morning": (9, 12), "afternoon": (12, 17), "evening": (16, 18), "tonight": (16, 18)}
_MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"


@dataclass(frozen=True)
class Window:
    first_day: dt.date
    last_day: dt.date
    start_hour: int = OPEN_HOUR
    end_hour: int = CLOSE_HOUR
    exact: bool = False  # True when the patient named a day
    timed: bool = False  # True when the patient named a time of day


def _date(year: int, month: int, day: int):
    try:
        return dt.date(year, month, day)
    except ValueError:
        return None


def _named_date(text: str, today: dt.date):
    iso = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if iso:
        return _date(*map(int, iso.groups()))
    for pattern, day_group, month_group in (
        (rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+{_MONTH}\b", 1, 2),
        (rf"\b{_MONTH}\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", 2, 1),
    ):
        found = re.search(pattern, text)
        if found:
            month = _MONTHS.index(found.group(month_group)[:3]) + 1
            day = int(found.group(day_group))
            date = _date(today.year, month, day)
            if date and date < today:
                date = _date(today.year + 1, month, day)
            return date
    return None


def _day_range(text: str, today: dt.date):
    """(first, last, named). Without a named day, search the next two weeks."""
    named = _named_date(text, today)
    if named:
        return named, named, True
    if "day after tomorrow" in text:
        day = today + dt.timedelta(days=2)
        return day, day, True
    if re.search(r"\btomorrow\b", text):
        day = today + dt.timedelta(days=1)
        return day, day, True
    if re.search(r"\b(today|tonight)\b", text):
        return today, today, True
    for index, name in enumerate(_WEEKDAYS):
        if re.search(rf"\b{name}\b", text):
            ahead = (index - today.weekday()) % 7 or 7
            day = today + dt.timedelta(days=ahead)
            return day, day, True
    if "next week" in text:
        monday = today + dt.timedelta(days=7 - today.weekday())
        return monday, monday + dt.timedelta(days=6), True
    return today, today + dt.timedelta(days=SEARCH_DAYS), False


def _hours(text: str):
    at = re.search(r"\b(\d{1,2})(?::\d{2})?\s*(am|pm)\b", text) or re.search(r"\bat\s+(\d{1,2}):\d{2}\b", text)
    if at:
        hour = int(at.group(1))
        meridiem = at.group(2) if at.lastindex and at.lastindex >= 2 else None
        if meridiem == "pm" and hour < 12:
            hour += 12
        if meridiem == "am" and hour == 12:
            hour = 0
        if OPEN_HOUR <= hour < CLOSE_HOUR:
            return hour, CLOSE_HOUR, True
    for word, hours in _PERIODS.items():
        if re.search(rf"\b{word}\b", text):
            return (*hours, True)
    return OPEN_HOUR, CLOSE_HOUR, False


def parse_when(message: str, now: dt.datetime) -> Window:
    text = (message or "").lower()
    first, last, named = _day_range(text, now.date())
    start, end, timed = _hours(text)
    return Window(first, last, start, end, exact=named, timed=timed)
