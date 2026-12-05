from datetime import datetime,timedelta

from psycopg.types.json import Jsonb


def record_overrun_impacts(conn, now: datetime) -> int:
    """Escalate active appointments whose dock is still occupied past its unload estimate."""
    trucks=conn.execute("""SELECT fc.shipment_id,fc.actual_dock_id,fc.facility_id,
      COALESCE(fc.unload_start_ts,fc.dock_in_ts) AS actual_start,s.expected_unload_min
      FROM facility_checkins fc JOIN shipments s USING(shipment_id)
      WHERE fc.queue_state='IN_DOCK' AND fc.unload_end_ts IS NULL AND fc.actual_dock_id IS NOT NULL
       AND COALESCE(fc.unload_start_ts,fc.dock_in_ts) IS NOT NULL""").fetchall()
    count=0
    for truck in trucks:
        expected_end=truck["actual_start"]+timedelta(minutes=int(truck["expected_unload_min"]))
        if expected_end>=now:
            continue
        projected_end=now+timedelta(minutes=15)
        appts=conn.execute("""SELECT DISTINCT a.appointment_id,a.shipment_id,s.driver_id,
          COALESCE(a.booking_start_ts,sl.slot_start_ts) AS booking_start
          FROM appointments a JOIN shipments s USING(shipment_id) JOIN appointment_slots sl USING(slot_id)
          JOIN dock_buckets b ON b.booking_id=a.appointment_id AND b.dock_id=%s
          WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED')
           AND COALESCE(a.booking_start_ts,sl.slot_start_ts)>=%s
           AND COALESCE(a.booking_start_ts,sl.slot_start_ts)<%s""",
          (truck["actual_dock_id"],expected_end,projected_end)).fetchall()
        for appt in appts:
            cursor=conn.execute("""INSERT INTO escalations(driver_id,shipment_id,reason,context)
              SELECT %s,%s,'UNLOAD_OVERRUN_APPOINTMENT_IMPACT',%s WHERE NOT EXISTS(
               SELECT 1 FROM escalations WHERE shipment_id=%s AND reason='UNLOAD_OVERRUN_APPOINTMENT_IMPACT'
                AND context->>'appointment_id'=%s AND context->>'in_dock_shipment_id'=%s AND status='OPEN')""",
              (appt["driver_id"],appt["shipment_id"],Jsonb({"appointment_id":appt["appointment_id"],
               "in_dock_shipment_id":truck["shipment_id"],"dock_id":truck["actual_dock_id"],
               "expected_end":expected_end.isoformat(),"projected_end":projected_end.isoformat()}),
               appt["shipment_id"],appt["appointment_id"],truck["shipment_id"]))
            count+=cursor.rowcount
    return count
