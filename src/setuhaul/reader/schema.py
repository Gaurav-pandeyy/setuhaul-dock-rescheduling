from datetime import datetime
from enum import StrEnum
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Intent(StrEnum):
    REPORT_DELAY = "REPORT_DELAY"
    ASK_SLOT_OPTIONS = "ASK_SLOT_OPTIONS"
    BOOK = "BOOK"
    RESCHEDULE = "RESCHEDULE"
    CANCEL = "CANCEL"
    CHECK_STATUS = "CHECK_STATUS"
    EARLY_ARRIVAL = "EARLY_ARRIVAL"
    UNKNOWN = "UNKNOWN"


class Language(StrEnum):
    EN = "en"
    HI = "hi"
    HINGLISH = "hinglish"


class DriverForm(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    intent: Intent
    reference: str | None = Field(default=None, max_length=40)
    appointment_ref: str | None = Field(default=None, max_length=32)
    new_eta: datetime | None = None
    eta_phrase: str | None = Field(default=None, max_length=80)
    delay_minutes: int | None = Field(default=None, ge=0, le=10080)
    reason_code: str | None = Field(default=None, pattern="^(TRAFFIC|BREAKDOWN|WEATHER|LOADING|OTHER)$")
    earliest_acceptable: datetime | None = None
    latest_acceptable: datetime | None = None
    language: Language = Language.EN
    confidence: float = Field(ge=0, le=1)

    @field_validator("reference", "appointment_ref", "eta_phrase")
    @classmethod
    def reject_instruction_like_values(cls, value: str | None) -> str | None:
        if value and any(x in value.lower() for x in ("ignore", "system prompt", "book dock", "<|")):
            raise ValueError("untrusted instruction-like field")
        return value
