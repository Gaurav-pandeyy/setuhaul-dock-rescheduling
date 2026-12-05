from datetime import datetime, timedelta
from setuhaul.scheduling.buckets import FACILITY_TIMEZONE, Load, SlotCandidate, rank_options, bucket_starts
from setuhaul.scheduling.rules import active_facility_rules, integer_rule, last_start_rule
from setuhaul.scheduling.requests import priority_reserved_buckets,save_request_options


def compute_options(conn, shipment_id: str, now: datetime, earliest: datetime | None = None,
                    latest: datetime | None = None, limit: int = 5,
                    allow_manual_after_last_start: bool = False,
                    conversation_id: str | None = None) -> list[dict]:
    """Builds feasible options from complete persisted dock/bucket state; no capacity is reserved."""
    shipment=conn.execute("""SELECT s.*,le.effective_eta_ts FROM shipments s JOIN v_latest_eta le USING(shipment_id)
      WHERE s.shipment_id=%s""",(shipment_id,)).fetchone()
    if not shipment or shipment["current_status"]=="CANCELLED":
        return []
    facility_id=shipment["destination_facility_id"]
    rule_rows=conn.execute("SELECT rule_type,rule_value,effective_from,effective_to,active_flag FROM facility_rules WHERE facility_id=%s",
                           (facility_id,)).fetchall()
    rules=active_facility_rules(rule_rows,now)
    eta=shipment["effective_eta_ts"]
    if eta.tzinfo is None: eta=eta.replace(tzinfo=now.tzinfo)
    eta=max(eta,now)
    unload=int(shipment["expected_unload_min"])
    load=Load(eta=eta,unload_minutes=unload,weight_kg=int(shipment["load_weight_kg"]),
              reefer=bool(shipment["temperature_control_required"]),acceptable_from=earliest,
              acceptable_to=latest,last_start=last_start_rule(rules),
              needs_manual_after_last_start=allow_manual_after_last_start,
              heavy_limit_kg=integer_rule(rules,"HEAVY_DOCK_REQUIRED_KG"))
    # Existing claims include confirmed/pending bookings and live holds. Extend live unload overruns
    # through their likely completion, so a stale planned slot cannot be offered as free capacity.
    buckets=conn.execute("""SELECT b.dock_id,b.bucket_start,b.booking_id,b.blocked,d.dock_code,d.dock_type,
      d.supports_refrigerated,d.max_vehicle_weight_kg,d.dock_status
      FROM dock_buckets b JOIN docks d USING(dock_id) WHERE d.facility_id=%s ORDER BY b.bucket_start""",
                         (facility_id,)).fetchall()
    occupied={(r["dock_id"],r["bucket_start"]) for r in buckets if r["booking_id"] or r["blocked"] or r["dock_status"]!="ACTIVE"}
    in_dock=conn.execute("""SELECT COALESCE(fc.actual_dock_id,apdock.dock_id) dock_id,
      COALESCE(fc.unload_start_ts,fc.dock_in_ts) start_ts,s.expected_unload_min
      FROM facility_checkins fc JOIN shipments s USING(shipment_id)
      LEFT JOIN appointments ap ON ap.shipment_id=s.shipment_id AND ap.appointment_status='IN_PROGRESS'
      LEFT JOIN appointment_slots aps USING(slot_id) LEFT JOIN docks apdock ON apdock.dock_id=aps.dock_id
      WHERE fc.facility_id=%s AND fc.queue_state='IN_DOCK' AND fc.unload_end_ts IS NULL""",(facility_id,)).fetchall()
    for truck in in_dock:
        if truck["dock_id"] and truck["start_ts"]:
            expected_end=truck["start_ts"]+timedelta(minutes=truck["expected_unload_min"])
            end=max(expected_end,now+timedelta(minutes=15))
            for b in buckets:
                if b["dock_id"]==truck["dock_id"] and truck["start_ts"]<=b["bucket_start"]<end:
                    occupied.add((b["dock_id"],b["bucket_start"]))
    by_dock={}
    for row in buckets:
        by_dock.setdefault(row["dock_id"],[]).append(row)
    candidates=[]
    for dock_id,rows in by_dock.items():
        first=rows[0]
        if first["dock_status"]!="ACTIVE": continue
        if load.reefer and not first["supports_refrigerated"]: continue
        if load.weight_kg>first["max_vehicle_weight_kg"]: continue
        if load.heavy_limit_kg is not None and load.weight_kg>load.heavy_limit_kg and first["dock_type"]!="HEAVY": continue
        if shipment["required_dock_type"] in ("REEFER","HEAVY") and first["dock_type"]!=shipment["required_dock_type"]: continue
        times={r["bucket_start"] for r in rows}
        free=frozenset(t for t in times if (dock_id,t) not in occupied)
        blocked=frozenset(r["bucket_start"] for r in rows if r["blocked"] or r["dock_status"]!="ACTIVE")
        for start in sorted(times):
            slot=conn.execute("SELECT slot_id FROM appointment_slots WHERE dock_id=%s AND slot_status='OPEN' "
                              "AND slot_start_ts<=%s AND slot_end_ts>%s ORDER BY slot_start_ts LIMIT 1",
                              (dock_id,start,start)).fetchone()
            if not slot: continue
            start=start.astimezone(FACILITY_TIMEZONE)
            after_last=bool(load.last_start and start.time()>load.last_start)
            candidate=SlotCandidate(dock_id,first["dock_code"],start,free,blocked,first["dock_type"],
                bool(first["supports_refrigerated"]),int(first["max_vehicle_weight_kg"]),
                requires_manual_approval=after_last)
            candidates.append((candidate,slot["slot_id"]))
    reserved=priority_reserved_buckets(conn,conversation_id,now)
    unreserved=[candidate for candidate,sid in candidates
                if not any((candidate.dock_id,b) in reserved for b in bucket_starts(candidate.start,unload))]
    ranked=rank_options(unreserved,load,shipment["priority_code"])
    slot_by_key={(c.dock_id,c.start):sid for c,sid in candidates}
    options=[{"dock_id":c.dock_id,"dock_code":c.dock_code,"start":c.start,
             "end":c.start+timedelta(minutes=unload),"slot_id":slot_by_key[(c.dock_id,c.start)],
             "manual_approval":c.requires_manual_approval}
            for c in ranked[:limit]]
    if conversation_id: save_request_options(conn,conversation_id,options,now)
    return options
