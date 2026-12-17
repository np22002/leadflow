"""Pydantic schemas: the single source of truth for lead data shapes."""
from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator


class Source(str, Enum):
    INSTAGRAM_DM = "instagram_dm"
    INSTAGRAM_COMMENT = "instagram_comment"
    INSTAGRAM_LEAD_FORM = "instagram_lead_form"
    WEBSITE_FORM = "website_form"


class NormalizedLead(BaseModel):
    """Every channel is mapped to this one schema before any AI touches it."""
    event_id: str                      # idempotency key (webhook delivery id)
    source: Source
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    instagram_handle: Optional[str] = None
    company: Optional[str] = None
    message: str = ""
    received_at: str

    @field_validator("email")
    @classmethod
    def _lower_email(cls, v):
        return v.strip().lower() if v else v

    @field_validator("phone")
    @classmethod
    def _digits_phone(cls, v):
        if not v:
            return v
        digits = "".join(c for c in v if c.isdigit())
        return digits[-10:] if len(digits) >= 10 else (digits or None)

    @field_validator("instagram_handle")
    @classmethod
    def _handle(cls, v):
        return v.strip().lstrip("@").lower() if v else v


BudgetBand = Literal["none", "under_1l", "1l_5l", "5l_plus", "unknown"]
TimelineBand = Literal["urgent", "this_quarter", "later", "unknown"]
Intent = Literal["service_enquiry", "job_or_student", "spam", "browsing", "out_of_scope",
                 "complaint", "opt_out", "unknown"]


class Extraction(BaseModel):
    """Structured output the LLM must return. Validated; repaired on failure."""
    need: Optional[str] = Field(None, description="Short description of what they want built/done")
    service_category: Literal["web_app", "mobile_app", "ai_automation", "cloud_devops",
                              "data_analytics", "other", "unknown"] = "unknown"
    budget_band: BudgetBand = "unknown"
    budget_text: Optional[str] = None
    timeline_band: TimelineBand = "unknown"
    timeline_text: Optional[str] = None
    is_decision_maker: Optional[bool] = None
    role: Optional[str] = None
    company: Optional[str] = None
    location: Optional[str] = None
    intent: Intent = "unknown"
    language: str = "en"
    sensitive_flags: list[Literal["complaint", "legal_threat", "abuse", "human_request", "opt_out"]] = []
    injection_detected: bool = False
    missing_critical: list[Literal["need", "budget", "timeline", "decision_maker", "contact"]] = []
    clarifying_questions: list[str] = Field(default_factory=list, max_length=2)


class ScoreResult(BaseModel):
    score: Literal["Hot", "Warm", "Cold"]
    points: int
    confidence: float = Field(ge=0, le=1)
    reason: str
    signals: dict[str, int]


class Route(str, Enum):
    BOOK_MEETING = "book_meeting"
    FOLLOW_UP = "follow_up"
    NURTURE = "nurture"
    PARK = "park"
    CLARIFY = "clarify"
    HUMAN_REVIEW = "human_review"
    OPT_OUT = "opt_out"
    NONE = "none"
