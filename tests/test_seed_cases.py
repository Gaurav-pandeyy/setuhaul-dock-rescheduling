"""PostgreSQL assertions for the supplied seed's named edge cases."""
from datetime import datetime
from zoneinfo import ZoneInfo

from setuhaul.scheduling.engine import compute_options
from setuhaul.scheduling.buckets import bucket_starts


TZ=ZoneInfo("Asia/Kolkata")
SNAPSHOT=datetime(2026,8,4,10,0,tzinfo=TZ)


def test_seeded_case_rows_and_runtime_views(pg):
    # Normal service and early/late physical arrivals.
    assert pg.execute("SELECT current_status FROM shipments WHERE shipment_id='SHP1002'").fetchone()["current_status"]=="IN_DOCK"
    early=pg.execute("SELECT arrival_state,queue_state FROM facility_checkins WHERE shipment_id='SHP1003'").fetchone()
    assert early["arrival_state"]=="EARLY" and early["queue_state"]=="WAITING_EARLY"
    late=pg.execute("SELECT arrival_state,queue_state FROM facility_checkins WHERE shipment_id='SHP1004'").fetchone()
    assert late["arrival_state"]=="LATE" and late["queue_state"]=="WAITING_LATE"

    # Reported ETA updates, duplicates, ambiguous shipment, and ask-only thread.
    eta=pg.execute("SELECT effective_eta_ts FROM v_latest_eta WHERE shipment_id='SHP1006'").fetchone()["effective_eta_ts"]
    assert eta==datetime(2026,8,4,11,20,tzinfo=TZ)
    assert pg.execute("SELECT count(*) n FROM driver_exceptions WHERE shipment_id='SHP1006' AND exception_status='DUPLICATE'").fetchone()["n"]==1
    assert pg.execute("SELECT shipment_id FROM chat_threads WHERE thread_id='THR010'").fetchone()["shipment_id"] is None
    assert pg.execute("SELECT thread_intent FROM chat_threads WHERE thread_id='THR011'").fetchone()["thread_intent"]=="ASK_SLOT_OPTIONS"
    assert pg.execute("SELECT count(*) n FROM eta_updates WHERE shipment_id IN ('SHP1013','SHP1017') AND confidence_code='LOW'").fetchone()["n"]==2

    # Dock failure/overrun and the known pending booking conflicts are escalated,
    # while their buckets remain unavailable for further assignment.
    breakdown=pg.execute("SELECT dock_id FROM dock_status_events WHERE dock_event_id='DEVT001'").fetchone()["dock_id"]
    assert pg.execute("SELECT 1 FROM escalations WHERE shipment_id='SHP1005' AND reason='SEEDED_APPOINTMENT_BUCKET_CONFLICT'").fetchone()
    assert pg.execute("SELECT 1 FROM escalations WHERE shipment_id='SHP1002' AND reason='SEEDED_APPOINTMENT_BUCKET_CONFLICT'").fetchone()
    assert pg.execute("SELECT count(*) n FROM dock_buckets WHERE dock_id=%s AND blocked",(breakdown,)).fetchone()["n"]>0
    assert pg.execute("SELECT 1 FROM appointments WHERE appointment_id='APT1014A' AND appointment_status='PENDING_CONFIRMATION'").fetchone()

    # Cancellation, no-show history, reefers, heavy vehicles, and no-slot case.
    assert pg.execute("SELECT appointment_status FROM appointments WHERE appointment_id='APT1008'").fetchone()["appointment_status"]=="CANCELLED"
    assert pg.execute("SELECT appointment_status FROM appointments WHERE appointment_id='APT1018'").fetchone()["appointment_status"]=="NO_SHOW"
    assert pg.execute("SELECT required_dock_type,temperature_control_required FROM shipments WHERE shipment_id='SHP1010'").fetchone()["required_dock_type"]=="REEFER"
    heavy=pg.execute("SELECT load_weight_kg,expected_unload_min FROM shipments WHERE shipment_id='SHP1016'").fetchone()
    assert heavy["load_weight_kg"]==31000 and heavy["expected_unload_min"]==90
    heavy_options=compute_options(pg,"SHP1016",SNAPSHOT,limit=50)
    assert heavy_options and all(o["dock_code"]=="D6" for o in heavy_options)
    assert all(len(bucket_starts(o["start"],90))==6 for o in heavy_options)
    assert compute_options(pg,"SHP1015",datetime(2026,8,4,18,30,tzinfo=TZ))==[]

    # Priority, history, failed email, missing contact, hours, and multi-facility data.
    assert pg.execute("SELECT priority_code FROM shipments WHERE shipment_id='SHP1009'").fetchone()["priority_code"]=="CRITICAL"
    assert pg.execute("SELECT is_current FROM appointments WHERE appointment_id='APT1012A'").fetchone()["is_current"]==0
    assert pg.execute("SELECT delivery_status FROM operational_messages WHERE operational_message_id='OM004'").fetchone()["delivery_status"]=="FAILED"
    assert pg.execute("SELECT email FROM facility_contacts WHERE contact_id='CON005'").fetchone()["email"] is None
    assert pg.execute("SELECT rule_value FROM facility_rules WHERE rule_id='RULE005'").fetchone()["rule_value"]=="21:00"
    assert pg.execute("SELECT count(*) n FROM facilities").fetchone()["n"]==2
    assert pg.execute("SELECT count(*) n FROM shipments WHERE destination_facility_id='FAC-GGN-01'").fetchone()["n"]>0
    tracking_columns=pg.execute("SELECT count(*) n FROM information_schema.columns WHERE table_schema=current_schema() "
        "AND (column_name ILIKE '%gps%' OR column_name ILIKE '%latitude%' OR column_name ILIKE '%longitude%')").fetchone()["n"]
    assert tracking_columns==0
