from dataclasses import dataclass
from datetime import datetime, time, timedelta
from math import ceil
from zoneinfo import ZoneInfo

BUCKET_MINUTES = 15
FACILITY_TIMEZONE=ZoneInfo("Asia/Kolkata")


def bucket_count(unload_minutes: int) -> int:
    if unload_minutes <= 0:
        raise ValueError("unload duration must be positive")
    return ceil(unload_minutes / BUCKET_MINUTES)


def bucket_starts(start: datetime, unload_minutes: int) -> list[datetime]:
    if start.minute % BUCKET_MINUTES or start.second or start.microsecond:
        raise ValueError("slot start must align to a 15-minute boundary")
    return [start + timedelta(minutes=BUCKET_MINUTES * i) for i in range(bucket_count(unload_minutes))]


@dataclass(frozen=True)
class SlotCandidate:
    dock_id: str
    dock_code: str
    start: datetime
    free_buckets: frozenset[datetime]
    blocked_buckets: frozenset[datetime] = frozenset()
    dock_type: str = "STANDARD"
    refrigerated: bool = False
    max_weight_kg: int = 999999
    within_seed_coverage: bool = True
    requires_manual_approval: bool = False


@dataclass(frozen=True)
class Load:
    eta: datetime
    unload_minutes: int
    weight_kg: int
    reefer: bool
    acceptable_from: datetime | None = None
    acceptable_to: datetime | None = None
    last_start: time | None = None
    needs_manual_after_last_start: bool = False
    heavy_limit_kg: int | None = None


def feasible(candidate: SlotCandidate, load: Load) -> bool:
    start = candidate.start
    if not candidate.within_seed_coverage or start < load.eta:
        return False
    if load.acceptable_from and start < load.acceptable_from:
        return False
    if load.acceptable_to and start > load.acceptable_to:
        return False
    local_start=start.astimezone(FACILITY_TIMEZONE) if start.tzinfo else start
    if load.last_start and local_start.time() > load.last_start and not (
        load.needs_manual_after_last_start and candidate.requires_manual_approval
    ):
        return False
    if load.reefer and not candidate.refrigerated:
        return False
    if load.heavy_limit_kg is not None and load.weight_kg > load.heavy_limit_kg and candidate.dock_type != "HEAVY":
        return False
    if candidate.dock_type == "REEFER" and not load.reefer:
        return False
    if candidate.dock_type == "HEAVY" and load.weight_kg > candidate.max_weight_kg:
        return False
    starts = bucket_starts(start, load.unload_minutes)
    return all(t in candidate.free_buckets and t not in candidate.blocked_buckets for t in starts)


PRIORITY = {"CRITICAL": 0, "HIGH": 1, "NORMAL": 2, "LOW": 3}


def rank_options(candidates: list[SlotCandidate], load: Load, priority: str,
                 physically_waiting_minutes: int = 0) -> list[SlotCandidate]:
    # Feasibility is a hard gate. Priority, arrival/waiting and stable time/dock tie breaks follow.
    valid = [c for c in candidates if feasible(c, load)]
    return sorted(valid, key=lambda c: (PRIORITY.get(priority, 2), c.start,
                                        -physically_waiting_minutes, c.dock_code))


@dataclass(frozen=True)
class SchedulingRequest:
    shipment_id: str
    priority: str
    effective_eta: datetime
    physical_arrival: datetime | None = None
    waiting_minutes: int = 0
    has_commitment: bool = False


def rank_requests(requests: list[SchedulingRequest]) -> list[SchedulingRequest]:
    """Pure request queue order; existing commitments are preserved before new work."""
    return sorted(requests,key=lambda r:(0 if r.has_commitment else 1,
        PRIORITY.get(r.priority,2),r.effective_eta,
        0 if r.physical_arrival is not None else 1,-r.waiting_minutes,r.shipment_id))
