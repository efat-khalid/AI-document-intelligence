"""Run the full pipeline on the labelled dataset and report measured metrics.

Every file is uploaded through the real REST API (FastAPI TestClient, Celery in eager mode so the
same task code runs inline), then the stored results are compared with labels.json.

Usage:
  CELERY_EAGER=true LLM_PROVIDER=heuristic python eval/evaluate.py --data eval/dataset --reset
  CELERY_EAGER=true LLM_PROVIDER=anthropic ANTHROPIC_API_KEY=... python eval/evaluate.py --reset
"""
import argparse
import json
import os
import statistics
import sys
import time
from collections import Counter, defaultdict
from decimal import Decimal

os.environ.setdefault("CELERY_EAGER", "true")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from rapidfuzz import fuzz  # noqa: E402

from app.extraction.normalize import norm_key  # noqa: E402

FIELDS = ["invoice_number", "invoice_date", "supplier_name", "customer_name", "subtotal", "tax", "total",
          "currency"]


def _eq(field, truth, pred) -> bool:
    if truth is None or truth == "":
        return pred is None
    if pred is None:
        return False
    if field in ("subtotal", "tax", "total"):
        return abs(Decimal(truth) - Decimal(pred)) <= Decimal("0.01")
    if field in ("supplier_name", "customer_name"):
        return norm_key(truth) == norm_key(pred)
    if field == "invoice_number":
        return truth.strip().lower().lstrip("#") == pred.strip().lower().lstrip("#")
    return str(truth) == str(pred)


def _match_items(truth_items, pred_items):
    """Greedy match of line items on amount + description similarity."""
    used, tp = set(), 0
    for t in truth_items:
        for j, p in enumerate(pred_items):
            if j in used or p.get("amount") is None:
                continue
            if abs(Decimal(t["amount"]) - Decimal(p["amount"])) <= Decimal("0.01") and \
                    fuzz.token_set_ratio(t["description"].lower(), (p.get("description") or "").lower()) >= 80:
                used.add(j)
                tp += 1
                break
    return tp


def _pair(truth_list, pred_list):
    pairs, used = [], set()
    for t in truth_list:
        best = None
        for j, p in enumerate(pred_list):
            if j in used:
                continue
            if p["invoice_number"] and _eq("invoice_number", t["invoice_number"], p["invoice_number"]):
                best = j
                break
        if best is None and t.get("pages"):
            a, b = (int(x) for x in t["pages"].split("-"))
            for j, p in enumerate(pred_list):
                if j not in used and p.get("page_start") == a:
                    best = j
                    break
        if best is None and len(truth_list) == 1 and len(pred_list) == 1 and 0 not in used:
            best = 0
        if best is not None:
            used.add(best)
        pairs.append((t, pred_list[best] if best is not None else None))
    return pairs, len(pred_list) - len(used)


def pct(a, b):
    return round(100.0 * a / b, 2) if b else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="eval/dataset")
    ap.add_argument("--reset", action="store_true", help="drop and recreate all tables first")
    ap.add_argument("--out", default="eval/results")
    ap.add_argument("--limit", type=int, default=0, help="only the first N files (quick runs)")
    ap.add_argument("--subset", type=int, default=0,
                    help="keep only N digital and N scanned files per layout (+ all batch/sheet/duplicate/"
                         "corrupted files) - fewer LLM calls for free-tier API quotas")
    args = ap.parse_args()

    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.db import Base, engine, init_db

    s = get_settings()
    if args.reset:
        from app import models  # noqa: F401
        Base.metadata.drop_all(engine)
        init_db()
    from app.main import app

    labels = json.load(open(os.path.join(args.data, "labels.json")))
    names = sorted(labels["files"], key=lambda n: (n.startswith("duplicate"), n.startswith("ledger"),
                                                   n.startswith("legacy"), n))
    if args.subset:
        seen = Counter()
        kept = []
        for n in names:
            m = labels["files"][n]
            if m["kind"] == "digital_pdf" and not n.startswith("duplicate") or m["kind"].startswith("scan_"):
                key = ("scan" if m["kind"].startswith("scan_") else "digital", m.get("template"))
                if seen[key] >= args.subset:
                    continue
                seen[key] += 1
            kept.append(n)
        names = kept
    if args.limit:
        names = names[: args.limit]
    headers = {"X-API-Key": s.api_key}
    per_file = []
    t_all = time.time()
    with TestClient(app) as client:
        for n in names:
            meta = labels["files"][n]
            with open(os.path.join(args.data, n), "rb") as fh:
                data = fh.read()
            t0 = time.time()
            r = client.post("/api/documents", headers=headers, files=[("files", (n, data))])
            wall_ms = int((time.time() - t0) * 1000)
            body = r.json()
            if not body.get("accepted"):
                per_file.append({"file": n, "meta": meta, "status": "rejected", "error": body["rejected"][0]["error"],
                                 "wall_ms": wall_ms, "invoices": [], "pages": 0, "processing_ms": None})
                print(f"  {n:45s} rejected: {body['rejected'][0]['error']}")
                continue
            doc_id = body["accepted"][0]["id"]
            doc = client.get(f"/api/documents/{doc_id}", headers=headers).json()
            per_file.append({"file": n, "meta": meta, "doc_id": doc_id, "status": doc["status"], "error": doc["error"],
                             "wall_ms": wall_ms, "processing_ms": doc["processing_ms"], "pages": doc["page_count"]})
            print(f"  {n:45s} {doc['status']:13s} {wall_ms:6d} ms  pages={doc['page_count']}")
        # fetch final results after all uploads (duplicates/cross-checks re-validate earlier invoices)
        for f in per_file:
            if f.get("doc_id"):
                f["invoices"] = client.get(f"/api/documents/{f['doc_id']}/results", headers=headers).json()["invoices"]
        stats = client.get("/api/jobs/stats", headers=headers).json()
    total_wall = time.time() - t_all

    # ------------------------------------------------------------------ scoring
    field_ok = Counter()
    field_n = Counter()
    by_kind = defaultdict(lambda: Counter())
    by_tpl = defaultdict(lambda: Counter())
    hallucinated = present_null = 0
    items_truth = items_pred = items_tp = 0
    inv_total = inv_found = extra_inv = 0
    exact_invoices = 0
    methods = Counter()
    issue_expected = issue_hit = 0
    clean_invoices = clean_flagged_error = 0
    errors_detail = []
    doc_numbers = {t["invoice_number"] for f in per_file if f["meta"]["kind"] not in ("xlsx", "xls", "csv")
                   for t in f["meta"]["invoices"]}
    for f in per_file:
        meta = f["meta"]
        if meta["expect_failure"]:
            continue
        preds = f.get("invoices", [])
        for p_ in preds:
            methods[p_.get("extraction_method", "").split(":")[0] or "?"] += 1
        pairs, extra = _pair(meta["invoices"], preds)
        extra_inv += extra
        kind = meta["kind"].replace("scan_", "scan:")
        for t, p in pairs:
            inv_total += 1
            if p is not None:
                inv_found += 1
            all_ok = True
            for fld in FIELDS:
                tv = t.get(fld)
                pv = p.get(fld) if p else None
                ok = p is not None and _eq(fld, tv, pv)
                field_n[fld] += 1
                field_ok[fld] += ok
                by_kind[kind]["n"] += 1
                by_kind[kind]["ok"] += ok
                if meta.get("template") in ("T1", "T2", "T3", "T4"):
                    by_tpl[meta["template"]]["n"] += 1
                    by_tpl[meta["template"]]["ok"] += ok
                if not ok:
                    all_ok = False
                    if len(errors_detail) < 300:
                        errors_detail.append({"file": f["file"], "field": fld, "truth": tv, "pred": pv})
                if tv in (None, ""):
                    present_null += 1
                    if p is not None and pv is not None:
                        hallucinated += 1
            exact_invoices += all_ok
            ti = t.get("line_items", [])
            pi = p.get("line_items", []) if p else []
            if ti:
                items_truth += len(ti)
                items_pred += len(pi)
                items_tp += _match_items(ti, pi)
            if p is not None:
                codes = {i["code"] for i in p.get("issues", [])}
                for code in t.get("expected_issues", []):
                    if code.startswith("CROSS_") and t["invoice_number"] not in doc_numbers:
                        continue  # counterpart PDF not part of this (subset) run
                    issue_expected += 1
                    issue_hit += code in codes
                if not t.get("expected_issues") or t["expected_issues"] == ["CROSS_VERIFIED"]:
                    clean_invoices += 1
                    errs = [i for i in p.get("issues", []) if i["severity"] == "error"]
                    clean_flagged_error += bool(errs)

    docs_valid = [f for f in per_file if not f["meta"]["expect_failure"]]
    docs_bad = [f for f in per_file if f["meta"]["expect_failure"]]
    ok_docs = [f for f in docs_valid if f["status"] in ("completed", "needs_review")]
    failed_docs = [f for f in docs_valid if f["status"] in ("failed", "rejected")]
    times = [f["processing_ms"] or f["wall_ms"] for f in ok_docs]
    kind_times = defaultdict(list)
    for f in ok_docs:
        kind_times[f["meta"]["kind"]].append(f["processing_ms"] or f["wall_ms"])
    total_pages = sum(f["pages"] or 0 for f in ok_docs)

    report = {
        "config": {"llm_provider": s.llm_provider, "llm_model": s.llm_model or "(default)",
                   "embedding_provider": s.embedding_provider, "files": len(per_file),
                   "labelled_invoices": inv_total},
        "documents": {
            "valid_documents": len(docs_valid), "processed_ok": len(ok_docs), "failed": len(failed_docs),
            "success_rate_pct": pct(len(ok_docs), len(docs_valid)),
            "failure_rate_pct": pct(len(failed_docs), len(docs_valid)),
            "corrupted_inputs": len(docs_bad),
            "corrupted_detected": sum(1 for f in docs_bad if f["status"] in ("failed", "rejected")),
            "failed_files": [{"file": f["file"], "error": f["error"]} for f in failed_docs],
        },
        "extraction": {
            "field_accuracy_pct": {fld: pct(field_ok[fld], field_n[fld]) for fld in FIELDS},
            "overall_field_accuracy_pct": pct(sum(field_ok.values()), sum(field_n.values())),
            "accuracy_by_document_kind_pct": {k: pct(v["ok"], v["n"]) for k, v in sorted(by_kind.items())},
            "accuracy_by_layout_pct": {k: pct(v["ok"], v["n"]) for k, v in sorted(by_tpl.items())},
            "layout_note": "T4 uses wording the rule-based extractor was not written for (generalisation test)",
            "invoice_detection_recall_pct": pct(inv_found, inv_total),
            "spurious_invoices": extra_inv,
            "fully_correct_invoices_pct": pct(exact_invoices, inv_total),
            "line_items": {"precision_pct": pct(items_tp, items_pred), "recall_pct": pct(items_tp, items_truth),
                           "truth": items_truth, "predicted": items_pred, "matched": items_tp},
            "hallucination_rate_pct": pct(hallucinated, present_null),
            "hallucination_note": "share of fields absent from the document for which a value was returned",
            "extraction_methods": dict(methods),
            "llm_fallback_invoices": methods.get("heuristic-fallback", 0),
        },
        "validation": {
            "expected_issue_detection_recall_pct": pct(issue_hit, issue_expected), "expected_issues": issue_expected,
            "clean_invoices_with_false_error_pct": pct(clean_flagged_error, clean_invoices),
            "clean_invoices": clean_invoices,
        },
        "performance": {
            "total_wall_s": round(total_wall, 1), "pages_processed": total_pages,
            "pages_per_s": round(total_pages / total_wall, 2) if total_wall else None,
            "doc_ms_mean": round(statistics.mean(times), 1) if times else None,
            "doc_ms_p50": statistics.median(times) if times else None,
            "doc_ms_p95": sorted(times)[int(0.95 * (len(times) - 1))] if times else None,
            "doc_ms_mean_by_kind": {k: round(statistics.mean(v), 1) for k, v in sorted(kind_times.items())},
        },
        "api_stats": stats,
    }
    os.makedirs(args.out, exist_ok=True)
    tag = s.llm_provider
    with open(os.path.join(args.out, f"report_{tag}.json"), "w") as fh:
        json.dump(report, fh, indent=2, default=str)
    with open(os.path.join(args.out, f"errors_{tag}.json"), "w") as fh:
        json.dump(errors_detail, fh, indent=2, default=str)
    if methods.get("heuristic-fallback"):
        print(f"WARNING: {methods['heuristic-fallback']} invoice(s) used the rule-based fallback because the LLM "
              f"call failed (quota/rate limit?). LLM metrics are not clean - rerun with a lower LLM_RPM or --subset.")
    print(json.dumps({k: report[k] for k in ("documents", "extraction", "validation", "performance")}, indent=2,
                     default=str))


if __name__ == "__main__":
    main()
