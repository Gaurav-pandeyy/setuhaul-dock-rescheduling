# SetuHaul dock rescheduling agent

FastAPI + PostgreSQL 16 service for driver requests and a staff review console. The reader only produces a typed form; deterministic code validates all fields, schedules against operational state, and fills fixed English/Hindi/Hinglish replies. No GPS data is used.

## Run locally

Copy `.env.example` to `.env` and configure passwords for `planner` and `opslead`. Run `make up`, then open [health](http://127.0.0.1:8000/health) or [staff login](http://127.0.0.1:8000/login). The example freezes the clock at the seed snapshot. Clear `APP_TIME` to use the current time with your own slot data.

On Windows without Make, these commands run the same workflows:

```powershell
docker compose up --build -d
docker compose exec -T -e LLM_ENABLED=false -e SETUHAUL_TEST_LIVE=1 app python -m pytest -q
python scripts/run_proofs.py
docker compose exec -T -e LLM_ENABLED=false app python -m eval.run
docker compose exec -T app python scripts/fake_telegram.py --demo
```

The live suite and demo use the seed clock and the recording messenger. Leave `TELEGRAM_BOT_TOKEN` empty in `.env` for these runs.

The staff console includes planner/operations-lead roles, approve/reject/edit actions, audited priority and after-hours overrides, facility auto-approval switches, no-show handling, dock-event recovery, and appointment re-planning. Reschedules keep the old confirmed booking until its replacement is approved. Staff decisions and re-plans enter a durable translated notification queue consumed by the worker. Each LangGraph node writes a checkpoint without raw message text; stale jobs resume from completed terminal checkpoints, and outboxes track outbound delivery.

The public prototype ships a sanitized, rebuilt SQLite snapshot in `data/setuhaul/`. See [data release notes](docs/submission/PUBLIC_DATA.md). See `docs/PLAN.md`, `docs/DECISIONS.md`, `docs/STATE_MACHINE.md`, and `docs/KNOWN_ISSUES.md` for design and verification. `make proof` runs the application and database checks and executes the direct overlap SQL inside the PostgreSQL container. The evaluation runner checks the held-out file's hash. Model evaluation is `NOT RUN` without a key.

## Library versions used for verification

| Component | Observed version |
|---|---|
| Python, PostgreSQL | 3.12.16, 16.16 |
| FastAPI, Uvicorn | 0.165.1, 0.55.0 |
| Psycopg, Psycopg pool | 3.3.9, 3.3.3 |
| LangGraph | 0.6.11 |
| Pydantic, Pydantic Settings | 2.14.4, 2.16.4 |
| HTTPX | 0.29.0 |
| Jinja2, HTMX | 3.1.6, 2.0.4 |
| python-multipart, itsdangerous | 0.0.34, 2.2.0 |
| OpenTelemetry API, SDK and OTLP exporter | 1.45.3 |
| Passlib, bcrypt | 1.9.6, 5.1.0 |
| pytest, pytest-asyncio | 8.4.2, 0.26.0 |

These are the versions observed in the verified container. Dependency ranges are in `pyproject.toml`.

## Academy submission

See the [submission index](docs/submission/SUBMISSION.md), [scenario transcript](docs/submission/scenario-run.txt), and [one-page client readout](output/pdf/client-readout.pdf).

```powershell
python scripts/run_data_audit.py
Get-Content -Raw scripts/submission_scenario.py | docker compose exec -T app python -u -
```

The scenario uses the seed clock and local fake Telegram. It inserts synthetic fixtures, checks that the first hold removes the competing offer, asserts one escalation, and then removes its temporary fixtures.
