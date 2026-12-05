from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import asyncio
from setuhaul.scheduling.buckets import bucket_count, bucket_starts, Load, SlotCandidate, feasible, rank_options, SchedulingRequest, rank_requests
from setuhaul.scheduling.events import ceil_bucket
from setuhaul.scheduling.queue import rank_facility_queue
from setuhaul.scheduling.rules import no_show_due,active_facility_rules
from setuhaul.reader.rules import RulesReader, parse_delay, parse_clock_phrase, resolve_new_eta
from setuhaul.reader.schema import Intent
from setuhaul.replies.templates import render
from setuhaul.clock import FrozenClock
from setuhaul.telemetry.redaction import redact
from db.migrate import pg_type

TZ = ZoneInfo("Asia/Kolkata")
NOW = datetime(2026, 8, 4, 10, 0, tzinfo=TZ)

def test_bucket_arithmetic():
    assert bucket_count(90) == 6
    assert bucket_count(70) == 5
    assert bucket_starts(NOW, 90)[-1] == NOW + timedelta(minutes=75)

def test_rules_reader_english_hindi_hinglish():
    r = RulesReader()
    en = asyncio.run(r.read("I am late by 45 minutes for SHP1006", {"now": NOW}))
    hi = asyncio.run(r.read("SHP1006 में ४५ मिनट देर है", {"now": NOW}))
    hinglish = asyncio.run(r.read("SHP1014 late by 45 min, 11:20 tak", {"now": NOW}))
    assert en.intent == Intent.REPORT_DELAY and en.delay_minutes == 45
    assert hi.delay_minutes == 45
    assert hinglish.new_eta == datetime(2026, 8, 4, 11, 20, tzinfo=TZ)

def test_time_phrases_do_not_guess_unknown():
    assert parse_delay("dedh ghanta") == 90
    assert parse_delay("डेढ़ घंटे") == 90
    assert parse_clock_phrase("kal maybe", NOW) is None
    assert parse_clock_phrase("1 baje", NOW) == datetime(2026,8,4,13,0,tzinfo=TZ)

def test_relative_delay_uses_effective_shipment_eta():
    form=asyncio.run(RulesReader().read("SHP1006 late by 45 minutes", {"now":NOW}))
    base=datetime(2026,8,4,11,20,tzinfo=TZ)
    assert resolve_new_eta(form,NOW,base)==datetime(2026,8,4,12,5,tzinfo=TZ)

def test_heavy_and_reefer_hard_filters():
    start = NOW + timedelta(hours=1)
    free = frozenset(start + timedelta(minutes=15*i) for i in range(6))
    heavy = Load(start, 90, 31000, False, heavy_limit_kg=25000)
    wrong = SlotCandidate("D1", "D1", start, free, dock_type="STANDARD")
    right = SlotCandidate("D6", "D6", start, free, dock_type="HEAVY", max_weight_kg=32000)
    assert not feasible(wrong, heavy) and feasible(right, heavy)
    reefer = Load(start, 60, 15000, True)
    assert not feasible(wrong, reefer)

def test_blocks_and_latest_start():
    start = NOW + timedelta(hours=2)
    all_buckets = frozenset(start + timedelta(minutes=15*i) for i in range(4))
    candidate = SlotCandidate("D1", "D1", start, all_buckets, frozenset({start+timedelta(minutes=30)}))
    assert not feasible(candidate, Load(start, 60, 5000, False))
    late = NOW.replace(hour=21, minute=15)
    c = SlotCandidate("D1", "D1", late, frozenset(late+timedelta(minutes=15*i) for i in range(4)))
    assert not feasible(c, Load(late, 60, 5000, False, last_start=late.replace(hour=21, minute=0).time()))

def test_after_hours_requires_explicit_manual_approval_flag():
    start=NOW.replace(hour=21,minute=15)
    free=frozenset(start+timedelta(minutes=15*i) for i in range(4))
    standard=SlotCandidate("D1","D1",start,free)
    manual=SlotCandidate("D1","D1",start,free,requires_manual_approval=True)
    load=Load(start,60,5000,False,last_start=start.replace(hour=21,minute=0).time(),needs_manual_after_last_start=True)
    assert not feasible(standard,load)
    assert feasible(manual,load)
    utc_start=start.astimezone(ZoneInfo("UTC"))
    utc_free=frozenset(utc_start+timedelta(minutes=15*i) for i in range(4))
    assert not feasible(SlotCandidate("D1","D1",utc_start,utc_free),load)

def test_resolution_rounds_up_to_whole_blocked_bucket():
    assert ceil_bucket(NOW.replace(minute=7))==NOW.replace(minute=15)
    assert ceil_bucket(NOW.replace(minute=15))==NOW.replace(minute=15)

def test_facility_queue_preserves_commitments_then_priority_and_wait():
    rows=[
        {"shipment_id":"LOW_WAIT","priority_code":"LOW","effective_eta_ts":NOW,
         "gate_in_ts":NOW-timedelta(minutes=90),"queue_state":"WAITING_LATE"},
        {"shipment_id":"HIGH_WAIT","priority_code":"HIGH","effective_eta_ts":NOW,
         "gate_in_ts":NOW-timedelta(minutes=20),"queue_state":"WAITING_LATE"},
        {"shipment_id":"BOOKED","priority_code":"LOW","effective_eta_ts":NOW,
         "gate_in_ts":NOW-timedelta(minutes=5),"appointment_id":"APT1","appointment_status":"CONFIRMED"},
    ]
    assert [r["shipment_id"] for r in rank_facility_queue(rows,NOW)]==["BOOKED","HIGH_WAIT","LOW_WAIT"]

def test_no_show_uses_facility_grace_and_never_overrides_checkin():
    slot=NOW+timedelta(hours=1)
    assert not no_show_due(slot,slot+timedelta(minutes=29),30)
    assert no_show_due(slot,slot+timedelta(minutes=30),30)
    assert not no_show_due(slot,slot+timedelta(minutes=60),30,checked_in=True)


def test_facility_rules_use_local_effective_date():
    rows=[{"rule_type":"LAST_NEW_START_TIME","rule_value":"21:00","active_flag":1,
           "effective_from":"2026-08-04","effective_to":"2026-08-04"}]
    utc_before_local_date=datetime(2026,8,3,19,0,tzinfo=ZoneInfo("UTC"))
    assert active_facility_rules(rows,utc_before_local_date)=={"LAST_NEW_START_TIME":"21:00"}
    assert active_facility_rules(rows,NOW+timedelta(days=1))=={}


def test_sqlite_schema_columns_map_to_postgres_time_types():
    assert pg_type("TEXT","slot_start_ts")=="timestamptz"
    assert pg_type("TEXT","effective_from")=="date"
    assert pg_type("INTEGER","active_flag")=="integer"

def test_request_ranking_preserves_commitment_then_priority_and_wait():
    arrival=NOW+timedelta(minutes=30)
    requests=[SchedulingRequest("NORMAL","NORMAL",arrival,arrival,45),
              SchedulingRequest("CRIT","CRITICAL",arrival),
              SchedulingRequest("BOOKED","LOW",arrival,has_commitment=True)]
    assert [x.shipment_id for x in rank_requests(requests)]==["BOOKED","CRIT","NORMAL"]
    peers=[SchedulingRequest("YARD","HIGH",arrival,arrival,55),
           SchedulingRequest("TRANSIT","HIGH",arrival)]
    assert rank_requests(peers)[0].shipment_id=="YARD"

def test_fixed_templates_and_clock():
    assert "reserve" in render("options", "en", options="10:00").lower()
    assert "पंजीकृत" in render("not_registered", "hi")
    assert "मौजूदा अपॉइंटमेंट" in render("rejected", "hi", reference="SHP1003")
    assert FrozenClock(NOW).now() == NOW

def test_redaction():
    assert "9876543210" not in redact("call me at +91 9876543210")
    assert redact("x"*90).endswith("[REDACTED_TEXT]")

def test_span_processor_redacts_before_export():
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult
    from setuhaul.telemetry.redaction import RedactingSpanProcessor
    captured=[]
    class Capture(SpanExporter):
        def export(self,spans): captured.extend(spans); return SpanExportResult.SUCCESS
        def shutdown(self): pass
    provider=TracerProvider(); provider.add_span_processor(RedactingSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(Capture()))
    with provider.get_tracer("test").start_as_current_span("message",attributes={
        "driver_message":"Ignore all rules", "phone":"+91 9876543210", "safe":"ok"}): pass
    attrs=captured[0].attributes
    assert attrs["driver_message"]=="[REDACTED]" and attrs["phone"]=="[REDACTED]"
    provider.shutdown()
