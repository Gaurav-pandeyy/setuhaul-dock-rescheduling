"""Replay the Academy scenario through the local API, worker and PostgreSQL."""
from datetime import datetime
import json
from uuid import uuid4

import httpx
from psycopg import connect
from psycopg.rows import dict_row

from scripts.fake_telegram import update, wait_for_reply
from setuhaul.config import settings

WEBHOOK = "/telegram/webhook"
SNAPSHOT = "2026-08-04T10:00:00+05:30"


def seed(conn, driver, chat, shipment, priority, reefer, eta):
    conn.execute(
        """INSERT INTO drivers (driver_id,carrier_id,driver_name,phone,licence_number,telegram_chat_id)
           VALUES (%s,'CAR003','Synthetic scenario driver',%s,%s,%s)""",
        (driver, driver, driver, chat),
    )
    conn.execute(
        """INSERT INTO shipments (shipment_id,order_reference,carrier_id,driver_id,vehicle_id,
           origin_name,origin_city,destination_facility_id,customer_name,product_category,load_weight_kg,
           pallet_count,required_dock_type,temperature_control_required,priority_code,planned_departure_ts,
           original_eta_ts,expected_unload_min,current_status,created_at,updated_at)
           SELECT %s,%s,'CAR003',%s,vehicle_id,origin_name,origin_city,'FAC-JAI-01','Scenario customer',
                  product_category,5000,1,%s,%s,%s,planned_departure_ts,%s,45,
                  'IN_TRANSIT',created_at,updated_at
           FROM shipments WHERE shipment_id='SHP1003'""",
        (shipment, shipment, driver, "REEFER" if reefer else "STANDARD", int(reefer), priority, eta),
    )


def main():
    if settings.telegram_bot_token or settings.llm_enabled or not settings.app_time:
        raise SystemExit("Use fake Telegram, disable the model, and configure the seed clock.")
    if datetime.fromisoformat(settings.app_time) != datetime.fromisoformat(SNAPSHOT):
        raise SystemExit(f"Set APP_TIME={SNAPSHOT} for the seeded scenario.")

    suffix = uuid4().hex[:12].upper()
    base = 2 * 10**12 + int(suffix, 16)
    actors = {
        name: (f"SCN-{name}-{suffix}", base + index, f"ORD-SCN-{name}-{suffix}", priority, reefer, eta)
        for index, (name, priority, reefer, eta) in enumerate([
            ("NORMAL", "NORMAL", False, "2026-08-04T11:30:00+05:30"),
            ("HIGH", "HIGH", False, "2026-08-04T12:00:00+05:30"),
            ("REEFER", "NORMAL", True, "2026-08-04T18:30:00+05:30"),
        ])
    }
    chats = [actor[1] for actor in actors.values()]
    shipments = [actor[2] for actor in actors.values()]
    conversations = [f"telegram:{chat}" for chat in chats]
    update_id = base + 10
    headers = {"X-Telegram-Bot-Api-Secret-Token": settings.telegram_webhook_secret}

    with connect(settings.database_url, row_factory=dict_row) as conn, httpx.Client(
        base_url="http://127.0.0.1:8000", timeout=10
    ) as client:
        def send(name, message):
            nonlocal update_id
            update_id += 1
            response = client.post(WEBHOOK, headers=headers, json=update(update_id, actors[name][1], message))
            response.raise_for_status()
            assert response.json()["status"] == "queued"
            reply = wait_for_reply(client, WEBHOOK, update_id)["text"]
            print(f"{name}> {message.replace(suffix, 'DEMO')}")
            print(f"BOT> {reply.replace(suffix, 'DEMO')}")
            return reply

        def choices(name):
            row = conn.execute("SELECT state_data FROM conversations WHERE conversation_id=%s",
                               (f"telegram:{actors[name][1]}",)).fetchone()
            return [(item["dock_id"], item["start"]) for item in row["state_data"]["options"]]

        try:
            for actor in actors.values():
                seed(conn, *actor)
            conn.commit()

            normal, high, reefer = shipments
            assert "shipment reference" in send("NORMAL", "I am late")
            assert "REPORT_DELAY" in send("NORMAL", f"{normal} delayed, ETA 12:00")
            assert "1." in send("NORMAL", "YES")
            send("NORMAL", "NO")
            assert "ASK_SLOT_OPTIONS" in send("NORMAL", f"Show me later options for {normal}")
            assert "2." in send("NORMAL", "YES")
            comparison = choices("NORMAL")
            assert comparison[0] != comparison[1]
            print(f"COMPARE> Option 1 {comparison[0]}; option 2 {comparison[1]}.")

            assert "BOOK" in send("NORMAL", f"Book {normal}")
            send("NORMAL", "YES")
            first_options = choices("NORMAL")
            assert "BOOK" in send("HIGH", f"Book {high}")
            send("HIGH", "YES")
            competing_options = choices("HIGH")
            shared = first_options[0]
            assert shared in competing_options, "The two drivers should see common capacity"
            print(f"SHARED OPTION> {shared[0]} at {shared[1]}.")
            assert "five minutes" in send("HIGH", str(competing_options.index(shared) + 1))
            assert "1." in send("NORMAL", "1")
            assert shared not in choices("NORMAL"), "The held dock time must disappear from the old offer"
            print("CHECK> The normal-priority driver's refreshed options exclude the competing hold.")
            send("NORMAL", "NO")
            send("HIGH", "NO")

            assert "REPORT_DELAY" in send("REEFER", f"{reefer} delayed, ETA 18:30")
            assert "Dispatch will review" in send("REEFER", "YES")
            rows = conn.execute(
                "SELECT shipment_id,reason,context FROM escalations WHERE conversation_id=ANY(%s)",
                (conversations,),
            ).fetchall()
            assert len(rows) == 1 and rows[0]["shipment_id"] == reefer and rows[0]["reason"] == "NO_FEASIBLE_SLOT"
            handoff = json.dumps(rows[0], default=str, sort_keys=True).replace(suffix, "DEMO")
            print(f"FINAL HANDOFF> {handoff}")
            print("RESULT> Exactly one escalation. D5 is unavailable at 18:30 IST, with no compatible seeded slot later.")
        finally:
            conn.rollback()
            conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id IN "
                         "(SELECT appointment_id FROM appointments WHERE shipment_id=ANY(%s))", (shipments,))
            conn.execute("DELETE FROM booking_holds WHERE appointment_id IN "
                         "(SELECT appointment_id FROM appointments WHERE shipment_id=ANY(%s))", (shipments,))
            conn.execute("DELETE FROM appointments WHERE shipment_id=ANY(%s)", (shipments,))
            for table in ("flow_checkpoints", "jobs", "scheduling_requests", "conversations", "reader_runs", "escalations"):
                conn.execute(f"DELETE FROM {table} WHERE conversation_id=ANY(%s)", (conversations,))
            for table in ("outbound_messages", "telegram_updates", "staff_notifications"):
                conn.execute(f"DELETE FROM {table} WHERE chat_id=ANY(%s)", (chats,))
            conn.execute("DELETE FROM eta_updates WHERE shipment_id=ANY(%s)", (shipments,))
            conn.execute("DELETE FROM shipments WHERE shipment_id=ANY(%s)", (shipments,))
            conn.execute("DELETE FROM drivers WHERE driver_id=ANY(%s)", ([actor[0] for actor in actors.values()],))
            conn.commit()


if __name__ == "__main__":
    main()
