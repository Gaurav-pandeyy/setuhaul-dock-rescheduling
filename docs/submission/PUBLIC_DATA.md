# Public data release

This standalone copy includes a rebuilt SQLite snapshot. It preserves the scenario IDs, facility and dock rules, time windows, appointment status history, confidence labels and availability conflicts required to reproduce the audit and the tests.

The original source SQLite file, SQL dump, data dictionary and ER diagram are excluded. The public database was built in a new file from the structural schema and allowed operational fields. Contact information, driver and carrier names, licence and registration identifiers, customer and origin details, free text and external chat references were replaced. Missing fields were preserved where relevant, including the missing email case. Public email-shaped fixtures use the reserved example.invalid domain.

Checks on the rebuilt database returned SQLite integrity_check = ok and no foreign-key violations. The rebuild replaced 342 populated fields and checked that original sensitive values were absent from their replacement columns. The public tree contains no local .env file, original data package, prior Git history, or Academy PDF. The public audit outputs show operational IDs and timestamps without contact details.

Verification on a fresh isolated PostgreSQL 16 stack returned 43 passed. Both integrity checks passed with 20 attempts, 1 booking and 3 claimed buckets. PostgreSQL rejected the direct duplicate insert. The scenario replay ended in exactly one NO_FEASIBLE_SLOT escalation.
