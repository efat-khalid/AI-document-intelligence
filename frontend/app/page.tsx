"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, Doc, fmtBytes, fmtMs } from "@/lib/api";

type Stats = { documents: number; invoices: number; by_status: Record<string, number>;
  invoices_by_review_status: Record<string, number>; avg_processing_ms: number | null;
  success_rate: number | null };

const ACTIVE = ["queued", "processing", "extracting"];
const ACCEPT = ".pdf,.jpg,.jpeg,.png,.tif,.tiff,.xlsx,.xls,.csv";

export default function DocumentsPage() {
  const [docs, setDocs] = useState<Doc[]>([]);
  const [stats, setStats] = useState<Stats | null>(null);
  const [status, setStatus] = useState("");
  const [query, setQuery] = useState("");
  const [drag, setDrag] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  const load = useCallback(async () => {
    try {
      const params = new URLSearchParams({ limit: "200" });
      if (status) params.set("status", status);
      if (query) params.set("q", query);
      const [list, st] = await Promise.all([
        api<{ items: Doc[] }>(`/api/documents?${params}`),
        api<Stats>("/api/jobs/stats"),
      ]);
      setDocs(list.items);
      setStats(st);
      setError(null);
    } catch (e) {
      setError(`Cannot reach the API: ${(e as Error).message}`);
    }
  }, [status, query]);

  useEffect(() => { load(); }, [load]);

  // poll while anything is still processing
  const active = docs.some((d) => ACTIVE.includes(d.status));
  useEffect(() => {
    const t = setInterval(load, active ? 1500 : 8000);
    return () => clearInterval(t);
  }, [active, load]);

  async function upload(files: FileList | File[]) {
    const list = Array.from(files);
    if (!list.length) return;
    setUploading(true);
    const fd = new FormData();
    list.forEach((f) => fd.append("files", f));
    try {
      const r = await api<{ accepted: Doc[]; rejected: { filename: string; error: string }[] }>("/api/documents",
        { method: "POST", body: fd });
      setMessage(`${r.accepted.length} file(s) queued` +
        (r.rejected.length ? ` · rejected: ${r.rejected.map((x) => `${x.filename} (${x.error})`).join(", ")}` : ""));
      load();
    } catch (e) {
      setMessage(`Upload failed: ${(e as Error).message}`);
    } finally {
      setUploading(false);
      setTimeout(() => setMessage(null), 7000);
    }
  }

  async function reprocess(id: string) {
    await api(`/api/documents/${id}/reprocess`, { method: "POST" }).catch((e) => setMessage(e.message));
    load();
  }

  async function reprocessFailed() {
    const r = await api<{ requeued: string[] }>("/api/jobs/reprocess-failed", { method: "POST" });
    setMessage(`${r.requeued.length} failed job(s) re-queued`);
    load();
  }

  return (
    <>
      <h1>Documents</h1>
      {error && <div className="panel err-text">{error}</div>}
      {stats && (
        <div className="stats">
          <div className="stat"><div className="v">{stats.documents}</div><div className="l">Documents</div></div>
          <div className="stat"><div className="v">{stats.invoices}</div><div className="l">Invoices extracted</div></div>
          <div className="stat"><div className="v">{stats.invoices_by_review_status.needs_review ?? 0}</div>
            <div className="l">Invoices to review</div></div>
          <div className="stat"><div className="v">{stats.by_status.failed ?? 0}</div><div className="l">Failed jobs</div></div>
          <div className="stat"><div className="v">{stats.success_rate == null ? "–" : `${(stats.success_rate * 100).toFixed(1)}%`}</div>
            <div className="l">Success rate</div></div>
          <div className="stat"><div className="v">{fmtMs(stats.avg_processing_ms ? Math.round(stats.avg_processing_ms) : null)}</div>
            <div className="l">Avg. processing time</div></div>
        </div>
      )}

      <div className="panel">
        <div className={`dropzone ${drag ? "active" : ""}`}
             onClick={() => input.current?.click()}
             onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
             onDragLeave={() => setDrag(false)}
             onDrop={(e) => { e.preventDefault(); setDrag(false); upload(e.dataTransfer.files); }}>
          <strong>{uploading ? "Uploading…" : "Drop files here or click to upload"}</strong>
          <div className="muted small" style={{ marginTop: 6 }}>PDF, JPG, PNG, TIFF, XLSX, XLS, CSV · multiple files allowed</div>
          <input ref={input} type="file" multiple accept={ACCEPT} hidden
                 onChange={(e) => { if (e.target.files) upload(e.target.files); e.target.value = ""; }} />
        </div>
      </div>

      <div className="panel">
        <div className="row" style={{ marginBottom: 12 }}>
          <input placeholder="Filter by file name" value={query} onChange={(e) => setQuery(e.target.value)} />
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">All statuses</option>
            {["queued", "processing", "extracting", "completed", "needs_review", "failed"].map((s) =>
              <option key={s} value={s}>{s.replace("_", " ")}</option>)}
          </select>
          <div className="spacer" />
          <button onClick={reprocessFailed} disabled={!stats?.by_status.failed}>Reprocess all failed</button>
        </div>
        <table>
          <thead><tr><th>File</th><th>Type</th><th>Status</th><th>Progress</th><th>Pages</th><th>Invoices</th>
            <th>Time</th><th>Uploaded</th><th /></tr></thead>
          <tbody>
            {docs.map((d) => (
              <tr key={d.id}>
                <td><Link href={`/documents/${d.id}`}>{d.filename}</Link>
                  <div className="muted small">{fmtBytes(d.size_bytes)}{d.duplicate_of ? " · identical file uploaded before" : ""}</div>
                  {d.error && <div className="err-text small">{d.error}</div>}</td>
                <td className="muted">{d.file_type.toUpperCase()}</td>
                <td><span className={`badge b-${d.status}`}>{d.status.replace("_", " ")}</span></td>
                <td><div className="progress"><div style={{ width: `${d.progress}%` }} /></div>
                  <div className="muted small">{Math.round(d.progress)}%</div></td>
                <td>{d.page_count ? `${d.pages_done}/${d.page_count}` : "–"}</td>
                <td>{d.invoice_count ?? 0}</td>
                <td style={{ whiteSpace: "nowrap" }}>{fmtMs(d.processing_ms)}</td>
                <td className="muted small">{new Date(d.created_at).toLocaleString()}</td>
                <td>{!ACTIVE.includes(d.status) && <button onClick={() => reprocess(d.id)}>Reprocess</button>}</td>
              </tr>
            ))}
            {!docs.length && <tr><td colSpan={9} className="muted">No documents yet. Upload some above.</td></tr>}
          </tbody>
        </table>
      </div>
      {message && <div className="toast">{message}</div>}
    </>
  );
}
