-- A1: active bookings in distinct slots overlap when unload duration is counted.
WITH active AS (
  SELECT a.appointment_id, a.slot_id, sl.dock_id, sl.slot_start_ts AS starts,
         datetime(sl.slot_start_ts) AS start_utc,
         datetime(sl.slot_start_ts, '+' || s.expected_unload_min || ' minutes') AS end_utc
  FROM appointments a
  JOIN appointment_slots sl USING (slot_id)
  JOIN shipments s USING (shipment_id)
  WHERE a.is_current=1 AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
)
SELECT a.dock_id, a.appointment_id AS booking_a, b.appointment_id AS booking_b,
       a.starts AS start_a_ist, b.starts AS start_b_ist, a.end_utc AS end_a_utc, b.end_utc AS end_b_utc
FROM active a JOIN active b
  ON a.dock_id=b.dock_id AND a.appointment_id<b.appointment_id AND a.slot_id<>b.slot_id
 AND a.start_utc<b.end_utc AND b.start_utc<a.end_utc
ORDER BY a.dock_id, booking_a;

-- A2: active bookings also overlap operational outages.
SELECT a.appointment_id, sl.dock_id, e.dock_event_id, e.event_type, e.event_start_ts, e.event_end_ts
FROM appointments a JOIN appointment_slots sl USING (slot_id)
JOIN shipments s USING (shipment_id) JOIN dock_status_events e ON e.dock_id=sl.dock_id
WHERE a.is_current=1 AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
  AND e.event_type IN ('BREAKDOWN','MAINTENANCE','CAPACITY_REDUCTION','MANUAL_BLOCK')
  AND datetime(sl.slot_start_ts)<COALESCE(datetime(e.event_end_ts),'9999-12-31')
  AND datetime(sl.slot_start_ts,'+' || s.expected_unload_min || ' minutes')>datetime(e.event_start_ts)
ORDER BY a.appointment_id, e.dock_event_id;

-- A3: an unresolved thread can match multiple shipments for the same driver.
SELECT m.chat_message_id, t.thread_id, t.driver_id, s.shipment_id, s.order_reference, s.destination_facility_id
FROM chat_threads t JOIN shipments s USING (driver_id)
JOIN chat_messages m ON m.thread_id=t.thread_id AND m.sender_type='DRIVER'
WHERE t.shipment_id IS NULL AND t.thread_id='THR010' ORDER BY s.shipment_id;

-- A4: ETA revisions and low-confidence evidence mean the planned time is insufficient.
SELECT s.shipment_id, s.original_eta_ts, u.eta_update_id, u.source_type,
       u.declared_eta_ts, u.confidence_code, u.created_at
FROM shipments s JOIN eta_updates u USING (shipment_id)
WHERE s.shipment_id IN ('SHP1006','SHP1017') ORDER BY s.shipment_id, u.created_at;

-- A5: the refrigerated shipment arrives during a block on its compatible dock.
SELECT s.shipment_id, e.effective_eta_ts, d.dock_id, x.dock_event_id, x.event_end_ts
FROM shipments s JOIN v_latest_eta e USING (shipment_id)
JOIN docks d ON d.facility_id=s.destination_facility_id AND d.dock_type='REEFER'
JOIN dock_status_events x ON x.dock_id=d.dock_id
WHERE s.shipment_id='SHP1015' AND s.temperature_control_required=1
  AND x.event_type='MAINTENANCE'
  AND datetime(e.effective_eta_ts)>=datetime(x.event_start_ts)
  AND datetime(e.effective_eta_ts)<datetime(x.event_end_ts);

-- A6: notification failure and a missing fallback address are separate operational gaps.
SELECT 'failed_delivery' AS issue, operational_message_id AS record_id, shipment_id AS reference
FROM operational_messages WHERE delivery_status='FAILED'
UNION ALL
SELECT 'missing_email', contact_id, facility_id
FROM facility_contacts WHERE email IS NULL OR trim(email)=''
ORDER BY issue, record_id;

-- A7: duplicated messages and exceptions must not trigger another operational action.
SELECT 'chat_message' AS layer, chat_message_id AS record_id, thread_id
FROM chat_messages WHERE is_duplicate=1
UNION ALL
SELECT 'driver_exception', exception_id, thread_id
FROM driver_exceptions WHERE exception_status='DUPLICATE'
ORDER BY layer, record_id;

-- A8: snapshot coverage and source schema are evidence of the prototype inputs.
SELECT (SELECT count(*) FROM facilities) AS facilities,
       (SELECT count(*) FROM docks) AS docks, (SELECT count(*) FROM shipments) AS shipments,
       (SELECT min(substr(slot_start_ts,1,10)) FROM appointment_slots) AS first_slot_date_ist,
       (SELECT max(substr(slot_end_ts,1,10)) FROM appointment_slots) AS last_slot_date_ist,
       (SELECT count(*) FROM sqlite_master WHERE type='table') AS source_tables;
