# Build plan

## Architecture

One Python 3.12 FastAPI image runs as `app` and `worker`; PostgreSQL 16 is the only runtime store. `jobs` are claimed with `FOR UPDATE SKIP LOCKED` while a PostgreSQL advisory lock serializes a conversation. `conversations` persists the LangGraph state. Telegram long polling and the secret-header webhook share an idempotent update intake. Server-rendered Jinja2 + HTMX staff pages use session authentication, role checks, and CSRF tokens.

Only the LangGraph `reader` node calls `LLMReader`. Reader output is a Pydantic `DriverForm`; all time arithmetic, shipment lookup, scheduling, capacity claims, and replies are deterministic. Replies are fixed translated templates. A 15-minute `dock_buckets` unique key is the capacity primitive; holds and confirmed bookings claim all required buckets transactionally. The seeded SQLite schema/data are ported as the authority; added operational tables live in PostgreSQL. OpenTelemetry redacts message and phone attributes before export.

## Schema mapping

Port the 18 source tables and four views in the guide. Keep source identifiers and operational fields; convert timestamp columns to `timestamptz`, integer flags to booleans where appropriate, preserve checks and FKs, and retain historical appointments. Source `appointment_slots` are treated as the authoritative *open coverage* envelope: emit 15-minute buckets only within their coverage, using the union per dock. Source blocks and dock events mark buckets unavailable. Active seed appointments claim their full unload duration; conflicting legacy bookings are escalated and their buckets blocked. Non-active appointment history remains history without claims. The original partial unique index on one `slot_id` is replaced by a unique `(dock_id,bucket_start)` claim, so differently shaped or adjoining source windows cannot overlap silently.

## Build order and evidence

1. Port source schema/data and add runtime tables; verify source row counts and views.
2. Build bucket generation, expiry/release, constraints, and concurrency/overlap proofs.
3. Build pure feasibility and ranking against all inbound, yard, dock, appointment, hold, block, and rule state.
4. Implement multilingual rules reader, `DriverForm`, fixed reply templates, clock, and unit tests.
5. Implement the explicit LangGraph transitions and persisted conversation state.
6. Implement jobs, worker locks, Telegram webhook/polling, fake simulator, and idempotency.
7. Build staff queue/escalation/yard/grid/audit console with roles and CSRF.
8. Add optional OpenRouter client, spend cap, mocked failure paths, and telemetry redaction.
9. Run no-model suite, proof suite, and held-out evaluation; record actual output and gaps.

## Case coverage map (guide §6)

| Seed case | Implemented evidence |
|---|---|
| Normal appointment — SHP1002 | Seed state assertion in `tests/test_seed_cases.py::test_seeded_case_rows_and_runtime_views` |
| Early arrival — SHP1003 / THR007 | Seed state assertion; ranking guard in `tests/test_core.py::test_facility_queue_preserves_commitments_then_priority_and_wait` |
| Late arrival already at yard — SHP1004 / THR008 | Seed state assertion in `tests/test_seed_cases.py` |
| Late ETA before arrival — SHP1006 / THR001 | Latest ETA assertion in `tests/test_seed_cases.py`; ETA parsing in `tests/test_core.py` |
| Multiple ETA updates — SHP1006 | `v_latest_eta` assertion in `tests/test_seed_cases.py` |
| Uncertain ETA — SHP1013 / SHP1017 | Seed confidence rows in `tests/test_seed_cases.py` |
| Dock breakdown — SHP1005 / DEVT001 | Event bucket and escalation assertions in `tests/test_seed_cases.py`; runtime recovery in `src/setuhaul/scheduling/events.py` |
| Unload overrun — SHP1002 / DEVT003 | In-dock extension in `src/setuhaul/scheduling/engine.py`; impact escalation in `src/setuhaul/scheduling/recovery.py` |
| Cancellation frees capacity — SHP1008 / APT1008 | Seed cancellation assertion in `tests/test_seed_cases.py`; transactional release in `src/setuhaul/worker/main.py` |
| No-show — SHP1018 / APT1018 | Rule-based threshold test in `tests/test_core.py::test_no_show_uses_facility_grace_and_never_overrides_checkin`; staff action in `src/setuhaul/api/main.py` |
| Reefer compatibility — SHP1010 / SHP1015 | Seed and availability assertions in `tests/test_seed_cases.py`; wrong-dock unit gate in `tests/test_core.py` |
| Reefer dock unavailable — SHP1015 / THR005 | `tests/test_seed_cases.py` exercises `compute_options` against maintenance |
| Heavy compatibility — SHP1016 | Six-bucket D6 assertion in `tests/test_seed_cases.py` and hard-filter unit test |
| No feasible slot — SHP1015 | `tests/test_seed_cases.py` checks no same-day option during maintenance |
| Simultaneous slot competition — SHP1006/1012/1013/1014 | `proofs/concurrency.py`; pure request order in `tests/test_core.py` |
| Priority conflict — SHP1009 / SHP1014 | Pure priority order in `tests/test_core.py`; audited operations-lead override in `src/setuhaul/api/main.py` |
| Race protection | `proofs/concurrency.py` and `proofs/direct_overlap.sql` via `scripts/run_proofs.py` |
| Appointment history — APT1012A / APT1016A | Seed status assertions and replacement transaction tests in `tests/test_postgres_integration.py` |
| Duplicate message — THR001 / THR009 | Seed duplicate and unique update tests in `tests/test_seed_cases.py` and `tests/test_postgres_integration.py` |
| Ambiguous shipment — DRV004 / THR010 | `tests/test_flow.py::test_ambiguous_shipment_requests_clarification` and seed assertion |
| Ask-only — THR011 | Seed intent assertion in `tests/test_seed_cases.py` |
| Cancelled shipment — SHP1019 / THR012 | Seed status assertion in `tests/test_seed_cases.py` |
| Pending warehouse confirmation — APT1013A / APT1014A | Seed status/conflict assertions plus hold lifecycle integration tests |
| Communication failure — OM004 | Seed delivery status assertion in `tests/test_seed_cases.py`; approval is only through staff action |
| Missing contact — CON005 | Null email assertion in `tests/test_seed_cases.py` |
| Early truck cannot displace work — SHP1003 | Bucket feasibility and queue ordering tests |
| Different unload durations — SHP1006 / SHP1011 | `tests/test_core.py::test_bucket_arithmetic` and heavy seed assertion |
| Operating-hours limit — RULE005 | `tests/test_core.py::test_after_hours_requires_explicit_manual_approval_flag` and UTC offset check |
| No live tracking | README and rules/templates; source schema mapping assertion |
| Multi-facility isolation | Facility counts and shipment isolation assertion in `tests/test_seed_cases.py` |

See `docs/KNOWN_ISSUES.md` and `proofs/results/proofs.md` for the latest Compose run, including which cases have live coverage.

## Seven design questions (guide §10)

The written answers and rationale are in `docs/DECISIONS.md` §§Clarification, Capacity, Contention, Ranking, Expiry, No-slot, Deterministic validation. Evidence is linked to the corresponding tests and proof scripts above.

## Risks

- Existing 60/90-minute slot windows do not all align to 15-minute boundaries; preserve only their covered quarter-hours and report any active booking that cannot map exactly.
- A single source appointment can have a window shorter than its unload duration; it must not silently become an infeasible confirmed booking.
- The package uses synthetic example names, registration strings, phone-like values, and emails. They remain confined to the supplied synthetic dataset and are never copied into application logs or external telemetry.
- Docker/PostgreSQL availability and OpenRouter credentials vary by environment; no-model operation is mandatory, and anything not run will be marked NOT RUN.
