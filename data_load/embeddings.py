"""
data_load/embeddings.py — Task 3: Embedding.

Vectorizes transactions locally using all-MiniLM-L6-v2 (384-dim) for semantic search.
What gets embedded: normalized_merchant, description (deduplicated), category,
macro_group, and notes — normalized (lowercase, collapsed whitespace).
What does NOT get embedded: raw numeric amount, date, close_date (INV-09 / domain.md).
"""

from __future__ import annotations

import re

_MODEL_NAME = "all-MiniLM-L6-v2"  # 384-dim, fast on CPU
_model = None


def get_model():
    """Lazy-load the SentenceTransformer model once per process."""
    global _model
    if _model is None:
        try:
            from sentence_transformers import SentenceTransformer

            _model = SentenceTransformer(_MODEL_NAME)
        except ImportError:
            _model = False
    return _model if _model is not False else None


def normalize_description(description: str) -> str:
    """
    Normalizes a text string for embedding:
      - lowercase
      - collapse multiple spaces
      - keep merchant identity and installment tags intact
    """
    if not description:
        return ""
    text = str(description).lower().strip()
    text = re.sub(r"\s+", " ", text)
    return text


def build_embedding_text(txn: dict) -> str:
    """
    Build enriched semantic text for a transaction embedding.

    Combines normalized_merchant, description (deduplicating tokens already
    present in normalized_merchant), category, macro_group, and notes.
    Strictly excludes raw numeric amount, date, and close_date.
    """
    if not isinstance(txn, dict):
        return ""

    parts: list[str] = []

    merchant_norm = normalize_description(txn.get("normalized_merchant") or "")
    desc_norm = normalize_description(txn.get("description") or "")

    if merchant_norm:
        parts.append(merchant_norm)
        if desc_norm and desc_norm != merchant_norm:
            merchant_tokens = set(merchant_norm.split())
            extra_tokens = [tok for tok in desc_norm.split() if tok not in merchant_tokens]
            if extra_tokens:
                parts.append(" ".join(extra_tokens))
    elif desc_norm:
        parts.append(desc_norm)

    for field in ("category", "macro_group", "notes"):
        val = normalize_description(txn.get(field) or "")
        if val:
            parts.append(val)

    return normalize_description(" ".join(parts))


def encode_text(text: str) -> list[float]:
    """Generates a 384-float vector from normalized text."""
    normalized = normalize_description(text)
    if not normalized:
        normalized = "unknown"

    model = get_model()
    if model is not None:
        vector = model.encode(normalized).tolist()
    else:
        # Fallback dummy zero vector if sentence_transformers package is missing
        vector = [0.0] * 384

    return vector


def encode_transaction(txn: dict) -> list[float]:
    """Generates a 384-float semantic vector for a transaction dictionary."""
    return encode_text(build_embedding_text(txn))


def generate_embeddings_for_transactions(transactions: list[dict]) -> list[dict]:
    """
    Task 3: Embedding.

    Generates enriched local embedding vectors ONLY after Task 2 categorization completes.
    Attaches vector as 'embedding' key on each transaction dictionary.
    """
    processed = []
    for txn in transactions:
        updated_txn = dict(txn)
        updated_txn["embedding"] = encode_transaction(updated_txn)
        processed.append(updated_txn)
    return processed
