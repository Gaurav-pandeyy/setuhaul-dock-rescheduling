from datetime import datetime
from zoneinfo import ZoneInfo


class Clock:
    def now(self) -> datetime:
        raise NotImplementedError


class SystemClock(Clock):
    def now(self) -> datetime:
        return datetime.now(ZoneInfo("Asia/Kolkata"))


class FrozenClock(Clock):
    def __init__(self, value: datetime):
        if value.tzinfo is None:
            raise ValueError("Clock value must include a timezone")
        self.value = value

    def now(self) -> datetime:
        return self.value
