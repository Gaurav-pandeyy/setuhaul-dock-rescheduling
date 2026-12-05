from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from setuhaul.api.main import current_user,check_csrf,_pending_rows,_auto_approval_rows
from setuhaul.worker.main import _json_safe
from datetime import datetime, timezone


def test_console_requires_login_and_role():
    request=SimpleNamespace(session={})
    with pytest.raises(HTTPException) as exc: current_user(request)
    assert exc.value.status_code==401
    request.session["user"]={"username":"planner","role":"planner"}
    with pytest.raises(HTTPException) as exc: current_user(request,"operations_lead")
    assert exc.value.status_code==403


def test_console_csrf_uses_constant_time_token_match():
    request=SimpleNamespace(session={"csrf":"good-token"})
    check_csrf(request,"good-token")
    with pytest.raises(HTTPException) as exc: check_csrf(request,"bad-token")
    assert exc.value.status_code==403


def test_console_pending_actions_escape_seed_values_and_include_csrf():
    html=_pending_rows([{"appointment_id":"<script>","shipment_id":"SHP1001&x",
                         "appointment_status":"PENDING_CONFIRMATION"}],"csrf","operations_lead")
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "SHP1001&amp;x" in html and 'name="csrf_token" value="csrf"' in html
    assert "priority_override" in html and "/console/edit" in html and "/console/reject" in html


def test_only_operations_lead_sees_auto_approval_switch():
    rows=[{"facility_id":"FAC1","facility_name":"Jaipur & Centre","enabled":False}]
    lead=_auto_approval_rows(rows,"csrf","operations_lead")
    planner=_auto_approval_rows(rows,"csrf","planner")
    assert "Turn on" in lead and "facility_id" in lead
    assert "Jaipur &amp; Centre" in lead and "Disabled (operations lead only)" in planner
    assert "<form" not in planner


def test_conversation_state_json_serializes_selected_slot_times():
    now=datetime(2026,8,4,10,15,tzinfo=timezone.utc)
    value=_json_safe({"selected_option":{"start":now,"end":now}})
    assert value["selected_option"]["start"]=="2026-08-04T10:15:00+00:00"
