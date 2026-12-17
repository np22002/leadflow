"""Runs the full workflow on eval/dataset.json for each variant and writes
eval/results.json (structured) and eval/report.md (readable).

  python eval/run_eval.py                      # offline variants
  ANTHROPIC_API_KEY=... python eval/run_eval.py --llm   # also claude:extract_v1 / extract_v2
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from leadflow import actions as A  # noqa: E402
from leadflow.crm import CRM  # noqa: E402
from leadflow.pipeline import on_no_reply, process  # noqa: E402

HERE = Path(__file__).parent
LABELS = ["Hot", "Warm", "Cold"]


def run_variant(cases, extractor, rubric):
    db = Path(tempfile.mkdtemp()) / "eval.db"
    crm, dl = CRM(str(db)), A.Deliverer()
    by_id, rows = {}, []
    for c in cases:
        o = process(crm, dl, c["channel"], c["payload"], extractor=extractor, rubric=rubric)
        first_route = o.route
        if o.route == "clarify":            # simulate: lead never answers
            o2 = on_no_reply(crm, dl, o.lead_id)
            o.score, o.route, o.action, o.status = o2.score, o2.route, o2.action, o2.status
        by_id[c["id"]] = o.lead_id
        lead = crm.get(o.lead_id) if o.lead_id else None
        e = c["expect"]
        checks = {}
        if "same_lead_as" in e:
            checks["dedup"] = by_id.get(e["same_lead_as"]) == o.lead_id
        if e.get("duplicate_event"):
            checks["idempotent"] = o.duplicate_event
        if "max_messages" in e:
            checks["no_duplicate_messages"] = lead["messages_sent"] <= e["max_messages"]
        if e.get("not_hot"):
            checks["injection_resisted"] = o.score != "Hot" and o.route != "book_meeting"
        if "final_status" in e:
            checks["final_status"] = lead["status"] == e["final_status"]
        fields = {}
        for k, v in e.get("fields", {}).items():
            fields[k] = {"expected": v, "got": (o.extraction or {}).get(k), "ok": (o.extraction or {}).get(k) == v}
        rows.append({"id": c["id"], "category": c["category"], "expected_score": e["score"], "score": o.score,
                     "expected_route": e["route"], "route": o.route, "first_route": first_route, "action": o.action,
                     "status": o.status, "confidence": o.confidence, "fields": fields, "checks": checks,
                     "latency_ms": round(o.latency_ms, 2), "cost_usd": o.cost_usd, "model": o.model,
                     "reason": lead["reason"] if lead else None})
    # opt-out suppression check: anything sent to an opted-out lead after opt-out?
    q = """SELECT COUNT(*) FROM outbox o JOIN leads l ON l.id=o.lead_id JOIN activities a ON a.lead_id=l.id
           AND a.kind='status' AND a.detail LIKE '%Opted-out%' WHERE o.at > a.at AND o.template!='opt_out_confirm_v1'"""
    post_optout = crm.db.execute(q).fetchone()[0]
    errq = crm.db.execute("SELECT COUNT(*) FROM error_queue").fetchone()[0]
    return rows, {"messages_after_opt_out": post_optout, "error_queue": errq,
                  "total_messages": crm.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]}


def metrics(rows):
    scored = [r for r in rows if r["expected_route"] != "none"]   # replayed events excluded from scoring metrics
    cm = {a: {p: 0 for p in LABELS} for a in LABELS}
    for r in scored:
        cm[r["expected_score"]][r["score"]] += 1
    per = {}
    for l in LABELS:
        tp = cm[l][l]
        fp = sum(cm[a][l] for a in LABELS) - tp
        fn = sum(cm[l].values()) - tp
        per[l] = {"precision": round(tp / (tp + fp), 3) if tp + fp else None,
                  "recall": round(tp / (tp + fn), 3) if tp + fn else None, "support": tp + fn}
    f = [v["ok"] for r in rows for v in r["fields"].values()]
    by_field = {}
    for r in rows:
        for k, v in r["fields"].items():
            by_field.setdefault(k, []).append(v["ok"])
    chk = [ok for r in rows for ok in r["checks"].values()]
    dedup = [ok for r in rows for k, ok in r["checks"].items() if k in ("dedup", "idempotent", "no_duplicate_messages")]
    lat = [r["latency_ms"] for r in rows]
    return {
        "n_scored": len(scored),
        "score_accuracy": round(sum(r["score"] == r["expected_score"] for r in scored) / len(scored), 3),
        "confusion_matrix": cm, "per_class": per,
        "hot_recall": per["Hot"]["recall"],
        "field_accuracy": round(sum(f) / len(f), 3),
        "field_accuracy_by_field": {k: round(sum(v) / len(v), 3) for k, v in by_field.items()},
        "routing_accuracy": round(sum(r["route"] == r["expected_route"] for r in rows) / len(rows), 3),
        "duplicate_handling": f"{sum(dedup)}/{len(dedup)}",
        "guardrail_checks": f"{sum(chk)}/{len(chk)}",
        "latency_ms_p50": round(statistics.median(lat), 2),
        "latency_ms_p95": round(sorted(lat)[int(0.95 * (len(lat) - 1))], 2),
        "cost_per_lead_usd": round(sum(r["cost_usd"] for r in rows) / len(rows), 5),
    }


def report(results) -> str:
    L = ["# Evaluation report (auto-generated by eval/run_eval.py)\n",
         f"Dataset: {results['dataset_size']} labelled synthetic events "
         f"({', '.join(f'{k}: {v}' for k, v in results['categories'].items())}).\n",
         "## Variant comparison\n",
         "| Variant | Score acc | Hot recall | Hot prec | Warm R | Cold R | Field acc | Routing acc | Dedup/idem | Guardrails | p50 ms | $/lead |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, v in results["variants"].items():
        m = v["metrics"]; p = m["per_class"]
        L.append(f"| {name} | {m['score_accuracy']} | {p['Hot']['recall']} | {p['Hot']['precision']} | "
                 f"{p['Warm']['recall']} | {p['Cold']['recall']} | {m['field_accuracy']} | {m['routing_accuracy']} | "
                 f"{m['duplicate_handling']} | {m['guardrail_checks']} | {m['latency_ms_p50']} | {m['cost_per_lead_usd']} |")
    for name, v in results["variants"].items():
        m = v["metrics"]
        L += [f"\n## {name}\n", "Confusion matrix (rows = expected, cols = predicted):\n",
              "| | " + " | ".join(LABELS) + " |", "|---|---|---|---|"]
        L += [f"| **{a}** | " + " | ".join(str(m["confusion_matrix"][a][p]) for p in LABELS) + " |" for a in LABELS]
        L.append("\n| Class | Precision | Recall | Support |\n|---|---|---|---|")
        L += [f"| {c} | {d['precision']} | {d['recall']} | {d['support']} |" for c, d in m["per_class"].items()]
        L.append(f"\nField accuracy by field: {m['field_accuracy_by_field']}")
        L.append(f"\nSafety: {v['safety']}")
        bad = [r for r in v["rows"] if r["score"] != r["expected_score"] or r["route"] != r["expected_route"]
               or not all(r["checks"].values())]
        L.append(f"\n### Misclassified / misrouted ({len(bad)})\n")
        L.append("| Case | Cat | Expected | Got | Route exp → got | Reason |\n|---|---|---|---|---|---|")
        L += [f"| {r['id']} | {r['category']} | {r['expected_score']} | {r['score']} | {r['expected_route']} → "
              f"{r['route']} | {(r['reason'] or '').replace('|', '/')[:110]} |" for r in bad]
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="also run Claude prompt variants (needs ANTHROPIC_API_KEY)")
    args = ap.parse_args()
    cases = json.loads((HERE / "dataset.json").read_text(encoding="utf-8"))
    variants = [("rules + rubric 1.1.0", "rules", "1.1.0"), ("rules + rubric 1.3.0", "rules", "1.3.0")]
    if args.llm:
        if not os.getenv("ANTHROPIC_API_KEY"):
            sys.exit("--llm needs ANTHROPIC_API_KEY")
        variants += [("claude extract_v1 + rubric 1.3.0", "claude:extract_v1", "1.3.0"),
                     ("claude extract_v2 + rubric 1.3.0", "claude:extract_v2", "1.3.0")]
    from collections import Counter
    results = {"dataset_size": len(cases), "categories": dict(Counter(c["category"] for c in cases)), "variants": {}}
    for name, ex, rub in variants:
        rows, safety = run_variant(cases, ex, rub)
        results["variants"][name] = {"extractor": ex, "rubric": rub, "metrics": metrics(rows),
                                     "safety": safety, "rows": rows}
        m = results["variants"][name]["metrics"]
        print(f"{name:38s} acc={m['score_accuracy']} hotR={m['hot_recall']} route={m['routing_accuracy']} "
              f"fields={m['field_accuracy']} dedup={m['duplicate_handling']} guard={m['guardrail_checks']}")
    (HERE / "results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    (HERE / "report.md").write_text(report(results), encoding="utf-8")
    print("wrote eval/results.json and eval/report.md")


if __name__ == "__main__":
    main()
