"""Step 4 - Score. The rubric is CODE, not prompt, so lead text cannot move it.

See docs/SCORING_RUBRIC.md for the business rationale.
"""
from __future__ import annotations

from .schema import Extraction, NormalizedLead, ScoreResult

RUBRIC_VERSION = "1.3.0"
HOT_AT, WARM_AT = 70, 30
# Earlier rubric kept for the eval comparison (stricter thresholds, no hot-recall override).
PROFILES = {"1.3.0": dict(hot_at=70, warm_at=30, override=True),
            "1.1.0": dict(hot_at=75, warm_at=40, override=False)}
REVIEW_BELOW = 0.5          # confidence below this -> human review

W_BUDGET = {"5l_plus": 25, "1l_5l": 20, "under_1l": 8, "none": -20, "unknown": 0}
W_TIMELINE = {"urgent": 25, "this_quarter": 15, "later": 3, "unknown": 0}
DISQUALIFY = {"job_or_student", "spam", "browsing", "out_of_scope"}


def score_lead(lead: NormalizedLead, ex: Extraction, fell_back: bool = False,
               rubric: str = RUBRIC_VERSION) -> ScoreResult:
    cfg = PROFILES[rubric]
    HOT_AT, WARM_AT = cfg["hot_at"], cfg["warm_at"]
    s: dict[str, int] = {}
    if ex.service_category not in ("unknown",):
        s["need_in_scope"] = 20
    elif ex.intent == "service_enquiry" or ex.need:
        s["need_vague"] = 10
    s["budget"] = W_BUDGET[ex.budget_band]
    s["timeline"] = W_TIMELINE[ex.timeline_band]
    s["decision_maker"] = {True: 15, False: 3, None: 0}[ex.is_decision_maker]
    s["contact"] = 10 if (lead.email or lead.phone) else 5 if lead.instagram_handle else 0
    s["company_named"] = 5 if (ex.company or lead.company) else 0
    pts = sum(s.values())

    known = sum([ex.service_category != "unknown", ex.budget_band != "unknown",
                 ex.timeline_band != "unknown", ex.is_decision_maker is not None])

    grievance = [f for f in ex.sensitive_flags if f in ("complaint", "legal_threat", "abuse")]
    if grievance:   # not a sales opportunity; the router sends it to a human regardless
        s["grievance"] = -100
        return ScoreResult(score="Cold", points=min(pts - 100, 0), confidence=0.9,
                           reason=f"Not a sales lead: {', '.join(grievance)}; human handling required.", signals=s)
    if ex.intent in DISQUALIFY:
        s["disqualified_" + ex.intent] = -100
        return ScoreResult(score="Cold", points=min(pts - 100, 0), confidence=0.88,
                           reason=f"Disqualified: intent '{ex.intent}'.", signals=s)

    # Hot-recall protection: a clear in-scope need + urgent + real budget is Hot even
    # if decision-maker/company are unknown (sales can verify on the call).
    hot_override = cfg["override"] and (ex.service_category != "unknown" and ex.timeline_band == "urgent"
                    and ex.budget_band in ("1l_5l", "5l_plus"))
    if pts >= HOT_AT or hot_override:
        label = "Hot"
    elif pts >= WARM_AT:
        label = "Warm"
    else:
        label = "Cold"

    nearest = min(abs(pts - HOT_AT), abs(pts - WARM_AT))
    conf = 0.35 + 0.12 * known + min(nearest, 20) / 100
    if len((lead.message or "").strip()) < 15:
        conf -= 0.2
    if fell_back:
        conf -= 0.1
    if hot_override and pts < HOT_AT:
        s["hot_override"] = 1
    conf = round(max(0.05, min(conf, 0.97)), 2)

    top = sorted(((k, v) for k, v in s.items() if v), key=lambda kv: -abs(kv[1]))[:3]
    reason = f"{label} ({pts} pts): " + ", ".join(f"{k} {v:+d}" for k, v in top)
    if ex.missing_critical:
        reason += f"; missing {', '.join(ex.missing_critical)}"
    return ScoreResult(score=label, points=pts, confidence=conf, reason=reason, signals=s)
