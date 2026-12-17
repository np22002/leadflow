# Workflow diagram

```mermaid
flowchart TD
    IG[Instagram webhook<br/>DM / comment / lead form] --> N
    WEB[Website form webhook] --> N
    N[capture.normalize<br/>NormalizedLead] -->|bad payload| EQ[(error_queue)]
    N --> ID{event_id seen?}
    ID -->|yes| ACK[ack, no-op<br/>ignored_duplicate_event]
    ID -->|no| UP[crm.upsert<br/>dedup on email / phone / IG handle]
    UP -->|write fails x3| EQ
    UP --> ST{lead status}
    ST -->|Opted-out| SUP[suppress + log]
    ST -->|Handed Over| OWN[attach to human owner]
    ST -->|other| GR[guardrails regex<br/>opt-out / sensitive / injection]
    GR -->|opt-out| OPT[Opted-out + confirmation]
    GR --> EX[LLM extraction<br/>Pydantic schema]
    EX -->|timeout: retry w/ backoff| EX
    EX -->|invalid JSON: repair x2| EX
    EX -->|all failed| RB[rules extractor fallback<br/>confidence -0.1]
    EX --> SC[scoring.py code rubric<br/>Hot/Warm/Cold + confidence + signals]
    RB --> SC
    SC --> RT{decide_route}
    RT -->|sensitive / hot+injection /<br/>hot w/o contact / low conf w/o contact| HO[Handover queue<br/>priority urgent/high/normal]
    RT -->|low conf + contact| CQ[clarifying question<br/>status Qualifying]
    CQ -->|reply| UP
    CQ -->|48h no reply: demote one band| RT2[follow-up / nurture]
    RT -->|Hot| BM[booking-link message<br/>Meet / Teams]
    RT -->|Warm| FU[templated follow-up]
    RT -->|Cold| NU[nurture or park]
    BM & FU & NU & CQ --> DL[Deliverer<br/>rate limit, opt-out check, outbox dedupe]
    DL -->|fail x3| EQ
    BM -->|undeliverable| HO
    SC -.-> AU[(audit_log: input masked, model,<br/>prompt+rubric version, output, decision, action)]
```

**Components**

| Module | Responsibility |
|---|---|
| `capture.py` | Channel adapters → `NormalizedLead`; phone/email/handle canonicalisation |
| `crm.py` | SQLite schema, status machine, dedup upsert, activities, audit, error queue, write retries |
| `guardrails.py` | Injection and sensitive-content regex, PII masking, prompt delimiting |
| `extract.py` | Claude extractor with retry, repair and fallback; offline rules extractor |
| `scoring.py` | Versioned rubric (weights, thresholds, hot override, confidence) |
| `pipeline.py` | Orchestration; `decide_route` (pure function); `on_no_reply` scheduler hook |
| `actions.py` | Templates, question bank, rate limit, delivery with retries, handovers |

**Human handover design.** A handover row (`handovers`) carries the reason, the priority and `status=open`. The lead owner becomes `sales-queue` and the status becomes `Handed Over`. Automation stops: new inbound messages are attached for the owner rather than auto-answered. A human closes the handover with an `outcome`, and that column is the hook for the feedback loop in the reflection doc.
