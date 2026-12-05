from datetime import date, datetime, time
from datetime import timedelta
from zoneinfo import ZoneInfo


def active_facility_rules(rows, at: datetime) -> dict[str, str]:
    """Resolve current facility rule values solely from facility_rules rows."""
    today=at.astimezone(ZoneInfo("Asia/Kolkata")).date() if at.tzinfo else at.date()
    result={}
    for row in rows:
        if not row.get("active_flag"):
            continue
        start=row.get("effective_from")
        end=row.get("effective_to")
        if isinstance(start,str): start=date.fromisoformat(start)
        if isinstance(end,str): end=date.fromisoformat(end)
        if start and start>today or end and end<today:
            continue
        result[row["rule_type"]]=str(row["rule_value"])
    return result


def last_start_rule(rules: dict[str,str]) -> time | None:
    val=rules.get("LAST_NEW_START_TIME")
    return time.fromisoformat(val) if val else None


def integer_rule(rules: dict[str,str], name: str) -> int | None:
    raw=rules.get(name)
    return int(raw) if raw is not None else None


def no_show_due(slot_start: datetime, now: datetime, grace_minutes: int, checked_in: bool=False) -> bool:
    if checked_in or grace_minutes<0:
        return False
    if slot_start.tzinfo is None or now.tzinfo is None:
        raise ValueError("no-show check requires timezone-aware timestamps")
    return now>=slot_start+timedelta(minutes=grace_minutes)
