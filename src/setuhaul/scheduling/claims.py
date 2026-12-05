from datetime import datetime, timedelta
from uuid import uuid4
from setuhaul.scheduling.buckets import bucket_count, bucket_starts
from setuhaul.scheduling.requests import has_higher_request_claim

HOLD_MINUTES=5
WAREHOUSE_MINUTES=15


def has_live_claim(conn, appointment_id: str, unload_minutes: int) -> bool:
    rows = conn.execute("SELECT blocked FROM dock_buckets WHERE booking_id=%s FOR UPDATE",
                        (appointment_id,)).fetchall()
    return len(rows) == bucket_count(unload_minutes) and not any(row["blocked"] for row in rows)


def expire_stale_holds(conn, now: datetime) -> int:
    expired=conn.execute("SELECT hold_id,appointment_id,status FROM booking_holds WHERE "
        "(status='HELD' AND expires_at<=%s) OR "
        "(status='WAITING_WAREHOUSE' AND warehouse_expires_at<=%s) FOR UPDATE",(now,now)).fetchall()
    for hold in expired:
        conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(hold["appointment_id"],))
        conn.execute("UPDATE appointments SET appointment_status='CANCELLED',is_current=0,cancelled_at=%s,updated_at=%s WHERE appointment_id=%s",
                     (now,now,hold["appointment_id"]))
        conn.execute("UPDATE booking_holds SET status='EXPIRED' WHERE hold_id=%s",(hold["hold_id"],))
        if hold["status"] == "WAITING_WAREHOUSE":
            conn.execute("""INSERT INTO escalations(conversation_id,driver_id,shipment_id,reason,context)
                SELECT c.conversation_id,s.driver_id,s.shipment_id,'WAREHOUSE_APPROVAL_EXPIRED',
                       jsonb_build_object('appointment_id',a.appointment_id)
                FROM appointments a JOIN shipments s USING(shipment_id)
                LEFT JOIN conversations c ON c.state_data->>'appointment_id'=a.appointment_id
                WHERE a.appointment_id=%s""", (hold["appointment_id"],))
        conn.execute("UPDATE scheduling_requests SET status='EXPIRED',updated_at=%s WHERE conversation_id IN "
                     "(SELECT conversation_id FROM conversations WHERE state_data->>'appointment_id'=%s) AND status='HOLDING'",
                     (now,hold["appointment_id"]))
    return len(expired)


def create_hold(conn, driver_id: str, shipment_id: str, option: dict, now: datetime,
                *, reschedule: bool=False,conversation_id: str|None=None) -> tuple[str,str]:
    """Create a five-minute appointment hold and atomically claim all duration buckets."""
    appointment_id="APT-"+uuid4().hex[:16].upper()
    hold_id="HOLD-"+uuid4().hex[:16].upper()
    start=option["start"]
    end=option["end"]
    starts=bucket_starts(start,int((end-start).total_seconds()/60))
    with conn.transaction():
        expire_stale_holds(conn,now)
        shipment=conn.execute("SELECT driver_id,current_status,destination_facility_id FROM shipments WHERE shipment_id=%s FOR UPDATE",(shipment_id,)).fetchone()
        if not shipment or shipment["driver_id"]!=driver_id: raise PermissionError("shipment ownership mismatch")
        if shipment["current_status"]=="CANCELLED": raise ValueError("cancelled shipment")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(shipment["destination_facility_id"],))
        if has_higher_request_claim(conn,conversation_id,shipment_id,option["dock_id"],starts,now):
            raise ValueError("a higher-ranked waiting request has precedence for these buckets")
        active=conn.execute("SELECT appointment_id,appointment_status FROM appointments WHERE shipment_id=%s AND is_current=1 "
            "AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') FOR UPDATE",(shipment_id,)).fetchall()
        if active and not reschedule: raise ValueError("shipment already has an active appointment")
        if len(active)>1 or any(x["appointment_status"] in {"PENDING_CONFIRMATION","IN_PROGRESS"} for x in active):
            raise ValueError("shipment already has an in-flight or in-progress appointment")
        replaced_id=active[0]["appointment_id"] if active else None
        # Keep a confirmed appointment and its buckets until the replacement is approved.
        # If the new hold expires or is rejected, the original commitment remains valid.
        is_current=0 if replaced_id else 1
        conn.execute("INSERT INTO appointments(appointment_id,shipment_id,slot_id,appointment_status,booking_source,is_current,booked_at,updated_at,booking_start_ts,booking_end_ts,replaced_appointment_id) "
                     "VALUES(%s,%s,%s,'PENDING_CONFIRMATION','DRIVER_CHAT',%s,%s,%s,%s,%s,%s)",
                     (appointment_id,shipment_id,option["slot_id"],is_current,now,now,start,end,replaced_id))
        conn.execute("INSERT INTO booking_holds(hold_id,appointment_id,expires_at,status) VALUES(%s,%s,%s,'HELD')",
                     (hold_id,appointment_id,now+timedelta(minutes=HOLD_MINUTES)))
        claimed=conn.execute("UPDATE dock_buckets SET booking_id=%s WHERE dock_id=%s AND bucket_start=ANY(%s) "
                             "AND booking_id IS NULL AND blocked=false RETURNING bucket_start",
                             (appointment_id,option["dock_id"],starts)).fetchall()
        if len(claimed)!=len(starts): raise RuntimeError("slot became unavailable; recompute options")
        if conversation_id:
            conn.execute("UPDATE scheduling_requests SET status='HOLDING',expires_at=%s,updated_at=%s "
                         "WHERE conversation_id=%s AND status='WAITING'",
                         (now+timedelta(minutes=HOLD_MINUTES),now,conversation_id))
    return hold_id,appointment_id


def finalize_replacement(conn, appointment_id: str, now: datetime) -> None:
    """Retire a replaced commitment only after its replacement has been approved."""
    row=conn.execute("SELECT replaced_appointment_id FROM appointments WHERE appointment_id=%s FOR UPDATE",
                     (appointment_id,)).fetchone()
    if not row:
        raise ValueError("appointment not found")
    old_id=row["replaced_appointment_id"]
    if old_id:
        old=conn.execute("SELECT appointment_status FROM appointments WHERE appointment_id=%s FOR UPDATE",
                         (old_id,)).fetchone()
        if old and old["appointment_status"]=="IN_PROGRESS":
            raise ValueError("cannot replace an appointment already in progress")
        if old and old["appointment_status"]=="CONFIRMED":
            conn.execute("""UPDATE appointments SET appointment_status='CANCELLED',is_current=0,cancelled_at=%s,
                          cancellation_reason='REPLACED_BY_RESCHEDULE',updated_at=%s WHERE appointment_id=%s""",
                         (now,now,old_id))
            conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(old_id,))
    conn.execute("UPDATE appointments SET is_current=1,updated_at=%s WHERE appointment_id=%s",
                 (now,appointment_id))


def confirm_hold(conn, conversation_id: str, now: datetime) -> str:
    with conn.transaction():
        expire_stale_holds(conn,now)
        row=conn.execute("SELECT h.hold_id,h.appointment_id,h.expires_at,h.status,s.current_status "
            "FROM conversations c JOIN booking_holds h ON h.appointment_id=(c.state_data->>'appointment_id') "
            "JOIN appointments a ON a.appointment_id=h.appointment_id "
            "JOIN shipments s ON s.shipment_id=a.shipment_id "
            "WHERE c.conversation_id=%s FOR UPDATE OF h,a,s",(conversation_id,)).fetchone()
        if not row or row["status"]!="HELD" or row["expires_at"]<=now:
            return "EXPIRED"
        if row["current_status"]=="CANCELLED":
            conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(row["appointment_id"],))
            conn.execute("UPDATE appointments SET appointment_status='CANCELLED',is_current=0,cancelled_at=%s,"
                         "cancellation_reason='SHIPMENT_CANCELLED',updated_at=%s WHERE appointment_id=%s",
                         (now,now,row["appointment_id"]))
            conn.execute("UPDATE booking_holds SET status='RELEASED' WHERE hold_id=%s",(row["hold_id"],))
            return "CANCELLED"
        deadline=now+timedelta(minutes=WAREHOUSE_MINUTES)
        conn.execute("UPDATE booking_holds SET status='WAITING_WAREHOUSE',warehouse_expires_at=%s WHERE hold_id=%s",
                     (deadline,row["hold_id"]))
        conn.execute("UPDATE conversations SET state='PENDING_WAREHOUSE',updated_at=%s WHERE conversation_id=%s",
                     (now,conversation_id))
        return row["appointment_id"]


def release_hold(conn, conversation_id: str, now: datetime) -> None:
    with conn.transaction():
        row=conn.execute("SELECT h.appointment_id FROM conversations c JOIN booking_holds h "
                         "ON h.appointment_id=c.state_data->>'appointment_id' "
                         "WHERE c.conversation_id=%s AND h.status IN ('HELD','WAITING_WAREHOUSE') FOR UPDATE OF h",
                         (conversation_id,)).fetchone()
        if not row or not row["appointment_id"]: return
        conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(row["appointment_id"],))
        conn.execute("UPDATE appointments SET appointment_status='CANCELLED',is_current=0,cancelled_at=%s,updated_at=%s WHERE appointment_id=%s",
                     (now,now,row["appointment_id"]))
        conn.execute("UPDATE booking_holds SET status='RELEASED' WHERE appointment_id=%s AND status IN ('HELD','WAITING_WAREHOUSE')",
                     (row["appointment_id"],))
        conn.execute("UPDATE scheduling_requests SET status='CANCELLED',updated_at=%s WHERE conversation_id=%s AND status='HOLDING'",
                     (now,conversation_id))
