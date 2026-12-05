"""Keyword (Postgres full-text + trigram), semantic (pgvector) and hybrid search."""
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import Session

from app.models import Chunk, Document, Invoice
from app.search.embeddings import embed_texts


def _invoice_filters(supplier=None, customer=None, date_from: date | None = None, date_to: date | None = None,
                     min_total: Decimal | None = None, max_total: Decimal | None = None, currency=None,
                     review_status=None, file_type=None):
    conds = []
    if supplier:
        conds.append(Invoice.supplier_name.ilike(f"%{supplier}%"))
    if customer:
        conds.append(Invoice.customer_name.ilike(f"%{customer}%"))
    if date_from:
        conds.append(Invoice.invoice_date >= date_from)
    if date_to:
        conds.append(Invoice.invoice_date <= date_to)
    if min_total is not None:
        conds.append(Invoice.total >= min_total)
    if max_total is not None:
        conds.append(Invoice.total <= max_total)
    if currency:
        conds.append(Invoice.currency == currency.upper())
    if review_status:
        conds.append(Invoice.review_status == review_status)
    if file_type:
        conds.append(Document.file_type == file_type)
    return conds


def keyword_search(db: Session, q: str, limit: int, filters: list) -> list[dict]:
    tsq = func.websearch_to_tsquery("english", q)
    tsv = func.to_tsvector("english", Chunk.text)
    rank = func.ts_rank_cd(tsv, tsq)
    like = f"%{q}%"
    stmt = (select(Chunk, Document, Invoice, rank.label("score"),
                   func.ts_headline("english", Chunk.text, tsq,
                                    "MaxWords=30,MinWords=10,StartSel=<mark>,StopSel=</mark>").label("snippet"))
            .join(Document, Document.id == Chunk.document_id)
            .outerjoin(Invoice, Invoice.id == Chunk.invoice_id)
            .where(or_(tsv.op("@@")(tsq), Invoice.invoice_number.ilike(like), Invoice.supplier_name.ilike(like),
                       Invoice.customer_name.ilike(like)), *filters)
            .order_by(text("score DESC")).limit(limit))
    return [_row(c, d, i, float(score or 0), snip, "keyword") for c, d, i, score, snip in db.execute(stmt)]


def semantic_search(db: Session, q: str, limit: int, filters: list) -> list[dict]:
    vec = embed_texts([q], query=True)[0]
    dist = Chunk.embedding.cosine_distance(vec)
    stmt = (select(Chunk, Document, Invoice, (1 - dist).label("score"))
            .join(Document, Document.id == Chunk.document_id)
            .outerjoin(Invoice, Invoice.id == Chunk.invoice_id)
            .where(*filters).order_by(dist).limit(limit))
    return [_row(c, d, i, float(score), None, "semantic") for c, d, i, score in db.execute(stmt)]


def _row(chunk: Chunk, doc: Document, inv: Invoice | None, score: float, snippet: str | None, mode: str) -> dict:
    return {
        "chunk_id": chunk.id, "document_id": str(doc.id), "filename": doc.filename, "file_type": doc.file_type,
        "page_number": chunk.page_number, "score": round(score, 4), "match": mode,
        "snippet": snippet or (chunk.text[:300] + ("…" if len(chunk.text) > 300 else "")),
        "invoice": None if inv is None else {
            "id": str(inv.id), "invoice_number": inv.invoice_number, "supplier_name": inv.supplier_name,
            "customer_name": inv.customer_name, "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else None,
            "total": str(inv.total) if inv.total is not None else None, "currency": inv.currency,
            "review_status": inv.review_status},
    }


def search(db: Session, q: str | None, mode: str = "hybrid", limit: int = 20, **filter_kwargs) -> list[dict]:
    filters = _invoice_filters(**filter_kwargs)
    if not q:
        # pure filtering over invoices
        stmt = (select(Invoice, Document).join(Document, Document.id == Invoice.document_id)
                .where(and_(*filters) if filters else True).order_by(Invoice.invoice_date.desc().nullslast())
                .limit(limit))
        out = []
        for inv, doc in db.execute(stmt):
            fake_chunk = Chunk(id=0, text=f"{inv.supplier_name or ''} {inv.invoice_number or ''}", page_number=inv.page_start)
            out.append(_row(fake_chunk, doc, inv, 1.0, None, "filter"))
        return out
    if mode == "keyword":
        return keyword_search(db, q, limit, filters)
    if mode == "semantic":
        return semantic_search(db, q, limit, filters)
    # hybrid: reciprocal rank fusion of both result lists
    kw = keyword_search(db, q, limit * 2, filters)
    sem = semantic_search(db, q, limit * 2, filters)
    fused: dict[int, dict] = {}
    for results in (kw, sem):
        for rank, r in enumerate(results):
            entry = fused.setdefault(r["chunk_id"], {**r, "score": 0.0, "match": r["match"]})
            entry["score"] += 1.0 / (60 + rank)
            if r["match"] != entry["match"]:
                entry["match"] = "keyword+semantic"
            if r["match"] == "keyword":
                entry["snippet"] = r["snippet"]
    ranked = sorted(fused.values(), key=lambda r: r["score"], reverse=True)[:limit]
    for r in ranked:
        r["score"] = round(r["score"], 5)
    return ranked
