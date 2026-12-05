"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { api, Invoice } from "@/lib/api";

export default function ReviewPage() {
  const [items, setItems] = useState<Invoice[]>([]);
  const [status, setStatus] = useState("needs_review");
  const [total, setTotal] = useState(0);

  useEffect(() => {
    api<{ total: number; items: Invoice[] }>(`/api/invoices?limit=200${status ? `&review_status=${status}` : ""}`)
      .then((r) => { setItems(r.items); setTotal(r.total); }).catch(() => {});
  }, [status]);

  return (
    <>
      <div className="row" style={{ marginBottom: 14 }}>
        <h1 style={{ margin: 0 }}>Review queue</h1>
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="needs_review">Needs review</option><option value="ok">OK</option>
          <option value="approved">Approved</option><option value="">All</option>
        </select>
        <span className="muted">{total} invoice(s)</span>
      </div>
      <div className="panel">
        <table>
          <thead><tr><th>Invoice</th><th>Supplier</th><th>Customer</th><th>Date</th><th>Total</th><th>Issues</th><th>Status</th></tr></thead>
          <tbody>
            {items.map((i) => (
              <tr key={i.id}>
                <td><Link href={`/documents/${i.document_id}`}>{i.invoice_number ?? "(no number)"}</Link>
                  <div className="muted small">{i.source_ref}</div></td>
                <td>{i.supplier_name ?? <span className="muted">–</span>}</td>
                <td>{i.customer_name ?? <span className="muted">–</span>}</td>
                <td>{i.invoice_date ?? "–"}</td>
                <td>{i.total ?? "–"} {i.currency ?? ""}</td>
                <td>{!!i.error_count && <span className="badge b-error">{i.error_count} error</span>}{" "}
                  {!!i.warning_count && <span className="badge b-warning">{i.warning_count} warn</span>}</td>
                <td><span className={`badge b-${i.review_status}`}>{i.review_status.replace("_", " ")}</span></td>
              </tr>
            ))}
            {!items.length && <tr><td colSpan={7} className="muted">Nothing here.</td></tr>}
          </tbody>
        </table>
      </div>
    </>
  );
}
