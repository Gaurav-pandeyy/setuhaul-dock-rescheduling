from time import perf_counter
from inspect import isawaitable
from typing import Any, TypedDict
from datetime import timedelta
from langgraph.graph import StateGraph, END
from opentelemetry import trace
from setuhaul.reader.rules import RulesReader
from setuhaul.reader.schema import DriverForm, Intent


class FlowState(TypedDict, total=False):
    text: str
    driver_id: str | None
    shipments: list[dict]
    context: dict
    reader_impl: Any
    conversation_state: str | None
    conversation_data: dict
    pending_handler: Any
    checkpoint_writer: Any
    reply: str
    pending_handled: bool
    form: DriverForm
    matched_shipment: dict | None
    reader_name: str
    reader_latency_ms: int
    error: str | None
    next_state: str
    transitions: list[str]
    tries: int


def build_graph():
    g = StateGraph(FlowState)

    def simple(name):
        return lambda s: {"transitions": [*s.get("transitions", []), name]}

    def route_after_identity(s):
        if not s.get("driver_id"):
            return "escalate"
        if s.get("conversation_state") in {"AWAIT_CONFIRMATION","AWAIT_OPTION_CHOICE","AWAIT_HOLD_CONFIRMATION","PENDING_WAREHOUSE"}:
            return "pending_action"
        return "reader"

    def pending_action(s):
        handler=s.get("pending_handler")
        reply=handler(s) if handler else None
        return {"reply":reply,"pending_handled":reply is not None,
                "transitions":[*s.get("transitions",[]),"pending_action"]}

    async def read(s):
        start = perf_counter()
        tracer=trace.get_tracer("setuhaul.flow")
        try:
            reader = s.get("reader_impl") or RulesReader()
            with tracer.start_as_current_span("conversation.reader") as span:
                span.set_attribute("reader.name",getattr(reader,"name","unknown"))
                form = await reader.read(s["text"], s.get("context", {}))
            err = None
        except Exception as e:
            reader = RulesReader()
            with tracer.start_as_current_span("conversation.reader.fallback") as span:
                span.set_attribute("reader.name","rules")
                form = await reader.read(s["text"], s.get("context", {}))
            err = type(e).__name__
        return {"form": form, "error": err, "reader_name": getattr(reader, "name", "rules"),
                "reader_latency_ms": int((perf_counter() - start) * 1000),
                "transitions": [*s.get("transitions", []), "reader"]}

    def validate(s):
        text = s.get("text", "").lower()
        human = any(token in text for token in ("human", "agent", "dispatch", "इंसान", "आदमी", "insaan"))
        form=s["form"]
        now=(s.get("context") or {}).get("now")
        invalid=form.intent==Intent.UNKNOWN or (form.intent==Intent.REPORT_DELAY and form.new_eta is None and form.delay_minutes is None)
        if form.earliest_acceptable and form.latest_acceptable and form.earliest_acceptable>form.latest_acceptable:
            invalid=True
        for value in (form.new_eta,form.earliest_acceptable,form.latest_acceptable):
            if value is not None and (value.tzinfo is None or (now and abs(value-now)>timedelta(days=7))):
                invalid=True
        target = "escalate" if human else "clarify" if invalid else "resolve_shipment"
        return {"next_state": target, "transitions": [*s.get("transitions", []), "validate_form"]}

    def resolve(s):
        form = s["form"]
        rows = s.get("shipments", [])
        if form.reference:
            rows = [r for r in rows if form.reference in (r.get("shipment_id"),
                    r.get("order_reference"), r.get("registration_number"))]
        if len(rows) == 1:
            target, match = "readback", rows[0]
        elif len(rows) > 1:
            target, match = "clarify", None
        else:
            target, match = "clarify", None
        return {"next_state": target, "matched_shipment": match,
                "transitions": [*s.get("transitions", []), "resolve_shipment"]}

    def clarify(s):
        count = s.get("tries", 0) + 1
        return {"tries": count, "next_state": "escalate" if count >= 2 else "await_driver",
                "transitions": [*s.get("transitions", []), "clarify"]}

    def done(s):
        return {"transitions": [*s.get("transitions", []), "end"]}

    def checkpointed(name,node):
        async def invoke(s):
            result=node(s)
            if isawaitable(result): result=await result
            writer=s.get("checkpoint_writer")
            if writer:
                writer(name,{**s,**result})
            return result
        return invoke

    for name, node in [("receive", simple("receive")), ("identify_driver", simple("identify_driver")),
                       ("reader", read), ("validate_form", validate), ("resolve_shipment", resolve),
                       ("clarify", clarify), ("await_driver", simple("await_confirmation")),
                       ("readback", simple("readback")), ("escalate", simple("escalate")),
                       ("pending_action",pending_action)]:
        g.add_node(name, checkpointed(name,node))
    g.set_entry_point("receive")
    g.add_edge("receive", "identify_driver")
    g.add_conditional_edges("identify_driver",route_after_identity,
                            {"reader":"reader","pending_action":"pending_action","escalate":"escalate"})
    g.add_conditional_edges("pending_action",lambda s:"end" if s.get("pending_handled") else "reader",
                            {"end":END,"reader":"reader"})
    g.add_edge("reader", "validate_form")
    g.add_conditional_edges("validate_form", lambda s: s["next_state"],
                            {"clarify": "clarify", "resolve_shipment": "resolve_shipment", "escalate": "escalate"})
    g.add_conditional_edges("resolve_shipment", lambda s: s["next_state"],
                            {"clarify": "clarify", "escalate": "escalate", "readback": "readback"})
    g.add_conditional_edges("clarify", lambda s: s["next_state"],
                            {"await_driver": "await_driver", "escalate": "escalate"})
    for node in ("await_driver", "readback", "escalate"):
        g.add_edge(node, END)
    return g.compile()


flow = build_graph()
