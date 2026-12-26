"""
data_load/balanz.py — Local parser for the monthly Balanz account statement (INT-001 c8).

The user sends dollars to Balanz, exchanges them for pesos by buying and selling a bond, and
sends the pesos back to the banks. The statement gives the exact dollars sold and pesos
received, so no exchange rate has to be estimated.

Every running balance is checked. Any line that does not add up stops the load (INV-05).
Holdings are not read: the statement lists them without prices.
"""

from __future__ import annotations

import datetime
import re
from collections import defaultdict

from data_load.transfers import _fold

BANK = "balanz"
EXCHANGE_MAX_DAYS = 5  # between the first purchase and the last sale of one exchange

_PERIOD_RE = re.compile(
    r"cuenta corriente por concertacion del \d{1,2}/\d{1,2}/\d{4} al (\d{1,2}/\d{1,2}/\d{4})"
)
_NUMBER = r"-?\d[\d.]*,\d+"
_MOVEMENT_RE = re.compile(r"^(.*\S)\s+(\d{1,2}/\d{1,2}/\d{4})\s+(\d{1,2}/\d{1,2}/\d{4})$")
_TRADE_RE = re.compile(r"^boleto\s*/\s*(\d+)\s*/\s*(compra|venta)\s*/[^/]*/\s*([^\s/]+)\s*/")
_HEADER_RE = re.compile(r"^(dolar|pesos|euro)\w*\b.* - \S")


def is_balanz_statement(text: str) -> bool:
    """A bank statement can name Balanz as a recipient, so its name alone is not enough."""
    folded = " ".join(_fold(text).split())
    return bool("balanz" in folded and "comitente" in folded and _PERIOD_RE.search(folded))


def _number(text: str) -> float:
    return float(text.replace(".", "").replace(",", "."))


def _iso(text: str) -> str:
    day, month, year = (int(part) for part in text.split("/"))
    return datetime.date(year, month, day).isoformat()


def _read_cash(text: str) -> tuple[list[dict], dict[str, float]]:
    """Return the cash movements and the closing balance of each currency."""
    movements: list[dict] = []
    balances: dict[str, float] = {}
    in_cash = False
    section = currency = None
    running: float | None = None

    def check(printed: float, line_no: int) -> None:
        if running is None or abs(running - printed) > 0.015:
            raise ValueError(f"Balanz statement: the balance does not add up at line {line_no}.")

    def close_section() -> None:
        if currency and running is not None:
            balances[currency] = round(balances.get(currency, 0.0) + running, 2)

    for line_no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        folded = _fold(line)
        if folded in ("instrumentos", "monedas"):
            close_section()
            in_cash, section, currency, running = folded == "monedas", None, None, None
            continue
        if not in_cash or not line:
            continue
        numbers = re.findall(rf"(?<![\w.,-]){_NUMBER}(?![\w,])", line)

        if folded.startswith("saldo anterior"):
            if section is None or not numbers:
                raise ValueError(f"Balanz statement: unexpected opening balance at line {line_no}.")
            running = _number(numbers[-1])
        elif folded.startswith("saldo al"):
            if numbers:
                check(_number(numbers[-1]), line_no)
        elif match := _MOVEMENT_RE.match(line):
            description = re.split(r"\s{2,}", line)[0]
            values = [
                _number(n)
                for n in re.findall(rf"(?<!\S){_NUMBER}(?!\S)", match[1][len(description):])
            ]
            trade = _TRADE_RE.match(_fold(description))
            balance_at = 1 if trade else 0  # trades print the quantity before the balance
            if section is None or running is None or len(values) < balance_at + 2:
                raise ValueError(f"Balanz statement: movement not understood at line {line_no}.")
            if currency is None:
                raise ValueError(f"Balanz statement: currency not supported at line {line_no}.")
            running += values[-1]
            check(values[balance_at], line_no)
            running = values[balance_at]  # cents rounded in print must not add up over the month
            movements.append({
                "date": _iso(match[2]), "description": description, "currency": currency,
                "amount": values[-1], "section": section,
                "trade": {
                    "number": int(trade[1]), "ticker": trade[3].upper(), "quantity": values[0],
                } if trade else None,
            })
        elif _HEADER_RE.match(folded) and not numbers:
            close_section()
            section = line
            currency = (
                "USD" if folded.startswith("dolar") else "ARS" if folded.startswith("pesos") else None
            )
            running = None
        elif re.search(r"\d{1,2}/\d{1,2}/\d{4}", line) and not _PERIOD_RE.search(folded):
            raise ValueError(f"Balanz statement: line {line_no} was not understood.")
    close_section()
    return movements, balances


def _exchanges(trades: list[dict]) -> tuple[list[dict], list[dict]]:
    """
    Turn bond trades into dollar exchanges: bought with dollars and sold for pesos.

    An exchange ends when everything bought has been sold. The net amounts include the
    costs charged in both currencies. Other trades are returned unchanged.
    """
    legs: dict[tuple, list[dict]] = defaultdict(list)
    for movement in trades:
        legs[(movement["trade"]["ticker"], movement["trade"]["number"])].append(movement)

    exchanges: list[dict] = []
    other: list[dict] = []
    open_groups: dict[str, dict] = {}

    def new_group() -> dict:
        return {"quantity": 0.0, "rows": [], "number": None}

    for (ticker, number), rows in sorted(
        legs.items(), key=lambda item: (item[1][0]["date"], item[0][1])
    ):
        group = open_groups.setdefault(ticker, new_group())
        if group["rows"] and (
            datetime.date.fromisoformat(rows[0]["date"])
            - datetime.date.fromisoformat(group["rows"][0]["date"])
        ).days > EXCHANGE_MAX_DAYS:
            other += group["rows"]
            group = open_groups[ticker] = new_group()
        group["number"] = group["number"] or number
        group["quantity"] += rows[0]["trade"]["quantity"]
        group["rows"] += rows
        if abs(group["quantity"]) > 0.005:
            continue
        usd = -sum(r["amount"] for r in group["rows"] if r["currency"] == "USD")
        ars = sum(r["amount"] for r in group["rows"] if r["currency"] == "ARS")
        if usd > 0 and ars > 0:
            exchanges.append({
                "reference": f"{BANK}:{group['number']}", "date": group["rows"][-1]["date"],
                "usd_amount": round(usd, 2), "ars_amount": round(ars, 2), "instrument": ticker,
            })
        else:
            other += group["rows"]
        del open_groups[ticker]
    for group in open_groups.values():
        other += group["rows"]
    return exchanges, other


def _without_internal_moves(movements: list[dict]) -> list[dict]:
    """Drop moves between two dollar balances of the same account, which cancel out."""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for m in movements:
        groups[(m["date"], m["description"], m["currency"])].append(m)
    internal = {
        id(m)
        for rows in groups.values()
        if len({m["section"] for m in rows}) > 1 and abs(sum(m["amount"] for m in rows)) < 0.005
        for m in rows
    }
    return [m for m in movements if id(m) not in internal]


def parse_balanz_statement(text: str) -> dict:
    """Return the Task 1 payload of a statement whose text keeps the printed columns."""
    period = _PERIOD_RE.search(" ".join(_fold(text).split()))
    if period is None:
        raise ValueError("Balanz statement: the period was not found.")
    close_date = _iso(period[1])
    movements, balances = _read_cash(text)
    if not balances:
        raise ValueError("Balanz statement: no currency balances were found.")

    exchanges, other_trades = _exchanges([m for m in movements if m["trade"]])
    cash = _without_internal_moves([m for m in movements if not m["trade"]])
    # No close date: receipts are numbered, so statements with overlapping periods do not repeat them
    transactions = [
        {
            "bank": BANK, "account_type": "broker", "account_name": f"Balanz {m['currency']}",
            "card_network": None, "close_date": None, "date": m["date"],
            "description": m["description"], "amount": m["amount"], "currency": m["currency"],
            "installment": None,
        }
        for m in sorted(cash + other_trades, key=lambda m: m["date"])
        if m["amount"]
    ]
    return {
        "close_date": close_date,
        "transactions": transactions,
        "upcoming_installments": [],
        "currency_exchanges": exchanges,
        "balance_snapshots": [
            {
                "account_type": "broker", "account_name": f"Balanz {currency}", "currency": currency,
                "as_of_date": close_date, "balance": balance, "source": "statement",
            }
            for currency, balance in sorted(balances.items())
        ],
    }


def extract_balanz_statement(pdf_path: str) -> dict:
    from pypdf import PdfReader

    return parse_balanz_statement(
        "\n".join(
            page.extract_text(extraction_mode="layout") or "" for page in PdfReader(pdf_path).pages
        )
    )
