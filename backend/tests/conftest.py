"""Test configuration: real Postgres test database, Celery eager mode, rule-based extractor."""
import os
import random
import sys
import tempfile

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://docintel:docintel@localhost:5432/docintel_test")
os.environ["CELERY_EAGER"] = "true"
os.environ["LLM_PROVIDER"] = "heuristic"
os.environ["EMBEDDING_PROVIDER"] = "hash"
os.environ["STORAGE_DIR"] = tempfile.mkdtemp(prefix="docintel-test-")
os.environ["API_KEY"] = "test-key"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402

from eval import generate_dataset as gen  # noqa: E402


@pytest.fixture(scope="session")
def db_setup():
    from app import models  # noqa: F401
    from app.db import Base, engine, init_db

    Base.metadata.drop_all(engine)
    init_db()
    yield
    engine.dispose()


@pytest.fixture()
def clean_db(db_setup):
    from sqlalchemy import text

    from app.db import engine

    with engine.begin() as conn:
        conn.execute(text("TRUNCATE documents, invoices, line_items, validation_issues, pages, chunks, "
                          "processing_events, corrections CASCADE"))
    yield


@pytest.fixture()
def client(clean_db):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as c:
        c.headers.update({"X-API-Key": "test-key"})
        yield c


@pytest.fixture()
def rng():
    return random.Random(1234)


@pytest.fixture()
def sample_invoice(rng):
    inv = gen.make_invoice(rng, 1)
    while len(inv["line_items"]) > 10 or inv["customer_name"] is None:
        inv = gen.make_invoice(rng, 1)
    return inv


@pytest.fixture()
def sample_pdf(sample_invoice):
    return gen.render_pdf(sample_invoice, "T1")


@pytest.fixture()
def scanned_png(sample_invoice, rng):
    import cv2

    img = gen.degrade(gen.pdf_to_images(gen.render_pdf(sample_invoice, "T1"), dpi=200)[0], rng, "medium")
    ok, enc = cv2.imencode(".png", img)
    return enc.tobytes()
