"""
data_load/bank.py — Task 0: Bank Identification.

Determines which bank issued an uploaded PDF statement using deterministic
pattern matching on the first page's text / header and account metadata.
No LLM inference or guessing.
"""

import os
import re

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - optional in lightweight test/runtime envs
    PdfReader = None

from data_load.balanz import BANK as BALANZ, is_balanz_statement

_COPY_SUFFIX_RE = re.compile(r"(?:[\s_-]*\(\d+\))+$")


def normalize_pattern(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (value or "").lower())


def strip_copy_suffix(filename: str) -> str:
    """
    Remove OS duplicate copy suffixes (e.g. ' (1)', '_(2)', '-(3)') before the file extension.

    Used for resilient filename-fallback matching while preserving the original
    filename for statement auditability (INV-05).
    """
    if not filename:
        return ""
    stem, ext = os.path.splitext(filename)
    cleaned_stem = _COPY_SUFFIX_RE.sub("", stem).rstrip()
    return f"{cleaned_stem}{ext}"


# Known bank identifier patterns for Argentine bank statements
BANK_PATTERNS = {
    "bbva": [
        "bbva",
        "banco bilbao vizcaya",
        "bbva argentina",
        "cuit 30-50000319-3",
        "30500003193",
    ],
    "galicia": [
        "banco galicia",
        "banco de galicia",
        "galicia",
        "cuit 30-50000173-5",
        "30500001735",
    ],
    "bna": [
        "banco nacion",
        "banco nación",
        "bna",
        "banco de la nacion argentina",
        "banco de la nación argentina",
        "cuit 30-50001091-2",
        "30500010912",
        "nativa internacional",
        "30-50001091-2",
    ],
    "santander": [
        "santander",
        "santander rio",
        "santander río",
        "banco santander",
        "cuit 30-50000845-4",
        "30500008454",
    ],
    "cencopay": [
        "cencopay",
        "cenco pay",
        "cen co pay",
        "cencopay sa",
        "cencopay s.a.",
        "cencopay s.a",
        "cencopay payment",
        "cencopay settlement",
        "cencopay movimientos",
        "cencopay estados de cuenta",
        "cencodev",
    ],
}

BANK_CUITS = {
    "bbva": "30-50000319-3",
    "galicia": "30-50000173-5",
    "bna": "30-50001091-2",
    "santander": "30-50000845-4",
}

# BCRA 3-digit entity prefix for explicitly labeled account-header CBUs (INV-05)
BCRA_CBU_ENTITY_MAP = {
    "007": "galicia",
    "017": "bbva",
    "011": "bna",
    "072": "santander",
}

# Explicit 'CBU' label followed by a 22-digit CBU (allowing optional spaces/hyphens inside the 22 digits).
# Intentionally ignores unlabeled 22-digit counterparty CBUs inside transaction descriptions.
_LABELED_CBU_RE = re.compile(
    r"\bCBU\b\s*[:#-]?\s*((?:\d[ \-]?){21}\d)(?!\d)",
    re.IGNORECASE,
)

# Unambiguous official issuer signatures for scanning continuation/legal pages (pages 2..N)
STRONG_ISSUER_SIGNATURES = {
    "galicia": [
        BANK_CUITS["galicia"],
        "30500001735",
        "banco de galicia y buenos aires",
        "bancogalicia.com",
    ],
    "bbva": [
        BANK_CUITS["bbva"],
        "30500003193",
        "banco bbva argentina",
    ],
    "bna": [
        BANK_CUITS["bna"],
        "30500010912",
        "banco de la nacion argentina",
        "banco de la nación argentina",
    ],
    "santander": [
        BANK_CUITS["santander"],
        "30500008454",
        "banco santander argentina",
        "banco santander rio",
        "banco santander río",
    ],
    "cencopay": [
        "cencopay s.a.",
        "cencopay s.a",
        "cencopay sa",
    ],
}


def extract_first_page_text(pdf_path: str) -> str:
    """Extract only page one, where the statement issuer is identified."""
    if not os.path.exists(pdf_path):
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")
    if PdfReader is None:
        raise ImportError("pypdf is required to extract text from PDF statements")

    try:
        reader = PdfReader(pdf_path)
        if len(reader.pages) == 0:
            return ""

        return reader.pages[0].extract_text() or ""
    except Exception as e:
        raise ValueError(f"Failed to read PDF file '{pdf_path}': {e}")


def extract_remaining_pages_text(pdf_path: str) -> str:
    """Extract text from pages 2..N for deterministic legal-footer issuer fallback."""
    if PdfReader is None or not os.path.exists(pdf_path):
        return ""
    try:
        reader = PdfReader(pdf_path)
        if len(reader.pages) <= 1:
            return ""
        return "\n".join((page.extract_text() or "") for page in reader.pages[1:])
    except Exception:
        return ""


def _extract_cbu_banks(text: str) -> set[str]:
    """Extract deterministic bank matches from explicitly labeled 22-digit account CBUs."""
    banks: set[str] = set()
    for match in _LABELED_CBU_RE.finditer(text or ""):
        digits = re.sub(r"[^0-9]", "", match.group(1))
        if len(digits) == 22:
            bank_key = BCRA_CBU_ENTITY_MAP.get(digits[:3])
            if bank_key:
                banks.add(bank_key)
    return banks


def _match_strong_issuer_signatures(text: str) -> set[str]:
    """Match unambiguous official issuer names, domains, or CUITs on continuation/legal pages."""
    normalized = normalize_pattern(text)
    if not normalized:
        return set()
    matched: set[str] = set()
    for bank_key, signatures in STRONG_ISSUER_SIGNATURES.items():
        if any(normalize_pattern(sig) in normalized for sig in signatures):
            matched.add(bank_key)
    return matched


def identify_bank(pdf_path: str, filename: str | None = None) -> dict:
    """
    Task 0: Bank Identification.
    
    Determines which bank issued each uploaded PDF via deterministic pattern match.
    Returns: { "file": filename, "bank": bank_name }
    
    Rule: If no bank can be confidently identified, stop and raise ValueError.
    Do NOT guess or fall back to a default extractor.
    """
    target_filename = filename or os.path.basename(pdf_path)
    text = extract_first_page_text(pdf_path)
    normalized_text = normalize_pattern(text)

    if is_balanz_statement(text):
        return {"file": target_filename, "bank": BALANZ}

    bank_hits = {bank_key: [] for bank_key in BANK_PATTERNS}
    for bank_key, patterns in BANK_PATTERNS.items():
        for pattern in patterns:
            if normalize_pattern(pattern) in normalized_text:
                bank_hits[bank_key].append(pattern)

    matched_banks = {bank_key for bank_key, hits in bank_hits.items() if hits}

    # Strong identifiers outweigh generic account/card markers. This prevents a
    # Cencopay statement from being rejected when a BNA-issued card number appears in
    # the account metadata, while still allowing real BNA statements to match.
    if "cencopay" in matched_banks:
        explicit_cencopay = any(
            normalize_pattern(pattern) in normalized_text
            for pattern in [
                "cencopay",
                "cenco pay",
                "cen co pay",
                "cencopay sa",
                "cencopay s.a.",
                "cencopay payment",
                "cencopay settlement",
                "cencopay movimientos",
                "cencopay estados de cuenta",
            ]
        )
        if explicit_cencopay:
            return {"file": target_filename, "bank": "cencopay"}

    # Issuer CUITs are stronger evidence than bank or card names mentioned in text.
    cuit_matches = {
        bank_key
        for bank_key, cuit in BANK_CUITS.items()
        if normalize_pattern(cuit) in normalized_text
    }
    if len(cuit_matches) == 1:
        return {"file": target_filename, "bank": cuit_matches.pop()}
    if len(cuit_matches) > 1:
        raise ValueError(
            f"Ambiguous issuer CUITs for '{target_filename}': matched multiple banks {sorted(cuit_matches)}"
        )

    # Deterministic fallbacks when Page 1 uses an image logo without issuer text/CUIT:
    #   (a) Explicitly labeled account-header CBU (BCRA 3-digit entity prefix) on Page 1
    #   (b) Unambiguous official issuer signatures on remaining pages (pages 2..N)
    if not matched_banks and not cuit_matches:
        cbu_banks = _extract_cbu_banks(text)
        remaining_text = extract_remaining_pages_text(pdf_path)
        remaining_banks = _match_strong_issuer_signatures(remaining_text)
        fallback_banks = cbu_banks | remaining_banks
        if len(fallback_banks) == 1:
            return {"file": target_filename, "bank": fallback_banks.pop()}
        if len(fallback_banks) > 1:
            raise ValueError(
                f"Ambiguous bank identification for '{target_filename}': "
                f"conflicting issuer evidence {sorted(fallback_banks)}"
            )

    # If header text pattern fails or is empty, try exact prefix/keyword match on filename
    if not matched_banks and target_filename:
        cleaned_name = strip_copy_suffix(target_filename)
        lower_name = normalize_pattern(cleaned_name)
        for bank_key in BANK_PATTERNS:
            if normalize_pattern(bank_key) in lower_name:
                matched_banks.add(bank_key)

    if len(matched_banks) == 1:
        detected_bank = matched_banks.pop()
        return {
            "file": target_filename,
            "bank": detected_bank,
        }

    if len(matched_banks) > 1:
        if "cencopay" in matched_banks and any(
            phrase in normalized_text
            for phrase in [
                "cencopay",
                "cenco pay",
                "cencopay sa",
                "cencopay settlement",
                "cencopay movimientos",
                "estado de cuenta cencopay",
            ]
        ):
            return {"file": target_filename, "bank": "cencopay"}
        raise ValueError(
            f"Ambiguous bank identification for '{target_filename}': matched multiple banks {list(matched_banks)}"
        )

    raise ValueError(
        f"Could not confidently identify bank for file '{target_filename}'. No deterministic bank signature matched."
    )
