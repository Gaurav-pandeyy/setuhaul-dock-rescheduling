# SetuHaul coding notes

- Python 3.12, FastAPI, PostgreSQL 16, LangGraph. PostgreSQL is the runtime store.
- No model writes data, chooses slots, or writes replies. Driver responses are fixed templates.
- Use the injected `Clock` for all business time. Demo time defaults to `2026-08-04T10:00:00+05:30`.
- Run `make test-nomodel` for no-network tests and `make proof` for executable proofs. Tests must reject non-local database URLs.
- Never add real contact data, secrets, or tokens. Keep `.env` untracked.
