"""Orchestrator: capture -> idempotency -> dedup/store -> guardrails -> extract ->
score -> route -> act, with an audit row for every event.

Deliberately a plain, deterministic state machine rather than an autonomous
agent loop: the LLM is one bounded step (extraction); everything with business
consequences (score, route, status, messages) is code that can be tested.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass

from . import actions as A
from . import crm as C
from .capture import normalize
from .extract import extract
from .guardrails import detect_injection, detect_sensitive, mask_pii, remove_injection
from .schema import Extraction, Route, ScoreResult
PARK_INTENTS = {"spam", "out_of_scope", "job_or_student"}

from .scoring import REVIEW_BELOW, RUBRIC_VERSION, score_lead


@dataclass
class Outcome:
    event_id: str
    lead_id: str | None
    duplicate_event: bool
    merged: bool
    score: str | None
    confidence: float | None
    route: str
    action: str
    status: str | None
    extraction: dict | None
    latency_ms: float
    cost_usd: float
    model: str | None = None


def decide_route(ex: Extraction, sc: ScoreResult, sensitive: list[str], injection: bool,
                 has_contact: bool, clarify_count: int) -> tuple[Route, str]:
    """Pure function - the whole routing policy in one testable place."""
    if "opt_out" in sensitive:
        return Route.OPT_OUT, "opt-out requested"
    hard = [f for f in sensitive if f != "opt_out"]
    if hard:
        return Route.HUMAN_REVIEW, "sensitive: " + ",".join(hard)
    if sc.score == "Hot" and injection:
        return Route.HUMAN_REVIEW, "hot score on message containing instructions; verify before automation"
    if sc.score == "Hot":
        if not has_contact:
            return Route.HUMAN_REVIEW, "hot lead with no contact channel: a human must reach out"
        if sc.confidence < REVIEW_BELOW:
            return Route.HUMAN_REVIEW, "hot but low confidence (protect hot leads)"
        return Route.BOOK_MEETING, sc.reason
    if sc.confidence < REVIEW_BELOW:
        if has_contact and clarify_count < A.MAX_CLARIFY and ex.missing_critical:
            return Route.CLARIFY, "low confidence: ask clarifying questions"
        if not has_contact:
            return Route.HUMAN_REVIEW, "low confidence and no contact channel"
    if sc.score == "Warm":
        return Route.FOLLOW_UP, sc.reason
    if ex.intent in PARK_INTENTS:
        return Route.PARK, sc.reason
    return Route.NURTURE, sc.reason


def _merge(old: dict | None, new: Extraction) -> Extraction:
    """Combine what we knew with what the new message says (known beats unknown)."""
    if not old:
        return new
    o, n = Extraction.model_validate(old).model_dump(), new.model_dump()
    out = {}
    for k, v in n.items():
        if isinstance(v, list):
            out[k] = list(dict.fromkeys(o.get(k, []) + v)) if k != "missing_critical" else v
        else:
            out[k] = o.get(k) if v in (None, "unknown") else v
    keep_missing = [m for m in out["missing_critical"]
                    if not ((m == "budget" and out["budget_band"] != "unknown") or
                            (m == "timeline" and out["timeline_band"] != "unknown") or
                            (m == "decision_maker" and out["is_decision_maker"] is not None))]
    out["missing_critical"] = keep_missing
    out["clarifying_questions"] = out["clarifying_questions"][:2]
    if new.intent == "service_enquiry" and o.get("intent") in ("unknown", "browsing"):
        out["intent"] = "service_enquiry"
    return Extraction.model_validate(out)


def process(crm: C.CRM, dl: A.Deliverer, channel: str, payload: dict, extractor: str = "rules",
            rubric: str = RUBRIC_VERSION) -> Outcome:
    t0 = time.perf_counter()
    try:
        lead = normalize(channel, payload)
    except Exception as e:
        crm.enqueue_error("normalize", str(payload.get("id") or payload.get("submission_id")), payload, repr(e))
        return Outcome("?", None, False, False, None, None, "error", "normalize_failed", None, None, 0, 0)

    # Idempotency: a replayed webhook is acknowledged but does nothing.
    prior = crm.seen_event(lead.event_id)
    if prior:
        r = crm.get(prior)
        return Outcome(lead.event_id, prior, True, False, r["score"], r["confidence"], "none", "ignored_duplicate_event",
                       r["status"], json.loads(r["extracted"]) if r["extracted"] else None,
                       (time.perf_counter() - t0) * 1000, 0)

    lead_id, is_new = crm.upsert(lead)
    row = crm.get(lead_id)

    def finish(route, action, ex=None, sc=None, er=None):
        crm.write(lambda: (crm.mark_event(lead.event_id, lead_id), crm.audit(
            lead_id=lead_id, input_masked=mask_pii(lead.model_dump_json()),
            model=er.model if er else None, prompt_id=er.prompt_id if er else None,
            prompt_version=er.prompt_version if er else None, rubric_version=RUBRIC_VERSION,
            model_output=mask_pii(er.raw_output[:4000]) if er else None,
            decision=json.dumps({"score": sc.score, "confidence": sc.confidence, "reason": sc.reason,
                                 "route": route.value} if sc else {"route": route.value}),
            action=action, latency_ms=er.latency_ms if er else 0, cost_usd=er.cost_usd if er else 0,
            errors=json.dumps(er.errors) if er else None)))
        r = crm.get(lead_id)
        return Outcome(lead.event_id, lead_id, False, not is_new, sc.score if sc else r["score"],
                       sc.confidence if sc else r["confidence"], route.value, action, r["status"],
                       ex.model_dump() if ex else None, (time.perf_counter() - t0) * 1000,
                       er.cost_usd if er else 0, er.model if er else None)

    if row["status"] == C.OPTED_OUT:
        crm.activity(lead_id, "inbound_after_opt_out", {"event_id": lead.event_id})
        return finish(Route.NONE, "suppressed_opted_out")
    if row["status"] == C.HANDED_OVER:
        crm.activity(lead_id, "inbound_for_owner", {"event_id": lead.event_id, "msg": lead.message[:200]})
        return finish(Route.NONE, "attached_to_human_owner")

    sensitive_rx = detect_sensitive(lead.message)
    injection_rx = detect_injection(lead.message)
    if "opt_out" in sensitive_rx:     # never wait on an LLM to honour an opt-out
        A.act(crm, dl, lead_id, Route.OPT_OUT, Extraction(), "final")
        return finish(Route.OPT_OUT, "opted_out")

    crm.write(lambda: crm.transition(lead_id, C.QUALIFYING, "extracting"))
    # Injected spans are removed before ANY extraction (LLM or rules): the score is computed only
    # from the lead's genuine content. The original text is still kept in the audit log.
    ai_lead = lead.model_copy(update={"message": remove_injection(lead.message)}) if injection_rx else lead
    if injection_rx:
        crm.activity(lead_id, "injection_removed", {"kept_chars": len(ai_lead.message), "orig_chars": len(lead.message)})
    er = extract(ai_lead, extractor)
    ex = _merge(json.loads(row["extracted"]) if row["extracted"] else None, er.extraction)
    sensitive = sorted(set(sensitive_rx) | set(ex.sensitive_flags))
    injection = injection_rx or ex.injection_detected
    ex = ex.model_copy(update={"sensitive_flags": sensitive, "injection_detected": injection})

    current = crm.get(lead_id)
    sc = score_lead(ai_lead.model_copy(update={"email": current["email"], "phone": current["phone"],
                                            "instagram_handle": current["instagram_handle"],
                                            "company": current["company"]}), ex, er.fell_back, rubric)
    crm.write(lambda: (crm.set_fields(lead_id, extracted=ex.model_dump_json(), score=sc.score, points=sc.points,
                                      reason=sc.reason, confidence=sc.confidence, signals=json.dumps(sc.signals)),
                       crm.transition(lead_id, C.SCORED, sc.reason)))
    has_contact = bool(current["email"] or current["phone"] or current["instagram_handle"])
    route, why = decide_route(ex, sc, sensitive, injection, has_contact, current["clarify_count"])
    if route == Route.CLARIFY:
        action = A.clarify(crm, dl, lead_id, ex, cycle="clarify")
    else:
        action = A.act(crm, dl, lead_id, route, ex, cycle=sc.score, reason=why)
    return finish(route, action, ex, sc, er)


def on_no_reply(crm: C.CRM, dl: A.Deliverer, lead_id: str) -> Outcome:
    """Scheduler hook (e.g. 48h after a clarifying question): score conservatively, demoting one band."""
    t0 = time.perf_counter()
    r = crm.get(lead_id)
    if r["status"] != C.QUALIFYING:
        return Outcome("no_reply", lead_id, False, False, r["score"], r["confidence"], "none", "not_waiting",
                       r["status"], None, 0, 0)
    ex = Extraction.model_validate_json(r["extracted"])
    demoted = {"Hot": "Warm", "Warm": "Cold", "Cold": "Cold"}[r["score"]]
    sc = ScoreResult(score=demoted, points=r["points"], confidence=r["confidence"],
                     reason=f"No reply to clarification; conservatively {r['score']}->{demoted}",
                     signals=json.loads(r["signals"]))
    crm.write(lambda: (crm.set_fields(lead_id, score=sc.score, reason=sc.reason),
                       crm.transition(lead_id, C.SCORED, sc.reason)))
    route = Route.FOLLOW_UP if demoted == "Warm" else (Route.PARK if ex.intent in PARK_INTENTS else Route.NURTURE)
    action = A.act(crm, dl, lead_id, route, ex, cycle=sc.score + "-noreply", reason=sc.reason)
    crm.write(lambda: crm.audit(lead_id=lead_id, rubric_version=RUBRIC_VERSION, decision=json.dumps(
        {"score": sc.score, "route": route.value, "reason": sc.reason}), action=action))
    return Outcome("no_reply", lead_id, False, False, sc.score, sc.confidence, route.value, action,
                   crm.get(lead_id)["status"], ex.model_dump(), (time.perf_counter() - t0) * 1000, 0)
