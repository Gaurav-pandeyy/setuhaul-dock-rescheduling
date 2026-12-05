import re
from opentelemetry.sdk.trace import SpanProcessor

_PHONE = re.compile(r"(?<!\w)(?:\+?\d[\d ()-]{7,}\d)(?!\w)")


def redact(value: object) -> str:
    text = _PHONE.sub("[REDACTED_PHONE]", str(value))
    return text[:80] + "…[REDACTED_TEXT]" if len(text) > 80 else text


class RedactingSpanProcessor(SpanProcessor):
    def on_start(self, span, parent_context=None):
        attrs = getattr(span, "_attributes", None)
        if attrs is None:
            return
        for key, value in list(attrs.items()):
            lowered = str(key).lower()
            if any(x in lowered for x in ("message", "driver_text", "phone", "telephone")):
                attrs[key] = "[REDACTED]"
            elif isinstance(value, str):
                attrs[key] = redact(value)

    def on_end(self, span):
        pass

    def shutdown(self):
        pass

    def force_flush(self, timeout_millis=30000):
        return True
