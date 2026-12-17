"""Step 5 - Act. Approved templates only, slot-filled from enums/validated fields
(never from free LLM text), so messages cannot invent prices, dates or promises.
Delivery is simulated (logged to the outbox) - see README for why.
"""
from __future__ import annotations

import os
import time
import uuid

from . import crm as C
from .schema import Route

MAX_AUTOMATED_MESSAGES = int(os.getenv("LEADFLOW_MAX_MSGS", "3"))
MAX_CLARIFY = 1

SERVICE_LABEL = {"web_app": "web platform", "mobile_app": "mobile app", "ai_automation": "AI automation",
                 "cloud_devops": "cloud setup", "data_analytics": "analytics", "other": "project",
                 "unknown": "project"}

TEMPLATES = {
    "book_meeting_v1": ("Hi {first_name}, thanks for reaching out about your {service}. A short consultation "
                        "call with our team is the best next step. Please pick any open slot here and you'll get a "
                        "{platform} invite automatically: {booking_url}\nReply STOP to opt out."),
    "follow_up_v1": ("Hi {first_name}, thanks for your interest in working with us on your {service}. To suggest the right approach, "
                     "could you tell us {question} If it's easier, you can book a call: {booking_url}\n"
                     "Reply STOP to opt out."),
    "clarify_v1": "Hi {first_name}, thanks for your message! {questions}\nReply STOP to opt out.",
    "nurture_v1": ("Hi {first_name}, thanks for getting in touch. We've added you to our occasional updates on "
                   "{service} case studies. Reply STOP anytime to opt out."),
    "opt_out_confirm_v1": "You've been unsubscribed and won't receive further messages from us.",
}


class DeliveryError(Exception):
    pass


class Deliverer:
    """Simulated channel. fail_next lets tests exercise retries / error queue."""
    def __init__(self, fail_next: int = 0):
        self.fail_next = fail_next
        self.sent: list[dict] = []

    def send(self, channel: str, to: str, body: str):
        if self.fail_next > 0:
            self.fail_next -= 1
            raise DeliveryError("simulated provider 503")
        self.sent.append({"channel": channel, "to": to, "body": body})


def _first(name):
    return (name or "there").split()[0].title()


def _channel(lead) -> tuple[str, str] | None:
    if lead["email"]:
        return "email", lead["email"]
    if lead["phone"]:
        return "whatsapp", lead["phone"]
    if lead["instagram_handle"]:
        return "instagram_dm", lead["instagram_handle"]
    return None


def send_template(crm: C.CRM, dl: Deliverer, lead_id: str, template: str, cycle: str, *,
                  vars: dict, system_msg: bool = False) -> str:
    """Returns 'sent' | 'duplicate' | 'blocked_opt_out' | 'blocked_rate_limit' | 'no_channel' | 'failed'."""
    lead = crm.get(lead_id)
    if lead["status"] == C.OPTED_OUT and not system_msg:
        return "blocked_opt_out"
    if lead["messages_sent"] >= MAX_AUTOMATED_MESSAGES and not system_msg:
        crm.activity(lead_id, "rate_limited", {"template": template})
        return "blocked_rate_limit"
    ch = _channel(lead)
    if not ch:
        return "no_channel"
    key = f"{lead_id}:{template}:{cycle}"
    if crm.db.execute("SELECT 1 FROM outbox WHERE dedupe_key=?", (key,)).fetchone():
        return "duplicate"           # idempotent: same action never sent twice
    body = TEMPLATES[template].format(first_name=_first(lead["name"]),
                                      booking_url=os.getenv("BOOKING_URL", "https://cal.example.com/consult"),
                                      platform=os.getenv("MEETING_PLATFORM", "Google Meet"), **vars)
    for attempt in range(3):
        try:
            dl.send(ch[0], ch[1], body)
            crm.write(lambda: (crm.db.execute(
                "INSERT INTO outbox VALUES(?,?,?,?,?,?,?,?,?)",
                (uuid.uuid4().hex[:12], lead_id, key, ch[0], template, body, "sent", attempt + 1, C._now())),
                crm.db.execute("UPDATE leads SET messages_sent=messages_sent+? WHERE id=?",
                               (0 if system_msg else 1, lead_id)),
                crm._activity(lead_id, "message_sent", {"template": template, "channel": ch[0]})))
            return "sent"
        except DeliveryError as e:
            time.sleep(0.05 * 2 ** attempt)
            err = str(e)
    crm.enqueue_error("delivery", key, {"lead_id": lead_id, "template": template}, err)
    crm.activity(lead_id, "delivery_failed", {"template": template})
    return "failed"


def handover(crm: C.CRM, lead_id: str, reason: str, priority: str = "normal"):
    crm.write(lambda: (crm.db.execute("INSERT INTO handovers VALUES(?,?,?,?,?,?,?)",
                                      ("H-" + uuid.uuid4().hex[:8], lead_id, reason, priority, "open", None, C._now())),
                       crm.set_fields(lead_id, owner="sales-queue"),
                       crm.transition(lead_id, C.HANDED_OVER, reason)))


def act(crm: C.CRM, dl: Deliverer, lead_id: str, route: Route, ex, cycle: str, reason: str = "") -> str:
    service = SERVICE_LABEL[ex.service_category]
    if route == Route.OPT_OUT:
        crm.write(lambda: crm.transition(lead_id, C.OPTED_OUT, "lead requested opt-out"))
        send_template(crm, dl, lead_id, "opt_out_confirm_v1", "final", vars={}, system_msg=True)
        return "opted_out"
    if route == Route.HUMAN_REVIEW:
        handover(crm, lead_id, reason, "urgent" if "legal" in reason or "complaint" in reason else "normal")
        return "handover_created"
    if route == Route.BOOK_MEETING:
        r = send_template(crm, dl, lead_id, "book_meeting_v1", cycle, vars={"service": service})
        crm.write(lambda: crm.transition(lead_id, C.MEETING_REQUESTED, "hot lead"))
        if r != "sent":   # could not reach a hot lead automatically -> a human must
            handover(crm, lead_id, f"hot lead, invite {r}", "high")
        return f"meeting_invite:{r}"
    if route == Route.FOLLOW_UP:
        q = _question_for(ex)
        r = send_template(crm, dl, lead_id, "follow_up_v1", cycle, vars={"service": service, "question": q})
        crm.write(lambda: crm.transition(lead_id, C.FOLLOW_UP_SENT, "warm lead"))
        return f"follow_up:{r}"
    if route == Route.NURTURE:
        r = send_template(crm, dl, lead_id, "nurture_v1", cycle, vars={"service": service})
        crm.write(lambda: crm.transition(lead_id, C.NURTURE, "cold lead"))
        return f"nurture:{r}"
    if route == Route.PARK:
        crm.write(lambda: crm.transition(lead_id, C.PARKED, "spam/out of scope"))
        return "parked"
    return "none"


# Fixed question bank: questions are chosen by code from missing fields, never written by the LLM.
QUESTION_BANK = {"budget": "roughly what budget range you have in mind?",
                 "timeline": "by when you'd like this to go live?",
                 "decision_maker": "who else will be involved in the decision?",
                 "need": "a little more about what you'd like to build?"}


def _question_for(ex) -> str:
    for m in ex.missing_critical:
        if m in QUESTION_BANK:
            return QUESTION_BANK[m]
    return "a bit more about your goals for this project?"


def clarify(crm: C.CRM, dl: Deliverer, lead_id: str, ex, cycle: str) -> str:
    qs = [QUESTION_BANK[m] for m in ex.missing_critical if m in QUESTION_BANK][:2]
    if not qs:
        return "nothing_to_ask"
    qs = ["Could you share " + qs[0]] + (["Also, could you share " + qs[1]] if len(qs) > 1 else [])
    r = send_template(crm, dl, lead_id, "clarify_v1", cycle, vars={"questions": " ".join(qs)})
    if r == "sent":
        crm.write(lambda: (crm.db.execute("UPDATE leads SET clarify_count=clarify_count+1 WHERE id=?", (lead_id,)),
                           crm.transition(lead_id, C.QUALIFYING, "awaiting clarification")))
    return f"clarify:{r}"
