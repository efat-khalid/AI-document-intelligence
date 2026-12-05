from sqlalchemy import create_engine, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


_settings = get_settings()
engine = create_engine(_settings.database_url, pool_pre_ping=True, pool_size=10, max_overflow=20)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Create extensions, tables and search indexes (idempotent)."""
    from app import models  # noqa: F401  (register models)

    # Several API processes start at once: a transaction-scoped advisory lock makes
    # schema creation run in one process at a time (others then find everything existing).
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(724501)"))
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        conn.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        Base.metadata.create_all(conn)
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_chunks_tsv ON chunks USING GIN (to_tsvector('english', text))"))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_invoices_supplier_trgm ON invoices USING GIN (supplier_name gin_trgm_ops)"))
        conn.execute(text(
            "CREATE INDEX IF NOT EXISTS ix_chunks_embedding ON chunks USING hnsw (embedding vector_cosine_ops)"))
