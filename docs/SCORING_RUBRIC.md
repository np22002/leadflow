# Scoring rubric v1.3.0 (`leadflow/scoring.py`)

The score is computed **in code** from extracted fields. The LLM never outputs a score, so lead text can't argue its way to Hot.

## Signals and weights (max 100)

| Signal | Values → points | Why it matters for a services firm |
|---|---|---|
| **Need in scope** | Clear service we sell (web, mobile, AI automation, cloud, analytics) **20**; vague but genuine enquiry **10** | We can only sell what we deliver |
| **Budget** | ≥ ₹5L **25** · ₹1–5L **20** · < ₹1L **8** · explicitly none **−20** · unknown **0** | Project work has a minimum viable size; "no budget" is the strongest negative signal |
| **Timeline** | ≤ 1 month / ASAP **25** · 1–3 months **15** · later **3** · unknown **0** | Urgency predicts closing; services capacity is planned around near-term work |
| **Decision-maker** | Founder/owner/CXO/director **15** · must ask boss **3** · unknown **0** | Shortens the sales cycle |
| **Reachable contact** | Email/phone **10** · Instagram only **5** · none **0** | We can't book a call without a channel |
| **Company named** | **5** | Signals a real business, not an individual |

## Bands

| Band | Rule | Action |
|---|---|---|
| **Hot** | ≥ 70 points, **or** the *hot override*: in-scope need + urgent + budget ≥ ₹1L | Booking link for a Meet/Teams consult, immediately |
| **Warm** | 30–69 | Templated follow-up asking the single most useful missing question |
| **Cold** | < 30, or disqualified | Nurture (browsing, no budget) or park (spam, students/jobs, out of scope) |

**Disqualifiers** (force Cold, confidence 0.88): intent `job_or_student`, `spam`, `browsing`, `out_of_scope`.
**Grievances** (force Cold, always routed to a human): complaint, legal threat, abuse.

## Confidence

`0.35 + 0.12 × (known of: need, budget, timeline, decision-maker) + min(distance to nearest threshold, 20)/100`. Then −0.2 if the message is under 15 characters and −0.1 if the LLM failed and the rules fallback ran. The result is clamped to 0.05–0.97.
Confidence measures **how much evidence we have and how far we are from a boundary**, not the model's self-reported certainty, which is poorly calibrated. Below **0.5**: a clarifying question if we can reach the lead, otherwise human review. A Hot lead below 0.5 goes straight to a human, because we never let a possible hot lead sit in a bot loop.

## Why this fits a small technology-services business

- **Budget and timeline carry 50% of the weight.** For project-based services, these are the two facts that decide whether a deal exists this quarter (BANT, compressed).
- **Asymmetric costs drive the thresholds.** A missed hot lead loses a ₹5L+ deal to a faster competitor. A false hot costs one 20-minute call. Hence the hot override and the lower Hot bar (70). Eval: rubric v1.1 (Hot ≥ 75, no override) missed 1 of 11 hot leads; v1.3 missed none.
- **Unknown scores 0, never negative.** Absence of information isn't evidence of a bad lead. Only an explicit "no budget" is penalised, and the clarifying question exists to fill the gaps.
- **Warm starts at 30.** An in-scope need plus a way to reach the person is worth one personalised message for a small firm (20 + 10).
