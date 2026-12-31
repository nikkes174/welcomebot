"""Calendar and interval recurrence, returning aware UTC timestamps."""
import calendar
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc


def local_time(day, hour, minute, zone):
    # Resolve gaps by moving to the first valid minute, folds to the first occurrence.
    value = datetime(day.year, day.month, day.day, hour, minute)
    for _ in range(181):
        candidate = value.replace(tzinfo=zone, fold=0)
        if candidate.astimezone(UTC).astimezone(zone).replace(tzinfo=None) == value:
            return candidate.astimezone(UTC)
        value += timedelta(minutes=1)
    raise ValueError("Несуществующее местное время")


def next_occurrence(kind, params, after, tz):
    if after.tzinfo is None:
        raise ValueError("Нужна дата с часовым поясом")
    after = after.astimezone(UTC)
    zone = ZoneInfo(tz)
    if kind in ("hours", "days"):
        interval = int(params["interval"])
        if not 1 <= interval <= 10000:
            raise ValueError("Недопустимый интервал")
        anchor = datetime.fromisoformat(params["anchor"]).astimezone(UTC)
        step = timedelta(**{kind: interval})
        return anchor if after < anchor else anchor + ((after - anchor) // step + 1) * step
    if kind not in ("daily", "weekly", "monthly", "yearly"):
        raise ValueError("Неизвестная периодичность")
    hour, minute = int(params["hour"]), int(params["minute"])
    if not (0 <= hour < 24 and 0 <= minute < 60):
        raise ValueError("Неверное время")
    local = after.astimezone(zone).date()
    if kind == "weekly" and not 0 <= int(params["weekday"]) <= 6:
        raise ValueError("Неверный день недели")
    if kind in ("monthly", "yearly") and not 1 <= int(params["day"]) <= 31:
        raise ValueError("Неверное число")
    if kind == "yearly" and not 1 <= int(params["month"]) <= 12:
        raise ValueError("Неверный месяц")
    for offset in range(370):
        day = local + timedelta(days=offset)
        if kind == "weekly" and day.weekday() != int(params["weekday"]):
            continue
        if kind == "yearly" and day.month != int(params["month"]):
            continue
        if kind in ("monthly", "yearly"):
            target = min(int(params["day"]), calendar.monthrange(day.year, day.month)[1])
            if day.day != target:
                continue
        candidate = local_time(day, hour, minute, zone)
        if candidate > after:
            return candidate
    raise ValueError("Не удалось рассчитать дату")
