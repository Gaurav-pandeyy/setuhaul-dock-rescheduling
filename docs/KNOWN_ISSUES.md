# Known issues and run status

## Verified on 4 December 2026

- Docker Compose started the API, worker, and PostgreSQL 16. `/health` returned `{"status":"ok","store":"postgresql"}`. The run exercised fresh database migration and subsequent app and worker restarts. Docker Hub returned EOF during image downloads, so the same official images were fetched from `mirror.gcr.io` and tagged locally.
- The Linux container no-model suite returned **43 passed, 1 warning**. It includes live fake Telegram intake, staff approval, notification, and cancellation, plus PostgreSQL integration tests for claims, expiry, recovery, priority, checkpoints, and the seed data.
- The proof runner returned **PASS**. Twenty competing requests yielded one appointment and three claimed buckets. A direct SQL insert as PostgreSQL superuser failed with `duplicate key value violates unique constraint "dock_buckets_pkey"`. See `proofs/results/proofs.md`.
- The fake Telegram demo processed four updates and recorded four `SENT` replies. The rules evaluation checked the held-out hash and scored 1.00 on the reported fields across 38 synthetic examples. See `eval/EVAL_REPORT.md`.
- GNU Make is absent on this Windows host. The equivalent commands in `README.md` ran directly.

## Limits

- Live Telegram delivery and OpenRouter evaluation were **NOT RUN**. Telegram was verified with the recording messenger. Model format, timeout, and budget checks use mocks.
- The 188 synthetic examples include 150 development and 38 held-out examples. The same author wrote the templated data and rules, so the evaluation scores are optimistic.
- The Compose profile is for local operation. It uses the seeded timeline, binds published ports to loopback, and gives the app's database role schema bootstrap privileges. Set your own local passwords and secrets in `.env`.
- See `docs/BREAK_REPORT.md` for the scope of each check. The live suite covers refusal before the no-show grace period. Releasing an overdue appointment as a no-show has rule coverage and has yet to be replayed through the console. Non-terminal jobs can retry the reader after a restart.
