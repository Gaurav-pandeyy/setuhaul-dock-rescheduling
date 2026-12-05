from datetime import datetime,timedelta

from psycopg.types.json import Jsonb

from setuhaul.scheduling.buckets import SchedulingRequest,rank_requests,bucket_starts

REQUEST_TTL_MINUTES=10


def register_request(conn,conversation_id: str,shipment_id: str,now: datetime) -> None:
    row=conn.execute("""SELECT s.destination_facility_id,s.priority_code,s.expected_unload_min,le.effective_eta_ts,
      fc.gate_in_ts FROM shipments s JOIN v_latest_eta le USING(shipment_id)
      LEFT JOIN facility_checkins fc USING(shipment_id) WHERE s.shipment_id=%s""",(shipment_id,)).fetchone()
    if not row: raise LookupError("shipment not found")
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",(row["destination_facility_id"],))
    conn.execute("""INSERT INTO scheduling_requests(conversation_id,shipment_id,facility_id,priority_code,
      effective_eta_ts,physical_arrival_ts,expected_unload_min,candidate_options,status,created_at,expires_at,updated_at)
      VALUES(%s,%s,%s,%s,%s,%s,%s,'[]','WAITING',%s,%s,%s)
      ON CONFLICT(conversation_id) DO UPDATE SET shipment_id=excluded.shipment_id,facility_id=excluded.facility_id,
       priority_code=excluded.priority_code,effective_eta_ts=excluded.effective_eta_ts,
       physical_arrival_ts=excluded.physical_arrival_ts,expected_unload_min=excluded.expected_unload_min,
       candidate_options='[]',status='WAITING',
       created_at=excluded.created_at,expires_at=excluded.expires_at,updated_at=excluded.updated_at""",
      (conversation_id,shipment_id,row["destination_facility_id"],row["priority_code"],row["effective_eta_ts"],
       row["gate_in_ts"],row["expected_unload_min"],now,now+timedelta(minutes=REQUEST_TTL_MINUTES),now))


def finish_request(conn,conversation_id: str,status: str="DONE") -> None:
    if status not in {"DONE","CANCELLED","EXPIRED"}: raise ValueError("invalid request terminal status")
    conn.execute("UPDATE scheduling_requests SET status=%s,updated_at=now() WHERE conversation_id=%s AND status IN ('WAITING','HOLDING')",
                 (status,conversation_id))


def save_request_options(conn,conversation_id: str,options: list[dict],now: datetime) -> None:
    serial=[{**o,"start":o["start"].isoformat(),"end":o["end"].isoformat()} for o in options]
    conn.execute("UPDATE scheduling_requests SET candidate_options=%s,expires_at=%s,updated_at=%s "
                 "WHERE conversation_id=%s AND status='WAITING'",
                 (Jsonb(serial),now+timedelta(minutes=REQUEST_TTL_MINUTES),now,conversation_id))


def _as_request(row,now: datetime) -> SchedulingRequest:
    arrival=row["physical_arrival_ts"]
    wait=max(0,int((now-row["created_at"]).total_seconds()/60))
    return SchedulingRequest(row["shipment_id"],row["priority_code"],row["effective_eta_ts"],arrival,wait,False)


def priority_reserved_buckets(conn,conversation_id: str|None,now: datetime) -> set[tuple[str,datetime]]:
    if not conversation_id: return set()
    current=conn.execute("SELECT * FROM scheduling_requests WHERE conversation_id=%s AND status='WAITING' "
                         "AND expires_at>%s",(conversation_id,now)).fetchone()
    if not current: return set()
    rows=conn.execute("SELECT * FROM scheduling_requests WHERE facility_id=%s AND conversation_id<>%s "
      "AND status='WAITING' AND expires_at>%s AND candidate_options<>'[]'::jsonb",
      (current["facility_id"],conversation_id,now)).fetchall()
    current_rank=_as_request(current,now)
    reserved=set()
    for row in rows:
        competitor_rank=_as_request(row,now)
        if rank_requests([current_rank,competitor_rank])[0] is current_rank:
            continue
        for option in row["candidate_options"]:
            other_starts=set(bucket_starts(datetime.fromisoformat(option["start"]),int(row["expected_unload_min"])))
            reserved.update((option["dock_id"],start) for start in other_starts)
    return reserved


def has_higher_request_claim(conn,conversation_id: str|None,shipment_id: str,dock_id: str,
                             starts: list[datetime],now: datetime) -> bool:
    reserved=priority_reserved_buckets(conn,conversation_id,now)
    return any((dock_id,start) in reserved for start in starts)
