import asyncio
import json
import logging
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from psycopg import connect, sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from setuhaul.config import settings
from setuhaul.flow.graph import flow
from setuhaul.replies.templates import render
from setuhaul.reader.factory import get_reader
from setuhaul.db import pool
from setuhaul.clock import FrozenClock, SystemClock
from setuhaul.telemetry.setup import configure
from setuhaul.reader.schema import DriverForm, Intent
from setuhaul.reader.rules import resolve_new_eta
from setuhaul.scheduling.engine import compute_options
from setuhaul.scheduling.claims import create_hold, confirm_hold, release_hold, expire_stale_holds, finalize_replacement, has_live_claim
from setuhaul.scheduling.recovery import record_overrun_impacts
from setuhaul.scheduling.requests import register_request,finish_request
from setuhaul.replies.messenger import RecordingMessenger, TelegramMessenger
import re
from uuid import uuid4

log = logging.getLogger("setuhaul.worker")
recording_messenger=RecordingMessenger()


def ensure_schema():
    from db.migrate import migrate
    migrate(pool)
    try:
        from passlib.hash import bcrypt
        users = [("planner", "planner", settings.planner_password),
                 ("opslead", "operations_lead", settings.operations_lead_password)]
        with pool.connection() as conn, conn.transaction():
            for username, role, password in users:
                conn.execute("INSERT INTO staff_users(username,role,password_hash,active) VALUES(%s,%s,%s,%s) "
                             "ON CONFLICT(username) DO UPDATE SET role=excluded.role,password_hash=excluded.password_hash,active=excluded.active",
                             (username, role, bcrypt.hash(password or "disabled-account"), bool(password)))
    except Exception:
        log.exception("staff seed failed")


def _claim_and_process_once() -> bool:
    # Session-level advisory lock remains held for this conversation through all processing.
    with connect(settings.database_url, row_factory=dict_row) as conn:
        with conn.transaction():
            conn.execute("UPDATE jobs SET status='QUEUED' WHERE status='RUNNING' AND claimed_at<now()-interval '5 minutes'")
            job = conn.execute("SELECT job_id,update_id,conversation_id,payload FROM jobs WHERE status='QUEUED' "
                                "ORDER BY job_id LIMIT 1 FOR UPDATE SKIP LOCKED").fetchone()
            if not job:
                return False
            locked = conn.execute("SELECT pg_try_advisory_lock(hashtext(%s)) AS ok",
                                  (job["conversation_id"],)).fetchone()["ok"]
            if not locked:
                return False
            conn.execute("UPDATE jobs SET status='RUNNING',attempts=attempts+1,claimed_at=now() WHERE job_id=%s",
                         (job["job_id"],))
        try:
            payload = job["payload"] if isinstance(job["payload"], dict) else json.loads(job["payload"])
            msg = payload.get("message", {})
            chat_id = int(msg.get("chat", {}).get("id", 0))
            text = str(msg.get("text", ""))
            if len(text) > 4000:
                reply = render("escalate", "en")
                driver = None
                with conn.transaction():
                    conn.execute("INSERT INTO escalations(conversation_id,reason,context) VALUES(%s,%s,%s)",
                        (job["conversation_id"],"MESSAGE_TOO_LONG",Jsonb({"chat_id":chat_id,"length":len(text),"prefix":text[:500]})))
            else:
                driver = conn.execute("SELECT driver_id FROM drivers WHERE telegram_chat_id=%s", (chat_id,)).fetchone()
                if not driver:
                    reply = render("not_registered", "en")
                    with conn.transaction():
                        conn.execute("INSERT INTO escalations(conversation_id,reason,context) VALUES(%s,%s,%s)",
                                     (job["conversation_id"], "UNREGISTERED_CHAT", Jsonb({"chat_id": chat_id})))
                else:
                    shipments = conn.execute("""SELECT s.shipment_id,s.order_reference,s.current_status,
                      s.latest_eta_ts,s.original_eta_ts,v.registration_number FROM shipments s JOIN vehicles v USING(vehicle_id)
                      WHERE s.driver_id=%s ORDER BY s.shipment_id""",
                                             (driver["driver_id"],)).fetchall()
                    clock=FrozenClock(datetime.fromisoformat(settings.app_time)) if settings.app_time else SystemClock()
                    now=clock.now()
                    with conn.transaction():
                        expire_stale_holds(conn,now)
                    prior=conn.execute("SELECT state,state_data,retry_count FROM conversations WHERE conversation_id=%s",
                                       (job["conversation_id"],)).fetchone()
                    tries=prior["retry_count"] if prior and prior["state"]=="CLARIFY" else 0
                    # End intake reads before graph nodes begin committing durable checkpoints.
                    conn.commit()
                    pending_handler=lambda _s: handle_pending_reply(conn,job["conversation_id"],driver["driver_id"],text,chat_id,now,prior)
                    state=_resume_checkpoint(conn,job["conversation_id"],job["update_id"],shipments)
                    if state is None:
                        state=await_graph_input(text,driver["driver_id"],shipments,now,tries,
                            conversation_state=prior["state"] if prior else None,
                            conversation_data=prior["state_data"] if prior else {},pending_handler=pending_handler,
                            checkpoint_writer=lambda node,snapshot:_persist_flow_checkpoint(
                                conn,job["conversation_id"],job["update_id"],node,snapshot))
                    pending_reply=state.get("reply") if state.get("pending_handled") else None
                    form=state.get("form")
                    language=form.language.value if form else ((prior["state_data"] or {}).get("language","en") if prior else "en")
                    if pending_reply is not None: reply=pending_reply
                    with conn.transaction():
                        conn.execute("INSERT INTO reader_runs(conversation_id,reader_name,latency_ms,validation_ok) "
                                     "VALUES(%s,%s,%s,%s)", (job["conversation_id"],
                                     state.get("reader_name", "rules"),
                                     state.get("reader_latency_ms",0), form is not None))
                        for transition in state.get("transitions",[]):
                            conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) "
                                         "VALUES('agent',%s,'conversation',%s,%s)",
                                         ("STATE_"+transition.upper(),job["conversation_id"],Jsonb({"update_id":job["update_id"]})))
                    if pending_reply is not None:
                        matched={}
                    else:
                        matched = state.get("matched_shipment") or {}
                    if pending_reply is not None:
                        pass
                    elif matched.get("current_status") == "CANCELLED":
                        reply = render("cancelled_shipment", language)
                        with conn.transaction():
                            conn.execute("INSERT INTO escalations(conversation_id,driver_id,reason,context) VALUES(%s,%s,%s,%s)",
                                         (job["conversation_id"],driver["driver_id"],"CANCELLED_SHIPMENT_MESSAGE",
                                          Jsonb({"shipment_id":matched.get("shipment_id")})))
                    elif "escalate" in state.get("transitions", []):
                        reply = render("escalate", language)
                        with conn.transaction():
                            conn.execute("INSERT INTO escalations(conversation_id,driver_id,reason,context) VALUES(%s,%s,%s,%s)",
                                         (job["conversation_id"], driver["driver_id"], "NEEDS_HUMAN",
                                          Jsonb({"text": text[:4000], "transitions": state.get("transitions")})))
                    elif state.get("next_state") == "await_driver":
                        reply = render("clarify", language)
                        with conn.transaction():
                            conn.execute("INSERT INTO conversations(conversation_id,driver_id,state,state_data,retry_count) "
                                         "VALUES(%s,%s,'CLARIFY',%s,%s) ON CONFLICT(conversation_id) DO UPDATE "
                                         "SET state='CLARIFY',state_data=excluded.state_data,retry_count=excluded.retry_count,updated_at=now()",
                                         (job["conversation_id"],driver["driver_id"],Jsonb({"last_text":text[:4000]}),state.get("tries",1)))
                    elif form:
                        if form.delay_minutes is not None and form.new_eta is None and matched.get("shipment_id"):
                            effective=conn.execute("SELECT effective_eta_ts FROM v_latest_eta WHERE shipment_id=%s",
                                                   (matched["shipment_id"],)).fetchone()["effective_eta_ts"]
                            form.new_eta=resolve_new_eta(form,now,effective)
                        eta = form.new_eta.isoformat() if form.new_eta else "not provided"
                        reply = render("readback", language, intent=form.intent.value,
                                       reference=matched.get("shipment_id", "shipment"), eta=eta)
                        with conn.transaction():
                            conn.execute("INSERT INTO conversations(conversation_id,driver_id,state,state_data,retry_count) "
                                         "VALUES(%s,%s,'AWAIT_CONFIRMATION',%s,0) ON CONFLICT(conversation_id) "
                                         "DO UPDATE SET state='AWAIT_CONFIRMATION',state_data=excluded.state_data,updated_at=now()",
                                         (job["conversation_id"], driver["driver_id"],
                                          Jsonb({"form": form.model_dump(mode="json"), "shipment_id": matched.get("shipment_id"),
                                                 "language":language})))
                    else:
                        reply = render("clarify", language)
            # Durable outbox plus an explicit Messenger adapter supports live Telegram and local simulation.
            with conn.transaction():
                conn.execute("INSERT INTO outbound_messages(update_id,chat_id,message_text) VALUES(%s,%s,%s) "
                             "ON CONFLICT(update_id) DO NOTHING",(job["update_id"],chat_id,reply))
                outbox=conn.execute("SELECT delivery_status FROM outbound_messages WHERE update_id=%s FOR UPDATE",
                                    (job["update_id"],)).fetchone()
                should_send=outbox["delivery_status"]!="SENT"
                if should_send:
                    conn.execute("UPDATE outbound_messages SET delivery_status='SENDING' WHERE update_id=%s",(job["update_id"],))
            if should_send:
                try:
                    messenger=TelegramMessenger(settings.telegram_bot_token) if settings.telegram_bot_token else recording_messenger
                    asyncio.run(messenger.send(chat_id,reply))
                    with conn.transaction():
                        conn.execute("UPDATE outbound_messages SET delivery_status='SENT',sent_at=now() WHERE update_id=%s",
                                     (job["update_id"],))
                except Exception:
                    with conn.transaction(): conn.execute("UPDATE outbound_messages SET delivery_status='FAILED' WHERE update_id=%s",
                                                          (job["update_id"],))
                    raise
            with conn.transaction():
                conn.execute("UPDATE telegram_updates SET reply_sent=true WHERE update_id=%s", (job["update_id"],))
                conn.execute("UPDATE jobs SET status='DONE' WHERE job_id=%s", (job["job_id"],))
            return True
        except Exception:
            log.exception("job failed")
            with conn.transaction():
                conn.execute("UPDATE jobs SET status='QUEUED' WHERE job_id=%s", (job["job_id"],))
            return True
        finally:
            try:
                conn.execute("SELECT pg_advisory_unlock(hashtext(%s))", (job["conversation_id"],))
            except Exception:
                pass


def _json_safe(value):
    if isinstance(value,datetime): return value.isoformat()
    if hasattr(value,"model_dump"): return value.model_dump(mode="json")
    if isinstance(value,dict): return {str(k):_json_safe(v) for k,v in value.items() if not callable(v)}
    if isinstance(value,(list,tuple)): return [_json_safe(v) for v in value]
    if hasattr(value,"value"): return value.value
    if value is None or isinstance(value,(str,int,float,bool)): return value
    return str(value)


def _persist_flow_checkpoint(conn,conversation_id,update_id,node_name,state):
    # Checkpoints omit raw message text, reader clients, callbacks, and full driver records.
    snapshot={k:state[k] for k in ("driver_id","conversation_state","form",
              "next_state","tries","transitions","reader_name","error","pending_handled","reply") if k in state}
    match=state.get("matched_shipment")
    if match and match.get("shipment_id"):
        snapshot["matched_shipment"]={"shipment_id":match["shipment_id"]}
    try:
        conn.execute("INSERT INTO flow_checkpoints(conversation_id,update_id,node_name,state_snapshot) VALUES(%s,%s,%s,%s)",
                     (conversation_id,update_id,node_name,Jsonb(_json_safe(snapshot))))
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _resume_checkpoint(conn,conversation_id,update_id,shipments):
    row=conn.execute("SELECT node_name,state_snapshot FROM flow_checkpoints WHERE conversation_id=%s AND update_id=%s "
                     "ORDER BY checkpoint_id DESC LIMIT 1",(conversation_id,update_id)).fetchone()
    if not row or row["node_name"] not in {"readback","await_driver","escalate","pending_action"}:
        return None
    state=row["state_snapshot"] if isinstance(row["state_snapshot"],dict) else json.loads(row["state_snapshot"])
    if row["node_name"]=="pending_action" and not state.get("pending_handled"):
        return None
    if state.get("form"):
        state["form"]=DriverForm.model_validate(state["form"])
    reference=(state.get("matched_shipment") or {}).get("shipment_id")
    if reference:
        state["matched_shipment"]=next((dict(x) for x in shipments if x["shipment_id"]==reference),None)
    state.setdefault("reader_name","deterministic" if row["node_name"]=="pending_action" else "rules")
    state.setdefault("reader_latency_ms",0)
    return state


def await_graph_input(text, driver_id, shipments, now, tries=0,conversation_state=None,conversation_data=None,pending_handler=None,checkpoint_writer=None):
    return asyncio.run(flow.ainvoke({"text": text, "driver_id": driver_id,
        "shipments": [dict(x) for x in shipments], "context": {"now": now}, "reader_impl": get_reader(),"tries":tries,
        "conversation_state":conversation_state,"conversation_data":conversation_data or {},
        "pending_handler":pending_handler,"checkpoint_writer":checkpoint_writer}))


def handle_pending_reply(conn,conversation_id,driver_id,text,chat_id,now,prior):
    """Deterministic continuation for read-back, option choice, and hold confirmation states."""
    state=prior["state"] if prior else None
    body=(prior["state_data"] or {}) if prior else {}
    low=text.strip().lower()
    yes=low in {"yes","y","haan","han","हाँ","हां","जी","confirm","1 yes"}
    no=low in {"no","n","nahi","nahin","नहीं","नही","stop","cancel","रद्द","band karo"}
    human=any(x in low for x in ("human","agent","dispatch","इंसान","आदमी","insaan"))
    if not state or state in {"CLARIFY","CANCELLED","ESCALATED","DONE"}:
        return None
    if human:
        if state in {"AWAIT_HOLD_CONFIRMATION","PENDING_WAREHOUSE"}: release_hold(conn,conversation_id,now)
        with conn.transaction():
            finish_request(conn,conversation_id,"CANCELLED")
            conn.execute("INSERT INTO escalations(conversation_id,driver_id,reason,context) VALUES(%s,%s,%s,%s)",
                         (conversation_id,driver_id,"DRIVER_REQUESTED_HUMAN",Jsonb({"state":state,"chat_id":chat_id})))
            conn.execute("UPDATE conversations SET state='ESCALATED',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
        return render("escalate",body.get("language","en"))
    language=body.get("language","en")
    if state=="AWAIT_CONFIRMATION" and not yes and not no:
        return render("clarify",language)
    if state=="AWAIT_HOLD_CONFIRMATION" and not yes and not no:
        selected=body.get("selected_option",{})
        return render("hold_confirmation",language,dock=selected.get("dock_code","your selected dock"),
                      start=selected.get("start","the selected time"))
    if state=="AWAIT_CONFIRMATION":
        if no:
            with conn.transaction(): conn.execute("UPDATE conversations SET state='CANCELLED',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("stopped",language)
        if not yes: return render("clarify",language)
        form=DriverForm.model_validate(body.get("form",{}))
        shipment_id=body.get("shipment_id")
        shipment=conn.execute("SELECT current_status FROM shipments WHERE shipment_id=%s AND driver_id=%s",
                              (shipment_id,driver_id)).fetchone()
        if not shipment or shipment["current_status"]=="CANCELLED": return render("cancelled_shipment",language)
        if form.intent==Intent.CANCEL:
            with conn.transaction():
                appt=conn.execute("SELECT appointment_id,appointment_status FROM appointments WHERE shipment_id=%s AND is_current=1 "
                    "AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS') FOR UPDATE",(shipment_id,)).fetchone()
                if appt and appt["appointment_status"]=="IN_PROGRESS":
                    conn.execute("INSERT INTO escalations(conversation_id,driver_id,shipment_id,reason,context) "
                                 "VALUES(%s,%s,%s,'CANCEL_IN_PROGRESS_APPOINTMENT',%s)",
                                 (conversation_id,driver_id,shipment_id,Jsonb({"appointment_id":appt["appointment_id"]})))
                    conn.execute("UPDATE conversations SET state='ESCALATED',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
                    return render("escalate",language)
                if appt:
                    conn.execute("UPDATE appointments SET appointment_status='CANCELLED',is_current=0,cancelled_at=%s,updated_at=%s WHERE appointment_id=%s",
                                 (now,now,appt["appointment_id"]))
                    conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(appt["appointment_id"],))
                conn.execute("UPDATE conversations SET state='DONE',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("cancel_done",language)
        if form.intent==Intent.CHECK_STATUS:
            appt=conn.execute("""SELECT a.appointment_status,COALESCE(a.booking_start_ts,sl.slot_start_ts) start_ts,
              d.dock_code FROM appointments a JOIN appointment_slots sl USING(slot_id) JOIN docks d USING(dock_id)
              WHERE a.shipment_id=%s AND a.is_current=1 ORDER BY a.booked_at DESC LIMIT 1""",(shipment_id,)).fetchone()
            status=appt["appointment_status"] if appt else "NO CURRENT APPOINTMENT"
            when=appt["start_ts"].isoformat() if appt else "none"
            with conn.transaction(): conn.execute("UPDATE conversations SET state='DONE',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("status",language,reference=shipment_id,status=status,appointment=when)
        if form.intent==Intent.REPORT_DELAY:
            effective=conn.execute("SELECT effective_eta_ts FROM v_latest_eta WHERE shipment_id=%s",(shipment_id,)).fetchone()["effective_eta_ts"]
            eta=resolve_new_eta(form,now,effective)
            if eta is None:
                with conn.transaction(): conn.execute("UPDATE conversations SET state='CLARIFY',retry_count=1 WHERE conversation_id=%s",(conversation_id,))
                return render("clarify",language)
            with conn.transaction():
                conn.execute("INSERT INTO eta_updates(eta_update_id,shipment_id,source_type,reported_by_driver_id,declared_eta_ts,confidence_code,delay_reason_code,created_at) "
                    "VALUES(%s,%s,'DRIVER_DECLARED',%s,%s,%s,%s,%s)",
                    ("ETA-"+uuid4().hex[:14],shipment_id,driver_id,eta,"HIGH" if form.confidence>=.8 else "MEDIUM",form.reason_code,now))
                conn.execute("UPDATE shipments SET latest_eta_ts=%s,updated_at=%s WHERE shipment_id=%s",(eta,now,shipment_id))
        if form.intent==Intent.BOOK:
            active=conn.execute("SELECT 1 FROM appointments WHERE shipment_id=%s AND is_current=1 "
              "AND appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')",(shipment_id,)).fetchone()
            if active: return render("escalate",language)
        scheduling=form.intent in {Intent.BOOK,Intent.RESCHEDULE,Intent.REPORT_DELAY,Intent.EARLY_ARRIVAL}
        if scheduling: register_request(conn,conversation_id,shipment_id,now)
        options=compute_options(conn,shipment_id,now,form.earliest_acceptable,form.latest_acceptable,
                                conversation_id=conversation_id if scheduling else None)
        if not options:
            with conn.transaction():
                if scheduling: finish_request(conn,conversation_id,"DONE")
                conn.execute("INSERT INTO escalations(conversation_id,driver_id,shipment_id,reason,context) VALUES(%s,%s,%s,'NO_FEASIBLE_SLOT',%s)",
                             (conversation_id,driver_id,shipment_id,Jsonb({"eta":form.new_eta.isoformat() if form.new_eta else None})))
                conn.execute("UPDATE conversations SET state='ESCALATED',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("no_slot",language)
        serial=[{**o,"start":o["start"].isoformat(),"end":o["end"].isoformat()} for o in options]
        if form.intent==Intent.ASK_SLOT_OPTIONS:
            with conn.transaction(): conn.execute("UPDATE conversations SET state='DONE',state_data=%s,updated_at=%s WHERE conversation_id=%s",
                                                 (Jsonb({"options":serial,"language":language}),now,conversation_id))
            return render("options",language,options="; ".join(f"{i+1}. {x['dock_code']} {x['start']}" for i,x in enumerate(serial)))
        with conn.transaction(): conn.execute("UPDATE conversations SET state='AWAIT_OPTION_CHOICE',state_data=%s,updated_at=%s WHERE conversation_id=%s",
                                             (Jsonb({"form":form.model_dump(mode="json"),"shipment_id":shipment_id,
                                                     "options":serial,"language":language}),now,conversation_id))
        return render("options",language,options="; ".join(f"{i+1}. {x['dock_code']} {x['start']}" for i,x in enumerate(serial)))
    if state=="AWAIT_OPTION_CHOICE":
        if no:
            with conn.transaction():
                conn.execute("UPDATE conversations SET state='CANCELLED',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
                finish_request(conn,conversation_id,"CANCELLED")
            return render("stopped",language)
        selected=re.fullmatch(r"(?:option\s+)?([1-5१-५])",low)
        options=body.get("options",[])
        if not selected or int(selected.group(1))>len(options):
            return render("options",language,options="; ".join(f"{i+1}. {x['dock_code']} {x['start']}" for i,x in enumerate(options)))
        option=options[int(selected.group(1))-1]
        option={**option,"start":datetime.fromisoformat(option["start"]),"end":datetime.fromisoformat(option["end"])}
        form=DriverForm.model_validate(body["form"])
        fresh_options=compute_options(conn,body["shipment_id"],now,form.earliest_acceptable,form.latest_acceptable,
                                      conversation_id=conversation_id)
        fresh=next((o for o in fresh_options if o["dock_id"]==option["dock_id"] and o["start"]==option["start"]),None)
        if not fresh:
            if not fresh_options: finish_request(conn,conversation_id,"DONE")
            serial=[{**o,"start":o["start"].isoformat(),"end":o["end"].isoformat()} for o in fresh_options]
            with conn.transaction():
                conn.execute("UPDATE conversations SET state=%s,state_data=%s,updated_at=%s WHERE conversation_id=%s",
                    ("AWAIT_OPTION_CHOICE" if serial else "ESCALATED",Jsonb({**body,"options":serial}),now,conversation_id))
                if not serial:
                    conn.execute("INSERT INTO escalations(conversation_id,driver_id,shipment_id,reason,context) VALUES(%s,%s,%s,'NO_FEASIBLE_SLOT',%s)",
                        (conversation_id,driver_id,body["shipment_id"],Jsonb({"cause":"STALE_OR_PRIORITY_RESERVED_OPTION"})))
            if not serial: return render("no_slot",language)
            return render("options",language,options="; ".join(f"{i+1}. {x['dock_code']} {x['start']}" for i,x in enumerate(serial)))
        option=fresh
        try:
            hold_id,appointment_id=create_hold(conn,driver_id,body["shipment_id"],option,now,
                                               reschedule=form.intent in {Intent.RESCHEDULE,Intent.REPORT_DELAY,Intent.EARLY_ARRIVAL},
                                               conversation_id=conversation_id)
        except Exception:
            refreshed=compute_options(conn,body["shipment_id"],now,form.earliest_acceptable,form.latest_acceptable,
                                      conversation_id=conversation_id)
            if not refreshed:
                finish_request(conn,conversation_id,"DONE")
                return render("no_slot",language)
            serial=[{**o,"start":o["start"].isoformat(),"end":o["end"].isoformat()} for o in refreshed]
            with conn.transaction():
                conn.execute("UPDATE conversations SET state='AWAIT_OPTION_CHOICE',state_data=%s,updated_at=%s WHERE conversation_id=%s",
                    (Jsonb({**body,"options":serial}),now,conversation_id))
            return render("options",language,options="; ".join(f"{i+1}. {x['dock_code']} {x['start']}" for i,x in enumerate(serial)))
        with conn.transaction():
            conn.execute("UPDATE conversations SET state='AWAIT_HOLD_CONFIRMATION',state_data=%s,updated_at=%s WHERE conversation_id=%s",
                (Jsonb(_json_safe({**body,"hold_id":hold_id,"appointment_id":appointment_id,"selected_option":option})),now,conversation_id))
        return render("hold_confirmation",language,dock=option["dock_code"],start=option["start"].isoformat())
    if state=="AWAIT_HOLD_CONFIRMATION":
        if no:
            release_hold(conn,conversation_id,now)
            with conn.transaction(): conn.execute("UPDATE conversations SET state='CANCELLED',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("stopped",language)
        if not yes: return render("hold_confirmation",language,dock=body["selected_option"]["dock_code"],start=body["selected_option"]["start"])
        result=confirm_hold(conn,conversation_id,now)
        if result=="CANCELLED":
            finish_request(conn,conversation_id,"CANCELLED")
            with conn.transaction():
                conn.execute("UPDATE conversations SET state='CANCELLED',updated_at=%s WHERE conversation_id=%s",
                             (now,conversation_id))
            return render("cancelled_shipment",language)
        if result=="EXPIRED":
            finish_request(conn,conversation_id,"EXPIRED")
            conn.execute("UPDATE conversations SET state='DONE',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("expired",language)
        finish_request(conn,conversation_id,"DONE")
        appointment=conn.execute("""SELECT a.appointment_id,a.shipment_id,s.destination_facility_id,s.expected_unload_min,sl.dock_id,d.dock_code,
          COALESCE(a.booking_start_ts,sl.slot_start_ts) start_ts,a.manual_approval
          FROM appointments a JOIN shipments s USING(shipment_id) JOIN appointment_slots sl USING(slot_id)
          JOIN docks d USING(dock_id) WHERE a.appointment_id=%s""",(result,)).fetchone()
        auto=conn.execute("SELECT enabled FROM facility_auto_approve WHERE facility_id=%s",
                           (appointment["destination_facility_id"],)).fetchone()
        if auto and auto["enabled"] and not appointment["manual_approval"] and has_live_claim(
            conn,result,appointment["expected_unload_min"]
        ):
            with conn.transaction():
                finalize_replacement(conn,result,now)
                conn.execute("UPDATE appointments SET appointment_status='CONFIRMED',confirmed_at=%s,updated_at=%s WHERE appointment_id=%s",
                             (now,now,result))
                conn.execute("UPDATE booking_holds SET status='CONFIRMED',warehouse_expires_at=NULL WHERE appointment_id=%s",(result,))
                conn.execute("UPDATE conversations SET state='DONE',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("confirmed",language,reference=appointment["shipment_id"],dock=appointment["dock_code"],start=appointment["start_ts"].isoformat())
        return render("pending_warehouse",language)
    if state=="PENDING_WAREHOUSE":
        hold = conn.execute("SELECT status FROM booking_holds WHERE appointment_id=%s", (body.get("appointment_id"),)).fetchone()
        if hold and hold["status"] == "EXPIRED":
            conn.execute("UPDATE conversations SET state='DONE',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("expired", language)
        if no:
            release_hold(conn,conversation_id,now)
            with conn.transaction(): conn.execute("UPDATE conversations SET state='CANCELLED',updated_at=%s WHERE conversation_id=%s",(now,conversation_id))
            return render("stopped",language)
        return render("pending_warehouse",language)
    return None


def _send_staff_notification_once() -> bool:
    """Deliver one queued warehouse decision outside its database transaction."""
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("UPDATE staff_notifications SET delivery_status='QUEUED',next_attempt_at=now() "
                         "WHERE delivery_status='SENDING' AND last_attempt_at<now()-interval '5 minutes'")
            row=conn.execute("SELECT notification_id,chat_id,message_text,attempt_count FROM staff_notifications "
                "WHERE (delivery_status='QUEUED' OR delivery_status='FAILED') AND attempt_count<5 "
                "AND next_attempt_at<=now() ORDER BY notification_id LIMIT 1 FOR UPDATE SKIP LOCKED").fetchone()
            if not row:
                return False
            attempt=row["attempt_count"]+1
            conn.execute("UPDATE staff_notifications SET delivery_status='SENDING',attempt_count=%s,last_attempt_at=now() "
                         "WHERE notification_id=%s",(attempt,row["notification_id"]))
        try:
            messenger=TelegramMessenger(settings.telegram_bot_token) if settings.telegram_bot_token else recording_messenger
            asyncio.run(messenger.send(row["chat_id"],row["message_text"]))
        except Exception as exc:
            delay=min(3600,30*(2**(attempt-1)))
            with conn.transaction():
                conn.execute("UPDATE staff_notifications SET delivery_status='FAILED',next_attempt_at=now()+(%s*interval '1 second'),"
                             "last_error_code=%s WHERE notification_id=%s",
                             (delay,type(exc).__name__,row["notification_id"]))
                conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) "
                             "VALUES('worker','DRIVER_NOTIFICATION_FAILED','staff_notification',%s,%s)",
                             (str(row["notification_id"]),Jsonb({"attempt":attempt,"error_type":type(exc).__name__})))
            return True
        with conn.transaction():
            conn.execute("UPDATE staff_notifications SET delivery_status='SENT',sent_at=now(),last_error_code=NULL "
                         "WHERE notification_id=%s",(row["notification_id"],))
        return True


def main():
    logging.basicConfig(level=logging.INFO)
    configure(settings.otel_exporter)
    pool.open(wait=True)
    ensure_schema()
    last_sweep=0.0
    while True:
        if time.monotonic()-last_sweep>30:
            try:
                with pool.connection() as conn, conn.transaction():
                    clock=FrozenClock(datetime.fromisoformat(settings.app_time)) if settings.app_time else SystemClock()
                    now=clock.now()
                    expire_stale_holds(conn,now)
                    record_overrun_impacts(conn,now)
            except Exception: log.exception("hold sweep failed")
            last_sweep=time.monotonic()
        did_job=_claim_and_process_once()
        did_notice=_send_staff_notification_once()
        if not did_job and not did_notice: time.sleep(.5)


if __name__ == "__main__":
    main()
