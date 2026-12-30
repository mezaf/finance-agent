"""
data_analysis/card_debt.py — Unpaid credit card balances from statements and payments (INT-004 c2).

Replays each card's statements and payments in date order, per currency (INV-01):

  unpaid = MAX(0, carried balance + statement net charges - payments)

A payment is counted once even though the bank and the card both report it. Payments that
cannot be assigned with certainty are returned as unallocated and never reduce a balance.
A statement the user marked as paid in the Overview is settled in full.
"""

from __future__ import annotations

import datetime
import re
import sqlite3
from collections import defaultdict
from typing import Any

from data_load.transfers import _fold, _network as _bill_network
from db import db

USUAL_DUE_DAYS = 10  # until the user enters the payment date of a statement
# Statements of one card close about a month apart; closer than this, they are two cards
MIN_STATEMENT_GAP_DAYS = 15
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


def is_billed(row) -> bool:
    """
    Whether a card row is part of what the bank bills. A charge kept out of the budget still is,
    so the Overview and the debt add up the same rows (INT-004 c4).
    """
    return row["flow_type"] != "transfer" and row["category"] != "Payment"


def _is_payment_credit(row: dict) -> bool:
    return row["amount"] > 0 and (row["flow_type"] == "transfer" or row["category"] == "Payment")


def _load_rows(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT t.id, t.bank, t.account_id, t.account_type, t.close_date, t.date, t.description,
               t.amount, t.file_name, t.transfer_pair_id,
               COALESCE(t.card_network, a.card_network) AS card_network,
               t.card_network AS statement_network,
               a.name AS account_name,
               UPPER(COALESCE(NULLIF(TRIM(t.currency), ''), 'ARS')) AS currency,
               COALESCE(t.category, '') AS category,
               COALESCE(t.flow_type, 'expense') AS flow_type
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


def _find_aliases(rows: list[dict]) -> dict[tuple, tuple]:
    """
    Some statements are loaded without the network of the card. They belong to the bank's only
    named card, unless both closed at about the same time, which means that they are two cards.
    """
    closes: dict[tuple, set[str]] = defaultdict(set)
    for row in rows:
        if row["account_type"] == "tdc":
            closes[(row["bank"], row["account_id"] or 0, row["card_network"] or "")].add(row["close"])
    aliases = {}
    for key in closes:
        named = [k for k in closes if k[0] == key[0] and k[2]]
        if not key[2] and len(named) == 1 and all(
            _days_apart(a, b) >= MIN_STATEMENT_GAP_DAYS for a in closes[key] for b in closes[named[0]]
        ):
            aliases[key] = named[0]
    return aliases


def card_aliases(conn: sqlite3.Connection) -> dict[tuple, tuple]:
    """{(bank, account_id or 0, ""): (bank, account_id or 0, network)} for the same card."""
    return _find_aliases(_load_rows(conn))


def _load_paid_marks(conn: sqlite3.Connection) -> dict[tuple, str]:
    """{(bank, network, close): date} of the statements the user marked as paid (INT-003 c6)."""
    today = datetime.date.today().isoformat()
    marks = {}
    for state in db.list_card_bill_states(conn):
        if state["paid"]:
            close = state["close_date"]
            due = state["due_date"] or (
                datetime.date.fromisoformat(close) + datetime.timedelta(days=USUAL_DUE_DAYS)
            ).isoformat()
            marks[(state["bank"], state["network"], close)] = max(close, min(due, today))
    return marks


def _build_cards(rows: list[dict], paid_marks: dict[tuple, str]) -> dict[tuple, dict]:
    """Group card rows into statements: {card key: {info, statements: {close: {...}}}}."""
    cards: dict[tuple, dict] = {}
    aliases = _find_aliases(rows)
    for row in rows:
        if row["account_type"] != "tdc":
            continue
        own_key = (row["bank"], row["account_id"] or 0, row["card_network"] or "")
        row["card"] = aliases.get(own_key, own_key)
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
        if row["card"] == own_key:
            card.update({k: row[k] for k in ("account_id", "account_name", "card_network")})
        statement = card["statements"].setdefault(
            row["close"], {"charges": defaultdict(float), "files": set(), "paid_on": None}
        )
        bill = (
            str(row["bank"] or "").strip().lower(),
            _bill_network(_fold(row["statement_network"])) or "",
            row["close"],
        )
        statement["paid_on"] = statement["paid_on"] or paid_marks.get(bill)
        if row["file_name"]:
            statement["files"].add(row["file_name"])
        if is_billed(row):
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

    def settle(until: str | None) -> bool:
        """Clear what is left of the last statement if the user marked it as paid."""
        paid_on = card["statements"][last_close]["paid_on"] if last_close else None
        if paid_on is None or (until is not None and paid_on > until):
            return False
        for currency, value in balance.items():
            balance[currency] = min(0.0, value)
        return True

    for _, is_statement, item in events:
        if is_statement:
            missing_after = None
            settle(item)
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

    marked_paid = settle(as_of)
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
            "marked_paid": marked_paid,
        }
        for currency in sorted(currencies)
    ]
    return balances, unallocated


def load_card_history(conn: sqlite3.Connection) -> tuple[dict[tuple, dict], list[dict]]:
    """Read all card statements and payments once, to value them at several dates."""
    rows = _load_rows(conn)
    cards = _build_cards(rows, _load_paid_marks(conn))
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
