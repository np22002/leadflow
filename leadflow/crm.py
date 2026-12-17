"""Step 3 - Store: SQLite CRM with de-duplication, idempotency, status machine,
activity history, audit log and error queue. (Swap for Supabase/Postgres by
changing the connection; the SQL is portable.)
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .guardrails import mask_pii
from .schema import NormalizedLead

# ------------------------------------------------------------- status machine
NEW, QUALIFYING, SCORED = "New", "Qualifying", "Scored"
FOLLOW_UP_SENT, MEETING_REQUESTED = "Follow-up Sent", "Meeting Requested"
NURTURE, PARKED, HANDED_OVER = "Nurture", "Parked", "Handed Over"
CLOSED, OPTED_OUT = "Closed", "Opted-out"

TRANSITIONS: dict[str, set[str]] = {
    NEW: {QUALIFYING, SCORED, HANDED_OVER, OPTED_OUT},
    QUALIFYING: {SCORED, HANDED_OVER, OPTED_OUT},
    SCORED: {MEETING_REQUESTED, FOLLOW_UP_SENT, NURTURE, PARKED, HANDED_OVER, QUALIFYING, OPTED_OUT},
    MEETING_REQUESTED: {HANDED_OVER, FOLLOW_UP_SENT, CLOSED, OPTED_OUT, QUALIFYING},
    FOLLOW_UP_SENT: {QUALIFYING, MEETING_REQUESTED, HANDED_OVER, NURTURE, CLOSED, OPTED_OUT},
    NURTURE: {QUALIFYING, HANDED_OVER, CLOSED, OPTED_OUT},
    PARKED: {QUALIFYING, HANDED_OVER, CLOSED, OPTED_OUT},
    HANDED_OVER: {CLOSED, OPTED_OUT, QUALIFYING},   # human may send back into the flow
    CLOSED: {QUALIFYING, OPTED_OUT},                 # re-opened by a new enquiry
    OPTED_OUT: set(),                                # terminal: never contacted again
}


class InvalidTransition(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


SCHEMA = """
CREATE TABLE IF NOT EXISTS leads(
  id TEXT PRIMARY KEY, source TEXT, sources TEXT, name TEXT, email TEXT, phone TEXT, instagram_handle TEXT,
  company TEXT, extracted TEXT, score TEXT, points INT, reason TEXT, confidence REAL, signals TEXT,
  status TEXT, owner TEXT, messages_sent INT DEFAULT 0, clarify_count INT DEFAULT 0,
  created_at TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS ix_email ON leads(email);
CREATE INDEX IF NOT EXISTS ix_phone ON leads(phone);
CREATE INDEX IF NOT EXISTS ix_ig ON leads(instagram_handle);
CREATE TABLE IF NOT EXISTS processed_events(event_id TEXT PRIMARY KEY, lead_id TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS activities(id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id TEXT, at TEXT,
  kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS outbox(id TEXT PRIMARY KEY, lead_id TEXT, dedupe_key TEXT UNIQUE, channel TEXT,
  template TEXT, body TEXT, status TEXT, attempts INT, at TEXT);
CREATE TABLE IF NOT EXISTS handovers(id TEXT PRIMARY KEY, lead_id TEXT, reason TEXT, priority TEXT,
  status TEXT, outcome TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS audit_log(id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id TEXT, at TEXT,
  input_masked TEXT, model TEXT, prompt_id TEXT, prompt_version TEXT, rubric_version TEXT,
  model_output TEXT, decision TEXT, action TEXT, latency_ms REAL, cost_usd REAL, errors TEXT);
CREATE TABLE IF NOT EXISTS error_queue(id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, stage TEXT,
  event_id TEXT, payload TEXT, error TEXT, retries INT DEFAULT 0, resolved INT DEFAULT 0);
"""


class CRM:
    def __init__(self, path: str | None = None, fail_writes: int = 0):
        self.path = path or os.getenv("LEADFLOW_DB", "leadflow.db")
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._fail_writes = fail_writes        # chaos hook for tests: fail next N writes
        self.dead_letter = Path(os.getenv("LEADFLOW_DEADLETTER", "dead_letter.jsonl"))

    # ------------------------------------------------------------ write helper
    def write(self, fn, *, retries: int = 3, stage: str = "crm_write", event_id: str = ""):
        """Retry a transactional write with backoff; on exhaustion -> error queue (or dead-letter file)."""
        last = None
        for i in range(retries):
            try:
                if self._fail_writes > 0:
                    self._fail_writes -= 1
                    raise sqlite3.OperationalError("simulated CRM write failure")
                with self.db:
                    return fn()
            except sqlite3.IntegrityError:
                raise
            except sqlite3.Error as e:
                last = e
                time.sleep(0.05 * 2 ** i)
        self.enqueue_error(stage, event_id, {}, repr(last))
        raise RuntimeError(f"{stage} failed after {retries} retries: {last}")

    def enqueue_error(self, stage: str, event_id: str, payload: dict, error: str):
        rec = (_now(), stage, event_id, mask_pii(json.dumps(payload, default=str)), error[:500])
        try:
            with self.db:
                self.db.execute("INSERT INTO error_queue(at,stage,event_id,payload,error) VALUES(?,?,?,?,?)", rec)
        except sqlite3.Error:
            with self.dead_letter.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")

    # ------------------------------------------------------------ idempotency
    def seen_event(self, event_id: str) -> str | None:
        r = self.db.execute("SELECT lead_id FROM processed_events WHERE event_id=?", (event_id,)).fetchone()
        return r["lead_id"] if r else None

    def mark_event(self, event_id: str, lead_id: str):
        self.db.execute("INSERT OR IGNORE INTO processed_events VALUES(?,?,?)", (event_id, lead_id, _now()))

    # ------------------------------------------------------------ dedup / upsert
    def find_match(self, lead: NormalizedLead):
        for col in ("email", "phone", "instagram_handle"):
            v = getattr(lead, col)
            if v:
                r = self.db.execute(f"SELECT * FROM leads WHERE {col}=?", (v,)).fetchone()
                if r:
                    return r
        return None

    def upsert(self, lead: NormalizedLead) -> tuple[str, bool]:
        """Return (lead_id, is_new). Merges identifiers so later channels link up."""
        def tx():
            m = self.find_match(lead)
            if m:
                srcs = set(json.loads(m["sources"])) | {lead.source.value}
                self.db.execute(
                    "UPDATE leads SET name=COALESCE(name,?), email=COALESCE(email,?), phone=COALESCE(phone,?),"
                    " instagram_handle=COALESCE(instagram_handle,?), company=COALESCE(company,?), sources=?,"
                    " updated_at=? WHERE id=?",
                    (lead.name, lead.email, lead.phone, lead.instagram_handle, lead.company,
                     json.dumps(sorted(srcs)), _now(), m["id"]))
                self._activity(m["id"], "merged", {"source": lead.source.value, "event_id": lead.event_id})
                return m["id"], False
            lid = "L-" + uuid.uuid4().hex[:10]
            self.db.execute(
                "INSERT INTO leads(id,source,sources,name,email,phone,instagram_handle,company,status,owner,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (lid, lead.source.value, json.dumps([lead.source.value]), lead.name, lead.email, lead.phone,
                 lead.instagram_handle, lead.company, NEW, "ai-agent", _now(), _now()))
            self._activity(lid, "created", {"source": lead.source.value, "event_id": lead.event_id})
            return lid, True
        return self.write(tx, event_id=lead.event_id)

    # ------------------------------------------------------------ status
    def get(self, lead_id: str):
        return self.db.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()

    def transition(self, lead_id: str, new: str, why: str = ""):
        cur = self.get(lead_id)["status"]
        if cur == new:
            return
        if new not in TRANSITIONS[cur]:
            raise InvalidTransition(f"{cur} -> {new}")
        self.db.execute("UPDATE leads SET status=?, updated_at=? WHERE id=?", (new, _now(), lead_id))
        self._activity(lead_id, "status", {"from": cur, "to": new, "why": why})

    def set_fields(self, lead_id: str, **kw):
        cols = ", ".join(f"{k}=?" for k in kw)
        self.db.execute(f"UPDATE leads SET {cols}, updated_at=? WHERE id=?", (*kw.values(), _now(), lead_id))

    def _activity(self, lead_id: str, kind: str, detail: dict):
        self.db.execute("INSERT INTO activities(lead_id,at,kind,detail) VALUES(?,?,?,?)",
                        (lead_id, _now(), kind, mask_pii(json.dumps(detail, ensure_ascii=False))))

    def activity(self, lead_id, kind, detail):
        self.write(lambda: self._activity(lead_id, kind, detail))

    def audit(self, **row):
        row.setdefault("at", _now())
        cols = ",".join(row)
        self.db.execute(f"INSERT INTO audit_log({cols}) VALUES({','.join('?' * len(row))})", tuple(row.values()))

    def history(self, lead_id: str):
        return [dict(r) for r in self.db.execute("SELECT at,kind,detail FROM activities WHERE lead_id=? ORDER BY id",
                                                 (lead_id,))]
