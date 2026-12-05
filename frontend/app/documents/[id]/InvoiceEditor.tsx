"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { api, FIELDS, Invoice, Issue, LineItem } from "@/lib/api";

function confClass(c: number) { return c >= 0.85 ? "hi" : c >= 0.6 ? "mid" : "lo"; }

export default function InvoiceEditor({ invoice, onSaved }: { invoice: Invoice; onSaved: (i: Invoice) => void }) {
  const [values, setValues] = useState<Record<string, string>>(() =>
    Object.fromEntries(FIELDS.map((f) => [f.key, (invoice[f.key] as string | null) ?? ""])));
  const [items, setItems] = useState<LineItem[]>(invoice.line_items ?? []);
  const [itemsDirty, setItemsDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);

  const issuesByField = useMemo(() => {
    const m: Record<string, Issue[]> = {};
    (invoice.issues ?? []).forEach((i) => { if (i.field) (m[i.field] ||= []).push(i); });
    return m;
  }, [invoice.issues]);

  const changed = FIELDS.filter((f) => (values[f.key] ?? "") !== ((invoice[f.key] as string | null) ?? ""));
  const dirty = changed.length > 0 || itemsDirty;

  async function save(approve = false) {
    setSaving(true);
    setMsg(null);
    try {
      const body: Record<string, unknown> = {
        fields: Object.fromEntries(changed.map((f) => [f.key, values[f.key] === "" ? null : values[f.key]])),
        approve, corrected_by: "reviewer",
      };
      if (itemsDirty) body.line_items = items;
      const updated = await api<Invoice>(`/api/invoices/${invoice.id}`, { method: "PATCH", body: JSON.stringify(body) });
      onSaved(updated);
      setMsg(approve ? "Saved and approved" : "Saved - validation re-run");
    } catch (e) {
      setMsg(`Error: ${(e as Error).message}`);
    } finally { setSaving(false); }
  }

  function setItem(i: number, k: keyof LineItem, v: string) {
    setItems((list) => list.map((it, j) => (j === i ? { ...it, [k]: v === "" ? null : v } : it)));
    setItemsDirty(true);
  }

  const errors = (invoice.issues ?? []).filter((i) => i.severity === "error").length;
  const warnings = (invoice.issues ?? []).filter((i) => i.severity === "warning").length;

  return (
    <>
      <div className="panel">
        <div className="row" style={{ marginBottom: 14 }}>
          <h2 style={{ margin: 0 }}>Invoice {invoice.invoice_number ?? "(no number)"}</h2>
          <span className={`badge b-${invoice.review_status}`}>{invoice.review_status.replace("_", " ")}</span>
          <span className="muted small">{invoice.source_ref} · {invoice.extraction_method}</span>
        </div>
        <div className="fields">
          {FIELDS.map((f) => {
            const meta = invoice.field_meta?.[f.key as string];
            const fIssues = issuesByField[f.key as string] ?? [];
            const sev = fIssues.some((i) => i.severity === "error") ? "has-error" :
              fIssues.some((i) => i.severity === "warning") ? "has-warning" : "";
            return (
              <div key={f.key} className={`field ${sev}`}>
                <label>
                  <span>{f.label}</span>
                  {meta && invoice[f.key] != null && (
                    <span className={`conf ${confClass(meta.confidence)}`}
                          title={meta.verified ? "Evidence found in the document" : "Not verified"}>
                      {meta.manual ? "manual" : `${Math.round(meta.confidence * 100)}%`}{meta.verified ? " ✓" : ""}
                    </span>)}
                </label>
                <input type={f.type ?? "text"} value={values[f.key] ?? ""} placeholder="not found"
                       onChange={(e) => setValues({ ...values, [f.key]: e.target.value })} />
                {meta?.evidence && !meta.manual && <div className="evidence" title={meta.evidence}>“{meta.evidence}”</div>}
              </div>
            );
          })}
        </div>

        <h2 style={{ marginTop: 20 }}>Line items</h2>
        <table className="items">
          <thead><tr><th style={{ width: "46%" }}>Description</th><th>Qty</th><th>Unit price</th><th>Amount</th><th /></tr></thead>
          <tbody>
            {items.map((it, i) => (
              <tr key={i}>
                {(["description", "quantity", "unit_price", "amount"] as const).map((k) => (
                  <td key={k}><input value={it[k] ?? ""} onChange={(e) => setItem(i, k, e.target.value)} /></td>
                ))}
                <td><button onClick={() => { setItems(items.filter((_, j) => j !== i)); setItemsDirty(true); }}>✕</button></td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="row" style={{ marginTop: 10 }}>
          <button onClick={() => { setItems([...items, { description: "", quantity: null, unit_price: null, amount: null }]); setItemsDirty(true); }}>+ Add line</button>
          <div className="spacer" />
          {msg && <span className={msg.startsWith("Error") ? "err-text" : "muted"}>{msg}</span>}
          <button className="primary" disabled={!dirty || saving} onClick={() => save(false)}>Save corrections</button>
          <button className="ok" disabled={saving || invoice.review_status === "approved"} onClick={() => save(true)}>
            {dirty ? "Save & approve" : "Approve"}</button>
        </div>
      </div>

      <div className="panel">
        <h2>Validation · <span className="err-text">{errors} error(s)</span> · <span style={{ color: "var(--warn)" }}>{warnings} warning(s)</span></h2>
        {(invoice.issues ?? []).map((i) => (
          <div key={i.id} className={`issue ${i.severity}`}>
            <code>{i.code}</code>
            <span>{i.message}
              {i.related_invoice_id && typeof i.details?.other_document_id === "string" && (
                <> · <Link href={`/documents/${i.details.other_document_id}`}>open related document</Link></>)}
              {Array.isArray(i.details?.differences) && (
                <span className="muted small"> ({(i.details.differences as { field: string; a: string; b: string }[])
                  .map((d) => `${d.field}: ${d.a} ≠ ${d.b}`).join("; ")})</span>)}
            </span>
          </div>
        ))}
        {!invoice.issues?.length && <div className="muted">No issues - all checks passed.</div>}
      </div>

      {!!invoice.corrections?.length && (
        <div className="panel">
          <h2>Correction history</h2>
          <table><tbody>
            {invoice.corrections.map((c, i) => (
              <tr key={i}><td>{c.field}</td><td className="muted">{c.old_value ?? "∅"} → <strong>{c.new_value ?? "∅"}</strong></td>
                <td className="muted small">{c.by} · {new Date(c.at).toLocaleString()}</td></tr>
            ))}
          </tbody></table>
        </div>
      )}
    </>
  );
}
