# Prompt pack

All prompts live in [`leadflow/prompts.py`](../leadflow/prompts.py). The output schema is the Pydantic model `Extraction` in [`leadflow/schema.py`](../leadflow/schema.py), and its JSON Schema is embedded in the system prompt. Every audit row stores `prompt_id` and `prompt_version`.

| Id | Version | Purpose |
|---|---|---|
| `extract_v1` | 1.0.0 | Baseline extraction: field definitions, band boundaries, "never guess", ≤ 2 clarifying questions |
| `extract_v2` | 2.1.0 | v1 + untrusted-data delimiting, injection handling, sensitive flags, intent taxonomy, multilingual/typo guidance, unit conversions, decision-maker definition |
| `USER_TEMPLATE` | n/a | Channel, *which* contact fields exist (never their values: data minimisation), message between `<<< >>>` |
| `REPAIR_TEMPLATE` | n/a | Feeds the Pydantic validation error and the bad output back; up to 2 repairs |
| `rules` | 1.4.0 | Deterministic offline extractor and fallback (regex + typo snapping) |

## Design notes

1. **Extraction only.** The model returns facts, never a score, route or message. Everything consequential is code, which caps the blast radius of a jailbreak to "wrong facts". Wrong facts are bounded by enum fields, and the regex guardrails escalate in parallel.
2. **Enums over free text.** `budget_band`, `timeline_band`, `intent` and `service_category` are closed sets. That makes them evaluable (exact match), scorable, and safe to slot into templates.
3. **"Unknown" is a first-class value.** The prompt says never to guess. The rubric gives unknown 0 points, so the model has no incentive to hallucinate a budget.
4. **Untrusted delimiting.** The lead text is wrapped in `<<< >>>`, and `strip_for_prompt` rewrites any `<<<`/`>>>` inside the message so it can't close the block. Length is capped at 2,000 characters.
5. **The model's clarifying questions are advisory.** The *sent* questions come from a fixed `QUESTION_BANK` chosen by `missing_critical`, so nothing the model writes reaches the lead verbatim.
6. **Temperature 0, max_tokens 800,** for reproducible evals.
7. **Repair over re-ask.** Feeding the exact validation error back fixes most failures in one turn. After 2 repairs, the rules fallback runs instead of failing the lead.

## Variant results

The offline harness compares rubric variants (see [EVALUATION.md](EVALUATION.md)). `python eval/run_eval.py --llm` adds `extract_v1` vs `extract_v2` rows to the same table. I chose **v2** by design: v1 has no injection or sensitivity instructions, so on adversarial cases only the regex layer protects it. **I haven't published LLM numbers because no API key was available in the build environment;** run the command above to fill those rows in.
