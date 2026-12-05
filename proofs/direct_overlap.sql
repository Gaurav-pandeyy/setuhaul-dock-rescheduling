DO $$
DECLARE
  occupied record;
  error_message text;
BEGIN
  IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user) THEN
    RAISE EXCEPTION 'direct overlap proof requires a PostgreSQL superuser';
  END IF;
  SELECT b.dock_id,b.bucket_start,b.booking_id INTO occupied
  FROM dock_buckets b JOIN appointments a ON a.appointment_id=b.booking_id
  JOIN appointment_slots sl USING(slot_id) JOIN shipments s USING(shipment_id)
  JOIN docks dk ON dk.dock_id=b.dock_id
  WHERE b.booking_id IS NOT NULL AND b.blocked=false AND a.manual_approval=false
    AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
    AND s.current_status<>'CANCELLED' AND dk.dock_status='ACTIVE'
    AND EXISTS(SELECT 1 FROM appointment_slots os WHERE os.dock_id=b.dock_id AND os.slot_status='OPEN'
      AND os.slot_start_ts<=b.bucket_start AND os.slot_end_ts>b.bucket_start)
    AND NOT EXISTS(SELECT 1 FROM appointment_slots cs WHERE cs.dock_id=b.dock_id AND cs.slot_status<>'OPEN'
      AND cs.slot_start_ts<b.bucket_start+interval '15 minutes' AND cs.slot_end_ts>b.bucket_start)
    AND NOT EXISTS(SELECT 1 FROM dock_status_events e WHERE e.dock_id=b.dock_id
      AND e.event_type IN ('BREAKDOWN','MAINTENANCE','CAPACITY_REDUCTION','MANUAL_BLOCK')
      AND e.event_start_ts<b.bucket_start+interval '15 minutes'
      AND COALESCE(e.event_end_ts,'infinity'::timestamptz)>b.bucket_start)
    AND NOT EXISTS(SELECT 1 FROM facility_rules r WHERE r.facility_id=s.destination_facility_id
      AND r.rule_type='LAST_NEW_START_TIME' AND r.active_flag=1
      AND (r.effective_from IS NULL OR r.effective_from<=(COALESCE(a.booking_start_ts,sl.slot_start_ts) AT TIME ZONE 'Asia/Kolkata')::date)
      AND (r.effective_to IS NULL OR r.effective_to>=(COALESCE(a.booking_start_ts,sl.slot_start_ts) AT TIME ZONE 'Asia/Kolkata')::date)
      AND (COALESCE(a.booking_start_ts,sl.slot_start_ts) AT TIME ZONE 'Asia/Kolkata')::time>r.rule_value::time)
  ORDER BY b.bucket_start LIMIT 1;
  IF NOT FOUND THEN RAISE EXCEPTION 'no claimed bucket suitable for direct overlap proof'; END IF;
  BEGIN
    INSERT INTO dock_buckets(dock_id,bucket_start,booking_id)
    VALUES(occupied.dock_id,occupied.bucket_start,occupied.booking_id);
    RAISE EXCEPTION 'direct overlapping bucket insert unexpectedly succeeded';
  EXCEPTION WHEN unique_violation THEN
    GET STACKED DIAGNOSTICS error_message = MESSAGE_TEXT;
    RAISE NOTICE 'PASS: superuser direct insert was rejected: %',error_message;
  END;
END $$;
