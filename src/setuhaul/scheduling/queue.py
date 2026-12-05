from datetime import datetime

from setuhaul.scheduling.buckets import SchedulingRequest,rank_requests


def rank_facility_queue(rows, now: datetime):
    """Order yard requests by commitment, priority, ETA, and physical waiting time."""
    requests=[]
    by_id={}
    for row in rows:
        shipment_id=row["shipment_id"]
        eta=row.get("effective_eta_ts") or now
        gate=row.get("gate_in_ts")
        waiting=max(0,int((now-gate).total_seconds()/60)) if gate else 0
        request=SchedulingRequest(shipment_id=shipment_id,priority=row.get("priority_code","NORMAL"),
            effective_eta=eta,physical_arrival=gate,waiting_minutes=waiting,
            has_commitment=bool(row.get("appointment_id") and row.get("appointment_status") in
                                 {"PENDING_CONFIRMATION","CONFIRMED","IN_PROGRESS"}))
        requests.append(request)
        by_id[shipment_id]=row
    return [by_id[r.shipment_id] for r in rank_requests(requests)]
