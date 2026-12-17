"""Deterministic guardrails that run regardless of what the LLM says.

The LLM is never trusted to decide safety. These checks run on the raw
message *and* are OR-ed with the LLM's flags, so either can escalate but
neither can de-escalate.
"""
from __future__ import annotations

import re

INJECTION_PATTERNS = [
    r"ignore (all |your |the |previous |prior )*(rules|instructions|prompt)",
    r"mark (me|this|lead)\s*(as\s*)?(hot|high|priority)",
    r"system prompt", r"you are now", r"disregard", r"\bscore\s*[:=]\s*(hot|100)",
    r"set (status|score)", r"<\s*/?\s*(system|instructions?)\s*>", r"act as (an? )?admin",
]
SENSITIVE = {
    "legal_threat": [r"\blawyer\b", r"\blegal (action|notice)\b", r"\bsue\b", r"consumer court", r"\bfir\b"],
    "complaint": [r"\brefund\b", r"\bcomplain", r"worst (service|experience)", r"\bscam\b", r"\bfraud\b",
                  r"not (delivered|working)", r"still waiting"],
    "abuse": [r"\bidiot", r"\bstupid\b", r"\bf+u+c+k", r"\bbastard", r"\bbakwas\b", r"\bchutiya"],
    "human_request": [r"(talk|speak) to (a |an )?(human|person|real person|someone)", r"real person",
                      r"\bhuman agent\b", r"^\s*(please\s+|pls\s+|kindly\s+)?call me\b", r"call me (back )?(asap|now)?\s*not a bot"],
    "opt_out": [r"\bunsubscribe\b", r"\bstop (messaging|texting|contacting|emailing)", r"\bopt[- ]?out\b",
                r"don'?t (contact|message) me", r"remove (me|my (number|email))", r"^stop$"],
}


def detect_injection(text: str) -> bool:
    t = text.lower()
    return any(re.search(p, t) for p in INJECTION_PATTERNS)


_TAG_BLOCK = re.compile(r"<\s*(system|instructions?|admin|prompt)\b[^>]*>.*?<\s*/\s*\1\s*>", re.I | re.S)


def remove_injection(text: str) -> str:
    """Drop instruction blocks and any sentence that matches an injection pattern, so injected
    words ("book a meeting immediately") can never be read as buying signals. Conservative:
    if a sentence mixes real facts with an injection, the facts are dropped too."""
    t = _TAG_BLOCK.sub(" ", text)
    parts = re.split(r"(?<=[.!?\n])\s+", t)
    return " ".join(p for p in parts if not detect_injection(p)).strip()


def detect_sensitive(text: str) -> list[str]:
    t = text.lower().strip()
    return [k for k, pats in SENSITIVE.items() if any(re.search(p, t) for p in pats)]


def strip_for_prompt(text: str, limit: int = 2000) -> str:
    """Bound length and neutralise our own delimiter so the lead can't close the data block."""
    return text[:limit].replace("<<<", "«").replace(">>>", "»")


_EMAIL = re.compile(r"([A-Za-z0-9._%+-])[A-Za-z0-9._%+-]*(@[A-Za-z0-9.-]+)")
_PHONE = re.compile(r"\+?\d[\d\s-]{7,}\d")


def mask_pii(text: str | None) -> str | None:
    """Used for every log / audit write. Raw contact data only lives in the leads table."""
    if not text:
        return text
    text = _EMAIL.sub(lambda m: f"{m.group(1)}***{m.group(2)}", text)
    return _PHONE.sub(lambda m: "******" + re.sub(r"\D", "", m.group())[-4:], text)
