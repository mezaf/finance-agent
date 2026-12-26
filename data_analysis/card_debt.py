"""
data_analysis/card_debt.py — Unpaid credit card balances from statements and payments (INT-004 c2).

Replays each card's statements and payments in date order, per currency (INV-01):

  unpaid = MAX(0, carried balance + statement net charges - payments)

A payment is counted once even though the bank and the card both report it. Payments that
cannot be assigned with certainty are returned as unallocated and never reduce a balance.
"""

from __future__ import annotations

import datetime
import re
import sqlite3
from collections import defaultdict
from typing import Any

# Monthly closings further apart than this mean that a statement in between is missing
MAX_STATEMENT_GAP_DAYS = 45
SAME_PAYMENT_MAX_DAYS = 7

_NETWORK_PATTERNS = {
    "visa": re.compile(r"\bvisa\b", re.IGNORECASE),
    "mastercard": re.compile(r"\bmaster(?:card)?\b", re.IGNORECASE),
    "amex": re.compile(r"\b(?:amex|american\s+express)\b", re.IGNORECASE),
}
_CARD_PAYMENT_RE = re.compile(
    r"\b(?:tarjetas?|tdc|resumen|(?:su|tu)\s+pago|visa|master(?:card)?|amex|american\s+express)\b",
    re.IGNORECASE,
)


def _network(text: object) -> str | None:
    found = [name for name, regex in _NETWORK_PATTERNS.items() if regex.search(str(text or ""))]
    return found[0] if len(found) == 1 else None


def _days_apart(a: str, b: str) -> int:
    return abs((datetime.date.fromisoformat(a) - datetime.date.fromisoformat(b)).days)


def _iso(value: object) -> str | None:
    text = str(value or "")[:10]
    try:
        return datetime.date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _is_payment_credit(row: dict) -> bool:
    return row["amount"] > 0 and (row["flow_type"] == "transfer" or row["category"] == "Payment")


def _load_rows(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT t.id, t.bank, t.account_id, t.account_type, t.close_date, t.date, t.description,
               t.amount, t.file_name, t.transfer_pair_id,
               COALESCE(t.card_network, a.card_network) AS card_network,
               a.name AS account_name,
               UPPER(COALESCE(NULLIF(TRIM(t.currency), ''), 'ARS')) AS currency,
               COALESCE(t.category, '') AS category,
               COALESCE(t.flow_type, 'expense') AS flow_type,
               COALESCE(t.excluded_from_budget, 0) AS excluded
        FROM transactions t
        LEFT JOIN accounts a ON a.id = t.account_id
        WHERE t.account_type = 'tdc' OR (t.flow_type = 'transfer' AND t.amount < 0)
        ORDER BY t.date, t.id
        """
    ).fetchall()
    result = []
    for raw in rows:
        row = dict(raw)
        row["amount"] = float(row["amount"] or 0.0)
        row["date"] = _iso(row["date"])
        row["close"] = _iso(row["close_date"]) or row["date"]
        if row["date"] is not None:
            result.append(row)
    return result


def _build_cards(rows: list[dict]) -> dict[tuple, dict]:
    """Group card rows into statements: {card key: {info, statements: {close: {...}}}}."""
    cards: dict[tuple, dict] = {}
    for row in rows:
        if row["account_type"] != "tdc":
            continue
        row["card"] = (row["bank"], row["account_id"] or 0, row["card_network"] or "")
        card = cards.setdefault(
            row["card"],
            {
                "bank": row["bank"],
                "account_id": row["account_id"],
                "account_name": row["account_name"],
                "card_network": row["card_network"],
                "statements": {},
            },
        )
        statement = card["statements"].setdefault(
            row["close"], {"charges": defaultdict(float), "files": set()}
        )
        if row["file_name"]:
            statement["files"].add(row["file_name"])
        if (
            not row["excluded"]
            and row["category"] != "Payment"
            and row["flow_type"] in ("expense", "refund")
        ):
            statement["charges"][row["currency"]] -= row["amount"]
    return cards


def _payment(rows: list[dict], card: tuple | None, reason: str | None = None) -> dict:
    """One payment, seen from the bank side, the card side, or both."""
    first = rows[0]
    return {
        "card": card,
        "reason": reason,
        "date": min(row["date"] for row in rows),
        "amount": round(abs(first["amount"]), 2),
        "currency": first["currency"],
        "bank": first["bank"],
        "description": first["description"],
        "transaction_ids": [row["id"] for row in rows],
        "source_files": sorted({row["file_name"] for row in rows if row["file_name"]}),
    }


def _collect_payments(rows: list[dict], cards: dict[tuple, dict]) -> list[dict]:
    """Merge both sides of each payment and assign it to a card, or explain why not."""
    credits = {r["id"]: r for r in rows if r["account_type"] == "tdc" and _is_payment_credit(r)}
    debits = [r for r in rows if r["account_type"] != "tdc"]
    payments: list[dict] = []

    unpaired: list[dict] = []
    for debit in debits:
        credit = credits.pop(debit["transfer_pair_id"], None)
        if credit is not None:
            payments.append(_payment([debit, credit], credit["card"]))
        elif debit["transfer_pair_id"] is None and _CARD_PAYMENT_RE.search(debit["description"] or ""):
            unpaired.append(debit)

    for debit in unpaired:
        at_bank = [key for key, card in cards.items() if card["bank"] == debit["bank"]]
        named = _network(debit["description"])
        candidates = [
            key for key in at_bank if named is None or _network(cards[key]["card_network"]) == named
        ]
        if not candidates and len(at_bank) == 1 and not _network(cards[at_bank[0]]["card_network"]):
            candidates = at_bank

        # The card may report the same payment without a stored link between both rows
        same = [
            c
            for c in credits.values()
            if c["card"] in candidates
            and c["currency"] == debit["currency"]
            and round(abs(c["amount"] + debit["amount"]), 2) <= 0.01
            and _days_apart(c["date"], debit["date"]) <= SAME_PAYMENT_MAX_DAYS
        ]
        if len({c["card"] for c in same}) == 1:
            credit = min(same, key=lambda c: (_days_apart(c["date"], debit["date"]), c["id"]))
            del credits[credit["id"]]
            payments.append(_payment([debit, credit], credit["card"]))
        elif len(candidates) == 1:
            payments.append(_payment([debit], candidates[0]))
        elif not candidates:
            payments.append(_payment([debit], None, "card_not_loaded"))
        elif any(min(cards[key]["statements"]) < debit["date"] for key in candidates):
            payments.append(_payment([debit], None, "card_unclear"))
        # Otherwise it paid a statement older than anything loaded

    payments.extend(_payment([credit], credit["card"]) for credit in credits.values())
    return payments


def _replay_card(card: dict, payments: list[dict], as_of: str | None) -> tuple[list[dict], list[dict]]:
    """Return (one balance per currency, payment amounts left unallocated) for a card."""
    closes = sorted(c for c in card["statements"] if as_of is None or c <= as_of)
    if not closes:
        return [], []

    # On the same day, a payment comes before the statement that closes that day
    events = [(p["date"], 0, p) for p in payments] + [(c, 1, c) for c in closes]
    events.sort(key=lambda e: (e[0], e[1]))

    balance: dict[str, float] = defaultdict(float)
    carried: dict[str, float] = {}
    recent: list[dict] = []  # payments since the statement before the latest one
    since_close: list[dict] = []
    unallocated: list[dict] = []
    last_close: str | None = None
    missing_after: str | None = None

    for _, is_statement, item in events:
        if is_statement:
            missing_after = None
            if last_close and _days_apart(last_close, item) > MAX_STATEMENT_GAP_DAYS:
                # What happened in the missing statement is unknown, so start over
                missing_after = last_close
                balance.clear()
                since_close = []
            carried = dict(balance)
            for currency, charges in card["statements"][item]["charges"].items():
                balance[currency] = round(balance[currency] + charges, 2)
            last_close, recent, since_close = item, since_close, []
            continue

        if last_close is None:
            continue  # paid a statement older than the first one loaded
        currency, amount = item["currency"], item["amount"]
        applied = min(amount, max(0.0, balance[currency]))
        rest = round(amount - applied, 2)
        if rest > 0 and any(v > 0 for c, v in balance.items() if c != currency):
            # Probably paid a balance in another currency: never convert by guessing
            unallocated.append({**item, "amount": rest, "reason": "other_currency"})
        else:
            applied = amount  # any excess is an early payment of the next statement
        balance[currency] = round(balance[currency] - applied, 2)
        if applied > 0:
            since_close.append({**item, "applied": round(applied, 2)})

    statement = card["statements"][last_close]
    shown = recent + since_close
    currencies = (
        {c for c, v in balance.items() if v}
        | set(statement["charges"])
        | {p["currency"] for p in shown}
    )
    balances = [
        {
            "bank": card["bank"],
            "account_id": card["account_id"],
            "account_name": card["account_name"],
            "card_network": card["card_network"],
            "currency": currency,
            "unpaid": round(max(0.0, balance[currency]), 2),
            "credit": round(max(0.0, -balance[currency]), 2),
            "statement_close_date": last_close,
            "statement_charges": round(statement["charges"].get(currency, 0.0), 2),
            "carried_balance": round(carried.get(currency, 0.0), 2),
            "source_files": sorted(statement["files"]),
            "payments": [
                {
                    key: p[key]
                    for key in ("date", "amount", "applied", "description", "transaction_ids", "source_files")
                }
                for p in shown
                if p["currency"] == currency
            ],
            "missing_statement_after": missing_after,
        }
        for currency in sorted(currencies)
    ]
    return balances, unallocated


def load_card_history(conn: sqlite3.Connection) -> tuple[dict[tuple, dict], list[dict]]:
    """Read all card statements and payments once, to value them at several dates."""
    rows = _load_rows(conn)
    cards = _build_cards(rows)
    return cards, _collect_payments(rows, cards)


def get_card_balances(
    conn: sqlite3.Connection,
    as_of_date: str | None = None,
    *,
    history: tuple[dict[tuple, dict], list[dict]] | None = None,
) -> dict[str, Any]:
    """
    Unpaid balance per card and currency, as of a date (default: everything loaded).

    Returns {"cards": [...], "unallocated_payments": [...]}, both with source files.
    """
    cards, all_payments = history or load_card_history(conn)
    payments = [p for p in all_payments if as_of_date is None or p["date"] <= as_of_date]

    balances: list[dict] = []
    unallocated = [p for p in payments if p["card"] is None]
    for key in sorted(cards, key=str):
        card_balances, leftover = _replay_card(
            cards[key], [p for p in payments if p["card"] == key], as_of_date
        )
        balances.extend(card_balances)
        unallocated.extend(leftover)

    unallocated.sort(key=lambda p: (p["date"], p["transaction_ids"]), reverse=True)
    return {
        "cards": balances,
        "unallocated_payments": [
            {k: v for k, v in p.items() if k != "card"} for p in unallocated
        ],
    }
