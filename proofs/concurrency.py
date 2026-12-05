"""Twenty concurrent booking attempts for one seed-covered compatible option."""
import os,uuid
from urllib.parse import urlparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo
from psycopg import connect
from psycopg.rows import dict_row
from setuhaul.scheduling.claims import create_hold

TZ=ZoneInfo("Asia/Kolkata")

def main():
    url=os.getenv("DATABASE_URL","postgresql://setuhaul:setuhaul@localhost:5432/setuhaul")
    if urlparse(url).hostname not in {"localhost","127.0.0.1","::1","db","postgres"}:
        raise SystemExit("Refusing proof: DATABASE_URL must point to localhost or the Compose db service")
    proof_now=datetime(2026,8,4,10,0,tzinfo=TZ)
    with connect(url,connect_timeout=3,row_factory=dict_row) as conn:
        slot=conn.execute("""SELECT sl.slot_id,sl.dock_id,sl.facility_id,sl.slot_start_ts,sl.slot_end_ts
          FROM appointment_slots sl WHERE sl.slot_status='OPEN' AND sl.slot_start_ts>%s
          AND (SELECT count(*) FROM dock_buckets b WHERE b.dock_id=sl.dock_id AND b.bucket_start>=sl.slot_start_ts
            AND b.bucket_start<sl.slot_start_ts+interval '45 minutes' AND b.booking_id IS NULL AND b.blocked=false)=3
          ORDER BY sl.slot_start_ts LIMIT 1""",(proof_now,)).fetchone()
        if not slot: raise SystemExit("No seed-covered free 45-minute interval for concurrency proof")
        proof_ids=["PRF-"+uuid.uuid4().hex[:12] for _ in range(20)]
        for sid in proof_ids:
            conn.execute("""INSERT INTO shipments(shipment_id,order_reference,carrier_id,driver_id,vehicle_id,
              origin_name,origin_city,destination_facility_id,customer_name,product_category,load_weight_kg,
              pallet_count,required_dock_type,temperature_control_required,priority_code,planned_departure_ts,
              original_eta_ts,expected_unload_min,current_status,created_at,updated_at)
              SELECT %s,%s,'CAR003','DRV006','VEH015','Proof Origin','Jaipur',%s,'Synthetic Proof','Test',5000,1,
              'STANDARD',0,'NORMAL',now(),now(),45,'IN_TRANSIT',now(),now() FROM facilities WHERE facility_id=%s""",
              (sid,"ORD-"+sid,slot["facility_id"],slot["facility_id"]))
    start=slot["slot_start_ts"]
    option={"dock_id":slot["dock_id"],"dock_code":"proof","slot_id":slot["slot_id"],
            "start":start,"end":start+timedelta(minutes=45)}
    def attempt(sid):
        try:
            with connect(url,connect_timeout=3,row_factory=dict_row) as conn:
                create_hold(conn,"DRV006",sid,option,datetime(2026,8,4,10,0,tzinfo=TZ))
            return True
        except Exception:
            return False
    with ThreadPoolExecutor(max_workers=20) as executor:
        winners=sum(executor.map(attempt,proof_ids))
    with connect(url,connect_timeout=3,row_factory=dict_row) as conn:
        appts=conn.execute("SELECT appointment_id FROM appointments WHERE shipment_id=ANY(%s) AND appointment_status='PENDING_CONFIRMATION'",(proof_ids,)).fetchall()
        appointment_ids=[x["appointment_id"] for x in appts]
        claims=conn.execute("SELECT count(*) n FROM dock_buckets WHERE booking_id=ANY(%s)",(appointment_ids,)).fetchone()["n"] if appointment_ids else 0
        conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=ANY(%s)",(appointment_ids,))
        conn.execute("DELETE FROM booking_holds WHERE appointment_id=ANY(%s)",(appointment_ids,))
        conn.execute("DELETE FROM appointments WHERE shipment_id=ANY(%s)",(proof_ids,))
        conn.execute("DELETE FROM shipments WHERE shipment_id=ANY(%s)",(proof_ids,))
    passed=winners==1 and len(appointment_ids)==1 and claims==3
    print({"concurrent_attempts":20,"successful_bookings":winners,"active_appointments":len(appointment_ids),
           "claimed_buckets":claims,"pass":passed})
    if not passed: raise SystemExit(1)

if __name__=="__main__":main()
