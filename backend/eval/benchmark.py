"""Throughput benchmark for large documents against a running stack (API + Celery workers).

Generates a ~1,000-page digital PDF (hundreds of invoices) and a scanned (image-only) PDF,
uploads them through the HTTP API and polls until done.

Usage: python eval/benchmark.py --api http://localhost:8000 --key dev-api-key --digital-invoices 400 --scan-pages 60
"""
import argparse
import json
import os
import random
import sys
import time

import httpx
import pymupdf

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from eval import generate_dataset as gen  # noqa: E402


def build_digital(n_invoices: int, rng) -> tuple[bytes, int]:
    doc = pymupdf.open()
    for i in range(n_invoices):
        part = pymupdf.open(stream=gen.render_pdf(gen.make_invoice(rng, 5000 + i), ["T1", "T2", "T3"][i % 3]),
                            filetype="pdf")
        doc.insert_pdf(part)
        part.close()
    return doc.tobytes(garbage=3, deflate=True), n_invoices


def build_scanned(pages: int, rng) -> tuple[bytes, int]:
    imgs, count = [], 0
    while len(imgs) < pages:
        inv = gen.make_invoice(rng, 9000 + count)
        if len(inv["line_items"]) > 22:
            continue
        count += 1
        imgs.append(gen.degrade(gen.pdf_to_images(gen.render_pdf(inv, "T1"), dpi=200)[0], rng, "light"))
    return gen.images_to_pdf(imgs), count


def run(api: str, key: str, name: str, data: bytes, expected_invoices: int) -> dict:
    h = {"X-API-Key": key}
    t0 = time.time()
    r = httpx.post(f"{api}/api/documents", headers=h, files=[("files", (name, data, "application/pdf"))],
                   timeout=300)
    r.raise_for_status()
    doc_id = r.json()["accepted"][0]["id"]
    upload_s = time.time() - t0
    while True:
        d = httpx.get(f"{api}/api/documents/{doc_id}", headers=h, timeout=30).json()
        if d["status"] in ("completed", "needs_review", "failed"):
            break
        time.sleep(1)
    total_s = time.time() - t0
    res = httpx.get(f"{api}/api/documents/{doc_id}/results", headers=h, timeout=120).json()
    return {"file": name, "size_mb": round(len(data) / 1e6, 2), "pages": d["page_count"], "status": d["status"],
            "upload_s": round(upload_s, 2), "end_to_end_s": round(total_s, 1),
            "pages_per_s": round(d["page_count"] / total_s, 2), "invoices_expected": expected_invoices,
            "invoices_found": len(res["invoices"])}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--key", default="dev-api-key")
    ap.add_argument("--digital-invoices", type=int, default=400)
    ap.add_argument("--scan-pages", type=int, default=60)
    ap.add_argument("--out", default="eval/results/benchmark.json")
    args = ap.parse_args()
    rng = random.Random(99)
    results = []
    data, n = build_digital(args.digital_invoices, rng)
    results.append(run(args.api, args.key, "bench_digital_large.pdf", data, n))
    print(results[-1])
    data, n = build_scanned(args.scan_pages, rng)
    results.append(run(args.api, args.key, "bench_scanned.pdf", data, n))
    print(results[-1])
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    json.dump(results, open(args.out, "w"), indent=2)


if __name__ == "__main__":
    main()
