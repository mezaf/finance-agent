"""
data_load/extractor.py — Task 1: Extraction.

Converts the raw PDF into a normalized statement extraction payload containing:
  - close_date
  - transactions[]
  - upcoming_installments[]
  - balance_snapshots[]
"""

from __future__ import annotations

import base64
import datetime
import json
import os
import re

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover - optional when not running LLM PDF extraction
    genai = None
    types = None

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - optional in lightweight test/runtime envs
    PdfReader = None

MODEL_NAME = "gemini-3.5-flash"
SPEC_DIR = os.path.join(os.path.dirname(__file__), "specs")

_client: genai.Client | None = None

_SPANISH_MONTHS = {
    "ENERO": 1,
    "FEBRERO": 2,
    "MARZO": 3,
    "ABRIL": 4,
    "MAYO": 5,
    "JUNIO": 6,
    "JULIO": 7,
    "AGOSTO": 8,
    "SEPTIEMBRE": 9,
    "SETIEMBRE": 9,
    "OCTUBRE": 10,
    "NOVIEMBRE": 11,
    "DICIEMBRE": 12,
}

_BBVA_MOVEMENTS_MARKER_RE = re.compile(r"\bmovimientos\s+en\s+cuentas\b", re.IGNORECASE)
_BBVA_TABLE_HEADER_RE = re.compile(
    r"^FECHA\s+ORIGEN\s+CONCEPTO\s+D[ÉE]BITO\s+CR[ÉE]DITO\s+SALDO\b",
    re.IGNORECASE,
)
_BBVA_MOVEMENTS_SECTION_START_RE = re.compile(
    r"^Movimientos\s+en\s+cuentas\b",
    re.IGNORECASE,
)
_BBVA_MOVEMENTS_SECTION_END_RE = re.compile(
    r"^(?:Transferencias\b|RECIBIDAS\b|ENVIADAS\s+ACEPTADAS\b|"
    r"Otros\s+productos\b|Pr[eé]stamos\s+y\s+adelantos\b|Legales\s+y\s+avisos\b)",
    re.IGNORECASE,
)
_BBVA_ACCOUNT_HEADER_RE = re.compile(
    r"^(CA|CC)\s*(\$|U\$S|USD)\s*((?=[0-9A-Za-z/-]*\d)[0-9A-Za-z/-]+)(?:\s*\(([^)]+)\))?",
    re.IGNORECASE,
)
_BBVA_MOVEMENT_ROW_RE = re.compile(
    r"^(\d{2})/(\d{2})\s+(.+?)\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})$"
)
_BBVA_ZERO_MOVEMENT_RE = re.compile(r"^00/00\s+SIN\s+MOVIMIENTOS\b", re.IGNORECASE)
_BBVA_SALDO_AL_RE = re.compile(
    r"^SALDO\s+AL\s+.+?\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})$",
    re.IGNORECASE,
)
_BBVA_TOTAL_MOVIMIENTOS_RE = re.compile(
    r"^TOTAL\s+MOVIMIENTOS\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})$",
    re.IGNORECASE,
)
_BBVA_IGNORE_LINE_RE = re.compile(
    r"^(?:Sobre\s*\(|Banco\s+BBVA\s+Argentina\b|SALDO\s+ANTERIOR\b)",
    re.IGNORECASE,
)
_BBVA_VER_LEGALES_RE = re.compile(r"^\(\*\)\s*Ver\s+Legales\b", re.IGNORECASE)
_BBVA_INFO_AL_RE = re.compile(
    r"informaci[oó]n\s+al:\s*(\d{2})/(\d{2})/(\d{4})",
    re.IGNORECASE,
)
_BBVA_DIGITAL_STAMP_RE = re.compile(
    r"((?:19|20)\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d?DIGITAL",
    re.IGNORECASE,
)
_BBVA_SALDO_AL_DATE_RE = re.compile(
    r"SALDO\s+AL\s+(\d{1,2})\s+DE\s+([A-ZÁÉÍÓÚÑ]+)",
    re.IGNORECASE,
)
_BBVA_YEAR_FALLBACK_RE = re.compile(
    r"(?:VENCIMIENTO\s+\d{2}/\d{2}/|\b\d{2}/\d{2}/)((?:19|20)\d{2})\b",
    re.IGNORECASE,
)


def _parse_ar_decimal(value: str) -> float:
    """Parse Argentine formatted decimals like '-1.234.567,89' -> -1234567.89."""
    cleaned = value.strip().replace(".", "").replace(",", ".")
    parsed = float(cleaned)
    return 0.0 if parsed == 0.0 else parsed


def _extract_bbva_close_date(pages_text: list[str]) -> str | None:
    """Deterministically extract ISO YYYY-MM-DD statement close_date from BBVA account PDF."""
    full_text = "\n".join(pages_text)

    # 1. Explicit "información al: DD/MM/YYYY"
    m_info = _BBVA_INFO_AL_RE.search(full_text)
    if m_info:
        day, month, year = int(m_info.group(1)), int(m_info.group(2)), int(m_info.group(3))
        try:
            return datetime.date(year, month, day).isoformat()
        except ValueError:
            pass

    # 2. Digital barcode stamp on page 1 (e.g., "...YYYYMMDD<digit>DIGITAL")
    first_page = pages_text[0] if pages_text else ""
    m_stamp = _BBVA_DIGITAL_STAMP_RE.search(first_page) or _BBVA_DIGITAL_STAMP_RE.search(full_text)
    if m_stamp:
        year, month, day = int(m_stamp.group(1)), int(m_stamp.group(2)), int(m_stamp.group(3))
        try:
            return datetime.date(year, month, day).isoformat()
        except ValueError:
            pass

    # 3. "SALDO AL DD DE <MES>" combined with a 4-digit year in statement
    m_saldo = _BBVA_SALDO_AL_DATE_RE.search(full_text)
    if m_saldo:
        day = int(m_saldo.group(1))
        month_name = m_saldo.group(2).strip().upper()
        month = _SPANISH_MONTHS.get(month_name)
        m_year = _BBVA_YEAR_FALLBACK_RE.search(full_text)
        if month and m_year:
            year = int(m_year.group(1))
            try:
                return datetime.date(year, month, day).isoformat()
            except ValueError:
                pass

    return None


def _extract_bbva_account_statement(pdf_path: str) -> dict | None:
    """
    Deterministic, 100% local parser for BBVA Argentina "Resumen — Cuentas y paquetes" PDFs.

    Returns None when the PDF does not match BBVA account-statement markers
    (allowing BBVA credit-card/TDC statements to fall back to LLM extraction).
    Raises ValueError loudly on missing close_date, malformed movement lines,
    or TOTAL MOVIMIENTOS reconciliation mismatches (INV-04, INV-05).
    """
    if PdfReader is None or not os.path.exists(pdf_path):
        return None

    try:
        reader = PdfReader(pdf_path)
        pages_text = [(page.extract_text() or "") for page in reader.pages]
    except Exception:
        return None

    full_text = "\n".join(pages_text)
    if not (
        _BBVA_MOVEMENTS_MARKER_RE.search(full_text)
        and re.search(r"FECHA\s+ORIGEN\s+CONCEPTO", full_text, re.IGNORECASE)
    ):
        return None

    close_date = _extract_bbva_close_date(pages_text)
    if not close_date:
        raise ValueError(
            f"Could not determine statement close_date for BBVA account statement '{pdf_path}'"
        )

    close_dt = datetime.date.fromisoformat(close_date)
    close_year, close_month = close_dt.year, close_dt.month

    transactions: list[dict] = []
    balance_snapshots: list[dict] = []
    seen_snapshot_accounts: set[str] = set()

    in_movements_section = False
    saw_movements_section = False
    current_account: dict | None = None

    for page_text in pages_text:
        for raw_line in page_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            if not in_movements_section:
                if _BBVA_MOVEMENTS_SECTION_START_RE.match(line):
                    in_movements_section = True
                    saw_movements_section = True
                continue

            if _BBVA_MOVEMENTS_SECTION_END_RE.match(line):
                in_movements_section = False
                break

            m_acct = _BBVA_ACCOUNT_HEADER_RE.match(line)
            if m_acct:
                acct_prefix = m_acct.group(1).upper()
                raw_cur = m_acct.group(2).upper()
                acct_num = m_acct.group(3).strip()

                account_type = "savings" if acct_prefix == "CA" else "checking"
                if raw_cur in ("U$S", "USD"):
                    currency = "USD"
                    currency_sym = "U$S"
                else:
                    currency = "ARS"
                    currency_sym = "$"

                current_account = {
                    "account_type": account_type,
                    "account_name": f"BBVA {acct_prefix} {currency_sym} {acct_num}",
                    "currency": currency,
                    "in_table": False,
                    "debit_sum": 0.0,
                    "credit_sum": 0.0,
                }
                continue

            if current_account is None:
                continue

            if _BBVA_TABLE_HEADER_RE.match(line):
                current_account["in_table"] = True
                continue

            if _BBVA_IGNORE_LINE_RE.match(line):
                continue

            if _BBVA_VER_LEGALES_RE.match(line):
                current_account["in_table"] = False
                continue

            if _BBVA_ZERO_MOVEMENT_RE.match(line):
                continue

            m_saldo = _BBVA_SALDO_AL_RE.match(line)
            if m_saldo:
                closing_balance = _parse_ar_decimal(m_saldo.group(1))
                acct_name = current_account["account_name"]
                if acct_name not in seen_snapshot_accounts:
                    seen_snapshot_accounts.add(acct_name)
                    balance_snapshots.append({
                        "account_type": current_account["account_type"],
                        "account_name": acct_name,
                        "currency": current_account["currency"],
                        "as_of_date": close_date,
                        "balance": closing_balance,
                        "source": "statement",
                        "note": "Statement closing balance",
                    })
                current_account["in_table"] = False
                continue

            m_total = _BBVA_TOTAL_MOVIMIENTOS_RE.match(line)
            if m_total:
                expected_debit = _parse_ar_decimal(m_total.group(1))
                expected_credit = _parse_ar_decimal(m_total.group(2))
                debit_sum = round(current_account["debit_sum"], 2)
                credit_sum = round(current_account["credit_sum"], 2)

                debit_expected_signed = -abs(expected_debit) if expected_debit != 0 else 0.0
                if abs(debit_sum - debit_expected_signed) > 0.02 or abs(credit_sum - expected_credit) > 0.02:
                    raise ValueError(
                        f"BBVA movement total reconciliation mismatch for "
                        f"{current_account['account_name']}: "
                        f"parsed debits={debit_sum:.2f} (expected {debit_expected_signed:.2f}), "
                        f"parsed credits={credit_sum:.2f} (expected {expected_credit:.2f})"
                    )
                current_account["in_table"] = False
                continue

            if not current_account["in_table"]:
                continue

            m_row = _BBVA_MOVEMENT_ROW_RE.match(line)
            if m_row:
                day = int(m_row.group(1))
                month = int(m_row.group(2))
                if day == 0 and month == 0:
                    continue

                txn_year = close_year - 1 if month > close_month else close_year
                txn_date = datetime.date(txn_year, month, day).isoformat()
                description = re.sub(r"\s+", " ", m_row.group(3)).strip()
                amount = _parse_ar_decimal(m_row.group(4))

                if amount < 0:
                    current_account["debit_sum"] += amount
                elif amount > 0:
                    current_account["credit_sum"] += amount

                transactions.append({
                    "bank": "bbva",
                    "account_type": current_account["account_type"],
                    "account_name": current_account["account_name"],
                    "card_network": None,
                    "close_date": close_date,
                    "date": txn_date,
                    "description": description,
                    "amount": amount,
                    "currency": current_account["currency"],
                    "installment": None,
                })
                continue

            if re.match(r"^\d{2}/\d{2}\s+", line):
                raise ValueError(
                    f"Malformed BBVA account movement line in {current_account['account_name']}: {line}"
                )

        if saw_movements_section and not in_movements_section:
            break

    return {
        "close_date": close_date,
        "transactions": transactions,
        "upcoming_installments": [],
        "balance_snapshots": balance_snapshots,
    }


def get_client() -> genai.Client:
    global _client
    if _client is None:
        if genai is None:
            raise ImportError("google-genai is required for Task 1 PDF extraction")
        api_key = os.environ.get("GEMINI_API_KEY")
        if not api_key:
            raise ValueError("GEMINI_API_KEY environment variable is missing")
        _client = genai.Client(api_key=api_key)
    return _client


def _load_bank_prompt(bank: str) -> str:
    bank_file = os.path.join(SPEC_DIR, f"{bank.lower()}.md")
    if not os.path.exists(bank_file):
        raise FileNotFoundError(f"Bank spec file not found for '{bank}': {bank_file}")
    with open(bank_file, "r", encoding="utf-8") as f:
        return f.read().strip()


def extract_statement_data(pdf_path: str, bank: str) -> dict:
    """
    Task 1: Extraction.

    Uses deterministic local parsers where supported (e.g., BBVA account statements)
    and otherwise loads specs/<bank>.md to extract transactions + upcoming_installments
    + close_date + balance_snapshots.
    Returns:
    {
        "close_date": "YYYY-MM-DD",
        "transactions": [...],
        "upcoming_installments": [...],
        "balance_snapshots": [...]
    }
    """
    if not bank:
        raise ValueError("Bank identifier must be provided for Task 1 Extraction")

    if bank.lower() == "bbva":
        local_result = _extract_bbva_account_statement(pdf_path)
        if local_result is not None:
            return local_result

    system_prompt = _load_bank_prompt(bank)
    client = get_client()

    with open(pdf_path, "rb") as f:
        pdf_bytes = f.read()

    instruction = (
        f"{system_prompt}\n\n"
        "Extract statement data matching the requested schema as a single JSON object. "
        "Respond with ONLY valid JSON — no preamble, no markdown fences, no extra text."
    )

    try:
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=[
                instruction,
                types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
            ],
        )
        raw_text = (response.text or "").strip()
    except Exception:
        pdf_b64 = base64.standard_b64encode(pdf_bytes).decode("utf-8")
        response = client.models.generate_content(
            model=MODEL_NAME,
            contents=[
                instruction,
                {"inline_data": {"mime_type": "application/pdf", "data": pdf_b64}},
            ],
        )
        raw_text = (response.text or "").strip()

    if raw_text.startswith("```"):
        raw_text = re.sub(r"^```(?:json)?\s*", "", raw_text, flags=re.IGNORECASE)
        raw_text = re.sub(r"\s*```$", "", raw_text)
        raw_text = raw_text.strip()

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as e:
        raise ValueError(f"Task 1 Extraction model did not return valid JSON: {e}\nRaw output: {raw_text[:500]}")

    if isinstance(data, list):
        data = {"transactions": data, "upcoming_installments": []}

    if not isinstance(data, dict):
        raise ValueError(f"Expected Task 1 extraction JSON object, got: {type(data)}")

    transactions = data.get("transactions", [])
    if not isinstance(transactions, list):
        raise ValueError(f"Expected 'transactions' array in extraction output, got: {type(transactions)}")

    upcoming_installments = data.get("upcoming_installments", [])
    if not isinstance(upcoming_installments, list):
        upcoming_installments = []

    close_date = data.get("close_date")

    normalized_txns = []
    required_fields = ["date", "description", "amount"]

    for i, txn in enumerate(transactions):
        if not isinstance(txn, dict):
            raise ValueError(f"Transaction #{i} is not a dict: {txn}")

        missing = [f for f in required_fields if f not in txn or txn[f] is None]
        if missing:
            raise ValueError(f"Transaction #{i} missing required fields {missing}: {txn}")

        txn_close_date = txn.get("close_date") or close_date

        normalized_item = {
            "bank": bank.lower(),
            "account_type": (txn.get("account_type") or "account").lower(),
            "card_network": txn.get("card_network").lower() if txn.get("card_network") else None,
            "close_date": txn_close_date,
            "date": str(txn["date"]),
            "description": str(txn["description"]),
            "amount": float(txn["amount"]),
            "currency": str(txn.get("currency") or "ARS").upper(),
            "installment": str(txn["installment"]) if txn.get("installment") else None,
        }
        if txn.get("account_name"):
            normalized_item["account_name"] = str(txn["account_name"]).strip()
        normalized_txns.append(normalized_item)

    normalized_installments = []
    for inst in upcoming_installments:
        if (
            isinstance(inst, dict)
            and inst.get("month") is not None
            and inst.get("amount") is not None
        ):
            raw_network = inst.get("card_network")
            card_network = str(raw_network).strip().lower() if raw_network else None
            inst_currency = str(inst.get("currency") or "ARS").strip().upper() or "ARS"
            inst_close_date = inst.get("statement_close_date") or close_date
            normalized_installments.append({
                "month": str(inst["month"]),
                "amount": float(inst["amount"]),
                "currency": inst_currency,
                "statement_close_date": inst_close_date,
                "card_network": card_network,
            })

    return {
        "close_date": close_date,
        "transactions": normalized_txns,
        "upcoming_installments": normalized_installments,
        "balance_snapshots": [],
    }
