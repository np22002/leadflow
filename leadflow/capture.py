"""Step 1 - Capture: map channel-specific webhook payloads to NormalizedLead."""
from __future__ import annotations

from datetime import datetime, timezone

from .schema import NormalizedLead, Source


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_instagram(p: dict) -> NormalizedLead:
    """Meta-style webhook. Supports DM (messaging), comment and lead-form (leadgen) shapes."""
    kind = p.get("type", "dm")
    if kind == "lead_form":
        fields = {f["name"]: f["values"][0] for f in p.get("field_data", []) if f.get("values")}
        return NormalizedLead(
            event_id=p["id"], source=Source.INSTAGRAM_LEAD_FORM,
            name=fields.get("full_name"), email=fields.get("email"), phone=fields.get("phone_number"),
            company=fields.get("company_name"), instagram_handle=p.get("from", {}).get("username"),
            message=fields.get("message", ""), received_at=p.get("created_time", _now()))
    src = Source.INSTAGRAM_COMMENT if kind == "comment" else Source.INSTAGRAM_DM
    return NormalizedLead(
        event_id=p["id"], source=src,
        name=p.get("from", {}).get("name"), instagram_handle=p.get("from", {}).get("username"),
        message=p.get("text", ""), received_at=p.get("timestamp", _now()))


def normalize_website(p: dict) -> NormalizedLead:
    f = p.get("form", {})
    return NormalizedLead(
        event_id=p["submission_id"], source=Source.WEBSITE_FORM,
        name=f.get("name"), email=f.get("email"), phone=f.get("phone"),
        company=f.get("company"), instagram_handle=f.get("instagram"), message=f.get("message", ""),
        received_at=p.get("submitted_at", _now()))


def normalize(channel: str, payload: dict) -> NormalizedLead:
    if channel == "instagram":
        return normalize_instagram(payload)
    if channel == "website":
        return normalize_website(payload)
    raise ValueError(f"unknown channel {channel}")
