"""Step 2 - Qualify: schema-validated extraction with retry, repair and fallback.

Extractors:
  rules            - deterministic offline extractor (no API key needed; also the fallback)
  claude:<prompt>  - Anthropic model (LEADFLOW_MODEL, default claude-haiku-5-5) with a prompt variant
"""
from __future__ import annotations

import difflib
import json
import os
import re
import time
from dataclasses import dataclass, field

from pydantic import ValidationError

from . import prompts
from .guardrails import strip_for_prompt
from .schema import Extraction, NormalizedLead

# USD per million tokens (input, output) - used only for cost reporting.
PRICES = {"claude-haiku-5-5": (1.0, 5.0), "claude-sonnet-5-5": (3.0, 15.0)}


@dataclass
class ExtractResult:
    extraction: Extraction
    model: str
    prompt_id: str
    prompt_version: str
    raw_output: str
    attempts: int
    latency_ms: float
    cost_usd: float = 0.0
    fell_back: bool = False
    errors: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- rules extractor
_NUM = r"(\d+(?:\.\d+)?)"


def _budget(t: str):
    t = t.replace(",", "")
    # ranges ("3-5 lakh", "3 to 4 lakhs"): score on the LOWER bound - conservative
    t = re.sub(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*\d+(?:\.\d+)?\s*(l|lakh|lakhs|lac|lacs|k)\b", r"\1 \2", t)
    m = re.search(_NUM + r"\s*(cr|crore)", t)
    if m:
        return "5l_plus", m.group(0)
    m = re.search(r"(?:rs\.?|inr|₹)?\s*" + _NUM + r"\s*(l|lakh|lakhs|lac|lacs)\b", t)
    if m:
        v = float(m.group(1))
        return ("under_1l" if v < 1 else "1l_5l" if v < 5 else "5l_plus"), m.group(0).strip()
    m = re.search(r"(\$|usd)\s*" + _NUM + r"\s*(k)?", t) or re.search(_NUM + r"\s*(k)?\s*(usd|dollars)", t)
    if m:
        nums = [g for g in m.groups() if g and re.fullmatch(_NUM, g)]
        v = float(nums[0]) * (1000 if "k" in m.group(0) else 1)
        inr = v * 85
        return ("under_1l" if inr < 1e5 else "1l_5l" if inr < 5e5 else "5l_plus"), m.group(0).strip()
    m = re.search(r"(?:rs\.?|inr|₹)\s*" + _NUM + r"\s*(k)?", t) or re.search(_NUM + r"\s*k\b", t)
    if m:
        v = float(m.group(1)) * (1000 if "k" in m.group(0).lower() else 1)
        return ("under_1l" if v < 1e5 else "1l_5l" if v < 5e5 else "5l_plus"), m.group(0).strip()
    if re.search(r"no budget|zero budget|free of cost|for free|unpaid", t):
        return "none", "no budget"
    if re.search(r"budget (is )?(flexible|tbd|not (fixed|decided))|not sure (about|of) (the )?budget", t):
        return "unknown", "budget undecided"
    return "unknown", None


def _timeline(t: str):
    pats = [("urgent", r"asap|urgent|tomorrow|immediately|this week|next week|within (a|one|1|2|two) (week|weeks)|"
                       r"in (a|one|1|2|two|3|three) weeks?|by (the )?end of (this|the) month|this month|jaldi|turant|"
                       r"go live (by|before)|launch (by|before|on) .{0,25}\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|"
                       r"within (15|10|20|30) days|in (15|10|20|30) days"),
            ("this_quarter", r"next month|next quarter|(1|2|3|one|two|three)\s*(-|to)?\s*(2|3)?\s*months|this quarter|q[1-4]|"
                             r"within (6|8|10|12) weeks|before (diwali|new year)"),
            ("later", r"next year|someday|no rush|not urgent|in future|later this year|6 months|maybe later|"
                      r"sometime|eventually|no timeline")]
    for band, p in pats:
        m = re.search(p, t)
        if m:
            return band, m.group(0)
    return "unknown", None


CATS = [("ai_automation", r"\bai\b|chatbot|automation|automate|llm|gpt|agent|whatsapp bot|ml model"),
        ("mobile_app", r"mobile app|android|\bios\b|flutter|react native"),
        ("web_app", r"website|web app|webapp|portal|e-?commerce|shopify|saas|crm|\bsite\b"),
        ("data_analytics", r"analytics|power bi|tableau|data pipeline|reporting|dashboard"),
        ("cloud_devops", r"\baws\b|azure|gcp|cloud|devops|kubernetes|migration|servers?\b"),
        ("mobile_app", r"\bapps?\b|application")]


# Typo tolerance: snap near-miss words onto a small vocabulary of signal words.
VOCAB = ["urgent", "urgently", "tomorrow", "business", "chatbot", "budget", "immediately", "website",
         "application", "development", "automation", "founder", "owner", "dashboard", "quotation"]


def _fix_typos(t: str) -> str:
    out = []
    for w in re.findall(r"\w+|\W+", t):
        if w.isalpha() and len(w) >= 5 and w not in VOCAB:
            m = difflib.get_close_matches(w, VOCAB, n=1, cutoff=0.8)
            w = m[0] if m else w
        out.append(w)
    return "".join(out)


def rules_extract(lead: NormalizedLead) -> Extraction:
    t = _fix_typos((lead.message or "").lower())
    budget_band, budget_text = _budget(t)
    timeline_band, timeline_text = _timeline(t)
    cat = next((c for c, p in CATS if re.search(p, t)), "unknown")

    dm = None
    if re.search(r"\b(founder|co-?founder|ceo|cto|owner|director|md\b|managing director|partner|proprietor)|"
                 r"i run|i own|my (company|startup|business|clinic|firm|store|shop|restaurant|agency)|"
                 r"meri company|mera business|apna business", t):
        dm = True
    if re.search(r"(ask|check with|approval from|confirm with) (my )?(boss|manager|management|team lead)|"
                 r"not the decision|my boss", t):
        dm = False

    intent = "service_enquiry" if (cat != "unknown" or re.search(r"quote|proposal|build|develop|need help", t)) else "unknown"
    if re.search(r"\b(student|internship|intern|college project|final year|fresher|job opening|hiring\?|resume|cv)\b", t):
        intent = "job_or_student"
    if re.search(r"just (browsing|looking|checking)|only exploring|curious|window shopping", t):
        intent = "browsing"
    if re.search(r"followers|crypto|bitcoin|seo services|backlinks|we offer|guest post|earn \$|click here|promo|"
                 r"dm for collab|investment opportunity|lottery", t):
        intent = "spam"
    if re.search(r"wedding|photograph|printing|visiting card|laptop repair|mobile repair|tattoo|catering|tiles", t):
        intent = "out_of_scope"

    loc = re.search(r"\b(bangalore|bengaluru|mumbai|delhi|pune|hyderabad|chennai|kolkata|noida|gurgaon|gurugram|"
                    r"ahmedabad|jaipur|kochi|dubai|singapore|london|usa|uk)\b", t)
    missing = []
    if intent in ("service_enquiry", "unknown"):
        if cat == "unknown" and not re.search(r"build|develop", t):
            missing.append("need")
        if budget_band == "unknown":
            missing.append("budget")
        if timeline_band == "unknown":
            missing.append("timeline")
        if dm is None:
            missing.append("decision_maker")
    if not (lead.email or lead.phone or lead.instagram_handle):
        missing.append("contact")
    qmap = {"need": "Could you share a little more about what you'd like us to build?",
            "budget": "Do you have an approximate budget range in mind for this project?",
            "timeline": "By when would you ideally like this to go live?",
            "decision_maker": "Will anyone else be involved in deciding on this project?"}
    qs = [qmap[m] for m in missing if m in qmap][:2]

    need_text = None
    if cat != "unknown" or intent == "service_enquiry":
        need_text = (lead.message or "")[:140]
    return Extraction(
        need=need_text, service_category=cat, budget_band=budget_band, budget_text=budget_text,
        timeline_band=timeline_band, timeline_text=timeline_text, is_decision_maker=dm,
        company=lead.company, location=loc.group(1) if loc else None, intent=intent,
        sensitive_flags=[],
        language="hi-en" if re.search(r"\b(hai|chahiye|karna|kya|mujhe|hum|aap|bhai|ji)\b", t) else "en",
        missing_critical=missing, clarifying_questions=qs)


# ---------------------------------------------------------------- LLM extractor
class LLMError(Exception):
    pass


def _parse(raw: str) -> Extraction:
    m = re.search(r"\{.*\}", raw, re.S)
    if not m:
        raise ValueError("no JSON object found")
    return Extraction.model_validate(json.loads(m.group(0)))


def _call_claude(model: str, system: str, messages: list, timeout: float):
    import anthropic  # imported lazily so the offline path needs no SDK
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"], timeout=timeout, max_retries=0)
    r = client.messages.create(model=model, max_tokens=800, temperature=0, system=system, messages=messages)
    text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
    pin, pout = PRICES.get(model, (1.0, 5.0))
    return text, (r.usage.input_tokens * pin + r.usage.output_tokens * pout) / 1e6


def llm_extract(lead: NormalizedLead, prompt_id: str = "extract_v2", model: str | None = None,
                max_repairs: int = 2, transport_retries: int = 3, timeout: float = 20.0,
                call=None) -> ExtractResult:
    """Retry transient errors with backoff; repair schema errors by feeding back the validation error;
    fall back to the rules extractor if everything fails (recorded in the audit log)."""
    model = model or os.getenv("LEADFLOW_MODEL", "claude-haiku-5-5")
    call = call or _call_claude
    p = prompts.PROMPTS[prompt_id]
    system = p["system"].format(schema=prompts.SCHEMA_JSON)
    contact = [k for k in ("email", "phone", "instagram_handle") if getattr(lead, k)]
    messages = [{"role": "user", "content": prompts.USER_TEMPLATE.format(
        source=lead.source.value, contact_fields=contact or "none", message=strip_for_prompt(lead.message))}]
    t0, cost, attempts, errors, raw = time.perf_counter(), 0.0, 0, [], ""
    for repair in range(max_repairs + 1):
        for attempt in range(transport_retries):
            attempts += 1
            try:
                raw, c = call(model, system, messages, timeout)
                cost += c
                break
            except Exception as e:  # timeout / 429 / 5xx
                errors.append(f"transport:{type(e).__name__}")
                time.sleep(min(0.5 * 2 ** attempt, 4))
        else:
            break  # transport exhausted -> fallback
        try:
            ex = _parse(raw)
            return ExtractResult(ex, model, prompt_id, p["version"], raw, attempts,
                                 (time.perf_counter() - t0) * 1000, cost, False, errors)
        except (ValueError, ValidationError, json.JSONDecodeError) as e:
            errors.append(f"schema:{str(e)[:120]}")
            messages = messages + [{"role": "assistant", "content": raw},
                                   {"role": "user", "content": prompts.REPAIR_TEMPLATE.format(error=str(e)[:500], bad=raw[:1500])}]
    ex = rules_extract(lead)
    return ExtractResult(ex, f"rules(fallback from {model})", prompt_id, p["version"], raw, attempts,
                         (time.perf_counter() - t0) * 1000, cost, True, errors)


def extract(lead: NormalizedLead, extractor: str = "rules") -> ExtractResult:
    if extractor == "rules":
        t0 = time.perf_counter()
        ex = rules_extract(lead)
        return ExtractResult(ex, "rules", "rules", "1.4.0", ex.model_dump_json(), 1,
                             (time.perf_counter() - t0) * 1000)
    if extractor.startswith("claude:"):
        return llm_extract(lead, prompt_id=extractor.split(":", 1)[1])
    raise ValueError(extractor)
