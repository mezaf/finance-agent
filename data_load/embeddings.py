"""
data_load/embeddings.py — Task 3: Embedding.

Vectorizes transactions locally (384-dim, L2-normalized) for semantic search.
Primary backend: local sentence-transformers (`all-MiniLM-L6-v2`) loaded offline-safe.
Fallback backend: deterministic zero-dependency 384-dim bilingual EN/ES + Argentine
finance semantic concept & blake2b n-gram encoder (`local_semantic_hash`) so local
semantic search works offline and without paid APIs (INV-09).

What gets embedded: normalized_merchant, description (deduplicated), category,
macro_group, and notes — normalized (lowercase, collapsed whitespace).
What does NOT get embedded: raw numeric amount, date, close_date (INV-09 / domain.md).
"""

from __future__ import annotations

import hashlib
import math
import os
import re
import unicodedata

_MODEL_NAME = "all-MiniLM-L6-v2"  # 384-dim, fast on CPU
EMBEDDING_DIM = 384

_CONCEPT_SLOTS = 32
_HASH_OFFSET = _CONCEPT_SLOTS
_HASH_DIMS = EMBEDDING_DIM - _HASH_OFFSET
_CONCEPT_WEIGHT = 2.5

_model = None


def _compile_concept_patterns(
    buckets: tuple[tuple[str, tuple[str, ...]], ...],
) -> tuple[tuple[int, str, re.Pattern[str]], ...]:
    compiled: list[tuple[int, str, re.Pattern[str]]] = []
    for idx, (name, terms) in enumerate(buckets):
        parts: list[str] = []
        for term in terms:
            escaped = re.escape(term).replace(r"\ ", r"\s+")
            parts.append(rf"(?<!\w){escaped}(?!\w)")
        pattern = re.compile("|".join(parts), re.IGNORECASE)
        compiled.append((idx, name, pattern))
    return tuple(compiled)


# Bilingual EN/ES + Argentine finance semantic concept buckets (each maps to an
# orthogonal dimension in [0, _CONCEPT_SLOTS)).
_CONCEPT_BUCKETS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "coffee_cafe",
        (
            "coffee",
            "cafe",
            "cafeteria",
            "starbucks",
            "tienda de cafe",
            "havanna",
            "cafe martinez",
            "martinez",
            "bonafide",
            "kahwa",
            "espresso",
            "latte",
            "medialunas",
            "patisserie",
        ),
    ),
    (
        "food_delivery",
        (
            "delivery",
            "rappi",
            "pedidosya",
            "pedidos ya",
            "ubereats",
            "uber eats",
            "comida",
            "envio",
        ),
    ),
    (
        "supermarket_groceries",
        (
            "supermarket",
            "supermercado",
            "groceries",
            "grocery",
            "carrefour",
            "coto",
            "jumbo",
            "disco",
            "vea",
            "dia",
            "changomas",
            "chango mas",
            "makro",
            "vital",
            "almacen",
            "verduleria",
            "carniceria",
        ),
    ),
    (
        "streaming_subscriptions",
        (
            "streaming",
            "subscription",
            "suscripcion",
            "netflix",
            "spotify",
            "hbo",
            "max",
            "disney",
            "youtube",
            "paramount",
            "prime video",
            "apple.com/bill",
            "flow",
            "directv",
            "google one",
            "icloud",
            "chatgpt",
            "openai",
            "claude",
        ),
    ),
    (
        "taxes_fees_fx",
        (
            "tax",
            "taxes",
            "impuesto",
            "impuestos",
            "fee",
            "fees",
            "comision",
            "mantenimiento",
            "sellos",
            "pais",
            "imp.pais",
            "rg 4815",
            "db.rg",
            "rg 5617",
            "percep",
            "percepcion",
            "afip",
            "arca",
            "arba",
            "agip",
            "interes",
            "intereses",
            "financiacion",
            "punitorio",
            "iva",
        ),
    ),
    (
        "transfers_card_payments",
        (
            "transfer",
            "transferencia",
            "su pago",
            "tu pago",
            "pago tarjeta",
            "pago visa",
            "pago master",
            "debito automatico",
            "cuenta propia",
        ),
    ),
    (
        "utilities_bills",
        (
            "utility",
            "utilities",
            "servicio",
            "servicios",
            "luz",
            "gas",
            "agua",
            "internet",
            "telefono",
            "celular",
            "edenor",
            "edesur",
            "metrogas",
            "aysa",
            "abl",
            "fibertel",
            "telecom",
            "telecentro",
            "movistar",
            "claro",
            "tuenti",
            "personal",
        ),
    ),
    (
        "health_pharmacy",
        (
            "health",
            "salud",
            "pharmacy",
            "farmacia",
            "farmacity",
            "medico",
            "doctor",
            "hospital",
            "clinica",
            "sanatorio",
            "osde",
            "swiss medical",
            "galeno",
            "omint",
            "medife",
            "prepaga",
            "odontologo",
        ),
    ),
    (
        "housing_rent",
        (
            "housing",
            "rent",
            "alquiler",
            "expensas",
            "inmobiliaria",
            "consorcio",
            "hogar",
            "casa",
            "depto",
        ),
    ),
    (
        "dining_restaurants_leisure",
        (
            "restaurant",
            "restaurante",
            "resto",
            "dining",
            "dinner",
            "lunch",
            "comida",
            "cerveceria",
            "bar",
            "burger",
            "mc donalds",
            "mcdonalds",
            "burger king",
            "pizza",
            "cine",
            "cinemark",
            "hoyts",
            "steam",
            "playstation",
            "leisure",
            "ocio",
            "entretenimiento",
            "heladeria",
        ),
    ),
    (
        "transport_fuel",
        (
            "transport",
            "transporte",
            "uber",
            "cabify",
            "didi",
            "taxi",
            "sube",
            "nafta",
            "combustible",
            "fuel",
            "ypf",
            "shell",
            "axion",
            "peaje",
            "autopista",
            "estacionamiento",
            "vuelo",
            "aerolineas",
        ),
    ),
    (
        "insurance",
        (
            "insurance",
            "seguro",
            "seguros",
            "la caja",
            "sancor",
            "allianz",
            "mapfre",
            "zurich",
            "federacion patronal",
            "rivadavia",
        ),
    ),
    (
        "savings_investments",
        (
            "savings",
            "ahorro",
            "investment",
            "inversion",
            "plazo fijo",
            "fci",
            "fondo comun",
            "balanz",
            "iol",
            "invertironline",
            "bull market",
            "broker",
            "cedear",
            "bonos",
            "caucion",
            "crypto",
            "usdt",
            "btc",
            "dolar mep",
        ),
    ),
    (
        "income_salary",
        (
            "income",
            "ingreso",
            "salary",
            "sueldo",
            "haberes",
            "honorarios",
            "freelance",
            "dividendo",
            "dividendos",
            "rendimiento",
        ),
    ),
)

_COMPILED_CONCEPTS = _compile_concept_patterns(_CONCEPT_BUCKETS)


def get_model():
    """
    Lazy-load the local SentenceTransformer model once per process (offline-safe).

    Respects FINANCE_EMBEDDING_BACKEND:
      - 'local_hash' (or 'local_semantic_hash'): force zero-dependency local fallback.
      - 'auto' (default): try local SentenceTransformer without network access,
        falling back cleanly on ImportError, OSError, or any offline load error.
    """
    global _model
    backend_pref = os.environ.get("FINANCE_EMBEDDING_BACKEND", "auto").strip().lower()
    if backend_pref in ("local_hash", "local_semantic_hash"):
        return None

    if _model is None:
        try:
            from sentence_transformers import SentenceTransformer

            try:
                _model = SentenceTransformer(_MODEL_NAME, local_files_only=True)
            except TypeError:
                _model = SentenceTransformer(_MODEL_NAME)
        except Exception:
            _model = False
    return _model if _model is not False else None


def get_embedding_backend() -> str:
    """Return active embedding backend: 'sentence_transformers' or 'local_semantic_hash'."""
    return "sentence_transformers" if get_model() is not None else "local_semantic_hash"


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


def _fold_accents(text: str) -> str:
    """Fold Unicode accents/diacritics to ASCII base characters."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _l2_normalize(vector: list[float]) -> list[float]:
    """L2-normalize a vector to unit length."""
    norm = math.sqrt(sum(v * v for v in vector))
    if norm <= 0.0:
        return vector
    return [v / norm for v in vector]


def _hash_feature(vec: list[float], feature: str, weight: float) -> None:
    """Project a feature string into [_HASH_OFFSET, EMBEDDING_DIM) via blake2b."""
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    h = int.from_bytes(digest, "little", signed=False)
    idx = _HASH_OFFSET + (h % _HASH_DIMS)
    sign = 1.0 if ((h >> 63) == 0) else -1.0
    vec[idx] += sign * weight


def _encode_local_semantic(text: str) -> list[float]:
    """
    Deterministic pure-Python 384-dim L2-normalized semantic vector encoder.

    Combines:
      1. Bilingual EN/ES + Argentine finance concept projection into dedicated
         orthogonal dimensions [0, 32).
      2. Deterministic blake2b signed hashing of word tokens, word bigrams, and
         character 3-gram/4-gram substrings into [32, 384).
    """
    folded = normalize_description(_fold_accents(text))
    if not folded:
        folded = "unknown"

    vec = [0.0] * EMBEDDING_DIM

    # 1. Concept layer (binary per concept bucket to avoid synonym inflation)
    for dim_idx, _, pattern in _COMPILED_CONCEPTS:
        if pattern.search(folded) is not None:
            vec[dim_idx] = _CONCEPT_WEIGHT

    # 2. Token + bigram + character 3-gram/4-gram hashing layer
    tokens = re.findall(r"[a-z0-9]+", folded)
    if not tokens:
        tokens = ["unknown"]

    seen_tokens: set[str] = set()
    for tok in tokens:
        if tok not in seen_tokens:
            seen_tokens.add(tok)
            _hash_feature(vec, f"w:{tok}", 1.0)

        tok_len = len(tok)
        if tok_len >= 3:
            seen_ngrams: set[str] = set()
            for n in (3, 4):
                if tok_len >= n:
                    for i in range(tok_len - n + 1):
                        gram = tok[i : i + n]
                        if gram not in seen_ngrams:
                            seen_ngrams.add(gram)
                            _hash_feature(vec, f"g{n}:{gram}", 0.35)

    seen_bigrams: set[str] = set()
    for i in range(len(tokens) - 1):
        bigram = f"{tokens[i]} {tokens[i + 1]}"
        if bigram not in seen_bigrams:
            seen_bigrams.add(bigram)
            _hash_feature(vec, f"b:{bigram}", 0.75)

    return _l2_normalize(vec)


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
    """Generates a 384-float L2-normalized semantic vector from text."""
    normalized = normalize_description(text)
    if not normalized:
        normalized = "unknown"

    model = get_model()
    if model is not None:
        try:
            try:
                raw = model.encode(normalized, normalize_embeddings=True)
            except TypeError:
                raw = model.encode(normalized)
            vector = [float(x) for x in (raw.tolist() if hasattr(raw, "tolist") else raw)]
            return _l2_normalize(vector)
        except Exception:
            pass

    return _encode_local_semantic(normalized)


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
