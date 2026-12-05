import csv
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
source = ROOT / "data" / "setuhaul" / "setuhaul_freight_operations.db"
statements = (ROOT / "docs" / "submission" / "data_audit.sql").read_text(encoding="utf-8")
with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as db:
    for batch in statements.split(";"):
        if not batch.strip():
            continue
        print(batch.strip().splitlines()[0].removeprefix("-- "))
        rows = db.execute(batch)
        writer = csv.writer(sys.stdout, lineterminator="\n")
        writer.writerow([column[0] for column in rows.description])
        writer.writerows(rows)
        print()
