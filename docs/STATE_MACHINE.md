# Conversation state machine

Every inbound update is deduplicated in PostgreSQL before a job is queued. Workers use `SKIP LOCKED` for jobs and a per-conversation advisory lock. Conversation boundary states are persisted in `conversations.state` / `state_data`; every LangGraph node also writes a message-text-free snapshot to `flow_checkpoints`. If a worker dies after a completed terminal node, a stale-job retry resumes from that snapshot. A unique per-update outbox records outbound delivery state.

```mermaid
stateDiagram-v2
    [*] --> receive
    receive --> dedupe
    dedupe --> identify_driver: new update
    dedupe --> [*]: replay (no reply)
    identify_driver --> escalate: unknown chat / human requested
    identify_driver --> reader: registered driver
    reader --> validate_form
    validate_form --> clarify: invalid, vague, missing reference
    clarify --> reader: first clarification
    clarify --> escalate: second failed try
    validate_form --> resolve_shipment: valid typed form
    resolve_shipment --> escalate: ambiguous, cancelled, unsafe
    resolve_shipment --> readback: uniquely owned active shipment
    readback --> await_confirmation
    await_confirmation --> compute_options: explicit YES
    await_confirmation --> cancel_flow: explicit NO or changed mind
    compute_options --> present_options: feasible options
    compute_options --> escalate: no compatible option
    present_options --> await_driver_choice
    await_driver_choice --> hold: driver selects an option
    hold --> submit_for_approval: atomic bucket claim succeeds
    hold --> compute_options: bucket race / stale option
    submit_for_approval --> auto_approve: facility rule enabled and ordinary request
    submit_for_approval --> pending_warehouse: staff approval required
    auto_approve --> confirm_booking
    pending_warehouse --> confirm_booking: planner or lead approves
    pending_warehouse --> expire_hold: timeout
    confirm_booking --> notify: persist appointment, then fixed template
    expire_hold --> notify
    cancel_flow --> notify
    escalate --> notify
    notify --> [*]
```

Reschedules do not cancel the old confirmed appointment when a new hold is created. The replacement records `replaced_appointment_id` and remains non-current until warehouse approval; approval atomically retires the old appointment and makes the replacement current. Rejection, driver refusal, or hold expiry releases only the replacement, preserving the old commitment. Dock events block affected buckets and create escalations; an operations lead resolves the event and explicitly replans affected appointments.

The only model-capable node is `reader`; it returns `DriverForm`. Every other transition uses validated state and database rows. A failed model call or schema validation returns to deterministic `RulesReader`. An early arrival does not bypass feasibility or commitment ranking.
