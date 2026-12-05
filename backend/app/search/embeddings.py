"""Text embeddings for semantic search.

* fastembed (default in Docker): BAAI/bge-small-en-v1.5, 384-dim, runs locally on CPU (ONNX),
  no API key and no data leaves the server.
* hash: deterministic feature-hashing of words + character trigrams. No model download; used in
  tests/offline. It captures lexical similarity only and is a fallback, not true semantics.
"""
import hashlib
import logging
import math
import re
from functools import lru_cache

from app.config import get_settings

log = logging.getLogger(__name__)


def _hash_embed(text: str, dim: int) -> list[float]:
    vec = [0.0] * dim
    tokens = re.findall(r"[a-z0-9]+", text.lower())
    feats = tokens + [t[i:i + 3] for t in tokens if len(t) > 3 for i in range(len(t) - 2)]
    for f in feats:
        h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "little")
        vec[h % dim] += 1.0 if (h >> 63) & 1 else -1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


@lru_cache
def _fastembed_model():
    from fastembed import TextEmbedding

    # one ONNX thread per worker process: N worker processes x all-cores threads would oversubscribe the CPU
    return TextEmbedding(model_name=get_settings().embedding_model, threads=get_settings().embedding_threads)


def embed_texts(texts: list[str], query: bool = False) -> list[list[float]]:
    s = get_settings()
    if s.embedding_provider == "fastembed":
        try:
            model = _fastembed_model()
            gen = model.query_embed(texts) if query else model.embed(texts)
            return [list(map(float, v)) for v in gen]
        except Exception as exc:  # noqa: BLE001 - degrade gracefully, keep the pipeline running
            log.warning("fastembed unavailable (%s); falling back to hash embeddings", exc)
    return [_hash_embed(t, s.embedding_dim) for t in texts]


def chunk_text(text: str, size: int = 1200, overlap: int = 150) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= size:
        return [text]
    chunks, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        cut = text.rfind("\n", start + size // 2, end)
        end = cut if cut != -1 and end < len(text) else end
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [c for c in chunks if c]
