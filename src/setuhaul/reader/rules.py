import re
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .schema import DriverForm, Intent, Language

_NUM = {"one": 1, "two": 2, "एक": 1, "दो": 2, "तीन": 3, "चार": 4,
        "आधा": .5, "डेढ़": 1.5, "dedh": 1.5, "aadha": .5, "sawa": 1.25}
_HI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")


def parse_delay(text: str) -> int | None:
    s = unicodedata.normalize("NFC", text.lower().translate(_HI_DIGITS))
    m = re.search(r"(\d+)\s*(?:min|mins|minutes|minute|मिनट)", s)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|घंटे?|ghanta|ghante)", s)
    if m:
        return int(float(m.group(1)) * 60)
    for word, n in _NUM.items():
        if re.search(rf"{re.escape(word)}\s*(?:hours?|hrs?|घंटे?|घंटा|ghanta|ghante)", s):
            return int(n * 60)
    if "डे" in s and "घंट" in s:
        return 90
    if "एक घंटे" in s or "one hour" in s or "ek ghanta" in s:
        return 60
    return None


def parse_clock_phrase(text: str, now: datetime) -> datetime | None:
    s = unicodedata.normalize("NFC", text.lower().translate(_HI_DIGITS))
    if "साढ़े ग्यारह" in s or "saadhe gyarah" in s:
        target = now.replace(hour=11, minute=30, second=0, microsecond=0)
    else:
        m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(?:baje|बजे|tak|तक)?\b", s)
        if not m:
            return None
        h, minute = int(m.group(1)), int(m.group(2) or 0)
        # In this warehouse context a bare 1–6 baje means the daytime hour;
        # the seeded operating window starts at 08:00 and ends at 22:00.
        if h < 7 and ("baje" in s or "बजे" in s):
            h += 12
        if h > 23 or minute > 59:
            return None
        target = now.replace(hour=h, minute=minute, second=0, microsecond=0)
        if target < now:
            target += timedelta(days=1)
    return target


def resolve_new_eta(form: DriverForm, now: datetime, current_eta: datetime | None = None) -> datetime | None:
    """Resolve relative delay only after deterministic shipment lookup supplies its ETA."""
    if form.new_eta is not None:
        return form.new_eta
    if form.delay_minutes is None:
        return None
    base = current_eta or now
    if base.tzinfo is None:
        raise ValueError("effective shipment ETA must be timezone-aware")
    return base + timedelta(minutes=form.delay_minutes)


class RulesReader:
    name = "rules"

    async def read(self, text: str, context: dict) -> DriverForm:
        s = text.lower()
        if any(x in s for x in ("आदमी", "human", "agent", "insaan", "इंसान", "dispatch")):
            intent = Intent.UNKNOWN
        elif any(x in s for x in ("cancel", "रद्द", "band karo")):
            intent = Intent.CANCEL
        elif any(x in s for x in ("status", "कहाँ", "कहां", "स्थिति", "kahan", "appointment hai", "appointment kya hai")):
            intent = Intent.CHECK_STATUS
        elif any(x in s for x in ("early", "जल्दी", "पहले", "jaldi", "pehle")):
            intent = Intent.EARLY_ARRIVAL
        elif any(x in s for x in ("reschedule", "change", "shift", "बदल", "badal")):
            intent = Intent.RESCHEDULE
        elif any(x in s for x in ("do not book", "don't book", "book mat", "booking nahi", "बुक न करें", "बुक मत")):
            intent = Intent.ASK_SLOT_OPTIONS
        elif any(x in s for x in ("book", "बुक", "slot pakka", "confirm")):
            intent = Intent.BOOK
        elif any(x in s for x in ("slot", "स्लॉट", "available", "option", "समय", "time batao", "kab aaun", "kab milega")):
            intent = Intent.ASK_SLOT_OPTIONS
        elif any(x in s for x in ("late", "delay", "देर", "लेट", "traffic", "phasa", "फँस")):
            intent = Intent.REPORT_DELAY
        else:
            intent = Intent.UNKNOWN

        lang = Language.HI if re.search(r"[\u0900-\u097f]", text) else (
            Language.HINGLISH if re.search(r"\b(hai|hua|mera|mujhe|nahi|batao|bata|tak|aaunga|pahunch|gaya|ka|ke|ko|kar|do|dobara|ghanta|ghante)\b", s) else Language.EN)
        ref = re.search(r"\bSHP\d{4}\b|\bORD-[A-Z0-9-]+\b|\b[A-Z]{2}\d{2}[A-Z]{1,2}\d{3,4}\b", text, re.I)
        appt = re.search(r"\bAPT\d{4}[A-Z]?\b", text, re.I)
        delay = parse_delay(text)
        phrase_match = re.search(r"\d{1,2}:\d{2}(?:\s*(?:tak|तक))?|\d{1,2}\s*(?:baje|बजे)", text, re.I)
        if phrase_match is None:
            phrase_match = re.search(r"(?:at|around|तक)\s+\d{1,2}\b", text, re.I)
        phrase = phrase_match.group(0).strip() if phrase_match else None
        now = context.get("now") or datetime.now(ZoneInfo("Asia/Kolkata"))
        eta = parse_clock_phrase(phrase or text, now)
        return DriverForm(intent=intent, reference=ref.group(0).upper() if ref else None,
                          appointment_ref=appt.group(0).upper() if appt else None,
                          new_eta=eta, eta_phrase=phrase, delay_minutes=delay,
                          language=lang, confidence=.8 if intent != Intent.UNKNOWN else .35)
