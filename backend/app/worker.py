"""Celery tasks. Large PDFs are split into page batches processed in parallel (chord)."""
import logging
import uuid

from celery import Celery, chord
from celery.signals import worker_process_init

from app.config import get_settings
from app.pipeline.pdf import CorruptedFileError
from app.services import processing

log = logging.getLogger(__name__)
s = get_settings()

celery_app = Celery("docintel", broker=s.redis_url, backend=s.redis_url)
celery_app.conf.update(
    task_always_eager=s.celery_eager,
    task_eager_propagates=False,
    task_acks_late=True,                 # a crashed worker does not lose the job
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,        # fair scheduling for long OCR tasks
    task_soft_time_limit=1800,
    task_time_limit=2000,
    result_expires=3600,
    task_routes={"docintel.ingest_pdf_range": {"queue": "ocr"}},
    task_default_queue="default",
)


@worker_process_init.connect
def _warm_up(**_):
    """Load the embedding model once per worker process at start-up, so the first
    documents are not slowed down (and their processing time not inflated) by model loading."""
    try:
        from app.search.embeddings import embed_texts
        embed_texts(["warm-up"])
    except Exception:  # noqa: BLE001
        log.warning("embedding warm-up failed", exc_info=True)


@celery_app.task(name="docintel.process_document", bind=True, max_retries=0)
def process_document(self, doc_id: str):
    did = uuid.UUID(doc_id)
    try:
        batches = processing.prepare(did)
        if batches:
            # Small PDFs (one batch) are processed in this task: fanning out would only add queue
            # waiting time. Large PDFs fan out so all workers share the pages.
            if s.celery_eager or len(batches) == 1:
                for a, b in batches:
                    processing.ingest_pdf_range(did, a, b)
                processing.finalize(did)
            else:
                chord([ingest_pdf_range.s(doc_id, a, b) for a, b in batches])(
                    finalize_document.s(doc_id).on_error(on_chord_error.s(doc_id)))
        else:
            processing.ingest_inline(did)
            processing.finalize(did)
    except CorruptedFileError as exc:
        processing.mark_failed(did, str(exc))
    except Exception as exc:  # noqa: BLE001
        log.exception("processing failed for %s", doc_id)
        processing.mark_failed(did, f"{type(exc).__name__}: {exc}")


@celery_app.task(name="docintel.ingest_pdf_range", bind=True, autoretry_for=(OSError,), retry_backoff=True,
                 max_retries=2)
def ingest_pdf_range(self, doc_id: str, start: int, end: int):
    return processing.ingest_pdf_range(uuid.UUID(doc_id), start, end)


@celery_app.task(name="docintel.finalize_document")
def finalize_document(_batch_results, doc_id: str):
    did = uuid.UUID(doc_id)
    try:
        return processing.finalize(did)
    except Exception as exc:  # noqa: BLE001
        log.exception("finalize failed for %s", doc_id)
        processing.mark_failed(did, f"{type(exc).__name__}: {exc}")


@celery_app.task(name="docintel.on_chord_error")
def on_chord_error(request, exc, traceback, doc_id: str):
    processing.mark_failed(uuid.UUID(doc_id), f"page batch failed: {exc}")


def enqueue(doc_id) -> None:
    process_document.delay(str(doc_id))
