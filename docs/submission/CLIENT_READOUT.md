# Client readout · SetuHaul dock rescheduling

**For the head of operations and warehouse planners**

**What changes.** Drivers can report a delay, check later options, and ask for a booking by chat. The system checks the load and facility schedule before showing options. Dispatch gets a record when no feasible slot exists. Existing bookings remain in place until a replacement is approved.

**Operating policy.** A displayed time is provisional. The selected interval is held for five minutes. Driver confirmation sends the request to the warehouse for up to 15 minutes. A planner approves ordinary changes; operations leads control after-hours and priority overrides. Existing commitments and active holds are protected. Among competing new requests, priority comes before ETA and arrival/waiting tie-breaks.

**Evidence.** In the Jaipur scenario, two drivers saw the same D2 opening. The high-priority request held it, and the other driver saw alternatives. The walk-through ended with one escalation for a refrigerated load arriving at 18:30, during D5 maintenance. A separate database test sent 20 competing requests and produced one booking and zero double bookings.

**Limits and risks.** The seed covers one operating day. ETAs are estimates, and outages or missed scans can make them stale. Escalate no-slot requests, contradictory records, and safety or commercial decisions. The prototype uses simulated Telegram and the rules reader in the tested run. Live provider delivery and customer response times are unmeasured. An outage message and the booking record may have different statuses, so planners should review both.

**Pilot measure.** Track time to a usable response, changes to displayed options, escalation completion, gate-in wait, and duplicate allocations. Reconcile the seed’s overlapping commitments and verify actual facility coverage before using the prototype with a live dock schedule.
