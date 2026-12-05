"""Idempotent PostgreSQL bootstrap and synthetic SQLite-to-Postgres port."""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from psycopg import sql
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data" / "setuhaul" / "setuhaul_freight_operations.db"

RUNTIME_DDL = """
ALTER TABLE drivers ADD COLUMN IF NOT EXISTS telegram_chat_id BIGINT UNIQUE;
CREATE TABLE IF NOT EXISTS dock_buckets (
 dock_id TEXT NOT NULL REFERENCES docks(dock_id), bucket_start timestamptz NOT NULL,
 booking_id TEXT REFERENCES appointments(appointment_id), blocked boolean NOT NULL DEFAULT false, block_reason TEXT,
 PRIMARY KEY (dock_id,bucket_start)
);
ALTER TABLE dock_buckets ADD COLUMN IF NOT EXISTS source_blocked boolean NOT NULL DEFAULT false;
ALTER TABLE dock_buckets ADD COLUMN IF NOT EXISTS manual_blocked boolean NOT NULL DEFAULT false;
CREATE TABLE IF NOT EXISTS dock_event_blocks (
 dock_event_id TEXT NOT NULL REFERENCES dock_status_events(dock_event_id),
 dock_id TEXT NOT NULL, bucket_start timestamptz NOT NULL,
 PRIMARY KEY (dock_event_id,dock_id,bucket_start),
 FOREIGN KEY(dock_id,bucket_start) REFERENCES dock_buckets(dock_id,bucket_start) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS booking_holds (
 hold_id TEXT PRIMARY KEY, appointment_id TEXT NOT NULL REFERENCES appointments(appointment_id),
 expires_at timestamptz NOT NULL, status TEXT NOT NULL CHECK(status IN ('HELD','WAITING_WAREHOUSE','EXPIRED','CONFIRMED','RELEASED')),
 warehouse_expires_at timestamptz,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS conversations (
 conversation_id TEXT PRIMARY KEY, driver_id TEXT REFERENCES drivers(driver_id), state TEXT NOT NULL,
 state_data jsonb NOT NULL DEFAULT '{}', retry_count integer NOT NULL DEFAULT 0,
 lease_owner TEXT, lease_until timestamptz, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS flow_checkpoints (
 checkpoint_id bigserial PRIMARY KEY, conversation_id TEXT NOT NULL, update_id bigint NOT NULL,
 node_name TEXT NOT NULL, state_snapshot jsonb NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_flow_checkpoints_conversation ON flow_checkpoints(conversation_id,checkpoint_id);
CREATE TABLE IF NOT EXISTS runtime_migrations (
 migration_name TEXT PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS scheduling_requests (
 conversation_id TEXT PRIMARY KEY, shipment_id TEXT NOT NULL REFERENCES shipments(shipment_id),
 facility_id TEXT NOT NULL REFERENCES facilities(facility_id), priority_code TEXT NOT NULL,
 effective_eta_ts timestamptz NOT NULL, physical_arrival_ts timestamptz, expected_unload_min integer NOT NULL,
 candidate_options jsonb NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'WAITING'
  CHECK(status IN ('WAITING','HOLDING','DONE','CANCELLED','EXPIRED')),
 created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL,
 updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_scheduling_requests_rank ON scheduling_requests(facility_id,status,priority_code,effective_eta_ts,created_at);
CREATE TABLE IF NOT EXISTS jobs (
 job_id bigserial PRIMARY KEY, update_id bigint NOT NULL UNIQUE, conversation_id TEXT NOT NULL,
 payload jsonb NOT NULL, status TEXT NOT NULL DEFAULT 'QUEUED' CHECK(status IN ('QUEUED','RUNNING','DONE','FAILED')),
 attempts integer NOT NULL DEFAULT 0, created_at timestamptz NOT NULL DEFAULT now(), claimed_at timestamptz
);
CREATE INDEX IF NOT EXISTS ix_jobs_claim ON jobs(status,job_id);
CREATE TABLE IF NOT EXISTS telegram_updates (
 update_id bigint PRIMARY KEY, received_at timestamptz NOT NULL DEFAULT now(), chat_id bigint NOT NULL,
 message_id bigint, reply_sent boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS outbound_messages (
 update_id bigint PRIMARY KEY REFERENCES telegram_updates(update_id), chat_id bigint NOT NULL,
 message_text TEXT NOT NULL, delivery_status TEXT NOT NULL DEFAULT 'RECORDED'
 CHECK(delivery_status IN ('RECORDED','SENDING','SENT','FAILED')),
 created_at timestamptz NOT NULL DEFAULT now(), sent_at timestamptz
);
CREATE TABLE IF NOT EXISTS staff_notifications (
 notification_id bigserial PRIMARY KEY, chat_id bigint NOT NULL, message_text TEXT NOT NULL,
 delivery_status TEXT NOT NULL DEFAULT 'QUEUED'
  CHECK(delivery_status IN ('QUEUED','SENDING','SENT','FAILED')),
 attempt_count integer NOT NULL DEFAULT 0, next_attempt_at timestamptz NOT NULL DEFAULT now(),
 last_attempt_at timestamptz, sent_at timestamptz, last_error_code TEXT,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_staff_notifications_ready ON staff_notifications(delivery_status,next_attempt_at,created_at);
CREATE TABLE IF NOT EXISTS staff_users (
 username TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('planner','operations_lead')),
 password_hash TEXT NOT NULL, active boolean NOT NULL DEFAULT true
);
CREATE TABLE IF NOT EXISTS audit_log (
 audit_id bigserial PRIMARY KEY, actor TEXT NOT NULL, action TEXT NOT NULL,
 entity_type TEXT NOT NULL, entity_id TEXT, details jsonb NOT NULL DEFAULT '{}',
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS llm_usage (
 usage_id bigserial PRIMARY KEY, model TEXT NOT NULL, input_tokens integer NOT NULL DEFAULT 0,
 output_tokens integer NOT NULL DEFAULT 0, cost_usd numeric(12,6) NOT NULL DEFAULT 0,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS reader_runs (
 run_id bigserial PRIMARY KEY, conversation_id TEXT, reader_name TEXT NOT NULL,
 latency_ms integer NOT NULL, validation_ok boolean NOT NULL, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS facility_auto_approve (
 facility_id TEXT PRIMARY KEY REFERENCES facilities(facility_id), enabled boolean NOT NULL DEFAULT false,
 updated_by TEXT, updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS escalations (
 escalation_id bigserial PRIMARY KEY, conversation_id TEXT, driver_id TEXT, shipment_id TEXT,
 reason TEXT NOT NULL, context jsonb NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'OPEN',
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_active_booking_bucket ON dock_buckets(dock_id,bucket_start)
 WHERE booking_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_dock_bucket_unique ON dock_buckets(dock_id,bucket_start);
ALTER TABLE appointments ADD COLUMN IF NOT EXISTS manual_approval boolean NOT NULL DEFAULT false;
ALTER TABLE appointments ADD COLUMN IF NOT EXISTS booking_start_ts timestamptz;
ALTER TABLE appointments ADD COLUMN IF NOT EXISTS booking_end_ts timestamptz;
"""

RULE_TRIGGERS = """
CREATE OR REPLACE FUNCTION enforce_bucket_booking_rules() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ap appointments%ROWTYPE; sh shipments%ROWTYPE; dk docks%ROWTYPE; sl appointment_slots%ROWTYPE;
 threshold_kg integer; reefer_rule text; last_start time; local_start timestamp;
 start_ts timestamptz; expected_end timestamptz;
BEGIN
 IF NEW.booking_id IS NULL THEN RETURN NEW; END IF;
 SELECT * INTO ap FROM appointments WHERE appointment_id=NEW.booking_id;
 IF NOT FOUND THEN RAISE EXCEPTION 'bucket booking appointment does not exist'; END IF;
 IF ap.appointment_status NOT IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') THEN
  RAISE EXCEPTION 'inactive appointment cannot claim dock buckets';
 END IF;
 SELECT * INTO sh FROM shipments WHERE shipment_id=ap.shipment_id;
 IF sh.current_status='CANCELLED' THEN RAISE EXCEPTION 'cancelled shipment cannot claim dock buckets'; END IF;
 SELECT * INTO sl FROM appointment_slots WHERE slot_id=ap.slot_id;
 SELECT * INTO dk FROM docks WHERE dock_id=NEW.dock_id;
 IF sl.dock_id<>NEW.dock_id THEN RAISE EXCEPTION 'appointment dock does not match bucket dock'; END IF;
 IF dk.dock_status<>'ACTIVE' THEN RAISE EXCEPTION 'inactive dock cannot claim buckets'; END IF;
 IF NEW.blocked THEN RAISE EXCEPTION 'blocked bucket cannot be claimed'; END IF;
 IF NOT EXISTS(SELECT 1 FROM appointment_slots open_slot WHERE open_slot.dock_id=NEW.dock_id
   AND open_slot.slot_status='OPEN' AND open_slot.slot_start_ts<=NEW.bucket_start
   AND open_slot.slot_end_ts>NEW.bucket_start) THEN
  RAISE EXCEPTION 'bucket is outside seed open-slot coverage';
 END IF;
 IF EXISTS(SELECT 1 FROM appointment_slots closed_slot WHERE closed_slot.dock_id=NEW.dock_id
   AND closed_slot.slot_status<>'OPEN' AND closed_slot.slot_start_ts<NEW.bucket_start+interval '15 minutes'
   AND closed_slot.slot_end_ts>NEW.bucket_start) THEN
  RAISE EXCEPTION 'bucket overlaps a source-blocked slot';
 END IF;
 IF EXISTS(SELECT 1 FROM dock_status_events e WHERE e.dock_id=NEW.dock_id
   AND e.event_type IN ('BREAKDOWN','MAINTENANCE','CAPACITY_REDUCTION','MANUAL_BLOCK')
   AND e.event_start_ts<NEW.bucket_start+interval '15 minutes'
   AND COALESCE(e.event_end_ts,'infinity'::timestamptz)>NEW.bucket_start) THEN
  RAISE EXCEPTION 'bucket overlaps an active dock event';
 END IF;
 start_ts := COALESCE(ap.booking_start_ts,sl.slot_start_ts);
 IF start_ts<sl.slot_start_ts OR start_ts>=sl.slot_end_ts THEN
  RAISE EXCEPTION 'appointment start is outside its source slot';
 END IF;
 local_start := start_ts AT TIME ZONE 'Asia/Kolkata';
 expected_end := start_ts + sh.expected_unload_min * interval '1 minute';
 IF NEW.bucket_start<start_ts OR NEW.bucket_start>=expected_end THEN
  RAISE EXCEPTION 'bucket falls outside appointment unload duration';
 END IF;
 SELECT NULLIF(rule_value,'')::integer INTO threshold_kg FROM facility_rules
  WHERE facility_id=sh.destination_facility_id AND rule_type='HEAVY_DOCK_REQUIRED_KG' AND active_flag=1
  AND (effective_from IS NULL OR effective_from<=local_start::date)
  AND (effective_to IS NULL OR effective_to>=local_start::date) LIMIT 1;
 IF sh.required_dock_type='HEAVY' AND dk.dock_type<>'HEAVY' THEN
  RAISE EXCEPTION 'shipment requires a heavy dock';
 END IF;
 IF threshold_kg IS NOT NULL AND sh.load_weight_kg>threshold_kg AND dk.dock_type<>'HEAVY' THEN
  RAISE EXCEPTION 'load exceeds facility heavy-dock threshold';
 END IF;
 SELECT rule_value INTO reefer_rule FROM facility_rules WHERE facility_id=sh.destination_facility_id
  AND rule_type='REEFER_DOCK_REQUIRED' AND active_flag=1
  AND (effective_from IS NULL OR effective_from<=local_start::date)
  AND (effective_to IS NULL OR effective_to>=local_start::date) LIMIT 1;
 IF sh.temperature_control_required=1 AND (reefer_rule='TRUE' OR sh.required_dock_type='REEFER')
   AND (dk.dock_type<>'REEFER' OR dk.supports_refrigerated<>1) THEN
  RAISE EXCEPTION 'reefer shipment requires compatible reefer dock';
 END IF;
 SELECT rule_value::time INTO last_start FROM facility_rules WHERE facility_id=sh.destination_facility_id
  AND rule_type='LAST_NEW_START_TIME' AND active_flag=1
  AND (effective_from IS NULL OR effective_from<=local_start::date)
  AND (effective_to IS NULL OR effective_to>=local_start::date) LIMIT 1;
 IF last_start IS NOT NULL AND local_start::time>last_start AND NOT ap.manual_approval THEN
  RAISE EXCEPTION 'new unload start after facility last-start rule requires manual approval';
 END IF;
 RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS trg_bucket_booking_rules ON dock_buckets;
CREATE TRIGGER trg_bucket_booking_rules BEFORE INSERT OR UPDATE OF booking_id,dock_id,bucket_start
ON dock_buckets FOR EACH ROW EXECUTE FUNCTION enforce_bucket_booking_rules();
"""


def pg_type(sqlite_type: str, column_name: str) -> str:
    declared=sqlite_type.upper()
    column=column_name.lower()
    if column.endswith(("_ts", "_at")):
        return "timestamptz"
    if column in {"effective_from", "effective_to"}:
        return "date"
    if "INT" in declared:
        return "integer"
    if "REAL" in declared or "FLOA" in declared or "DOUB" in declared:
        return "double precision"
    return "text"


def source_ddl(conn, pg):
    src = sqlite3.connect(SOURCE)
    src.row_factory = sqlite3.Row
    names = [r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    # Create columns and PKs first so forward/cyclic FK references are legal.
    for table in names:
        info = src.execute(f'PRAGMA table_info("{table}")').fetchall()
        cols = []
        pks = [r["name"] for r in sorted((x for x in info if x["pk"]), key=lambda x: x["pk"])]
        for row in info:
            col = sql.Identifier(row["name"]).as_string(pg)
            typ = pg_type(row["type"],row["name"])
            nn = " NOT NULL" if row["notnull"] or row["pk"] else ""
            default = ""
            if row["dflt_value"] is not None:
                default = f" DEFAULT {row['dflt_value']}"
            cols.append(f"{col} {typ}{nn}{default}")
        source_sql=src.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()[0]
        for check in extract_checks(source_sql):
            cols.append(check)
        if pks:
            cols.append("PRIMARY KEY (" + ",".join(sql.Identifier(k).as_string(pg) for k in pks) + ")")
        pg.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} ({})").format(
            sql.Identifier(table), sql.SQL(",".join(cols))))
    for table in names:
        for idx in src.execute(f'PRAGMA index_list("{table}")').fetchall():
            if not idx["unique"] or idx["origin"] == "pk" or idx["partial"]:
                continue
            idx_name = idx["name"]
            cols = [r["name"] for r in src.execute(f'PRAGMA index_info("{idx_name}")')]
            # Runtime bucket constraints replace the seed's slot-level unique index.
            if idx_name == "ux_active_appointment_per_slot":
                continue
            pg.execute(sql.SQL("CREATE UNIQUE INDEX IF NOT EXISTS {} ON {} ({})").format(
                sql.Identifier(idx_name), sql.Identifier(table),
                sql.SQL(",").join(sql.Identifier(c) for c in cols)))
    pg.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_current_active_appointment_per_shipment ON appointments(shipment_id) WHERE is_current=1 AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')")
    for table in names:
        cur = src.execute(f'SELECT * FROM "{table}"')
        cols = [d[0] for d in cur.description]
        stmt = sql.SQL("INSERT INTO {} ({}) VALUES ({}) ON CONFLICT DO NOTHING").format(
            sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, cols)),
            sql.SQL(",").join(sql.Placeholder() for _ in cols))
        with pg.cursor() as cursor:
            cursor.executemany(stmt, [tuple(row) for row in cur])
    # Validate the import after all referenced rows, including self-references, exist.
    for table in names:
        for fk in src.execute(f'PRAGMA foreign_key_list("{table}")'):
            name = f"fk_{table}_{fk['from']}_{fk['table']}"
            if pg.execute("SELECT 1 FROM pg_constraint WHERE conname=%s", (name,)).fetchone():
                continue
            pg.execute(sql.SQL("ALTER TABLE {} ADD CONSTRAINT {} FOREIGN KEY ({}) REFERENCES {} ({}) ON UPDATE CASCADE").format(
                sql.Identifier(table), sql.Identifier(name), sql.Identifier(fk["from"]),
                sql.Identifier(fk["table"]), sql.Identifier(fk["to"])))
    # Reproduce the source's non-unique operational indexes.
    for stmt in [
        "CREATE INDEX IF NOT EXISTS ix_shipments_destination_status ON shipments(destination_facility_id,current_status)",
        "CREATE INDEX IF NOT EXISTS ix_eta_updates_shipment_created ON eta_updates(shipment_id,created_at DESC)",
        "CREATE INDEX IF NOT EXISTS ix_slots_facility_time ON appointment_slots(facility_id,slot_start_ts,slot_end_ts)",
        "CREATE INDEX IF NOT EXISTS ix_chat_messages_thread_time ON chat_messages(thread_id,message_ts)",
        "CREATE INDEX IF NOT EXISTS ix_exceptions_status_time ON driver_exceptions(exception_status,reported_at)",
    ]:
        pg.execute(stmt)
    src.close()


def extract_checks(definition: str) -> list[str]:
    checks=[]
    for match in __import__("re").finditer(r"\bCHECK\s*\(",definition,__import__("re").I):
        start=match.end()-1
        depth=0
        quote=None
        for i in range(start,len(definition)):
            ch=definition[i]
            if quote:
                if ch==quote: quote=None
                continue
            if ch in "'\"": quote=ch
            elif ch=="(": depth+=1
            elif ch==")":
                depth-=1
                if depth==0:
                    checks.append(definition[match.start():i+1])
                    break
    return checks


def seed_buckets(pg):
    pg.execute("""INSERT INTO dock_buckets(dock_id,bucket_start,blocked,source_blocked,block_reason)
       SELECT sl.dock_id, b, (sl.slot_status <> 'OPEN'), (sl.slot_status <> 'OPEN'), sl.block_reason
       FROM appointment_slots sl
       CROSS JOIN LATERAL generate_series(sl.slot_start_ts, sl.slot_end_ts - interval '15 minutes', interval '15 minutes') b
       ON CONFLICT(dock_id,bucket_start) DO UPDATE SET source_blocked=dock_buckets.source_blocked OR excluded.source_blocked,
       blocked=dock_buckets.blocked OR excluded.blocked,
       block_reason=COALESCE(dock_buckets.block_reason,excluded.block_reason)""")
    pg.execute("""INSERT INTO dock_event_blocks(dock_event_id,dock_id,bucket_start)
       SELECT e.dock_event_id,e.dock_id,b.bucket_start FROM dock_status_events e JOIN dock_buckets b USING(dock_id)
       WHERE e.event_start_ts < b.bucket_start+interval '15 minutes'
       AND COALESCE(e.event_end_ts,'infinity'::timestamptz)>b.bucket_start
       AND e.event_type IN ('BREAKDOWN','MAINTENANCE','CAPACITY_REDUCTION','MANUAL_BLOCK') ON CONFLICT DO NOTHING""")
    pg.execute("""UPDATE dock_buckets b SET blocked=true, block_reason=COALESCE(b.block_reason,
       (SELECT string_agg(DISTINCT e.reason,'; ' ORDER BY e.reason) FROM dock_event_blocks eb
        JOIN dock_status_events e USING(dock_event_id) WHERE eb.dock_id=b.dock_id AND eb.bucket_start=b.bucket_start))
       WHERE EXISTS(SELECT 1 FROM dock_event_blocks eb WHERE eb.dock_id=b.dock_id AND eb.bucket_start=b.bucket_start)""")
    # Claim the *unload duration*, not just the source slot window. A legacy booking
    # that conflicts with maintenance or another higher-priority commitment is kept
    # in history, blocked from reuse, and escalated for staff review.
    active=pg.execute("""SELECT a.appointment_id,a.shipment_id,a.appointment_status,s.driver_id,
       s.expected_unload_min,s.priority_code,sl.dock_id,sl.slot_start_ts
       FROM appointments a JOIN shipments s USING(shipment_id) JOIN appointment_slots sl USING(slot_id)
       WHERE a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') AND a.is_current=1
       ORDER BY CASE a.appointment_status WHEN 'IN_PROGRESS' THEN 0 WHEN 'CONFIRMED' THEN 1 ELSE 2 END,
       CASE s.priority_code WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1 WHEN 'NORMAL' THEN 2 ELSE 3 END,
       sl.slot_start_ts,a.appointment_id""").fetchall()
    from datetime import timedelta
    from math import ceil
    for appt in active:
        count=ceil(int(appt["expected_unload_min"])/15)
        starts=[appt["slot_start_ts"]+timedelta(minutes=15*i) for i in range(count)]
        rows=pg.execute("SELECT bucket_start,booking_id,blocked,block_reason FROM dock_buckets "
                        "WHERE dock_id=%s AND bucket_start=ANY(%s)",(appt["dock_id"],starts)).fetchall()
        indexed={r["bucket_start"]:r for r in rows}
        conflicts=[t for t in starts if t not in indexed or indexed[t]["blocked"] or
                   (indexed[t]["booking_id"] is not None and indexed[t]["booking_id"]!=appt["appointment_id"])]
        if conflicts:
            reason="Seeded booking overlaps a block, maintenance event, or higher-priority appointment"
            pg.execute("UPDATE dock_buckets SET blocked=true,manual_blocked=true,block_reason=COALESCE(block_reason,%s) "
                       "WHERE dock_id=%s AND bucket_start=ANY(%s)",(reason,appt["dock_id"],starts))
            context={"appointment_id":appt["appointment_id"],"bucket_conflicts":[t.isoformat() for t in conflicts]}
            pg.execute("""INSERT INTO escalations(driver_id,shipment_id,reason,context)
               SELECT %s,%s,'SEEDED_APPOINTMENT_BUCKET_CONFLICT',%s
               WHERE NOT EXISTS(SELECT 1 FROM escalations WHERE shipment_id=%s AND reason='SEEDED_APPOINTMENT_BUCKET_CONFLICT'
                 AND context->>'appointment_id'=%s)""",
               (appt["driver_id"],appt["shipment_id"],Jsonb(context),appt["shipment_id"],appt["appointment_id"]))
            continue
        claimed=pg.execute("UPDATE dock_buckets SET booking_id=%s WHERE dock_id=%s AND bucket_start=ANY(%s) "
                           "AND (booking_id IS NULL OR booking_id=%s) AND blocked=false RETURNING bucket_start",
                           (appt["appointment_id"],appt["dock_id"],starts,appt["appointment_id"])).fetchall()
        if len(claimed)!=count:
            raise RuntimeError(f"incomplete seeded bucket claim for {appt['appointment_id']}")


def create_views(pg):
    pg.execute("""CREATE OR REPLACE VIEW v_latest_eta AS
      SELECT s.shipment_id,s.original_eta_ts,
      COALESCE(e.declared_eta_ts,s.latest_eta_ts,s.original_eta_ts) effective_eta_ts,
      COALESCE(e.source_type,'ORIGINAL_PLAN') eta_source,COALESCE(e.confidence_code,'HIGH') eta_confidence,
      e.delay_reason_code,e.note eta_note,e.created_at eta_updated_at
      FROM shipments s LEFT JOIN LATERAL (SELECT * FROM eta_updates x WHERE x.shipment_id=s.shipment_id
      ORDER BY x.created_at DESC,x.eta_update_id DESC LIMIT 1) e ON TRUE""")
    pg.execute("""CREATE OR REPLACE VIEW v_slot_availability AS
      SELECT sl.slot_id,sl.facility_id,d.dock_code,d.dock_type,d.supports_refrigerated,d.max_vehicle_weight_kg,
      sl.slot_start_ts,sl.slot_end_ts,CASE WHEN sl.slot_status<>'OPEN' THEN sl.slot_status
      WHEN EXISTS(SELECT 1 FROM dock_buckets b WHERE b.dock_id=sl.dock_id AND b.bucket_start>=sl.slot_start_ts
       AND b.bucket_start<sl.slot_end_ts AND b.blocked) THEN 'BLOCKED'
      WHEN EXISTS(SELECT 1 FROM dock_buckets b WHERE b.dock_id=sl.dock_id AND b.bucket_start>=sl.slot_start_ts
       AND b.bucket_start<sl.slot_end_ts AND b.booking_id IS NOT NULL) THEN 'OCCUPIED'
      ELSE 'AVAILABLE' END availability_status,a.appointment_id,a.shipment_id,a.appointment_status
      FROM appointment_slots sl JOIN docks d ON d.dock_id=sl.dock_id LEFT JOIN appointments a
      ON a.appointment_id=(SELECT b.booking_id FROM dock_buckets b WHERE b.dock_id=sl.dock_id
       AND b.bucket_start>=sl.slot_start_ts AND b.bucket_start<sl.slot_end_ts AND b.booking_id IS NOT NULL LIMIT 1)""")
    pg.execute("""CREATE OR REPLACE VIEW v_inbound_operational_state AS
      SELECT s.shipment_id,s.driver_id,s.vehicle_id,s.destination_facility_id,s.priority_code,s.required_dock_type,
      s.temperature_control_required,s.load_weight_kg,s.expected_unload_min,s.current_status,le.effective_eta_ts,
      le.eta_source,le.eta_confidence,a.appointment_id,sl.slot_id,sl.slot_start_ts,sl.slot_end_ts,d.dock_code planned_dock_code,
      fc.gate_in_ts,fc.queue_state,fc.queue_position,ad.dock_code actual_dock_code FROM shipments s JOIN v_latest_eta le USING(shipment_id)
      LEFT JOIN appointments a ON a.shipment_id=s.shipment_id AND a.is_current=1
      AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
      LEFT JOIN appointment_slots sl USING(slot_id) LEFT JOIN docks d ON d.dock_id=sl.dock_id
      LEFT JOIN facility_checkins fc ON fc.shipment_id=s.shipment_id LEFT JOIN docks ad ON ad.dock_id=fc.actual_dock_id""")
    pg.execute("""CREATE OR REPLACE VIEW v_current_facility_queue AS
      SELECT fc.facility_id,fc.shipment_id,s.driver_id,s.vehicle_id,s.priority_code,fc.gate_in_ts,fc.arrival_state,
      fc.queue_state,fc.queue_position,le.effective_eta_ts,s.expected_unload_min,s.required_dock_type
      FROM facility_checkins fc JOIN shipments s USING(shipment_id) JOIN v_latest_eta le USING(shipment_id)
      WHERE fc.queue_state IN ('WAITING_EARLY','WAITING_LATE','WAITING_DOCK_UNAVAILABLE','CALLED_TO_DOCK')""")


def migrate(pool):
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(70808026)")
            source_ddl(conn, conn)
            conn.execute(RUNTIME_DDL)
            for i in range(1, 16):
                conn.execute("UPDATE drivers SET telegram_chat_id=%s WHERE driver_id=%s AND telegram_chat_id IS NULL",
                             (900000000000 + i, f"DRV{i:03d}"))
            conn.execute("INSERT INTO facility_auto_approve(facility_id) SELECT facility_id FROM facilities ON CONFLICT DO NOTHING")
            seeded=conn.execute("SELECT 1 FROM runtime_migrations WHERE migration_name='initial_dock_bucket_seed_v1'").fetchone()
            if not seeded:
                # Older builds seeded on every startup. Existing buckets mean that bootstrap
                # has already run, so keep runtime blocks, resolutions, and claims intact.
                has_buckets=conn.execute("SELECT EXISTS(SELECT 1 FROM dock_buckets)").fetchone()["exists"]
                if not has_buckets:
                    seed_buckets(conn)
                conn.execute("INSERT INTO runtime_migrations(migration_name) VALUES('initial_dock_bucket_seed_v1') ON CONFLICT DO NOTHING")
            conn.execute(RULE_TRIGGERS)
            create_views(conn)
