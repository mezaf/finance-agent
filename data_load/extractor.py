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

from data_load.balanz import BANK as BALANZ, extract_balanz_statement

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
# "Transferencias" annex: date, recipient tax ID, ..., currency, amount, own account
_BBVA_ANNEX_START_RE = re.compile(r"^Transferencias\b", re.IGNORECASE)
_BBVA_ANNEX_END_RE = re.compile(
    r"^(?:Otros\s+productos\b|Pr[eé]stamos\s+y\s+adelantos\b|Legales\s+y\s+avisos\b)",
    re.IGNORECASE,
)
_BBVA_ANNEX_ROW_RE = re.compile(
    r"^(\d{2}/\d{2})\s+(\d{11})\s.*?(?<!\S)(U\$S|USD|\$)\s+(\d{1,3}(?:\.\d{3})*,\d{2})\s+"
    r"(CA|CC)\s*(U\$S|USD|\$)\s*(\S+)$",
    re.IGNORECASE,
)
_BBVA_TRANSFER_CONCEPT_RE = re.compile(r"\b(?:TRANSF\w*|TR\.|DEBIN|CREDIN)", re.IGNORECASE)

# Banco Galicia "Resumen de Caja de Ahorro" / "Resumen de Cuenta Corriente" markers
_GALICIA_TITLE_RE = re.compile(
    r"Resumen\s+de\s+(Caja\s+de\s+Ahorro|Cuenta\s+Corriente)\b",
    re.IGNORECASE,
)
_GALICIA_MOVEMENTS_HEADER_RE = re.compile(
    r"^Fecha\s+Descripci[oó]n\s+Origen\s+Cr[eé]dito\s+D[eé]bito\s+Saldo\b",
    re.IGNORECASE,
)
_GALICIA_PAGE_NUM_RE = re.compile(r"^P[aá]gina\s+\d+\s*/\s*\d+", re.IGNORECASE)
_GALICIA_HEADER_STAMP_RE = re.compile(
    r"^((?:19|20)\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{6,}[A-Za-z]?$"
)
_GALICIA_PERIOD_LABEL_RE = re.compile(r"Per[ií]odo\s+de\s+movimientos", re.IGNORECASE)
_GALICIA_ACCT_TYPE_LABEL_RE = re.compile(r"^Tipo\s+de\s+cuenta\b", re.IGNORECASE)
_GALICIA_ACCT_NUM_LABEL_RE = re.compile(r"^N[uú]mero\s+de\s+cuenta\b", re.IGNORECASE)
_GALICIA_ACCT_NUM_VALUE_RE = re.compile(
    r"(?:N[°º\.]?\s*)?([0-9][0-9A-Za-z/\- ]*[0-9])",
    re.IGNORECASE,
)
_GALICIA_TXN_START_RE = re.compile(r"^(\d{2})/(\d{2})/(\d{2}|\d{4})(?:\s+(.*))?$")
_GALICIA_AMOUNT_BALANCE_RE = re.compile(
    r"^(-?\d{1,3}(?:\.\d{3})*,\d{2})\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})$"
)
_GALICIA_INLINE_AMOUNT_BALANCE_RE = re.compile(
    r"^(.+?)\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})\s+(-?\d{1,3}(?:\.\d{3})*,\d{2})$"
)
_GALICIA_CUR_AMOUNT_TOKEN = r"(?:(-)\s*)?(?:\$|U\$S|USD)\s*(-?\d{1,3}(?:\.\d{3})*,\d{2})"
_GALICIA_TOTAL_RE = re.compile(
    rf"^Total\s+{_GALICIA_CUR_AMOUNT_TOKEN}\s+{_GALICIA_CUR_AMOUNT_TOKEN}\s+{_GALICIA_CUR_AMOUNT_TOKEN}\s*$",
    re.IGNORECASE,
)
_GALICIA_CONTINUATION_FOOTER_RE = re.compile(
    r"^(?:Al\s+completa(?:r)?\s+esta\s+hoja\b|Contin[uú]a\b|Sin\s+movimientos\b)",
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


def _attach_bbva_counterparties(pages_text: list[str], transactions: list[dict]) -> None:
    """
    Add the other party's tax ID, printed only in the "Transferencias" annex, to movements.

    The annex never creates movements. An ID is attached only when date, account, and signed
    amount leave no doubt; otherwise the movement stays without one (INV-05).
    """
    annex: dict[tuple, list[str]] = {}
    in_annex = False
    sign = 0
    for line in (raw.strip() for text in pages_text for raw in text.splitlines()):
        if _BBVA_ANNEX_START_RE.match(line):
            in_annex, sign = True, 0
        elif _BBVA_ANNEX_END_RE.match(line):
            in_annex = False
        elif in_annex and re.match(r"^(?:ENVIADAS|RECIBIDAS)\b", line, re.IGNORECASE):
            if re.match(r"^RECIBIDAS\b(?!.*RECHAZADAS)", line, re.IGNORECASE):
                sign = 1
            else:
                sign = -1 if re.match(r"^ENVIADAS\s+ACEPTADAS\b", line, re.IGNORECASE) else 0
        elif in_annex and sign and (row := _BBVA_ANNEX_ROW_RE.match(line)):
            day, tax_id, money, amount, prefix, symbol, number = row.groups()
            money, symbol = ("$" if cur == "$" else "U$S" for cur in (money, symbol.upper()))
            if money == symbol:
                key = (
                    day,
                    f"BBVA {prefix.upper()} {symbol} {number}",
                    round(sign * _parse_ar_decimal(amount), 2),
                )
                annex.setdefault(key, []).append(tax_id)

    movements: dict[tuple, list[dict]] = {}
    for txn in transactions:
        if _BBVA_TRANSFER_CONCEPT_RE.search(txn["description"]):
            _, month, day = txn["date"].split("-")
            key = (f"{day}/{month}", txn["account_name"], round(txn["amount"], 2))
            movements.setdefault(key, []).append(txn)
    for key, tax_ids in annex.items():
        matched = movements.get(key, [])
        if len(set(tax_ids)) == 1 and len(matched) == len(tax_ids):
            for txn in matched:
                txn["counterparty_id"] = tax_ids[0]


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

                acct_name = f"BBVA {acct_prefix} {currency_sym} {acct_num}"
                if current_account is not None and current_account["account_name"] == acct_name:
                    continue

                current_account = {
                    "account_type": account_type,
                    "account_name": acct_name,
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

    _attach_bbva_counterparties(pages_text, transactions)
    return {
        "close_date": close_date,
        "transactions": transactions,
        "upcoming_installments": [],
        "balance_snapshots": balance_snapshots,
    }


def _parse_signed_cur_amount(neg_prefix: str | None, num_str: str) -> float:
    val = _parse_ar_decimal(num_str)
    if neg_prefix and val > 0:
        val = -val
    return 0.0 if val == 0.0 else val


def _extract_galicia_close_date(pages_text: list[str]) -> str | None:
    """Deterministically extract ISO YYYY-MM-DD statement close_date from Galicia account PDF."""
    all_lines = [line.strip() for page in pages_text for line in page.splitlines() if line.strip()]

    # 1. Dates adjacent to "Período de movimientos" (handles concatenated '31/01/202601/01/2026')
    for idx, line in enumerate(all_lines):
        if _GALICIA_PERIOD_LABEL_RE.search(line):
            window = "\n".join(all_lines[max(0, idx - 2) : min(len(all_lines), idx + 3)])
            parsed_dates: list[datetime.date] = []
            for d_str, m_str, y_str in re.findall(r"(\d{2})/(\d{2})/(\d{4})", window):
                try:
                    parsed_dates.append(datetime.date(int(y_str), int(m_str), int(d_str)))
                except ValueError:
                    pass
            if parsed_dates:
                return max(parsed_dates).isoformat()

    # 2. Fallback: page-1 header timestamp stamp (e.g. 'YYYYMMDD...P')
    first_page_lines = [line.strip() for line in (pages_text[0] if pages_text else "").splitlines() if line.strip()]
    for line in first_page_lines:
        m_stamp = _GALICIA_HEADER_STAMP_RE.match(line)
        if m_stamp:
            try:
                return datetime.date(
                    int(m_stamp.group(1)), int(m_stamp.group(2)), int(m_stamp.group(3))
                ).isoformat()
            except ValueError:
                pass

    return None


def _extract_galicia_account_metadata(pages_text: list[str]) -> tuple[str, str, str]:
    """Extract (account_type, currency, account_name) from Galicia account statement metadata."""
    first_page_lines = [line.strip() for line in (pages_text[0] if pages_text else "").splitlines() if line.strip()]

    acct_type_text = ""
    for idx, line in enumerate(first_page_lines):
        if _GALICIA_ACCT_TYPE_LABEL_RE.match(line):
            remainder = _GALICIA_ACCT_TYPE_LABEL_RE.sub("", line).strip(" :")
            if remainder:
                acct_type_text = remainder
            elif idx + 1 < len(first_page_lines):
                acct_type_text = first_page_lines[idx + 1]
            break

    if not acct_type_text:
        for line in first_page_lines:
            if _GALICIA_TITLE_RE.search(line):
                acct_type_text = line
                break

    if re.search(r"Cuenta\s+Corriente", acct_type_text, re.IGNORECASE):
        account_type = "checking"
        acct_prefix = "CC"
    else:
        account_type = "savings"
        acct_prefix = "CA"

    if re.search(r"D[oó]lares|U\$S|\bUSD\b", acct_type_text, re.IGNORECASE):
        currency = "USD"
        currency_sym = "U$S"
    else:
        currency = "ARS"
        currency_sym = "$"

    acct_num = ""
    for idx, line in enumerate(first_page_lines):
        if _GALICIA_ACCT_NUM_LABEL_RE.match(line):
            remainder = _GALICIA_ACCT_NUM_LABEL_RE.sub("", line).strip(" :")
            candidate = remainder or (first_page_lines[idx + 1] if idx + 1 < len(first_page_lines) else "")
            m_num = _GALICIA_ACCT_NUM_VALUE_RE.search(candidate)
            if m_num:
                acct_num = re.sub(r"\s+", " ", m_num.group(1)).strip()
            break

    account_name = (
        f"Galicia {acct_prefix} {currency_sym} {acct_num}"
        if acct_num
        else f"Galicia {acct_prefix} {currency_sym}"
    )
    return account_type, currency, account_name


def _extract_galicia_account_statement(pdf_path: str) -> dict | None:
    """
    Deterministic, 100% local parser for Banco Galicia "Resumen de Caja de Ahorro"
    and "Resumen de Cuenta Corriente" PDFs.

    Returns None when the PDF does not match Galicia deposit-account markers
    (allowing Galicia Visa/Mastercard TDC statements to fall back to LLM extraction).
    Raises ValueError loudly on missing close_date, malformed movements, or Total
    reconciliation mismatches (INV-04, INV-05).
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
        _GALICIA_TITLE_RE.search(full_text)
        and re.search(r"\bMovimientos\b", full_text, re.IGNORECASE)
        and re.search(r"Fecha\s+Descripci[oó]n\b.*?\bSaldo\b", full_text, re.IGNORECASE)
    ):
        return None

    close_date = _extract_galicia_close_date(pages_text)
    if not close_date:
        raise ValueError(
            f"Could not determine statement close_date for Galicia account statement '{pdf_path}'"
        )

    account_type, currency, account_name = _extract_galicia_account_metadata(pages_text)

    transactions: list[dict] = []
    balance_snapshots: list[dict] = []
    debit_sum = 0.0
    credit_sum = 0.0

    in_movements = False
    found_total = False
    pending_txn: dict | None = None

    def _emit_txn(txn_date: str, desc_parts: list[str], amount: float) -> None:
        nonlocal debit_sum, credit_sum
        description = re.sub(r"\s+", " ", " ".join(p for p in desc_parts if p)).strip()
        if amount < 0:
            debit_sum += amount
        elif amount > 0:
            credit_sum += amount
        transactions.append({
            "bank": "galicia",
            "account_type": account_type,
            "account_name": account_name,
            "card_network": None,
            "close_date": close_date,
            "date": txn_date,
            "description": description,
            "amount": amount,
            "currency": currency,
            "installment": None,
        })

    for page_text in pages_text:
        for raw_line in page_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            if not in_movements:
                if _GALICIA_MOVEMENTS_HEADER_RE.match(line):
                    in_movements = True
                continue

            # Skip repeated page continuation headers / footers inside multi-page tables
            if (
                _GALICIA_TITLE_RE.match(line)
                or _GALICIA_PAGE_NUM_RE.match(line)
                or _GALICIA_HEADER_STAMP_RE.match(line)
                or _GALICIA_MOVEMENTS_HEADER_RE.match(line)
                or line.lower() == "movimientos"
                or _GALICIA_CONTINUATION_FOOTER_RE.match(line)
            ):
                continue

            m_total = _GALICIA_TOTAL_RE.match(line)
            if m_total:
                if pending_txn is not None:
                    raise ValueError(
                        f"Incomplete Galicia movement before Total in {account_name}: {pending_txn}"
                    )
                expected_credit = _parse_signed_cur_amount(m_total.group(1), m_total.group(2))
                expected_debit = _parse_signed_cur_amount(m_total.group(3), m_total.group(4))
                closing_balance = _parse_signed_cur_amount(m_total.group(5), m_total.group(6))

                expected_debit_signed = -abs(expected_debit) if expected_debit != 0 else 0.0
                r_credit = round(credit_sum, 2)
                r_debit = round(debit_sum, 2)
                if abs(r_credit - expected_credit) > 0.02 or abs(r_debit - expected_debit_signed) > 0.02:
                    raise ValueError(
                        f"Galicia movement total reconciliation mismatch for {account_name}: "
                        f"parsed credits={r_credit:.2f} (expected {expected_credit:.2f}), "
                        f"parsed debits={r_debit:.2f} (expected {expected_debit_signed:.2f})"
                    )

                balance_snapshots.append({
                    "account_type": account_type,
                    "account_name": account_name,
                    "currency": currency,
                    "as_of_date": close_date,
                    "balance": closing_balance,
                    "source": "statement",
                    "note": "Statement closing balance",
                })
                found_total = True
                in_movements = False
                break

            m_start = _GALICIA_TXN_START_RE.match(line)
            if m_start:
                if pending_txn is not None:
                    raise ValueError(
                        f"Incomplete Galicia movement before next date in {account_name}: {pending_txn}"
                    )
                day = int(m_start.group(1))
                month = int(m_start.group(2))
                raw_year = m_start.group(3)
                year = 2000 + int(raw_year) if len(raw_year) == 2 else int(raw_year)
                txn_date = datetime.date(year, month, day).isoformat()
                rest = (m_start.group(4) or "").strip()

                m_inline = _GALICIA_INLINE_AMOUNT_BALANCE_RE.match(rest) if rest else None
                if m_inline:
                    _emit_txn(txn_date, [m_inline.group(1)], _parse_ar_decimal(m_inline.group(2)))
                else:
                    pending_txn = {
                        "date": txn_date,
                        "desc_parts": [rest] if rest else [],
                    }
                continue

            if pending_txn is not None:
                m_amt = _GALICIA_AMOUNT_BALANCE_RE.match(line)
                if m_amt:
                    _emit_txn(
                        pending_txn["date"],
                        pending_txn["desc_parts"],
                        _parse_ar_decimal(m_amt.group(1)),
                    )
                    pending_txn = None
                    continue

                m_inline = _GALICIA_INLINE_AMOUNT_BALANCE_RE.match(line)
                if m_inline:
                    pending_txn["desc_parts"].append(m_inline.group(1))
                    _emit_txn(
                        pending_txn["date"],
                        pending_txn["desc_parts"],
                        _parse_ar_decimal(m_inline.group(2)),
                    )
                    pending_txn = None
                    continue

                pending_txn["desc_parts"].append(line)
                continue

        if found_total:
            break

    if pending_txn is not None or not found_total:
        raise ValueError(
            f"Malformed or truncated Galicia account statement '{pdf_path}': missing Total reconciliation row"
        )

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

    if bank.lower() == BALANZ:
        return extract_balanz_statement(pdf_path)
    if bank.lower() == "bbva":
        local_result = _extract_bbva_account_statement(pdf_path)
        if local_result is not None:
            return local_result
    elif bank.lower() == "galicia":
        local_result = _extract_galicia_account_statement(pdf_path)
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
