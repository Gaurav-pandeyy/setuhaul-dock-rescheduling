# Problem Definition Sheet and data audit

**Client:** SetuHaul Logistics · **Scope:** freight arrival exceptions and dock capacity · **Snapshot:** 4 August 2026, Asia/Kolkata

## Problem and success criteria

When trucks run late, several drivers can receive the same apparent dock opening. Staff need to preserve existing commitments, avoid incompatible assignments, and know which cases require a human decision. Drivers need an ETA read-back, usable alternatives, and a clear difference between an offer, a hold, and a confirmed booking.

The prototype accepts driver messages, resolves the shipment, checks the facility schedule, and presents feasible choices. A database transaction claims a compatible time interval. Warehouse staff approve or decline sensitive cases. The acceptance run must show clarification, comparison of later options, contested capacity, a refreshed offer, and one escalation. The integrity test must produce at most one allocation for the shared interval.

| Category | What belongs here |
|---|---|
| Facts in the snapshot | 18 source tables, 2 facilities, 9 docks, 21 shipments, and slot coverage for 4 August only (A8). Booking IDs, slot IDs, gate scans, status events, rules, and delivery states are recorded observations. |
| Estimates | The current ETA is the latest declared or recorded estimate, with provenance and confidence. Expected unloading time is a planning estimate. (A1, A4) |
| Prototype assumptions | Asia/Kolkata facility time, a five-minute hold, a 15-minute warehouse approval limit, and priority ranking under the policy in the decision register. Unknown coverage is treated as unavailable. |
| Unknowns | Actual location, future staffing or recovery, post-snapshot availability, and detention savings. The data contains no live GPS feed. The prototype does not infer a customer promise, a commercial penalty, or a safety decision. |

## Query-backed audit

Run `python scripts/run_data_audit.py` from the repository root. It opens the supplied SQLite file in read-only mode. Each row below refers to a query in [data_audit.sql](data_audit.sql) and the captured [query results](data-audit-results.txt).

| Query | Evidence from the source | Operational response |
|---|---|---|
| A1 · Cross-slot overbooking | D2 bookings APT1002 and APT1004 overlap by 10 minutes. D1 bookings APT1014A and APT1017 overlap by 15 minutes. Each pair uses distinct slot IDs and passes the source slot-ID constraint. | Claim every 15-minute bucket in the unload interval. Preserve conflicting seed records, block affected capacity, and raise reconciliation items. |
| A2 · Active booking during an outage | APT1002 and APT1004 intersect D2 capacity-reduction event DEVT003. APT1005 intersects D3 breakdown DEVT001. | Apply dock events as capacity blocks. Confirmed commitments affected by an outage need staff reconciliation. |
| A3 · Ambiguous shipment | THR010 has no shipment link. DRV004 has SHP1004 and SHP1020, both for Jaipur. | Ask for a reference before changing either booking or ETA. |
| A4 · Changing and uncertain ETA | SHP1006’s plan was 10:20. Declarations revised it to 10:50 (MEDIUM), then 11:20 (HIGH). SHP1017’s latest recorded estimate is 12:45 (LOW). | Retain provenance and confidence. Confirm a revised ETA before treating it as the driver’s declaration. |
| A5 · Refrigeration outage | SHP1015’s latest ETA is 18:30, inside the D5 maintenance block ending at 22:00. | Preserve the refrigeration constraint. When no later validated slot exists, send a handoff to dispatch. |
| A6 · Contact and delivery gaps | OM004 failed for the reefer exception. CON005 has no email. | Keep delivery state separate from approval and booking state. An undelivered message needs staff attention or a verified alternate channel. |
| A7 · Replayed intake | MSG015 and EXC009 are marked duplicate under THR009. | Deduplicate Telegram update IDs before enqueuing jobs. Recheck booking state before mutations. |
| A8 · Limited coverage | The seed has slot coverage for a single day. | Avoid offering an invented next-day slot. Use validated operating data to extend coverage. |

**Top finding:** APT1002 and APT1004 show why a unique slot ID alone cannot protect the schedule. A 70-minute unload beginning at 08:00 remains on D2 until 09:10 IST, ten minutes into the next booking. This is a pre-existing seed conflict. The [integrity proof](../../proofs/results/proofs.md) exercises new bookings through PostgreSQL.
