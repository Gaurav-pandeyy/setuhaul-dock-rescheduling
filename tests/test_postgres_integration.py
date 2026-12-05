"""Local PostgreSQL integration checks. They never connect to a non-local URL."""
import os,uuid
import pytest
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from psycopg import connect,errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from setuhaul.config import settings
from setuhaul.scheduling.engine import compute_options
from setuhaul.scheduling.buckets import bucket_starts
from setuhaul.scheduling.claims import create_hold,confirm_hold,finalize_replacement,expire_stale_holds
from setuhaul.worker.main import _persist_flow_checkpoint,_resume_checkpoint
from setuhaul.reader.schema import DriverForm,Intent
from setuhaul.scheduling.requests import register_request
from setuhaul.scheduling.events import create_dock_event, resolve_dock_event


def test_seed_port_and_views(pg):
    assert pg.execute("select count(*) n from drivers").fetchone()["n"]==15
    assert pg.execute("select count(*) n from shipments").fetchone()["n"]==21
    assert pg.execute("select count(*) n from v_latest_eta").fetchone()["n"]==21
    assert pg.execute("select count(*) n from v_slot_availability").fetchone()["n"]==106
    assert pg.execute("select count(*) n from dock_buckets").fetchone()["n"]>0


def test_update_id_is_idempotent(pg):
    update_id=8_000_000_000_000_000_000+uuid.uuid4().int%100_000_000
    chat_id=999_000_000_000+uuid.uuid4().int%100_000_000
    try:
        first=pg.execute("INSERT INTO telegram_updates(update_id,chat_id) VALUES(%s,%s) "
                         "ON CONFLICT DO NOTHING RETURNING update_id",(update_id,chat_id)).fetchone()
        second=pg.execute("INSERT INTO telegram_updates(update_id,chat_id) VALUES(%s,%s) "
                          "ON CONFLICT DO NOTHING RETURNING update_id",(update_id,chat_id)).fetchone()
        assert first and second is None
        assert pg.execute("select count(*) n from telegram_updates where update_id=%s",(update_id,)).fetchone()["n"]==1
    finally:
        pg.execute("delete from jobs where update_id=%s",(update_id,))
        pg.execute("delete from telegram_updates where update_id=%s",(update_id,))


def test_jobs_skip_locked(pg):
    update_id=8_000_000_000_000_000_000+uuid.uuid4().int%100_000_000
    chat_id=998_000_000_000+uuid.uuid4().int%100_000_000
    conv="proof:"+str(uuid.uuid4())
    pg.execute("insert into telegram_updates(update_id,chat_id) values(%s,%s)",(update_id,chat_id))
    pg.execute("insert into jobs(update_id,conversation_id,payload,status) values(%s,%s,%s,'DONE')",
               (update_id,conv,Jsonb({"message":{"chat":{"id":chat_id},"text":"test"}})))
    pg.commit()
    first=connect(os.getenv("DATABASE_URL") or settings.database_url,connect_timeout=2,row_factory=dict_row)
    second=connect(os.getenv("DATABASE_URL") or settings.database_url,connect_timeout=2,row_factory=dict_row)
    try:
        got=first.execute("select job_id from jobs where update_id=%s for update skip locked",(update_id,)).fetchone()
        skipped=second.execute("select job_id from jobs where update_id=%s for update skip locked",(update_id,)).fetchone()
        assert got and skipped is None
    finally:
        first.rollback(); second.rollback(); first.close(); second.close()
        pg.execute("delete from jobs where update_id=%s",(update_id,))
        pg.execute("delete from telegram_updates where update_id=%s",(update_id,))
        pg.commit()


def test_unique_dock_bucket_claim_is_database_constraint(pg):
    dock="DOCK-JAI-D1"
    stamp="2026-08-06T04:00:00+00:00"
    pg.execute("insert into dock_buckets(dock_id,bucket_start) values(%s,%s) on conflict do nothing",(dock,stamp))
    with pytest.raises(errors.UniqueViolation):
        with pg.transaction():
            pg.execute("insert into dock_buckets(dock_id,bucket_start) values(%s,%s)",(dock,stamp))
    pg.execute("delete from dock_buckets where dock_id=%s and bucket_start=%s and booking_id is null",(dock,stamp))


def _demo_now():
    return datetime(2026, 8, 4, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))


def test_reschedule_hold_keeps_old_commitment_until_approved(pg):
    now=_demo_now()
    shipment=pg.execute("SELECT driver_id FROM shipments WHERE shipment_id='SHP1003'").fetchone()
    old=pg.execute("SELECT appointment_id,appointment_status,is_current FROM appointments WHERE appointment_id='APT1003'").fetchone()
    assert shipment and old and old["appointment_status"]=="CONFIRMED"
    options=compute_options(pg,"SHP1003",now,limit=30)
    assert options
    _,new_id=create_hold(pg,shipment["driver_id"],"SHP1003",options[0],now,reschedule=True)
    new=pg.execute("SELECT replaced_appointment_id,is_current FROM appointments WHERE appointment_id=%s",(new_id,)).fetchone()
    old_after=pg.execute("SELECT appointment_status,is_current FROM appointments WHERE appointment_id='APT1003'").fetchone()
    assert new["replaced_appointment_id"]=="APT1003" and new["is_current"]==0
    assert old_after["appointment_status"]=="CONFIRMED" and old_after["is_current"]==1


def test_approving_replacement_retires_old_commitment_atomically(pg):
    now=_demo_now()
    shipment=pg.execute("SELECT driver_id FROM shipments WHERE shipment_id='SHP1003'").fetchone()
    options=compute_options(pg,"SHP1003",now,limit=30)
    assert options
    _,new_id=create_hold(pg,shipment["driver_id"],"SHP1003",options[0],now,reschedule=True)
    finalize_replacement(pg,new_id,now)
    old=pg.execute("SELECT appointment_status,is_current,cancellation_reason FROM appointments WHERE appointment_id='APT1003'").fetchone()
    new=pg.execute("SELECT appointment_status,is_current FROM appointments WHERE appointment_id=%s",(new_id,)).fetchone()
    assert old["appointment_status"]=="CANCELLED" and old["is_current"]==0
    assert old["cancellation_reason"]=="REPLACED_BY_RESCHEDULE"
    assert new["is_current"]==1


def test_expired_reschedule_releases_only_new_claims(pg):
    now=_demo_now()
    conversation = f"expire:{uuid.uuid4()}"
    shipment=pg.execute("SELECT driver_id FROM shipments WHERE shipment_id='SHP1003'").fetchone()
    options=compute_options(pg,"SHP1003",now,limit=30)
    assert options
    _,new_id=create_hold(pg,shipment["driver_id"],"SHP1003",options[0],now,reschedule=True)
    pg.execute("INSERT INTO conversations(conversation_id,state,state_data) VALUES(%s,'AWAIT_HOLD_CONFIRMATION',%s)",
               (conversation,Jsonb({"appointment_id":new_id})))
    new_buckets=pg.execute("SELECT count(*) n FROM dock_buckets WHERE booking_id=%s",(new_id,)).fetchone()["n"]
    assert new_buckets>0
    expire_stale_holds(pg,now+timedelta(minutes=6))
    assert confirm_hold(pg,conversation,now+timedelta(minutes=6)) == "EXPIRED"
    new=pg.execute("SELECT appointment_status,is_current FROM appointments WHERE appointment_id=%s",(new_id,)).fetchone()
    old=pg.execute("SELECT appointment_status,is_current FROM appointments WHERE appointment_id='APT1003'").fetchone()
    remaining=pg.execute("SELECT count(*) n FROM dock_buckets WHERE booking_id=%s",(new_id,)).fetchone()["n"]
    assert new["appointment_status"]=="CANCELLED" and new["is_current"]==0 and remaining==0
    assert old["appointment_status"]=="CONFIRMED" and old["is_current"]==1


def test_open_ended_dock_recovery_releases_future_buckets(pg):
    now = _demo_now()
    option = compute_options(pg, "SHP1003", now)[0]
    event, _ = create_dock_event(pg, "proof", option["dock_code"], "BREAKDOWN",
                                 now - timedelta(minutes=15), None, "Synthetic recovery test", now)

    def blocked():
        return pg.execute("SELECT blocked FROM dock_buckets WHERE dock_id=%s AND bucket_start=%s",
                          (option["dock_id"], option["start"])).fetchone()["blocked"]

    assert blocked()
    resolve_dock_event(pg, "proof", event, now, now)
    assert not blocked()


def test_warehouse_deadline_releases_capacity_and_escalates(pg):
    now = _demo_now()
    conversation = f"warehouse-expiry:{uuid.uuid4()}"
    option = compute_options(pg, "SHP1003", now)[0]
    _, appointment = create_hold(pg, "DRV003", "SHP1003", option, now, reschedule=True)
    pg.execute("INSERT INTO conversations(conversation_id,state,state_data) VALUES(%s,'AWAIT_HOLD_CONFIRMATION',%s)",
               (conversation,Jsonb({"appointment_id":appointment})))
    assert confirm_hold(pg, conversation, now) == appointment
    expire_stale_holds(pg, now + timedelta(minutes=15))
    assert not pg.execute("SELECT 1 FROM dock_buckets WHERE booking_id=%s", (appointment,)).fetchone()
    assert pg.execute("SELECT 1 FROM escalations WHERE conversation_id=%s AND reason='WAREHOUSE_APPROVAL_EXPIRED'",
                      (conversation,)).fetchone()


def test_cancelled_shipment_cannot_confirm_new_hold(pg):
    now=_demo_now()
    conversation="cancel-hold:"+str(uuid.uuid4())
    shipment=pg.execute("SELECT driver_id FROM shipments WHERE shipment_id='SHP1003'").fetchone()
    options=compute_options(pg,"SHP1003",now,limit=30)
    assert options
    pg.execute("INSERT INTO conversations(conversation_id,state,state_data) VALUES(%s,'AWAIT_OPTION_CHOICE',%s)",
               (conversation,Jsonb({"shipment_id":"SHP1003"})))
    _,new_id=create_hold(pg,shipment["driver_id"],"SHP1003",options[0],now,
                         reschedule=True,conversation_id=conversation)
    pg.execute("UPDATE conversations SET state='AWAIT_HOLD_CONFIRMATION',state_data=%s WHERE conversation_id=%s",
               (Jsonb({"appointment_id":new_id}),conversation))
    pg.execute("UPDATE shipments SET current_status='CANCELLED' WHERE shipment_id='SHP1003'")
    assert confirm_hold(pg,conversation,now)=="CANCELLED"
    booking=pg.execute("SELECT appointment_status,is_current FROM appointments WHERE appointment_id=%s",
                        (new_id,)).fetchone()
    assert booking["appointment_status"]=="CANCELLED" and booking["is_current"]==0
    assert pg.execute("SELECT count(*) n FROM dock_buckets WHERE booking_id=%s",(new_id,)).fetchone()["n"]==0


def test_langgraph_node_checkpoint_is_durable_and_resumable(pg):
    conversation="checkpoint:"+str(uuid.uuid4())
    update_id=8_000_000_000_000_000_000+uuid.uuid4().int%100_000_000
    shipment=pg.execute("SELECT shipment_id FROM shipments ORDER BY shipment_id LIMIT 1").fetchone()["shipment_id"]
    form=DriverForm(intent=Intent.BOOK,reference=shipment,confidence=0.99)
    try:
        _persist_flow_checkpoint(pg,conversation,update_id,"readback",{
            "driver_id":"DRV001","form":form,"matched_shipment":{"shipment_id":shipment},
            "next_state":"readback","transitions":["reader","readback"],"text":"sensitive raw text"})
        resumed=_resume_checkpoint(pg,conversation,update_id,[{"shipment_id":shipment,"safe":"yes"}])
        assert resumed["form"].intent==Intent.BOOK
        assert resumed["matched_shipment"]["shipment_id"]==shipment
        assert "text" not in resumed
    finally:
        pg.execute("DELETE FROM flow_checkpoints WHERE conversation_id=%s AND update_id=%s",(conversation,update_id))
        pg.commit()


def test_higher_ranked_waiting_request_reserves_its_offered_buckets(pg):
    now=_demo_now()
    suffix=uuid.uuid4().hex[:10].upper()
    high_id="QHIGH-"+suffix
    low_id="QLOW-"+suffix
    for shipment_id,driver,vehicle,priority in ((high_id,"DRV013","VEH013","CRITICAL"),(low_id,"DRV014","VEH014","NORMAL")):
        pg.execute("""INSERT INTO shipments(shipment_id,order_reference,carrier_id,driver_id,vehicle_id,
          origin_name,origin_city,destination_facility_id,customer_name,product_category,load_weight_kg,
          pallet_count,required_dock_type,temperature_control_required,priority_code,planned_departure_ts,
          original_eta_ts,expected_unload_min,current_status,created_at,updated_at)
          VALUES(%s,%s,'CAR003',%s,%s,'Proof Origin','Jaipur','FAC-JAI-01','Synthetic Proof','Test',5000,1,
          'STANDARD',0,%s,%s,%s,45,'IN_TRANSIT',%s,%s)""",
          (shipment_id,"ORD-"+shipment_id,driver,vehicle,priority,now,now,now,now))
    high_conversation="priority:high:"+suffix
    low_conversation="priority:low:"+suffix
    register_request(pg,high_conversation,high_id,now)
    high=compute_options(pg,high_id,now,limit=5,conversation_id=high_conversation)
    assert high
    register_request(pg,low_conversation,low_id,now)
    low=compute_options(pg,low_id,now,limit=20,conversation_id=low_conversation)
    high_claims={(o["dock_id"],b) for o in high for b in bucket_starts(o["start"],45)}
    assert low and all(not high_claims.intersection(
        {(o["dock_id"],b) for b in bucket_starts(o["start"],45)}) for o in low)
