"""Run as database superuser; a duplicate dock/bucket key must fail at PostgreSQL."""
import os
from urllib.parse import urlparse
from datetime import datetime
from psycopg.rows import dict_row
from psycopg import connect, errors

def main():
    url=os.getenv("DATABASE_URL")
    if not url:
        raise SystemExit("NOT RUN: set a local superuser DATABASE_URL")
    if urlparse(url).hostname not in {"localhost","127.0.0.1","::1","db","postgres"}:
        raise SystemExit("Refusing proof: DATABASE_URL must point to localhost or the Compose db service")
    with connect(url,connect_timeout=3,row_factory=dict_row) as conn:
        superuser=conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname=current_user").fetchone()[0]
        if not superuser: raise SystemExit("NOT RUN: connection is not a superuser")
        occupied=conn.execute("SELECT dock_id,bucket_start,booking_id FROM dock_buckets WHERE booking_id IS NOT NULL LIMIT 1").fetchone()
        if not occupied: raise SystemExit("NOT RUN: no seeded active bucket claim")
        try:
            with conn.transaction():
                conn.execute("INSERT INTO dock_buckets(dock_id,bucket_start,booking_id) VALUES(%s,%s,%s)",
                             (occupied["dock_id"],occupied["bucket_start"],occupied["booking_id"]))
            raise AssertionError("overlap insert unexpectedly succeeded")
        except errors.UniqueViolation as exc:
            print({"pass":True,"superuser":True,"dock_id":occupied["dock_id"],
                   "bucket_start":occupied["bucket_start"].isoformat(),"error":str(exc).splitlines()[0]})

if __name__=="__main__":main()
