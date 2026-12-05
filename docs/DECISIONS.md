# Decisions

## Clarification

Before scheduling, the form needs an actionable intent and a shipment the driver owns. Drivers with several shipments must identify one. For a delay, the reader needs a time phrase or an explicit delay. Code resolves relative times using the injected clock and effective ETA. Incomplete forms get a fixed clarification and escalate after two failed tries. See `tests/test_flow.py`, `tests/test_core.py`, and `tests/test_live_workflow.py`.

## Capacity and confirmation

Displayed choices do not reserve capacity. After the driver confirms a read-back, a 5-minute hold atomically claims every 15-minute bucket; the driver then confirms the hold. Holds expire after 5 minutes to limit stranded capacity while allowing a normal mobile response. Warehouse-pending requests expire after 15 minutes, which is long enough for a quick operations decision and short enough to avoid stale allocation. Expiry is enforced both in the sweep and on reads/claims. Evidence: `proofs/concurrency.py`, `tests/test_postgres_integration.py`, and `src/setuhaul/scheduling/claims.py`.

## Contention

PostgreSQL unique `(dock_id,bucket_start)` claims are the final arbiter. One transaction claims all consecutive buckets or rolls back all of them; losing requests recompute options. This handles two simultaneous confirmations without trusting application-side checks. Evidence: `proofs/concurrency.py`, `proofs/direct_overlap.sql`, and `scripts/run_proofs.py`. Both PostgreSQL proofs passed on 4 December 2026.

## Ranking

Feasibility is a hard filter, independent of ranking. Among feasible alternatives, rank lexicographically by (1) preserving confirmed/pending commitments (never move them automatically), (2) priority CRITICAL/HIGH/NORMAL/LOW, (3) ETA fit (do not start before effective ETA), (4) physical arrival/wait duration for otherwise equal requests, then (5) earliest start and dock code for a stable tie-break. Physical presence cannot displace a higher-priority commitment. This makes priority meaningful without overriding hard dock/time/capacity constraints. Pure function evidence: `tests/test_core.py::test_request_ranking_preserves_commitment_then_priority_and_wait`.

## Expiry and no-slot

An expired hold releases all claimed buckets; a stale driver confirmation receives a fixed expired-hold template and must request new options. Pending warehouse confirmation times out at 15 minutes and escalates with assembled context. If no feasible slot exists, offer a next-day option only when source/active rules and generated coverage show it is actually feasible; otherwise escalate with compatible-dock, ETA, block, and appointment context. Never invent operating hours. Evidence: `src/setuhaul/scheduling/claims.py`, `tests/test_postgres_integration.py`, and `tests/test_seed_cases.py`.

## Deterministic validation

Always validate identity/ownership, cancelled shipment status, dock compatibility, weight, reefer capability, rule-derived operating time and early-check-in/no-show windows, slot coverage, ETA and acceptable range, all bucket claims, hold expiry, approval role, facility auto-approval switch, and current appointment state. Model output cannot bypass any check or generate driver-facing prose. Evidence: `proofs/break/`, `tests/test_core.py`, `tests/test_console_helpers.py`, and the PostgreSQL integration tests. The verified cases are recorded in `docs/BREAK_REPORT.md`.

## Source-to-form intent mapping

The reader intents are `REPORT_DELAY`, `ASK_SLOT_OPTIONS`, `BOOK`, `RESCHEDULE`, `CANCEL`, `CHECK_STATUS`, `EARLY_ARRIVAL`, and `UNKNOWN`. Seed `parsed_intent` additionally has workflow labels `ASK_MISSING_CONSTRAINT`, `ASK_MISSING_ETA`, `EXPLAIN_POLICY`, `ASK_SHIPMENT_ID`, `ESCALATE_NO_FEASIBLE_SLOT`, and `CANCELLED_SHIPMENT`. Those are deterministic flow outcomes, not driver intents, so they map to `UNKNOWN` plus a clarification/escalation, `ASK_SLOT_OPTIONS` plus policy template, or `CHECK_STATUS` with cancelled-status handling as appropriate. This keeps the model's intent list bounded to the requested schema.

For an ambiguous bare “1 baje”, daytime is resolved as 13:00 because the source facility operating window is 08:00–22:00; the rules parser never picks a time outside that window when interpreting this phrase.

## Capacity model versus seed index

The seed partial unique index only prevents two active appointments from naming the exact same `slot_id`. Source slots can be 60 or 90 minutes and do not ensure overlapping differently shaped windows conflict. Quarter-hour claims with a unique `(dock_id,bucket_start)` cover the full unload duration and serialize overlaps even for a direct SQL attempt. Existing completed/cancelled/no-show history is not an active claim. Seeded slots are the sole availability envelope; no extra hours are generated.

The initial bucket/appointment projection is recorded once in `runtime_migrations`. Re-running application or worker startup must not rebuild blocks from seed data over an operations lead's later event resolution or appointment re-plan. Runtime event and claim changes remain authoritative after the bootstrap. Evidence: `db/migrate.py`. The stack was restarted after the initial PostgreSQL migration.

## Package ambiguities observed

- The data package contains the 18 source tables described by its guide, including `appointment_slots`; the requested port list omits that table even though bucket generation and the source views depend on it. Retain it in PostgreSQL as migration provenance and for the source `v_slot_availability` view.
- Seed `APT1005` is confirmed on D3 during `DEVT001`'s 09:15–13:00 breakdown. `APT1002` (70-minute unload) overlaps confirmed D2 `APT1004` at 09:00 when projected to buckets; pending D1 `APT1014A` (75 minutes) overlaps confirmed D1 `APT1017` at 12:00. Preserve all appointment history and never remap silently. Project a full unload-duration claim for the in-progress/confirmed booking first, protect every overlapping bucket from reuse, and escalate each conflicting appointment for staff review. Pending `APT1014A` gets no partial claim; its candidate buckets are blocked. `APT1005` is also flagged and blocked due to the dock event. Migration order is in-progress, confirmed, then pending, with priority and slot start as tie-breakers.
- D6 windows are 90 minutes and line up with six 15-minute buckets. Several other source windows are 60 minutes even when expected unloading is longer; the three conflicts above are not treated as clean mappings. `APT1013A` remains pending and reserves four buckets until warehouse decision/expiry.
- Synthetic input contains fictional people/contact fields and phone-like strings. They are kept only in seed records, not in prompts beyond minimum driver identity, and never exported to telemetry.

## Runtime choices

The five-minute driver hold and fifteen-minute warehouse confirmation timeout use `Clock`, not wall time. All demo/test clocks use `2026-08-04T10:00:00+05:30`. PostgreSQL connection safety in tests requires a localhost/Compose host. OpenRouter is optional and defaults off; JSON schema response mode is attempted, with local Pydantic validation as the hard acceptance check.

The default `google/gemini-2.5-flash` model was checked on 30 November 2026: its [OpenRouter model page](https://openrouter.ai/google/gemini-2.5-flash) lists JSON-schema structured outputs in `response_format`; the request uses that mode and still validates every response locally.

## Priority offers and recovery

An option shown to a driver does not claim a dock bucket. A waiting request can place a short-lived, advisory reservation on its offered buckets so a later lower-ranked request does not take those choices; only an actual five-minute booking hold creates bucket claims. A facility advisory transaction lock serializes registration and claim-time priority checks. Reservations expire after ten minutes, or transition to the hold's five-minute lifetime after a claim. Evidence: `src/setuhaul/scheduling/requests.py`, `src/setuhaul/scheduling/engine.py`, and `tests/test_postgres_integration.py::test_higher_ranked_waiting_request_reserves_its_offered_buckets`.

Every LangGraph node writes a checkpoint without storing the raw incoming message. A stale job can resume from a completed terminal checkpoint. Earlier failures retry from the persisted conversation state. See `tests/test_postgres_integration.py::test_langgraph_node_checkpoint_is_durable_and_resumable`.

Staff approvals, rejections, and re-plans write a fixed translated reply to `staff_notifications` in the same transaction as the decision. The existing worker sends it outside the transaction with retry tracking; email delivery state is never used as approval. Evidence: `src/setuhaul/api/main.py`, `src/setuhaul/worker/main.py`, and `src/setuhaul/replies/templates.py`.

## Answers to the seven design questions (§10)

1. **Clarify first:** require an actionable intent, an owned and unambiguous shipment/appointment, and enough timing detail to act. Ask at most twice, then escalate. Relative ETA arithmetic uses the injected clock and effective ETA. Evidence: `docs/STATE_MACHINE.md`, `tests/test_flow.py`, and `src/setuhaul/reader/rules.py`.
2. **Displayed options:** options are advisory and do not claim capacity. After the driver's explicit selection, atomically claim all required buckets in a five-minute hold. Evidence: `src/setuhaul/scheduling/claims.py` and `proofs/concurrency.py`.
3. **Near-simultaneous choices:** the unique dock-bucket key and a single transaction allow one full claim; the losing request refreshes its choices. Evidence: `proofs/concurrency.py` and `proofs/direct_overlap.sql`.
4. **Ranking:** preserve existing commitments first, then priority, ETA fit, physical arrival, waiting time, and stable start/dock tie-breaks. Physical arrival never moves a confirmed booking. Evidence: `src/setuhaul/scheduling/buckets.py`, `src/setuhaul/scheduling/queue.py`, and `tests/test_core.py`.
5. **Expiry:** a driver hold lasts five minutes; a warehouse decision lasts fifteen minutes, then the new claim expires and the request escalates. The sweep and read-time path both enforce expiry. Evidence: `src/setuhaul/scheduling/claims.py` and `tests/test_postgres_integration.py`.
6. **No feasible slot:** escalate with ETA, compatible dock, active blocks, and appointment context. Offer another day only if the seed coverage and active facility rules permit a real slot. Evidence: `src/setuhaul/scheduling/engine.py`, `src/setuhaul/worker/main.py`, and `tests/test_seed_cases.py`.
7. **Deterministic validation:** identity and ownership, shipment status, facility rules, load/dock compatibility, coverage, acceptable times, bucket availability, hold expiry, and staff role are checked in code and where possible in PostgreSQL. Evidence: `src/setuhaul/scheduling/claims.py`, `db/migrate.py`, `tests/test_core.py`, and `docs/BREAK_REPORT.md`.
