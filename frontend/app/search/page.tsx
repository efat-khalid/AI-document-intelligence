"use client";

import Link from "next/link";
import { FormEvent, useState } from "react";
import { api, safeHighlight } from "@/lib/api";

type Result = { chunk_id: number; document_id: string; filename: string; file_type: string; page_number: number | null;
  score: number; match: string; snippet: string;
  invoice: { id: string; invoice_number: string | null; supplier_name: string | null; customer_name: string | null;
    invoice_date: string | null; total: string | null; currency: string | null; review_status: string } | null };

export default function SearchPage() {
  const [q, setQ] = useState("");
  const [mode, setMode] = useState("hybrid");
  const [f, setF] = useState({ supplier: "", customer: "", date_from: "", date_to: "", min_total: "", max_total: "",
    currency: "", review_status: "", file_type: "" });
  const [results, setResults] = useState<Result[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(e?: FormEvent) {
    e?.preventDefault();
    setLoading(true);
    setError(null);
    const p = new URLSearchParams({ mode, limit: "30" });
    if (q) p.set("q", q);
    Object.entries(f).forEach(([k, v]) => v && p.set(k, v));
    try {
      const r = await api<{ results: Result[] }>(`/api/search?${p}`);
      setResults(r.results);
    } catch (err) { setError((err as Error).message); } finally { setLoading(false); }
  }

  const input = (k: keyof typeof f, ph: string, type = "text") =>
    <input type={type} placeholder={ph} value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} />;

  return (
    <>
      <h1>Search</h1>
      <form className="panel" onSubmit={run}>
        <div className="row" style={{ marginBottom: 10 }}>
          <input style={{ flex: 1, minWidth: 260 }} placeholder='e.g. "toner cartridge", "consulting invoices from Harbor", INV-2025-1001'
                 value={q} onChange={(e) => setQ(e.target.value)} />
          <select value={mode} onChange={(e) => setMode(e.target.value)}>
            <option value="hybrid">Hybrid (keyword + semantic)</option>
            <option value="keyword">Keyword</option>
            <option value="semantic">Semantic</option>
          </select>
          <button className="primary" disabled={loading}>{loading ? "Searching…" : "Search"}</button>
        </div>
        <div className="row">
          {input("supplier", "Supplier")}{input("customer", "Customer")}
          <span className="muted small">Date</span>{input("date_from", "", "date")}{input("date_to", "", "date")}
          {input("min_total", "Min total", "number")}{input("max_total", "Max total", "number")}
          {input("currency", "Currency (USD)")}
          <select value={f.review_status} onChange={(e) => setF({ ...f, review_status: e.target.value })}>
            <option value="">Any review status</option><option value="needs_review">Needs review</option>
            <option value="ok">OK</option><option value="approved">Approved</option>
          </select>
          <select value={f.file_type} onChange={(e) => setF({ ...f, file_type: e.target.value })}>
            <option value="">Any file type</option>
            {["pdf", "image", "xlsx", "xls", "csv"].map((t) => <option key={t} value={t}>{t.toUpperCase()}</option>)}
          </select>
        </div>
      </form>

      {error && <div className="panel err-text">{error}</div>}
      {results && (
        <div className="panel">
          <div className="muted small" style={{ marginBottom: 6 }}>{results.length} result(s)</div>
          {results.map((r) => (
            <div key={`${r.chunk_id}-${r.invoice?.id}`} className="result">
              <div className="row">
                <Link href={`/documents/${r.document_id}`}><strong>{r.filename}</strong></Link>
                {r.page_number != null && <span className="muted small">page/sheet {r.page_number}</span>}
                <span className="badge b-info">{r.match}</span>
                <span className="muted small">score {r.score}</span>
                {r.invoice && <span className={`badge b-${r.invoice.review_status}`}>{r.invoice.review_status.replace("_", " ")}</span>}
              </div>
              {r.invoice && (
                <div className="small" style={{ margin: "4px 0" }}>
                  Invoice <strong>{r.invoice.invoice_number ?? "?"}</strong> · {r.invoice.supplier_name ?? "?"} → {r.invoice.customer_name ?? "?"}
                  {" "}· {r.invoice.invoice_date ?? "no date"} · <strong>{r.invoice.total ?? "?"} {r.invoice.currency ?? ""}</strong>
                </div>
              )}
              <div className="muted small" dangerouslySetInnerHTML={{ __html: safeHighlight(r.snippet) }} />
            </div>
          ))}
        </div>
      )}
    </>
  );
}
