"""Exercise the real Compose API, worker, PostgreSQL, and recording messenger."""
import os
import re
import time
from uuid import uuid4

import httpx
import pytest

from scripts.fake_telegram import update, wait_for_reply
from setuhaul.config import settings

pytestmark = pytest.mark.skipif(os.getenv("SETUHAUL_TEST_LIVE") != "1", reason="requires the Compose API and worker")

WEBHOOK = "/telegram/webhook"


def csrf(response):
    response.raise_for_status()
    return re.search(r'name="csrf_token" value="([^"]+)"', response.text)[1]


def login(client, username, password):
    token = csrf(client.get("/login"))
    client.post("/login", data={"username": username, "password": password,
                               "csrf_token": token}).raise_for_status()
    return csrf(client.get("/console"))


def test_fake_telegram_booking_to_staff_approval(pg):
    assert not settings.telegram_bot_token, "Live tests require the fake Telegram messenger"
    assert settings.planner_password and settings.operations_lead_password, "Set both staff passwords to exercise the console"
    suffix = uuid4().hex[:12].upper()
    driver = f"TEST-{suffix}"
    shipment = f"ORD-TEST-{suffix}"
    chat = 2 * 10**12 + int(suffix, 16)
    unregistered_chat = -chat
    conversation = f"telegram:{chat}"
    headers = {"X-Telegram-Bot-Api-Secret-Token": settings.telegram_webhook_secret}
    pg.execute("INSERT INTO drivers(driver_id,carrier_id,driver_name,phone,licence_number,telegram_chat_id) "
               "VALUES(%s,'CAR003','Synthetic test driver',%s,%s,%s)", (driver, driver, driver, chat))
    pg.execute("""INSERT INTO shipments(shipment_id,order_reference,carrier_id,driver_id,vehicle_id,
      origin_name,origin_city,destination_facility_id,customer_name,product_category,load_weight_kg,
      pallet_count,required_dock_type,temperature_control_required,priority_code,planned_departure_ts,
      original_eta_ts,expected_unload_min,current_status,created_at,updated_at)
      SELECT %s,%s,'CAR003',%s,vehicle_id,origin_name,origin_city,'FAC-JAI-01','Synthetic test customer',
      product_category,5000,1,'STANDARD',0,'NORMAL',planned_departure_ts,original_eta_ts,45,
      'IN_TRANSIT',created_at,updated_at FROM shipments WHERE shipment_id='SHP1003'""", (shipment, shipment, driver))
    pg.commit()

    try:
        with httpx.Client(base_url="http://127.0.0.1:8000", timeout=10) as client:
            def send(index, message):
                payload = update(chat + index, chat, message)
                response = client.post(WEBHOOK, headers=headers, json=payload)
                response.raise_for_status()
                assert response.json()["status"] == "queued"
                return wait_for_reply(client, WEBHOOK, payload["update_id"])["text"]

            assert client.get("/console").status_code == 401
            assert client.post(WEBHOOK, headers=headers, content=b"\xff").status_code == 400
            assert client.post(WEBHOOK, json=update(chat, chat)).status_code == 403
            client.post(WEBHOOK, headers=headers, json=update(chat, unregistered_chat, "Hello")).raise_for_status()
            assert "not registered" in wait_for_reply(client, WEBHOOK, chat)["text"]
            assert "person to review" in send(5, "x" * 4001)
            assert "shipment reference" in send(6, "Book SHP1006")
            assert "Reply YES" in send(1, f"Book {shipment}")
            replay = client.post(WEBHOOK, headers=headers, json=update(chat+1, chat, f"Book {shipment}"))
            assert replay.json()["status"] == "duplicate"
            assert pg.execute("SELECT count(*) n FROM jobs WHERE update_id=%s", (chat+1,)).fetchone()["n"] == 1
            assert "1." in send(2, "YES")
            assert "five minutes" in send(3, "1")
            pending = pg.execute("""SELECT a.appointment_id,a.booking_start_ts,d.dock_code FROM appointments a
                JOIN appointment_slots sl USING(slot_id) JOIN docks d USING(dock_id) WHERE a.shipment_id=%s""",
                (shipment,)).fetchone()
            appointment = pending["appointment_id"]

            token = login(client, "planner", settings.planner_password)
            decision = {"appointment_id": appointment, "csrf_token": token}
            assert client.post("/console/approve", data={**decision, "csrf_token": "wrong"}).status_code == 403
            assert client.post("/console/auto-approve", data={"facility_id": "FAC-JAI-01", "enabled": "true",
                                                              "csrf_token": token}).status_code == 403
            assert client.post("/console/approve", data=decision).status_code == 409
            assert "warehouse for review" in send(4, "YES")
            assert appointment in client.get("/console/pending").text
            with httpx.Client(base_url=client.base_url, timeout=10) as lead:
                lead_token = login(lead, "opslead", settings.operations_lead_password)
                lead_decision = {"appointment_id": appointment, "csrf_token": lead_token}
                edit = lead.post("/console/edit", data={**lead_decision, "dock_code": "D1", "priority_override": "HIGH",
                                                       "start": "2026-08-04T21:15"})
                edit.raise_for_status()
                assert client.post("/console/approve", data=decision).status_code == 403
                response = lead.post("/console/approve", data=lead_decision)
                response.raise_for_status()
                assert response.json()["status"] == "approved"
                replan = lead.post("/console/replan", data={**lead_decision, "dock_code": pending["dock_code"],
                                                           "start": pending["booking_start_ts"].isoformat()})
                replan.raise_for_status()
                assert replan.json()["status"] == "replanned"
                assert lead.post("/console/no-show", data=lead_decision).status_code == 409
            assert pg.execute("SELECT appointment_status FROM appointments WHERE appointment_id=%s",
                              (appointment,)).fetchone()["appointment_status"] == "CONFIRMED"
            assert pg.execute("SELECT count(*) n FROM dock_buckets WHERE booking_id=%s", (appointment,)).fetchone()["n"] == 3
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                notice = pg.execute("SELECT message_text FROM staff_notifications WHERE chat_id=%s AND delivery_status='SENT'",
                                    (chat,)).fetchone()
                if notice:
                    assert shipment in notice["message_text"] and "confirmed" in notice["message_text"]
                    break
                time.sleep(0.1)
            else:
                pytest.fail("Staff approval did not reach the recording messenger")
            assert "Reply YES" in send(7, f"Cancel {shipment}")
            assert pg.execute("SELECT appointment_status FROM appointments WHERE appointment_id=%s",
                              (appointment,)).fetchone()["appointment_status"] == "CONFIRMED"
            assert "capacity released" in send(8, "YES")
            assert pg.execute("SELECT count(*) n FROM dock_buckets WHERE booking_id=%s", (appointment,)).fetchone()["n"] == 0
    finally:
        pg.rollback()
        pg.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id IN "
                   "(SELECT appointment_id FROM appointments WHERE shipment_id=%s)", (shipment,))
        pg.execute("DELETE FROM booking_holds WHERE appointment_id IN "
                   "(SELECT appointment_id FROM appointments WHERE shipment_id=%s)", (shipment,))
        pg.execute("DELETE FROM appointments WHERE shipment_id=%s", (shipment,))
        for table in ("flow_checkpoints", "jobs", "scheduling_requests", "conversations", "reader_runs", "escalations"):
            pg.execute(f"DELETE FROM {table} WHERE conversation_id IN (%s,%s)", (conversation,f"telegram:{unregistered_chat}"))
        for table in ("outbound_messages", "telegram_updates", "staff_notifications"):
            pg.execute(f"DELETE FROM {table} WHERE chat_id IN (%s,%s)", (chat,unregistered_chat))
        pg.execute("DELETE FROM shipments WHERE shipment_id=%s", (shipment,))
        pg.execute("DELETE FROM drivers WHERE driver_id=%s", (driver,))
        pg.commit()
