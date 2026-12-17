"""Glue between the live demo page (index.html) and the unmodified leadflow package.

The page loads this file and leadflow/*.py into Pyodide and calls these functions;
every result is produced by the same pipeline code the eval and tests use.
"""
import json
import os

from leadflow import actions as A
from leadflow.capture import normalize
from leadflow.crm import CRM
from leadflow.guardrails import detect_injection, detect_sensitive, remove_injection
from leadflow.pipeline import on_no_reply, process

DB = "/tmp/leadflow_demo.db"
_S = {}


def reset():
    if "crm" in _S:
        _S["crm"].db.close()
    if os.path.exists(DB):
        os.remove(DB)
    _S["crm"], _S["dl"] = CRM(DB), A.Deliverer()
    return "ok"


def _env():
    if "crm" not in _S:
        reset()
    return _S["crm"], _S["dl"]


def _rows(crm, sql, *args):
    return [dict(r) for r in crm.db.execute(sql, args)]


def _snapshot(crm, dl, outcome, sent_before, audit_before, normalized, guard):
    lead = dict(crm.get(outcome.lead_id)) if outcome.lead_id else None
    if lead:
        for k in ("sources", "signals", "extracted"):
            lead[k] = json.loads(lead[k]) if lead.get(k) else None
    return {
        "outcome": outcome.__dict__,
        "normalized": normalized,
        "guardrails": guard,
        "lead": lead,
        "messages": dl.sent[sent_before:],
        "history": crm.history(outcome.lead_id) if outcome.lead_id else [],
        "handovers": _rows(crm, "SELECT * FROM handovers WHERE lead_id=?", outcome.lead_id),
        "audit": _rows(crm, "SELECT * FROM audit_log WHERE id>? AND lead_id=?", audit_before, outcome.lead_id),
        "crm": _rows(crm, "SELECT id, sources, name, score, points, confidence, status, owner, messages_sent "
                          "FROM leads ORDER BY created_at"),
        "errors": _rows(crm, "SELECT stage, error FROM error_queue"),
    }


def run(channel, payload_json):
    crm, dl = _env()
    payload = json.loads(payload_json)
    sent_before = len(dl.sent)
    audit_before = crm.db.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0]
    try:
        normalized = normalize(channel, payload).model_dump(mode="json")
    except Exception as e:  # shown on the page; the pipeline itself routes this to the error queue
        normalized = {"error": repr(e)}
    msg = normalized.get("message") or ""
    inj = detect_injection(msg)
    guard = {"injection_detected": inj, "sensitive_flags": detect_sensitive(msg),
             "text_for_extraction": remove_injection(msg) if inj else msg}
    o = process(crm, dl, channel, payload)
    if not o.lead_id:
        return json.dumps({"outcome": o.__dict__, "normalized": normalized, "guardrails": guard,
                           "errors": _rows(crm, "SELECT stage, error FROM error_queue")}, default=str)
    return json.dumps(_snapshot(crm, dl, o, sent_before, audit_before, normalized, guard), default=str)


def no_reply(lead_id):
    crm, dl = _env()
    sent_before = len(dl.sent)
    audit_before = crm.db.execute("SELECT COALESCE(MAX(id), 0) FROM audit_log").fetchone()[0]
    o = on_no_reply(crm, dl, lead_id)
    return json.dumps(_snapshot(crm, dl, o, sent_before, audit_before, None, None), default=str)
