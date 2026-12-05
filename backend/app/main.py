import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.documents import jobs_router, router as documents_router
from app.api.invoices import router as invoices_router
from app.config import get_settings
from app.db import engine, init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
settings = get_settings()


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    yield


app = FastAPI(title=settings.app_name, version="1.0.0", lifespan=lifespan,
              description="Upload invoices, receipts, scanned PDFs, images and spreadsheets; extract, validate, "
                          "cross-verify and search them. Authenticate with the `X-API-Key` header.")
app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
                   allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    if request.url.path.endswith("/file"):   # previews are embedded by the frontend origin only
        origins = " ".join(o.strip() for o in settings.cors_origins.split(",") if o.strip())
        response.headers.setdefault("Content-Security-Policy", f"frame-ancestors 'self' {origins}")
    else:
        response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


app.include_router(documents_router)
app.include_router(jobs_router)
app.include_router(invoices_router)


@app.get("/health", tags=["system"])
def health():
    db_ok = True
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "database": db_ok, "llm_provider": settings.llm_provider,
            "embedding_provider": settings.embedding_provider}
