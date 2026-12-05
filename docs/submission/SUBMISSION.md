# SetuHaul Logistics · Academy submission

**Name:** Gaurav Pandey (GitHub: Gaurav-pandeyy)\
**Repo link:** [SetuHaul dock rescheduling](https://github.com/Gaurav-pandeyy/setuhaul-dock-rescheduling)\
**Live demo link:** No hosted deployment. Local staff console runs at http://127.0.0.1:8000/login.\
**Stack used:** Python 3.12.16, FastAPI 0.165.1, LangGraph 0.6.11, PostgreSQL 16.16, Docker Compose, and fake Telegram for the demonstration.

1. [Problem Definition Sheet and data audit](PROBLEM_AND_AUDIT.md)\
   **Top data issue:** APT1002 and APT1004 have distinct slot IDs but overlap for 10 minutes on Jaipur D2. See [queries](data_audit.sql) and [results](data-audit-results.txt).
2. [Decision register](DECISION_REGISTER.md)\
   **Competing requests:** Protect committed work, then rank CRITICAL, HIGH, NORMAL, LOW. Break ties by effective ETA, physical arrival, waiting time, and shipment ID.
3. [Prototype and exact observed library versions](../../README.md)\
   **One command after local configuration:** `docker compose up --build -d`.
4. [Scenario script](../../scripts/submission_scenario.py) and [executed transcript](scenario-run.txt)\
   **Escalation:** The 18:30 refrigerated arrival has no compatible opening during D5 maintenance. The run ends with one `NO_FEASIBLE_SLOT` record.
5. [Integrity test](../../proofs/concurrency.py) and [proof results](../../proofs/results/proofs.md)\
   **Result:** 20 competing requests, 1 booking, 3 claimed buckets, 0 double bookings. PostgreSQL independently rejected a direct duplicate insert.
6. [One-page client readout](../../output/pdf/client-readout.pdf)\
   **Optional facility-wide optimiser:** Not attempted. The prototype includes the deterministic [per-request scheduler](../../src/setuhaul/scheduling/engine.py).

**What does not work yet:** No live Telegram/provider evaluation or hosted deployment. Slot coverage ends with the supplied one-day snapshot. The stale-choice response refreshes options without a dedicated reason message. See [current limits](../KNOWN_ISSUES.md).
