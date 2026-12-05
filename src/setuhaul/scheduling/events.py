from datetime import datetime, timedelta
from uuid import uuid4

from psycopg.types.json import Jsonb

from setuhaul.scheduling.buckets import BUCKET_MINUTES

EVENT_TYPES={"BREAKDOWN","MAINTENANCE","CAPACITY_REDUCTION","MANUAL_BLOCK"}


def ceil_bucket(value: datetime) -> datetime:
    if value.second or value.microsecond:
        value=value.replace(second=0,microsecond=0)+timedelta(minutes=1)
    remainder=value.minute % BUCKET_MINUTES
    return value if remainder==0 else value+timedelta(minutes=BUCKET_MINUTES-remainder)


def create_dock_event(conn, actor: str, dock_code: str, event_type: str, start: datetime,
                      end: datetime | None, reason: str, now: datetime) -> tuple[str,int]:
    if event_type not in EVENT_TYPES:
        raise ValueError("unsupported blocking event type")
    if start.tzinfo is None or (end is not None and end.tzinfo is None):
        raise ValueError("event times must include a timezone")
    if end is not None and end<=start:
        raise ValueError("event end must follow its start")
    if not reason.strip() or len(reason)>500:
        raise ValueError("event reason is required and must be at most 500 characters")
    event_id="DEVT-"+uuid4().hex[:16].upper()
    dock=conn.execute("SELECT dock_id,facility_id FROM docks WHERE dock_code=%s FOR UPDATE",(dock_code,)).fetchone()
    if not dock: raise LookupError("dock not found")
    conn.execute("INSERT INTO dock_status_events(dock_event_id,dock_id,event_type,event_start_ts,event_end_ts,reason,created_at) "
                 "VALUES(%s,%s,%s,%s,%s,%s,%s)",(event_id,dock["dock_id"],event_type,start,end,reason.strip(),now))
    conn.execute("""INSERT INTO dock_event_blocks(dock_event_id,dock_id,bucket_start)
      SELECT %s,b.dock_id,b.bucket_start FROM dock_buckets b
      WHERE b.dock_id=%s AND b.bucket_start<COALESCE(%s,'infinity'::timestamptz)
       AND b.bucket_start+interval '15 minutes'>%s ON CONFLICT DO NOTHING""",
      (event_id,dock["dock_id"],end,start))
    conn.execute("""UPDATE dock_buckets b SET blocked=true,
      block_reason=COALESCE(b.block_reason,%s)
      WHERE EXISTS(SELECT 1 FROM dock_event_blocks eb WHERE eb.dock_event_id=%s
        AND eb.dock_id=b.dock_id AND eb.bucket_start=b.bucket_start)""",(reason.strip(),event_id))
    impacted=conn.execute("""SELECT DISTINCT a.appointment_id,a.shipment_id,s.driver_id
      FROM appointments a JOIN shipments s USING(shipment_id) JOIN dock_buckets b ON b.booking_id=a.appointment_id
      JOIN dock_event_blocks eb ON eb.dock_id=b.dock_id AND eb.bucket_start=b.bucket_start
      WHERE eb.dock_event_id=%s AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')""",
      (event_id,)).fetchall()
    for row in impacted:
        conn.execute("""INSERT INTO escalations(driver_id,shipment_id,reason,context)
          SELECT %s,%s,'DOCK_EVENT_APPOINTMENT_IMPACT',%s WHERE NOT EXISTS(
           SELECT 1 FROM escalations WHERE shipment_id=%s AND reason='DOCK_EVENT_APPOINTMENT_IMPACT'
            AND context->>'dock_event_id'=%s AND context->>'appointment_id'=%s)""",
          (row["driver_id"],row["shipment_id"],Jsonb({"dock_event_id":event_id,"appointment_id":row["appointment_id"],
           "event_type":event_type,"reason":reason.strip()}),row["shipment_id"],event_id,row["appointment_id"]))
    conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) VALUES(%s,'DOCK_EVENT_BLOCK','dock_event',%s,%s)",
                 (actor,event_id,Jsonb({"dock_code":dock_code,"event_type":event_type,"start":start.isoformat(),
                                       "end":end.isoformat() if end else None,"impacted_appointments":len(impacted)})))
    return event_id,len(impacted)


def resolve_dock_event(conn, actor: str, event_id: str, resolved_at: datetime, now: datetime) -> int:
    if resolved_at.tzinfo is None:
        raise ValueError("resolution time must include a timezone")
    if resolved_at>now:
        raise ValueError("resolution time cannot be in the future")
    event=conn.execute("SELECT dock_id,event_start_ts,event_end_ts,reason FROM dock_status_events "
                       "WHERE dock_event_id=%s AND event_type IN ('BREAKDOWN','MAINTENANCE','CAPACITY_REDUCTION','MANUAL_BLOCK') FOR UPDATE",
                       (event_id,)).fetchone()
    if not event: raise LookupError("blocking dock event not found")
    if resolved_at<=event["event_start_ts"] or (event["event_end_ts"] and resolved_at>event["event_end_ts"]):
        raise ValueError("resolution time must fall after event start and no later than its current end")
    old_end=event["event_end_ts"]
    conn.execute("UPDATE dock_status_events SET event_end_ts=%s WHERE dock_event_id=%s",(resolved_at,event_id))
    release_from=ceil_bucket(resolved_at)
    conn.execute("DELETE FROM dock_event_blocks WHERE dock_event_id=%s AND bucket_start>=%s",(event_id,release_from))
    affected=conn.execute("""UPDATE dock_buckets b SET
      blocked=(b.source_blocked OR b.manual_blocked OR EXISTS(
        SELECT 1 FROM dock_event_blocks eb WHERE eb.dock_id=b.dock_id AND eb.bucket_start=b.bucket_start)),
      block_reason=CASE WHEN b.manual_blocked OR b.source_blocked THEN b.block_reason
        WHEN EXISTS(SELECT 1 FROM dock_event_blocks eb WHERE eb.dock_id=b.dock_id AND eb.bucket_start=b.bucket_start)
        THEN (SELECT string_agg(DISTINCT e.reason,'; ' ORDER BY e.reason) FROM dock_event_blocks eb
              JOIN dock_status_events e USING(dock_event_id) WHERE eb.dock_id=b.dock_id AND eb.bucket_start=b.bucket_start)
        ELSE NULL END
      WHERE b.dock_id=%s AND b.bucket_start>=%s AND b.bucket_start<COALESCE(%s,'infinity'::timestamptz) RETURNING b.bucket_start""",
      (event["dock_id"],release_from,old_end)).fetchall()
    remaining=conn.execute("""SELECT DISTINCT a.appointment_id,a.shipment_id,s.driver_id
      FROM appointments a JOIN shipments s USING(shipment_id) JOIN dock_buckets b ON b.booking_id=a.appointment_id
      JOIN dock_event_blocks eb ON eb.dock_id=b.dock_id AND eb.bucket_start=b.bucket_start
      WHERE eb.dock_event_id=%s AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')""",
      (event_id,)).fetchall()
    for row in remaining:
        conn.execute("""INSERT INTO escalations(driver_id,shipment_id,reason,context)
          SELECT %s,%s,'DOCK_EVENT_RECOVERY_REPLAN_REQUIRED',%s WHERE NOT EXISTS(
           SELECT 1 FROM escalations WHERE shipment_id=%s AND reason='DOCK_EVENT_RECOVERY_REPLAN_REQUIRED'
            AND context->>'dock_event_id'=%s AND context->>'appointment_id'=%s AND status='OPEN')""",
          (row["driver_id"],row["shipment_id"],Jsonb({"dock_event_id":event_id,"appointment_id":row["appointment_id"]}),
           row["shipment_id"],event_id,row["appointment_id"]))
    conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) VALUES(%s,'DOCK_EVENT_RESOLVED','dock_event',%s,%s)",
                 (actor,event_id,Jsonb({"resolved_at":resolved_at.isoformat(),"released_buckets":len(affected),
                                       "appointments_still_affected":len(remaining)})))
    return len(remaining)
