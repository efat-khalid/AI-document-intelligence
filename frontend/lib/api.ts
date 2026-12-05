export const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";
export const API_KEY = process.env.NEXT_PUBLIC_API_KEY || "dev-api-key";

export type Doc = {
  id: string; filename: string; file_type: string; size_bytes: number; status: string; progress: number;
  page_count: number; pages_done: number; error: string | null; attempts: number; duplicate_of: string | null;
  processing_ms: number | null; created_at: string; invoice_count?: number;
  sheets?: { index: number; name: string; rows: number; invoices: number; error: string | null }[] | null;
  events?: { stage: string; status: string; message: string; duration_ms: number | null; at: string }[];
};

export type FieldMeta = { confidence: number; evidence: string | null; verified: boolean; manual?: boolean };
export type LineItem = { id?: number; description: string | null; quantity: string | null; unit_price: string | null;
  amount: string | null };
export type Issue = { id: number; code: string; severity: "error" | "warning" | "info"; field: string | null;
  message: string; details: Record<string, unknown>; related_invoice_id: string | null };
export type Invoice = {
  id: string; document_id: string; source_ref: string; page_start: number | null; page_end: number | null;
  invoice_number: string | null; invoice_date: string | null; supplier_name: string | null;
  customer_name: string | null; subtotal: string | null; tax: string | null; total: string | null;
  currency: string | null; review_status: string; extraction_method: string;
  field_meta?: Record<string, FieldMeta>; line_items?: LineItem[]; issues?: Issue[];
  corrections?: { field: string; old_value: string | null; new_value: string | null; by: string; at: string }[];
  error_count?: number; warning_count?: number;
};

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("X-API-Key", API_KEY);
  if (init.body && !(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  const res = await fetch(`${API_URL}${path}`, { ...init, headers, cache: "no-store" });
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch {}
    throw new ApiError(res.status, msg);
  }
  return res.status === 204 ? (undefined as T) : res.json();
}

export const fileUrl = (docId: string) => `${API_URL}/api/documents/${docId}/file?api_key=${encodeURIComponent(API_KEY)}`;

export const FIELDS: { key: keyof Invoice; label: string; type?: string }[] = [
  { key: "invoice_number", label: "Invoice number" },
  { key: "invoice_date", label: "Invoice date", type: "date" },
  { key: "supplier_name", label: "Supplier" },
  { key: "customer_name", label: "Customer" },
  { key: "subtotal", label: "Subtotal" },
  { key: "tax", label: "Tax" },
  { key: "total", label: "Total" },
  { key: "currency", label: "Currency" },
];

export function fmtBytes(n: number) {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function fmtMs(ms: number | null | undefined) {
  if (ms == null) return "–";
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

/** Escape text, then re-enable only the <mark> tags produced by Postgres ts_headline. */
export function safeHighlight(snippet: string) {
  const esc = snippet.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  return esc.replace(/&lt;mark&gt;/g, "<mark>").replace(/&lt;\/mark&gt;/g, "</mark>");
}
