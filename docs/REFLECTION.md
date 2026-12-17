# Reflection

**Limitations.** The rules extractor scores 92% on my 39-case set, but its misses are the cases that matter most for an Indian SMB inbox: Tamil and Hindi phrasing, and references that need world knowledge ("like Swiggy"). The LLM extractor is built and tested with stubbed calls, but I haven't benchmarked it here because the build environment had no API key. That is the first thing to run (`eval/run_eval.py --llm`). The dataset is small and self-labelled, so a ±5-point difference is within noise. De-dup is exact-match only, so the same person using a different email and an unlinked Instagram account will create two leads. Delivery and booking are simulated, and `on_no_reply` needs a real scheduler (cron, or a Supabase scheduled function). SQLite is single-writer; production should use Supabase Postgres with row-level security.

**Cost and latency.** The offline path costs nothing and runs in about 1 ms of compute per lead; the measured 67 ms p50 is SQLite fsync. With Claude Haiku, one extraction call is roughly 1.1k input and 250 output tokens, about $0.002 per lead, or about ₹170 per 1,000 leads. Expected latency is 1–3 s, well inside a "reply in under 2 minutes" target. Prompt caching of the static system prompt and schema would cut input cost by about 80%. Sonnet is the escalation path for low-confidence leads only.

**What I'd do next.**
1. Run and publish the LLM rows; triple the dataset with real anonymised enquiries labelled by the sales team.
2. **Feedback loop.** The `handovers.outcome` and deal results feed a weekly job that compares rubric bands to outcomes and proposes weight and threshold changes, which a human approves and versions.
3. Real channels: Meta webhook verification and signature check, WhatsApp Cloud API sandbox for replies, and Google Calendar appointment schedules for booking confirmation.
4. Langfuse traces per lead (prompt version, tokens, repairs) and a small dashboard: pipeline by status, handover queue, hot-lead SLA.
5. Probabilistic de-dup (name + company + phone-prefix similarity) that suggests merges for a human to confirm, rather than merging automatically.
