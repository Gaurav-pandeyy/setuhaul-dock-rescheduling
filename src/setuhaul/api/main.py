import asyncio
import json
import secrets
from contextlib import asynccontextmanager
from datetime import datetime
from html import escape
from fastapi import FastAPI, Request, HTTPException, Form
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.sessions import SessionMiddleware
from passlib.hash import bcrypt
from psycopg.types.json import Jsonb
from jinja2 import Environment, select_autoescape
from zoneinfo import ZoneInfo
from opentelemetry import trace
from setuhaul.telemetry.setup import configure
from setuhaul.config import settings
from setuhaul.db import pool
from setuhaul.replies.templates import render
from setuhaul.worker.main import ensure_schema
from setuhaul.scheduling.engine import compute_options
from setuhaul.scheduling.claims import finalize_replacement, has_live_claim
from setuhaul.clock import FrozenClock,SystemClock
from setuhaul.scheduling.events import create_dock_event,resolve_dock_event
from setuhaul.scheduling.queue import rank_facility_queue
from setuhaul.scheduling.rules import active_facility_rules,integer_rule,no_show_due


@asynccontextmanager
async def lifespan(app):
    configure(settings.otel_exporter)
    pool.open(wait=True)
    ensure_schema()
    if settings.telegram_bot_token:
        app.state.poll_task = asyncio.create_task(poll_telegram(app))
    yield
    if getattr(app.state, "poll_task", None):
        app.state.poll_task.cancel()
    pool.close()


app = FastAPI(title="SetuHaul", lifespan=lifespan)
app.add_middleware(SessionMiddleware, secret_key=settings.session_secret,
                   same_site="lax", https_only=False)


def clock_now():
    return (FrozenClock(datetime.fromisoformat(settings.app_time)) if settings.app_time else SystemClock()).now()
templates = Environment(autoescape=select_autoescape(default=True))


@app.middleware("http")
async def trace_request(request: Request, call_next):
    tracer=trace.get_tracer("setuhaul.api")
    with tracer.start_as_current_span("http.request") as span:
        span.set_attribute("http.route",request.url.path)
        return await call_next(request)


@app.get("/health")
def health():
    with pool.connection() as conn:
        conn.execute("SELECT 1")
    return {"status": "ok", "store": "postgresql"}


@app.post("/telegram/webhook")
async def telegram_webhook(request: Request):
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != settings.telegram_webhook_secret:
        raise HTTPException(403, "invalid Telegram secret token")
    try:
        payload = await request.json()
        update_id = int(payload["update_id"])
        message = payload.get("message") or payload.get("edited_message") or {}
        chat_id = int(message["chat"]["id"])
    except Exception:
        raise HTTPException(400, "invalid update")
    conversation_id = f"telegram:{chat_id}"
    with pool.connection() as conn, conn.transaction():
        inserted = conn.execute("INSERT INTO telegram_updates(update_id,chat_id,message_id) VALUES(%s,%s,%s) "
                                 "ON CONFLICT DO NOTHING RETURNING update_id",
                                 (update_id, chat_id, message.get("message_id"))).fetchone()
        if not inserted:
            return {"status": "duplicate", "update_id": update_id}
        conn.execute("INSERT INTO jobs(update_id,conversation_id,payload) VALUES(%s,%s,%s)",
                     (update_id, conversation_id, Jsonb(payload)))
    return {"status": "queued", "update_id": update_id}


@app.get("/telegram/fake/outbox/{update_id}")
def fake_outbox(update_id: int):
    if settings.telegram_bot_token:
        raise HTTPException(404,"local recording outbox is disabled")
    with pool.connection() as conn:
        message=conn.execute("SELECT chat_id,message_text,delivery_status FROM outbound_messages WHERE update_id=%s",
                             (update_id,)).fetchone()
    if not message: raise HTTPException(404,"reply not recorded yet")
    return {"chat_id":message["chat_id"],"text":message["message_text"],"status":message["delivery_status"]}


async def poll_telegram(app):
    import httpx
    token = settings.telegram_bot_token
    offset = 0
    async with httpx.AsyncClient(timeout=40) as client:
        while True:
            try:
                response = await client.get(f"https://api.telegram.org/bot{token}/getUpdates",
                                            params={"offset": offset, "timeout": 30})
                response.raise_for_status()
                for update in response.json().get("result", []):
                    offset = update["update_id"] + 1
                    await client.post("http://127.0.0.1:8000/telegram/webhook",
                        headers={"X-Telegram-Bot-Api-Secret-Token": settings.telegram_webhook_secret},
                        json=update)
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(2)


def csrf(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(24)
        request.session["csrf"] = token
    return token


def current_user(request: Request, role: str | None = None):
    user = request.session.get("user")
    if not user:
        raise HTTPException(401, "login required")
    if role and user["role"] != role:
        raise HTTPException(403, "role not permitted")
    return user


def check_csrf(request: Request, token: str):
    expected = request.session.get("csrf")
    if not expected or not secrets.compare_digest(expected.encode(), token.encode()):
        raise HTTPException(403, "CSRF validation failed")


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    token = csrf(request)
    return HTMLResponse(f'<form method="post"><input name="username"><input name="password" type="password">'
                        f'<input type="hidden" name="csrf_token" value="{token}"><button>Login</button></form>')


@app.post("/login", response_class=HTMLResponse)
def login(request: Request, username: str = Form(...), password: str = Form(...), csrf_token: str = Form(...)):
    check_csrf(request, csrf_token)
    with pool.connection() as conn:
        user = conn.execute("SELECT username,role,password_hash FROM staff_users WHERE username=%s AND active", (username,)).fetchone()
    if not user or not bcrypt.verify(password, user["password_hash"]):
        raise HTTPException(401, "invalid login")
    request.session["user"] = {"username": user["username"], "role": user["role"]}
    request.session["csrf"] = secrets.token_urlsafe(24)
    return HTMLResponse('<a href="/console">Open console</a>')


@app.get("/console", response_class=HTMLResponse)
def console(request: Request):
    user = current_user(request)
    token = csrf(request)
    with pool.connection() as conn:
        pending = conn.execute("SELECT appointment_id,shipment_id,appointment_status FROM appointments "
                                "WHERE appointment_status='PENDING_CONFIRMATION' AND NOT EXISTS "
                                "(SELECT 1 FROM booking_holds h WHERE h.appointment_id=appointments.appointment_id AND h.status='HELD') "
                                "ORDER BY booked_at").fetchall()
        queue = conn.execute("""SELECT q.*,a.appointment_id,a.appointment_status FROM v_current_facility_queue q
          LEFT JOIN LATERAL(SELECT appointment_id,appointment_status FROM appointments a
            WHERE a.shipment_id=q.shipment_id AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED','IN_PROGRESS')
            ORDER BY a.booked_at DESC LIMIT 1) a ON TRUE""").fetchall()
        escalations = conn.execute("SELECT escalation_id,reason,status,context FROM escalations WHERE status='OPEN'").fetchall()
        audits = conn.execute("SELECT actor,action,entity_id,created_at FROM audit_log ORDER BY audit_id DESC LIMIT 50").fetchall()
        grid = conn.execute("SELECT v.facility_id,v.dock_code,v.slot_start_ts,v.slot_end_ts,v.availability_status,s.block_reason "
                             "FROM v_slot_availability v JOIN appointment_slots s USING(slot_id) ORDER BY v.facility_id,v.dock_code,v.slot_start_ts").fetchall()
        auto_rules=conn.execute("SELECT f.facility_id,f.facility_name,a.enabled FROM facility_auto_approve a "
                                "JOIN facilities f USING(facility_id) ORDER BY f.facility_name").fetchall()
        events=conn.execute("SELECT e.dock_event_id,d.dock_code,e.event_type,e.event_start_ts,e.event_end_ts,e.reason "
                             "FROM dock_status_events e JOIN docks d USING(dock_id) WHERE e.event_type IN "
                             "('BREAKDOWN','MAINTENANCE','CAPACITY_REDUCTION','MANUAL_BLOCK') ORDER BY e.event_start_ts DESC LIMIT 30").fetchall()
        docks=conn.execute("SELECT dock_code FROM docks ORDER BY dock_code").fetchall()
        now_for_rules=clock_now()
        no_shows=conn.execute("""SELECT a.appointment_id,s.shipment_id,COALESCE(a.booking_start_ts,sl.slot_start_ts) AS slot_start,
          f.facility_name,r.rule_value AS grace_minutes,EXISTS(SELECT 1 FROM facility_checkins fc
           WHERE fc.shipment_id=s.shipment_id AND fc.gate_in_ts IS NOT NULL) AS checked_in
          FROM appointments a JOIN shipments s USING(shipment_id) JOIN appointment_slots sl USING(slot_id)
          JOIN facilities f USING(facility_id) LEFT JOIN facility_rules r ON r.facility_id=f.facility_id
           AND r.rule_type='NO_SHOW_GRACE_MIN' AND r.active_flag=1
           AND (r.effective_from IS NULL OR r.effective_from<=%s) AND (r.effective_to IS NULL OR r.effective_to>=%s)
          WHERE a.appointment_status='CONFIRMED' AND a.is_current=1 ORDER BY slot_start""",
          (now_for_rules.date(),now_for_rules.date())).fetchall()
    def rows(values):
        return "".join("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row.values()) + "</tr>" for row in values)
    queue=rank_facility_queue(queue,clock_now())
    body = templates.from_string('''<!doctype html><html><head><script src="https://unpkg.com/htmx.org@2.0.4"></script></head>
      <body><h1>SetuHaul operations</h1><p>{{ username }} ({{ role }})</p>
      <h2>Pending requests</h2><div hx-get="/console/pending" hx-trigger="every 15s" hx-swap="innerHTML"><table>{{ pending|safe }}</table></div>
      <h2>Confirmed appointments / no-show</h2><table>{{ no_shows|safe }}</table>
      <h2>Facility auto approval</h2><table>{{ auto_rules|safe }}</table>
      <h2>Escalations</h2><table>{{ escalations|safe }}</table><h2>Yard queue</h2><table>{{ queue|safe }}</table>
      <h2>Dock events and recovery</h2>{{ dock_event_form|safe }}<table>{{ events|safe }}</table>
      <h2>Dock / slot grid and blocks</h2><table>{{ grid|safe }}</table><h2>Audit log</h2><table>{{ audits|safe }}</table>
      <form method="post" action="/console/logout"><input type="hidden" name="csrf_token" value="{{ csrf }}"><button>Logout</button></form>
      </body></html>''').render(username=user["username"],role=user["role"],pending=_pending_rows(pending,token,user["role"]),escalations=_escalation_rows(escalations,token,user["role"]),
                                  auto_rules=_auto_approval_rows(auto_rules,token,user["role"]),
                                  no_shows=_no_show_rows(no_shows,token,now_for_rules),
                                  dock_event_form=_dock_event_form(docks,token,user["role"]),
                                  events=_dock_event_rows(events,token,user["role"]),
                                  queue=rows(queue),grid=rows(grid),audits=rows(audits),csrf=token)
    return HTMLResponse(body)


@app.get("/console/pending", response_class=HTMLResponse)
def pending_partial(request: Request):
    user = current_user(request)
    token = csrf(request)
    with pool.connection() as conn:
        pending=conn.execute("SELECT appointment_id,shipment_id,appointment_status FROM appointments "
                             "WHERE appointment_status='PENDING_CONFIRMATION' AND NOT EXISTS "
                             "(SELECT 1 FROM booking_holds h WHERE h.appointment_id=appointments.appointment_id AND h.status='HELD') "
                             "ORDER BY booked_at").fetchall()
    return HTMLResponse(_pending_rows(pending, token, user["role"]))


def _pending_rows(pending, token, role):
    out=[]
    for row in pending:
        appt=escape(str(row["appointment_id"]), quote=True)
        shipment=escape(str(row["shipment_id"]), quote=True)
        status=escape(str(row["appointment_status"]), quote=True)
        actions=(f'<form method="post" action="/console/approve"><input type="hidden" name="csrf_token" value="{token}">'
                 f'<input type="hidden" name="appointment_id" value="{appt}"><button>Approve</button></form>'
                 f'<form method="post" action="/console/reject"><input type="hidden" name="csrf_token" value="{token}">'
                 f'<input type="hidden" name="appointment_id" value="{appt}"><button>Reject</button></form>')
        priority=(f'<label>Priority override <select name="priority_override"><option value="">Keep</option>'
                  '<option>LOW</option><option>NORMAL</option><option>HIGH</option><option>CRITICAL</option></select></label>'
                  if role=="operations_lead" else "")
        edit=(f'<form method="post" action="/console/edit"><input type="hidden" name="csrf_token" value="{token}">'
              f'<input type="hidden" name="appointment_id" value="{appt}"><label>Dock <input name="dock_code" required></label>'
              f'<label>New start <input type="datetime-local" name="start" required></label>{priority}<button>Move</button></form>')
        out.append(f"<tr><td>{appt}</td><td>{shipment}</td><td>{status}</td><td>{actions}{edit}</td></tr>")
    return "".join(out)


def _auto_approval_rows(facilities, token, role):
    out=[]
    for row in facilities:
        facility=escape(str(row["facility_id"]),quote=True)
        name=escape(str(row["facility_name"]))
        enabled=bool(row["enabled"])
        if role=="operations_lead":
            control=(f'<form method="post" action="/console/auto-approve"><input type="hidden" name="csrf_token" value="{token}">'
                     f'<input type="hidden" name="facility_id" value="{facility}"><input type="hidden" name="enabled" value="{"false" if enabled else "true"}">'
                     f'<button>{"Turn off" if enabled else "Turn on"}</button></form>')
        else:
            control="Enabled" if enabled else "Disabled (operations lead only)"
        out.append(f"<tr><td>{name}</td><td>{control}</td></tr>")
    return "".join(out)


def _dock_event_form(docks,token,role):
    if role!="operations_lead": return "<p>Only operations leads can record or resolve dock events.</p>"
    options="".join(f'<option value="{escape(str(d["dock_code"]),quote=True)}">{escape(str(d["dock_code"]))}</option>' for d in docks)
    return (f'<form method="post" action="/console/dock-events"><input type="hidden" name="csrf_token" value="{token}">'
            f'<select name="dock_code" required>{options}</select><select name="event_type"><option>BREAKDOWN</option>'
            '<option>MAINTENANCE</option><option>CAPACITY_REDUCTION</option><option>MANUAL_BLOCK</option></select>'
            '<label>Start <input type="datetime-local" name="start" required></label>'
            '<label>Expected end <input type="datetime-local" name="end"></label>'
            '<label>Reason <input name="reason" maxlength="500" required></label><button>Record block</button></form>')


def _dock_event_rows(events,token,role):
    out=[]
    for event in events:
        fields="".join(f"<td>{escape(str(event[k]))}</td>" for k in ("dock_code","event_type","event_start_ts","event_end_ts","reason"))
        if role=="operations_lead":
            event_id=escape(str(event["dock_event_id"]),quote=True)
            resolved=event["event_end_ts"].strftime("%Y-%m-%dT%H:%M") if event["event_end_ts"] else ""
            action=(f'<form method="post" action="/console/dock-events/resolve"><input type="hidden" name="csrf_token" value="{token}">'
                    f'<input type="hidden" name="event_id" value="{event_id}"><label>Effective end '
                    f'<input type="datetime-local" name="resolved_at" value="{resolved}" required></label><button>Resolve</button></form>')
        else:
            action="Open-ended event" if event["event_end_ts"] is None else ""
        out.append(f"<tr>{fields}<td>{action}</td></tr>")
    return "".join(out)


def _event_local_time(value):
    try:
        parsed=datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
    except (TypeError,ValueError):
        raise HTTPException(422,"invalid event time")


def _no_show_rows(rows,token,now):
    out=[]
    for row in rows:
        start=row["slot_start"]
        due=False
        if row["grace_minutes"] is not None:
            due=no_show_due(start,now,int(row["grace_minutes"]),bool(row["checked_in"]))
        action="Checked in" if row["checked_in"] else ("Grace period not passed" if not due else
          f'<form method="post" action="/console/no-show"><input type="hidden" name="csrf_token" value="{token}">'
          f'<input type="hidden" name="appointment_id" value="{escape(str(row["appointment_id"]),quote=True)}"><button>Mark no-show</button></form>')
        if row["grace_minutes"] is None: action="No active no-show rule; cannot mark automatically"
        out.append(f"<tr><td>{escape(str(row['appointment_id']))}</td><td>{escape(str(row['shipment_id']))}</td>"
                   f"<td>{escape(str(row['facility_name']))}</td><td>{escape(str(start))}</td><td>{action}</td></tr>")
    return "".join(out)


def _escalation_rows(values,token,role):
    out=[]
    for row in values:
        context=row["context"] or {}
        if isinstance(context,str):
            try: context=json.loads(context)
            except Exception: context={"details":context}
        context_text=escape(str(context))
        action=""
        appointment_id=context.get("appointment_id") if isinstance(context,dict) else None
        if role=="operations_lead" and appointment_id and row["reason"] in {
            "DOCK_EVENT_APPOINTMENT_IMPACT","DOCK_EVENT_RECOVERY_REPLAN_REQUIRED",
            "SEEDED_APPOINTMENT_BUCKET_CONFLICT","SEEDED_BOOKING_OVERLAPS_DOCK_EVENT",
            "UNLOAD_OVERRUN_APPOINTMENT_IMPACT"}:
            appt=escape(str(appointment_id),quote=True)
            action=(f'<form method="post" action="/console/replan"><input type="hidden" name="csrf_token" value="{token}">'
                    f'<input type="hidden" name="appointment_id" value="{appt}"><label>Compatible dock '
                    '<input name="dock_code" required></label><label>New start '
                    '<input type="datetime-local" name="start" required></label><button>Replan</button></form>')
        out.append(f"<tr><td>{escape(str(row['escalation_id']))}</td><td>{escape(str(row['reason']))}</td>"
                   f"<td>{escape(str(row['status']))}</td><td>{context_text}</td><td>{action}</td></tr>")
    return "".join(out)


@app.post("/console/logout")
def logout(request: Request, csrf_token: str = Form(...)):
    check_csrf(request, csrf_token)
    request.session.clear()
    return JSONResponse({"status": "logged_out"})


@app.post("/console/approve")
def approve(request: Request, appointment_id: str = Form(...), csrf_token: str = Form(...)):
    user = current_user(request)
    check_csrf(request, csrf_token)
    now = clock_now()
    with pool.connection() as conn, conn.transaction():
        hold = conn.execute("SELECT status,warehouse_expires_at FROM booking_holds WHERE appointment_id=%s FOR UPDATE",
                            (appointment_id,)).fetchone()
        if hold and (hold["status"] != "WAITING_WAREHOUSE" or hold["warehouse_expires_at"] <= now):
            raise HTTPException(409, "appointment has no live warehouse hold")
        appt = conn.execute("""SELECT a.appointment_id,a.shipment_id,a.booking_source,a.manual_approval,s.current_status,s.expected_unload_min,
          COALESCE(a.booking_start_ts,sl.slot_start_ts) AS slot_start_ts,r.rule_value AS last_start,
          dr.telegram_chat_id,dk.dock_code,
          COALESCE((SELECT c.state_data->>'language' FROM conversations c WHERE c.state_data->>'appointment_id'=a.appointment_id
                    ORDER BY c.updated_at DESC LIMIT 1),'en') AS language
          FROM appointments a
          JOIN shipments s USING(shipment_id) JOIN appointment_slots sl USING(slot_id)
          JOIN drivers dr ON dr.driver_id=s.driver_id JOIN docks dk ON dk.dock_id=sl.dock_id
          JOIN facilities f ON f.facility_id=s.destination_facility_id
          LEFT JOIN facility_rules r ON r.facility_id=f.facility_id AND r.rule_type='LAST_NEW_START_TIME' AND r.active_flag=1
          AND (r.effective_from IS NULL OR r.effective_from<=(COALESCE(a.booking_start_ts,sl.slot_start_ts) AT TIME ZONE 'Asia/Kolkata')::date)
          AND (r.effective_to IS NULL OR r.effective_to>=(COALESCE(a.booking_start_ts,sl.slot_start_ts) AT TIME ZONE 'Asia/Kolkata')::date)
          WHERE a.appointment_id=%s AND a.appointment_status='PENDING_CONFIRMATION' FOR UPDATE OF a""",
                            (appointment_id,)).fetchone()
        if not appt:
            raise HTTPException(404, "pending appointment not found")
        if appt["current_status"]=="CANCELLED":
            conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(appointment_id,))
            conn.execute("UPDATE appointments SET appointment_status='CANCELLED',is_current=0,cancelled_at=now(),"
                         "cancellation_reason='SHIPMENT_CANCELLED',updated_at=now() WHERE appointment_id=%s",(appointment_id,))
            conn.execute("UPDATE booking_holds SET status='RELEASED',warehouse_expires_at=NULL WHERE appointment_id=%s",
                         (appointment_id,))
            conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) "
                         "VALUES(%s,'REJECT_CANCELLED_SHIPMENT','appointment',%s,'{}')",
                         (user["username"],appointment_id))
            conn.execute("UPDATE conversations SET state='DONE',updated_at=now() WHERE state_data->>'appointment_id'=%s",
                         (appointment_id,))
            if appt["telegram_chat_id"] is not None:
                conn.execute("INSERT INTO staff_notifications(chat_id,message_text) VALUES(%s,%s)",
                             (appt["telegram_chat_id"],render("cancelled_shipment",appt["language"])))
            else:
                conn.execute("INSERT INTO escalations(shipment_id,reason,context) VALUES(%s,'STAFF_DECISION_NO_DRIVER_CHAT',%s)",
                             (appt["shipment_id"],Jsonb({"appointment_id":appointment_id,"decision":"CANCELLED"})))
            return {"status":"cancelled_shipment"}
        start=appt["slot_start_ts"].astimezone(ZoneInfo("Asia/Kolkata"))
        manual_required=(appt["last_start"] is not None and start.strftime("%H:%M")>appt["last_start"])
        manual_required=manual_required or appt["booking_source"]=="MANUAL_OVERRIDE" or appt["manual_approval"]
        if manual_required and user["role"]!="operations_lead":
            raise HTTPException(403,"operations lead required for manual approval")
        if not has_live_claim(conn, appointment_id, appt["expected_unload_min"]):
            raise HTTPException(409, "appointment needs a feasible dock assignment before approval")
        finalize_replacement(conn,appointment_id,now)
        conn.execute("UPDATE appointments SET appointment_status='CONFIRMED',manual_approval=%s,confirmed_at=%s,updated_at=%s WHERE appointment_id=%s",
                     (manual_required,now,now,appointment_id))
        conn.execute("UPDATE booking_holds SET status='CONFIRMED',warehouse_expires_at=NULL WHERE appointment_id=%s",
                     (appointment_id,))
        conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) VALUES(%s,'APPROVE','appointment',%s,%s)",
                     (user["username"], appointment_id, Jsonb({"manual_required": manual_required})))
        conn.execute("UPDATE conversations SET state='DONE',updated_at=now() WHERE state_data->>'appointment_id'=%s",
                     (appointment_id,))
        if appt["telegram_chat_id"] is not None:
            conn.execute("INSERT INTO staff_notifications(chat_id,message_text) VALUES(%s,%s)",
                         (appt["telegram_chat_id"],render("confirmed",appt["language"],
                          reference=appt["shipment_id"],dock=appt["dock_code"],start=appt["slot_start_ts"].isoformat())))
        else:
            conn.execute("INSERT INTO escalations(shipment_id,reason,context) VALUES(%s,'STAFF_DECISION_NO_DRIVER_CHAT',%s)",
                         (appt["shipment_id"],Jsonb({"appointment_id":appointment_id,"decision":"APPROVED"})))
    return {"status": "approved"}


@app.post("/console/reject")
def reject(request: Request, appointment_id: str = Form(...), csrf_token: str = Form(...)):
    user=current_user(request)
    check_csrf(request,csrf_token)
    with pool.connection() as conn, conn.transaction():
        appt=conn.execute("""SELECT a.appointment_id,a.shipment_id,dr.telegram_chat_id,
          COALESCE((SELECT c.state_data->>'language' FROM conversations c WHERE c.state_data->>'appointment_id'=a.appointment_id
                    ORDER BY c.updated_at DESC LIMIT 1),'en') AS language
          FROM appointments a JOIN shipments s USING(shipment_id) JOIN drivers dr ON dr.driver_id=s.driver_id
          WHERE a.appointment_id=%s AND a.appointment_status='PENDING_CONFIRMATION' FOR UPDATE OF a""",
                          (appointment_id,)).fetchone()
        if not appt: raise HTTPException(404,"pending appointment not found")
        conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(appointment_id,))
        conn.execute("UPDATE appointments SET appointment_status='CANCELLED',is_current=0,cancelled_at=now(),updated_at=now() WHERE appointment_id=%s",(appointment_id,))
        conn.execute("UPDATE booking_holds SET status='RELEASED',warehouse_expires_at=NULL WHERE appointment_id=%s AND status IN ('HELD','WAITING_WAREHOUSE')",(appointment_id,))
        conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) VALUES(%s,'REJECT','appointment',%s,'{}')",
                     (user["username"],appointment_id))
        conn.execute("UPDATE conversations SET state='DONE',updated_at=now() WHERE state_data->>'appointment_id'=%s",
                     (appointment_id,))
        if appt["telegram_chat_id"] is not None:
            conn.execute("INSERT INTO staff_notifications(chat_id,message_text) VALUES(%s,%s)",
                         (appt["telegram_chat_id"],render("rejected",appt["language"],reference=appt["shipment_id"])))
        else:
            conn.execute("INSERT INTO escalations(shipment_id,reason,context) VALUES(%s,'STAFF_DECISION_NO_DRIVER_CHAT',%s)",
                         (appt["shipment_id"],Jsonb({"appointment_id":appointment_id,"decision":"REJECTED"})))
    return {"status":"rejected"}


@app.post("/console/edit")
def edit_pending(request: Request, appointment_id: str = Form(...), dock_code: str = Form(...),
                 start: str = Form(...), csrf_token: str = Form(...), priority_override: str = Form("")):
    user=current_user(request)
    check_csrf(request,csrf_token)
    from datetime import datetime
    try:
        desired=datetime.fromisoformat(start)
        if desired.tzinfo is None: desired=desired.replace(tzinfo=ZoneInfo("Asia/Kolkata"))
    except ValueError: raise HTTPException(422,"invalid start time")
    with pool.connection() as conn, conn.transaction():
        appt=conn.execute("SELECT a.appointment_id,a.shipment_id FROM appointments a WHERE a.appointment_id=%s "
                          "AND a.appointment_status='PENDING_CONFIRMATION' FOR UPDATE",(appointment_id,)).fetchone()
        if not appt: raise HTTPException(404,"pending appointment not found")
        candidates=compute_options(conn,appt["shipment_id"],clock_now(),limit=200,
                                   allow_manual_after_last_start=user["role"]=="operations_lead")
        option=next((o for o in candidates if o["dock_code"]==dock_code and o["start"].replace(second=0,microsecond=0)==desired.replace(second=0,microsecond=0)),None)
        if not option: raise HTTPException(409,"requested dock and start are not feasible")
        start_local=option["start"].astimezone(ZoneInfo("Asia/Kolkata"))
        manual_row=conn.execute("SELECT r.rule_value FROM appointments a JOIN shipments s USING(shipment_id) "
            "JOIN facilities f ON f.facility_id=s.destination_facility_id LEFT JOIN facility_rules r ON r.facility_id=f.facility_id "
            "AND r.rule_type='LAST_NEW_START_TIME' AND r.active_flag=1 "
            "AND (r.effective_from IS NULL OR r.effective_from<=%s) "
            "AND (r.effective_to IS NULL OR r.effective_to>=%s) "
            "WHERE a.appointment_id=%s LIMIT 1",(start_local.date(),start_local.date(),appointment_id)).fetchone()
        manual_required=bool(option.get("manual_approval") or priority_override)
        manual_required=manual_required or bool(manual_row and manual_row["rule_value"] and start_local.strftime("%H:%M")>manual_row["rule_value"])
        if priority_override and user["role"]!="operations_lead": raise HTTPException(403,"operations lead required for priority override")
        if priority_override and priority_override not in {"LOW","NORMAL","HIGH","CRITICAL"}: raise HTTPException(422,"invalid priority override")
        if manual_required and user["role"]!="operations_lead": raise HTTPException(403,"operations lead required for after-hours edit")
        conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(appointment_id,))
        conn.execute("UPDATE appointments SET slot_id=%s,booking_start_ts=%s,booking_end_ts=%s,manual_approval=%s,updated_at=now() WHERE appointment_id=%s",
                     (option["slot_id"],option["start"],option["end"],manual_required,appointment_id))
        if priority_override:
            conn.execute("UPDATE shipments SET priority_code=%s,updated_at=now() WHERE shipment_id=%s",
                         (priority_override,appt["shipment_id"]))
        from setuhaul.scheduling.buckets import bucket_starts
        starts=bucket_starts(option["start"],int((option["end"]-option["start"]).total_seconds()/60))
        claimed=conn.execute("UPDATE dock_buckets SET booking_id=%s WHERE dock_id=%s AND bucket_start=ANY(%s) AND booking_id IS NULL AND blocked=false RETURNING bucket_start",
                             (appointment_id,option["dock_id"],starts)).fetchall()
        if len(claimed)!=len(starts): raise HTTPException(409,"slot changed; refresh and retry")
        conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) VALUES(%s,'EDIT_PENDING','appointment',%s,%s)",
                     (user["username"],appointment_id,Jsonb({"dock_code":dock_code,"start":option["start"].isoformat(),
                      "manual_approval":manual_required,"priority_override":priority_override or None})))
    return {"status":"edited","dock_code":dock_code,"start":option["start"].isoformat()}


@app.post("/console/auto-approve")
def auto_approve(request: Request, facility_id: str = Form(...), enabled: bool = Form(...), csrf_token: str = Form(...)):
    user = current_user(request, "operations_lead")
    check_csrf(request, csrf_token)
    with pool.connection() as conn, conn.transaction():
        updated=conn.execute("UPDATE facility_auto_approve SET enabled=%s,updated_by=%s,updated_at=now() WHERE facility_id=%s",
                     (enabled, user["username"], facility_id))
        if updated.rowcount!=1: raise HTTPException(404,"facility not found")
        conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) VALUES(%s,'AUTO_APPROVE_RULE','facility',%s,%s)",
                     (user["username"], facility_id, Jsonb({"enabled": enabled})))
    return {"enabled": enabled}


@app.post("/console/dock-events")
def add_dock_event(request: Request, dock_code: str = Form(...), event_type: str = Form(...),
                   start: str = Form(...), end: str = Form(""), reason: str = Form(...),
                   csrf_token: str = Form(...)):
    user=current_user(request,"operations_lead")
    check_csrf(request,csrf_token)
    start_at=_event_local_time(start)
    end_at=_event_local_time(end) if end else None
    try:
        with pool.connection() as conn, conn.transaction():
            event_id,impacted=create_dock_event(conn,user["username"],dock_code,event_type,start_at,end_at,reason,clock_now())
    except LookupError as exc: raise HTTPException(404,str(exc))
    except ValueError as exc: raise HTTPException(422,str(exc))
    return {"event_id":event_id,"impacted_appointments":impacted}


@app.post("/console/dock-events/resolve")
def close_dock_event(request: Request, event_id: str = Form(...), resolved_at: str = Form(...),
                     csrf_token: str = Form(...)):
    user=current_user(request,"operations_lead")
    check_csrf(request,csrf_token)
    try:
        with pool.connection() as conn, conn.transaction():
            pending=resolve_dock_event(conn,user["username"],event_id,_event_local_time(resolved_at),clock_now())
    except LookupError as exc: raise HTTPException(404,str(exc))
    except ValueError as exc: raise HTTPException(422,str(exc))
    return {"status":"resolved","appointments_requiring_replan":pending}


@app.post("/console/replan")
def replan_appointment(request: Request, appointment_id: str = Form(...), dock_code: str = Form(...),
                       start: str = Form(...), csrf_token: str = Form(...)):
    user=current_user(request,"operations_lead")
    check_csrf(request,csrf_token)
    desired=_event_local_time(start)
    with pool.connection() as conn, conn.transaction():
        appt=conn.execute("""SELECT a.appointment_id,a.shipment_id,a.appointment_status,dr.telegram_chat_id,
          COALESCE((SELECT c.state_data->>'language' FROM conversations c WHERE c.state_data->>'appointment_id'=a.appointment_id
                    ORDER BY c.updated_at DESC LIMIT 1),'en') AS language
          FROM appointments a JOIN shipments s USING(shipment_id) JOIN drivers dr ON dr.driver_id=s.driver_id
          WHERE a.appointment_id=%s AND a.appointment_status IN ('PENDING_CONFIRMATION','CONFIRMED') FOR UPDATE OF a""",
                          (appointment_id,)).fetchone()
        if not appt: raise HTTPException(404,"replannable appointment not found")
        options=compute_options(conn,appt["shipment_id"],clock_now(),limit=300,allow_manual_after_last_start=True)
        option=next((o for o in options if o["dock_code"]==dock_code and
                     o["start"].replace(second=0,microsecond=0)==desired.replace(second=0,microsecond=0)),None)
        if not option: raise HTTPException(409,"requested dock and start are not feasible")
        conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(appointment_id,))
        conn.execute("UPDATE appointments SET slot_id=%s,booking_start_ts=%s,booking_end_ts=%s,manual_approval=%s,updated_at=now() WHERE appointment_id=%s",
                     (option["slot_id"],option["start"],option["end"],option.get("manual_approval",False),appointment_id))
        from setuhaul.scheduling.buckets import bucket_starts
        starts=bucket_starts(option["start"],int((option["end"]-option["start"]).total_seconds()/60))
        claimed=conn.execute("UPDATE dock_buckets SET booking_id=%s WHERE dock_id=%s AND bucket_start=ANY(%s) AND booking_id IS NULL AND blocked=false RETURNING bucket_start",
                             (appointment_id,option["dock_id"],starts)).fetchall()
        if len(claimed)!=len(starts): raise HTTPException(409,"slot changed; refresh and retry")
        conn.execute("UPDATE escalations SET status='RESOLVED' WHERE shipment_id=%s AND status='OPEN' "
                     "AND reason IN ('DOCK_EVENT_APPOINTMENT_IMPACT','DOCK_EVENT_RECOVERY_REPLAN_REQUIRED',"
                     "'SEEDED_APPOINTMENT_BUCKET_CONFLICT','SEEDED_BOOKING_OVERLAPS_DOCK_EVENT',"
                     "'UNLOAD_OVERRUN_APPOINTMENT_IMPACT') "
                     "AND context->>'appointment_id'=%s",(appt["shipment_id"],appointment_id))
        conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) VALUES(%s,'REPLAN_APPOINTMENT','appointment',%s,%s)",
                     (user["username"],appointment_id,Jsonb({"dock_code":dock_code,"start":option["start"].isoformat(),
                                                              "manual_approval":option.get("manual_approval",False)})))
        if appt["telegram_chat_id"] is not None:
            notice_key="confirmed" if appt["appointment_status"]=="CONFIRMED" else "replanned_pending"
            conn.execute("INSERT INTO staff_notifications(chat_id,message_text) VALUES(%s,%s)",
                         (appt["telegram_chat_id"],render(notice_key,appt["language"],reference=appt["shipment_id"],
                          dock=option["dock_code"],start=option["start"].isoformat())))
        else:
            conn.execute("INSERT INTO escalations(shipment_id,reason,context) VALUES(%s,'STAFF_DECISION_NO_DRIVER_CHAT',%s)",
                         (appt["shipment_id"],Jsonb({"appointment_id":appointment_id,"decision":"REPLANNED"})))
    return {"status":"replanned","dock_code":dock_code,"start":option["start"].isoformat()}


@app.post("/console/no-show")
def mark_no_show(request: Request, appointment_id: str = Form(...), csrf_token: str = Form(...)):
    user=current_user(request)
    check_csrf(request,csrf_token)
    now=clock_now()
    with pool.connection() as conn, conn.transaction():
        row=conn.execute("""SELECT a.appointment_id,a.shipment_id,a.appointment_status,
          COALESCE(a.booking_start_ts,sl.slot_start_ts) AS slot_start,sl.facility_id
          FROM appointments a JOIN appointment_slots sl USING(slot_id)
          WHERE a.appointment_id=%s AND a.is_current=1 FOR UPDATE OF a""",(appointment_id,)).fetchone()
        if not row or row["appointment_status"]!="CONFIRMED": raise HTTPException(404,"confirmed appointment not found")
        rule_rows=conn.execute("SELECT rule_type,rule_value,effective_from,effective_to,active_flag FROM facility_rules "
                               "WHERE facility_id=%s AND rule_type='NO_SHOW_GRACE_MIN'",(row["facility_id"],)).fetchall()
        grace=integer_rule(active_facility_rules(rule_rows,now),"NO_SHOW_GRACE_MIN")
        if grace is None: raise HTTPException(409,"facility has no active no-show grace rule")
        checked=conn.execute("SELECT EXISTS(SELECT 1 FROM facility_checkins WHERE shipment_id=%s AND gate_in_ts IS NOT NULL) AS checked_in",
                             (row["shipment_id"],)).fetchone()["checked_in"]
        if not no_show_due(row["slot_start"],now,grace,checked):
            raise HTTPException(409,"appointment is checked in or its facility grace period has not passed")
        conn.execute("UPDATE appointments SET appointment_status='NO_SHOW',is_current=0,updated_at=%s WHERE appointment_id=%s",
                     (now,appointment_id))
        conn.execute("UPDATE dock_buckets SET booking_id=NULL WHERE booking_id=%s",(appointment_id,))
        conn.execute("UPDATE booking_holds SET status='RELEASED',warehouse_expires_at=NULL WHERE appointment_id=%s "
                     "AND status IN ('HELD','WAITING_WAREHOUSE')",(appointment_id,))
        conn.execute("INSERT INTO audit_log(actor,action,entity_type,entity_id,details) VALUES(%s,'MARK_NO_SHOW','appointment',%s,%s)",
                     (user["username"],appointment_id,Jsonb({"grace_minutes":grace,"at":now.isoformat()})))
    return {"status":"no_show"}
