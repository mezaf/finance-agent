"""
data_load/project_invoices.py — Suggest the date and total of a project PDF (INT-009).

Local text extraction only. Every value is a suggestion the user confirms before it is stored;
what cannot be read is left empty, never guessed (INV-05).
"""

from __future__ import annotations

import datetime
import re

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover
    PdfReader = None

_MONEY = re.compile(r"(?<![\d.,/])(\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?|\d+(?:[.,]\d{1,2})?)(?![\d.,/])")
_TOTAL = re.compile(r"\btotal\b", re.IGNORECASE)
_NOT_THE_TOTAL = re.compile(r"sub\s*-?\s*total|total\s+(iva|imp|desc)", re.IGNORECASE)
_DATE = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})\b")
_USD = re.compile(r"\bUSD\b|U\$S|US\$|\bd[oó]lares\b", re.IGNORECASE)


def parse_amount(text: str) -> float | None:
    """Read 1.234.567,89 or 1,234,567.89; a final group of one or two digits is the decimals."""
    match = re.search(r"[.,](\d{1,2})$", text)
    whole, cents = (text[: match.start()], match.group(1)) if match else (text, "0")
    digits = re.sub(r"\D", "", whole)
    return float(f"{digits}.{cents}") if digits else None


def _find_total(lines: list[str]) -> float | None:
    found = None
    for index, line in enumerate(lines):
        if not _TOTAL.search(line) or _NOT_THE_TOTAL.search(line):
            continue
        amounts = _MONEY.findall(line[_TOTAL.search(line).end():])
        if not amounts and index + 1 < len(lines):
            amounts = _MONEY.findall(lines[index + 1])
        if amounts and (value := parse_amount(amounts[-1])):
            found = value  # the last total of the document is the final one
    return found


def _find_date(lines: list[str]) -> str | None:
    ordered = [l for l in lines if re.search(r"fecha(?!\s*(de\s*)?v(to|enc))", l, re.IGNORECASE)] + lines
    for line in ordered:
        for day, month, year in _DATE.findall(line):
            try:
                return datetime.date(
                    int(year) + (2000 if len(year) == 2 else 0), int(month), int(day)
                ).isoformat()
            except ValueError:
                continue
    return None


def suggest_from_text(text: str) -> dict:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return {
        "date": _find_date(lines),
        "amount": _find_total(lines),
        "currency": "USD" if _USD.search(text) else "ARS",
        "has_text": bool(lines),
    }


def read_project_pdf(pdf_path: str) -> dict:
    if PdfReader is None:
        raise ImportError("pypdf is required to read PDF files")
    try:
        text = "\n".join(page.extract_text() or "" for page in PdfReader(pdf_path).pages)
    except Exception:
        text = ""  # unreadable or protected: the user types the values
    return suggest_from_text(text)
