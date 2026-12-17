# LeadFlow: agentic lead capture, qualification, scoring and routing

LeadFlow takes enquiries from **Instagram** (DM, comment, lead form) and **website forms**. It turns each one into a single schema and extracts the qualification facts with a schema-validated LLM step. Then it stores the lead in a de-duplicated CRM, scores it **Hot / Warm / Cold** with a rubric written in code, and acts: it books a meeting, sends a follow-up, nurtures, parks, or **hands the lead to a human**.

**Live demo: https://np22002.github.io/leadflow/**. It shows one hot, one warm, one cold and one adversarial lead end to end, plus a custom-lead box. The page runs this repository's unmodified `leadflow/*.py` in the browser via Pyodide, so there is no server and no data leaves the browser.

```
python -m pip install -r requirements.txt
python -m leadflow.cli demo                 # hot, warm, cold, adversarial and replayed-webhook leads, end to end
python eval/run_eval.py                     # 39-case labelled eval -> eval/results.json + eval/report.md
python tests/test_reliability.py            # 15 reliability/guardrail tests (also: python -m pytest -q)
```

With an Anthropic key, the LLM extractor and the prompt-variant comparison run too:

```
cp .env.example .env   # set ANTHROPIC_API_KEY, then export it in your shell
LEADFLOW_EXTRACTOR=claude:extract_v2 python -m leadflow.cli demo
python eval/run_eval.py --llm               # adds claude extract_v1 vs extract_v2 rows
```

Webhook server (simulated Instagram/website delivery):

```
python -m leadflow.cli serve --port 8000
curl -X POST localhost:8000/webhook/website -d '{"submission_id":"s1","form":{"name":"Asha","email":"a@x.example","message":"Founder here, need a web app, budget 6 lakh, ASAP"}}'
python -m leadflow.cli leads | show <lead_id> | handovers | errors
```

## Deliverables map

| # | Deliverable | Where |
|---|---|---|
| 1 | Code + README | this repo |
| 2 | Workflow diagram | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| 3 | Prompt pack (versioned) | [leadflow/prompts.py](leadflow/prompts.py), [leadflow/schema.py](leadflow/schema.py), [docs/PROMPTS.md](docs/PROMPTS.md) |
| 4 | Scoring rubric | [docs/SCORING_RUBRIC.md](docs/SCORING_RUBRIC.md) |
| 5 | Evaluation report | [docs/EVALUATION.md](docs/EVALUATION.md) (narrative), [eval/report.md](eval/report.md) (generated) |
| 6 | Mini PRD | [docs/PRD.md](docs/PRD.md) |
| 7 | Live demo (hot, warm, cold, adversarial end to end) | https://np22002.github.io/leadflow/ ([index.html](index.html), [web/](web/)); video script in [docs/DEMO_SCRIPT.md](docs/DEMO_SCRIPT.md) |
| 8 | Reflection | [docs/REFLECTION.md](docs/REFLECTION.md) |

## Architecture in one paragraph

`capture.py` turns each channel payload into a `NormalizedLead`. `pipeline.py` then runs a **deterministic orchestrator**: idempotency check → de-dup/upsert (`crm.py`) → regex guardrails → **LLM extraction** (`extract.py`, the only AI step) → **code rubric** (`scoring.py`) → **pure routing function** (`decide_route`) → **templated actions** (`actions.py`). Every event writes an audit row with the masked input, model, prompt version, rubric version, raw model output, decision and action.

### Why AI here and code there

| Concern | Who decides | Why |
|---|---|---|
| Understanding messy, multilingual text | LLM, constrained to a Pydantic schema | Only an LLM generalises to Hinglish, typos and rambling messages |
| Score, routing, status, rate limits, opt-out | Code | Must be testable and auditable, and immune to prompt injection |
| Outbound message wording | Approved templates, slot-filled from enums | Messages can't invent prices, availability or commitments |
| Sensitive / opt-out detection | Code regex **OR** LLM flag | Either can escalate; neither can de-escalate |

## Stack and justification

- **Python 3.11+, Pydantic v2.** Pydantic gives JSON-Schema validation and the schema we send to the model, with no framework lock-in.
- **Anthropic Claude (`claude-haiku-5-5` by default).** It is cheap and fast for extraction. Set `LEADFLOW_MODEL=claude-sonnet-5-5` for harder traffic. The provider is a single function, so it can be swapped.
- **SQLite** as the CRM, with portable SQL. Moving to **Supabase/Postgres** means changing the connection; indexes on email, phone and handle carry over. I chose SQLite so reviewers can run it with zero setup.
- **No agent framework.** The workflow is a fixed pipeline with one LLM step. LangGraph or CrewAI would add indirection without adding capability. The orchestrator is about 150 readable lines with a pure routing function.
- **Simulated delivery.** Outbound messages are logged to an `outbox` table and printed. I made this choice because real WhatsApp/Instagram sending needs business verification, and simulation makes the eval deterministic. The `Deliverer` class is the single seam where a real provider (SES, WhatsApp Cloud API sandbox, Telegram) plugs in.
- **Meeting booking.** Hot leads get a templated invite with `BOOKING_URL`, a Google Calendar appointment schedule or Microsoft Bookings page that creates the Meet or Teams link itself. The bot never proposes times, so it cannot invent availability.

## Status flow (enforced in `crm.TRANSITIONS`; invalid moves raise `InvalidTransition`)

`New → Qualifying → Scored → {Meeting Requested | Follow-up Sent | Nurture | Parked | Handed Over} → Closed`.
`Opted-out` is reachable from any state and is terminal. `Scored → Qualifying` happens when a clarifying question is sent.

## Assumptions (where the brief is open)

| Topic | Decision | Defence |
|---|---|---|
| Thresholds | Hot ≥ 70, Warm ≥ 30 points out of 100. Hot override: clear in-scope need + urgent + ≥ ₹1L budget | A missed hot lead costs a deal; a false hot costs one 20-minute call. See the rubric |
| Confidence | Starts at 0.35, +0.12 per known critical field, plus distance from the nearest threshold; penalised for very short messages or LLM fallback | Calibrated to how much evidence exists, not to model self-report |
| Human review threshold | confidence < 0.5 | Below this, a clarifying question goes first if a contact exists; otherwise a human handles it |
| Clarifying questions | Max **1** round of up to **2** questions, picked by code from missing fields | More rounds annoy prospects; two questions cover budget and timeline, the biggest gaps |
| No reply | A scheduler calls `on_no_reply` after 48h and **demotes one band** | The brief asks for conservative scoring; demotion is explicit and auditable |
| Message cap | Max **3** automated messages per lead (`LEADFLOW_MAX_MSGS`); the opt-out confirmation doesn't count | Respectful for a small B2B services firm |
| Hot leads never wait | Hot leads skip clarification and get the booking link at once | Speed-to-lead matters most for hot leads; sales can verify on the call |
| De-dup keys | Exact match on normalised email, last 10 phone digits, or Instagram handle | Precise and explainable. Fuzzy name matching would risk merging different people |
| Students / spam / out-of-scope | Parked, never messaged | Nurture messages to them waste the message budget |
| Currency | INR bands; USD converted at ~85; ranges scored on the **lower** bound | Conservative |

## Reliability features

- **Idempotency.** `processed_events(event_id)` means a replayed webhook returns `ignored_duplicate_event`. Outbox `dedupe_key = lead:template:cycle` is UNIQUE, so the same action is never sent twice, even across channels.
- **Retries.** LLM transport errors get exponential backoff (3 tries). Schema errors get up to 2 **repair** turns that feed the validation error back to the model. If all of that fails, the **rules extractor fallback** runs, with confidence lowered by 0.1 and recorded in the audit log. CRM writes retry 3× inside transactions. Delivery retries 3×.
- **Error queue.** The `error_queue` table holds failures, with a `dead_letter.jsonl` fallback if the DB itself is down. Webhook failures return HTTP 500 so the provider retries, which is safe because of idempotency. When a hot lead can't be reached, a **high-priority handover** is created.
- **Audit log.** One row per event: masked input, model, prompt id and version, rubric version, raw output, decision JSON, action, latency, cost and errors.

## Guardrails

- **Injection.** Detected instruction blocks and sentences are **removed before extraction**, so injected words can't count as buying signals. The remaining lead text is delimited and declared untrusted. The LLM only extracts. The score comes from code. Injection patterns are detected by regex and by the LLM. A Hot score on a message that contains instructions goes to a human, not to automation.
- **No fabrication.** Templates only. Variables come from enums (`service_category → label`) and a fixed question bank. A test asserts that no prices appear in messages.
- **PII.** Contact data lives only in `leads`. Activities and audit rows are masked (`a***@x.com`, `******3210`). All data is synthetic. Opt-out is honoured **before** any LLM call, and suppression is checked on every send.
- **Sensitive cases.** Complaints, legal threats, abuse, and requests for a human or a call-back create an immediate handover, with *urgent* priority for legal and complaint cases.
- **Secrets.** Read from the environment only (`.env.example`).

## AI-assistant disclosure

I built this with Claude Code as a pair programmer. It drafted modules and docs from my design decisions: one LLM step, code rubric, templated actions, SQLite. I reviewed every change, and the eval and tests are the guardrail on correctness. I can explain every design decision in the walkthrough.

## Layout

```
leadflow/  schema.py capture.py guardrails.py prompts.py extract.py scoring.py crm.py actions.py pipeline.py cli.py
eval/      build_dataset.py dataset.json run_eval.py results.json report.md (+ *_before_fixes for the failure analysis)
tests/     test_reliability.py
docs/      ARCHITECTURE PROMPTS SCORING_RUBRIC EVALUATION PRD REFLECTION DEMO_SCRIPT
index.html web/   live demo (GitHub Pages + Pyodide): runner.py glue, scenarios.json
```
