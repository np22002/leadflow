# Mini PRD: LeadFlow

## Problem
A small technology-services firm gets enquiries by Instagram DM, comment and lead form, and through its website form. One person reads each message, judges it, copies it into a sheet and decides whom to chase. Response takes hours, judgement varies, and hot leads go cold or to faster competitors.

## Users
| User | Need |
|---|---|
| **Founder / sales lead** | Hot leads on the calendar fast; a clean pipeline view; no embarrassing bot replies |
| **Sales/ops executive** (handover owner) | A prioritised queue of leads that need a human, with context, reason and history |
| **Prospect** | A quick, relevant reply; an easy way to book; an easy way to stop messages |

## Scope: automated vs human
| Automated | Handed to a human |
|---|---|
| Capture, normalise, de-dup, store | Complaints, legal threats, abuse, "talk to a person", call-back requests (immediate, *urgent*) |
| Extraction, scoring, reason, confidence | Hot leads with low confidence, no contact, or injection attempts (*high*) |
| Booking link for Hot; templated follow-up for Warm | Hot leads whose invite couldn't be delivered (*high*) |
| One clarifying round; nurture or park for Cold | Low-confidence leads with no contact channel |
| Opt-out handling, rate limits, audit | Pricing, proposals, discounts and any commitment. **The bot never quotes** |

Once a lead is handed over, automation stops for it; new messages are attached for the owner.

## Success metrics
| Metric | Definition | Target |
|---|---|---|
| **Speed-to-lead** | Median time from enquiry to first relevant reply | < 2 min (from hours today) |
| **Hot-lead capture rate** | Hot leads (by human audit) that got a booking link or a human within 15 min | ≥ 95% (eval recall: 100%) |
| **Meeting-booked rate** | Hot leads that book within 7 days | Baseline, then +25% |
| **Handover acceptance rate** | Handovers that the human agrees needed a human | ≥ 80%; lower means over-escalation |
| **Score agreement** | Weekly sample of 20 leads, human label vs system | ≥ 85% |
| **Complaint/opt-out safety** | Messages sent to opted-out leads; sensitive cases auto-replied | 0 / 0 |
| **Cost per lead** | LLM + infra | < ₹1 |

## Rollout
1. **Shadow mode, 2 weeks.** The system scores and drafts; humans still act. Measure score agreement.
2. **Assisted.** Automate Cold/park and Warm follow-ups; Hot leads get a booking link plus a human ping.
3. **Full.** Thresholds are tuned from handover outcomes.

## Risks and mitigations
| Risk | Mitigation |
|---|---|
| Prompt injection or gaming | The LLM only extracts; the rubric is code; Hot + injection goes to a human |
| Hallucinated commitments | Templates plus a fixed question bank; no free-form generation reaches prospects |
| Wrong merge of two people | Exact identifier matching only; the merge is logged in the activity history and can be reverted |
| Missed hot lead | Hot override, Hot never clarifies, failures become a high-priority handover, recall tracked weekly |
| Over-messaging or brand damage | Cap of 3 messages, STOP in every message, opt-out checked before any LLM call |
| PII exposure | Contact data only in the leads table; masked logs; data minimisation in prompts; synthetic eval data |
| Meta API approval delays | Webhook simulator now; the adapter is ready for the Graph API webhook format |
| LLM outage | Retries → repair → rules fallback with a confidence penalty → error queue |
