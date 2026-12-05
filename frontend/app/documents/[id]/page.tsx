"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { api, Doc, fileUrl, fmtMs, Invoice } from "@/lib/api";
import InvoiceEditor from "./InvoiceEditor";

type Page = { page_number: number; label: string; method: string; ocr_confidence: number | null; text: string;
  error: string | null };

export default function DocumentPage() {
  const { id } = useParams<{ id: string }>();
  const [doc, setDoc] = useState<Doc | null>(null);
  const [invoices, setInvoices] = useState<Invoice[]>([]);
  const [active, setActive] = useState(0);
  const [pages, setPages] = useState<Page[]>([]);
  const [view, setView] = useState<"file" | "text">("file");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const [d, r] = await Promise.all([
        api<Doc>(`/api/documents/${id}`),
        api<{ invoices: Invoice[] }>(`/api/documents/${id}/results`),
      ]);
      setDoc(d);
      setInvoices(r.invoices);
    } catch (e) { setError((e as Error).message); }
  }, [id]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!doc || !["queued", "processing", "extracting"].includes(doc.status)) return;
    const t = setInterval(load, 1500);
    return () => clearInterval(t);
  }, [doc, load]);

  const isSheet = doc && ["xlsx", "xls", "csv"].includes(doc.file_type);
  useEffect(() => {
    if (doc && (view === "text" || isSheet) && !pages.length)
      api<Page[]>(`/api/documents/${id}/pages?limit=200`).then(setPages).catch(() => {});
  }, [doc, view, isSheet, id, pages.length]);

  if (error) return <div className="panel err-text">{error}</div>;
  if (!doc) return <div className="muted">Loading…</div>;
  const inv = invoices[active];

  return (
    <>
      <div className="row" style={{ marginBottom: 14 }}>
        <Link href="/">← Documents</Link>
        <h1 style={{ margin: 0 }}>{doc.filename}</h1>
        <span className={`badge b-${doc.status}`}>{doc.status.replace("_", " ")}</span>
        <span className="muted small">{doc.file_type.toUpperCase()} · {doc.page_count} page(s) · {fmtMs(doc.processing_ms)} · attempt {doc.attempts}</span>
        <div className="spacer" />
        <button onClick={async () => { await api(`/api/documents/${id}/reprocess`, { method: "POST" }); setPages([]); load(); }}
                disabled={["queued", "processing", "extracting"].includes(doc.status)}>Reprocess</button>
      </div>
      {doc.error && <div className="panel err-text">{doc.error}</div>}
      {["queued", "processing", "extracting"].includes(doc.status) && (
        <div className="panel"><div className="row"><span>Processing… {Math.round(doc.progress)}%</span>
          <div className="progress" style={{ width: 300 }}><div style={{ width: `${doc.progress}%` }} /></div>
          <span className="muted small">{doc.pages_done}/{doc.page_count} pages</span></div></div>
      )}

      <div className="split">
        <div className="sticky">
          {!isSheet && (
            <div className="tabs">
              <span className={`tab ${view === "file" ? "active" : ""}`} onClick={() => setView("file")}>Original</span>
              <span className={`tab ${view === "text" ? "active" : ""}`} onClick={() => setView("text")}>Extracted text</span>
            </div>
          )}
          {isSheet || view === "text" ? (
            <pre className="text">{pages.map((p) =>
              `── ${p.label || `page ${p.page_number}`} [${p.method}${p.ocr_confidence != null ? `, OCR ${p.ocr_confidence}%` : ""}]${p.error ? ` ERROR: ${p.error}` : ""}\n${p.text}\n\n`).join("") || "Loading…"}</pre>
          ) : doc.file_type === "pdf" ? (
            <iframe className="preview" src={`${fileUrl(doc.id)}#page=${inv?.page_start ?? 1}`} key={inv?.page_start ?? 1} />
          ) : doc.file_type === "image" && !doc.filename.toLowerCase().match(/\.tiff?$/) ? (
            <img className="preview-img" src={fileUrl(doc.id)} alt={doc.filename} />
          ) : (
            <div className="panel muted">TIFF preview is not supported by browsers - use “Extracted text”, or
              <a href={fileUrl(doc.id)}> download the file</a>.</div>
          )}
        </div>

        <div>
          {invoices.length > 1 && (
            <div className="tabs">
              {invoices.map((v, i) => (
                <span key={v.id} className={`tab ${i === active ? "active" : ""}`} onClick={() => setActive(i)}>
                  {v.invoice_number || `Invoice ${i + 1}`} {v.review_status === "needs_review" ? "⚠" : "✓"}
                </span>
              ))}
            </div>
          )}
          {inv ? <InvoiceEditor key={inv.id} invoice={inv} onSaved={(u) =>
            setInvoices((list) => list.map((x) => (x.id === u.id ? u : x)))} /> :
            !["queued", "processing", "extracting"].includes(doc.status) &&
            <div className="panel muted">No invoice data was found in this document.</div>}

          <div className="panel">
            <h2>Processing history</h2>
            <div className="timeline">
              {doc.events?.map((e, i) => (
                <div key={i}><span className={`badge b-${e.status === "failed" ? "failed" : "info"}`}>{e.stage}</span>{" "}
                  {e.message} <span className="muted">{e.duration_ms != null ? `· ${fmtMs(e.duration_ms)}` : ""} · {new Date(e.at).toLocaleTimeString()}</span></div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
