"""
data_analysis/month_overview.py — One month at a glance, in pesos (INT-003 c3).

received - spent - set aside = left over

A credit card bill counts in the month it is paid, compared with the salary that pays it.
The bank payment gives the amount and the card statement gives the detail, so the same
purchases never count twice (INV-03). Read-only and deterministic (INV-04).
"""

from __future__ import annotations

import datetime
from collections import defaultdict

from data_load.categorize import BANK_DEPOSIT_ACCOUNT_TYPES, _is_bank_card_payment_debit
from data_load.transfers import CARD_PAYMENT_MAX_DAYS, _fold, _network
from db.db import list_fx_rates

HOUSE_LOAN = "House Loan"
SAVINGS_GROUP = "20% Savings & Invest"
UNCATEGORIZED = "Other/Uncategorized"
NO_STATEMENT = "Statement not loaded"
STATEMENT_GAP = "Difference with the statement"
PAYMENT_WINDOW_DAYS = 35  # a payment settles a statement closed at most this long before
USUAL_DUE_DAYS = 10  # used only while the payment is not loaded
TOP_CATEGORIES = 4


class _Rates:
    """MEP rate per month: the last one entered for it, else the closest one before, else after."""

    def __init__(self, conn):
        self.rows = sorted(
            (r["as_of_date"], float(r["ars_per_usd_mep"])) for r in list_fx_rates(conn)
        )

    def for_month(self, month: str) -> dict | None:
        if not self.rows:
            return None
        until = [r for r in self.rows if r[0][:7] <= month]
        as_of, rate = until[-1] if until else self.rows[0]
        return {"rate": rate, "as_of_date": as_of, "is_month_rate": as_of[:7] == month}


def _day(value) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _load_rows(conn) -> list[dict]:
    rows = []
    for raw in conn.execute("SELECT * FROM transactions ORDER BY date, id"):
        row = dict(raw)
        row["day"] = _day(row["date"])
        if row["day"] is None:
            continue
        row["currency"] = (row["currency"] or "ARS").strip().upper()
        row["account_type"] = (row["account_type"] or "").strip().lower()
        row["bank"] = (row["bank"] or "").strip().lower()
        row["category"] = (row["category"] or "").strip() or UNCATEGORIZED
        row["is_card"] = row["account_type"] == "tdc"
        row["counts"] = not row["excluded_from_budget"] and row["flow_type"] != "transfer"
        rows.append(row)
    return rows


def _card_payments(rows: list[dict]) -> list[dict]:
    """
    Payments of card bills, once each, from bank debits and card-side "su pago" credits.

    The card side says which card was paid. A credit without a matching debit is used only
    if no debit was loaded for that bank and month.
    """
    card_ids = {r["id"] for r in rows if r["is_card"]}
    debits = [
        {
            "bank": r["bank"], "network": _network(_fold(r["description"])), "day": r["day"],
            "currency": r["currency"], "amount": -float(r["amount"]), "file": r["file_name"],
            "id": r["id"], "matched": False,
        }
        for r in rows
        if r["account_type"] in BANK_DEPOSIT_ACCOUNT_TYPES
        and r["flow_type"] == "transfer"
        and r["amount"] < 0
        and (
            r["transfer_pair_id"] in card_ids
            or _is_bank_card_payment_debit(
                r["description"], r["normalized_merchant"] or "",
                amount=r["amount"], account_type=r["account_type"],
            )
        )
    ]
    leftovers = []
    for r in rows:
        if not (r["is_card"] and r["flow_type"] == "transfer" and r["amount"] > 0):
            continue
        same = [
            d for d in debits
            if not d["matched"] and d["currency"] == r["currency"]
            and abs(d["amount"] - r["amount"]) <= 0.01
            and abs((d["day"] - r["day"]).days) <= CARD_PAYMENT_MAX_DAYS
        ]
        network = _network(_fold(r["card_network"]))
        if same:
            best = min(same, key=lambda d: (
                d["id"] != r["transfer_pair_id"], d["bank"] != r["bank"],
                bool(d["network"] and network and d["network"] != network),
                abs((d["day"] - r["day"]).days), d["id"],
            ))
            best.update(matched=True, bank=r["bank"], network=network or best["network"])
        else:
            leftovers.append({
                "bank": r["bank"], "network": network, "day": r["day"], "currency": r["currency"],
                "amount": float(r["amount"]), "file": r["file_name"],
            })
    covered = {(d["bank"], d["day"].isoformat()[:7]) for d in debits}
    return debits + [p for p in leftovers if (p["bank"], p["day"].isoformat()[:7]) not in covered]


def _card_statements(rows: list[dict]) -> list[dict]:
    statements: dict[tuple, dict] = {}
    for r in rows:
        if not (r["is_card"] and r["counts"]):
            continue
        close = _day(r["close_date"]) or r["day"]
        network = _network(_fold(r["card_network"]))
        found = statements.setdefault(
            (r["bank"], network, close),
            {"bank": r["bank"], "network": network, "close": close, "rows": []},
        )
        found["rows"].append(r)
    return list(statements.values())


def _month_paid(statement: dict, payments: list[dict]) -> str:
    days = [
        p["day"] for p in payments
        if p["bank"] == statement["bank"]
        and (p["network"] is None or p["network"] == statement["network"])
        and 0 <= (p["day"] - statement["close"]).days <= PAYMENT_WINDOW_DAYS
    ]
    paid = min(days) if days else statement["close"] + datetime.timedelta(days=USUAL_DUE_DAYS)
    return paid.isoformat()[:7]


class _Month:
    def __init__(self, month: str, fx: dict | None):
        self.month = month
        self.fx = fx
        self.received: dict[tuple, dict] = {}
        self.loan = 0.0
        self.cards_total = 0.0
        self.card_lines: dict[str, float] = defaultdict(float)
        self.set_aside: dict[tuple, float] = defaultdict(float)
        self.cards_status: set[str] = set()
        self.not_counted = 0.0
        self.unconverted_usd = False
        self.review = {"count": 0, "amount": 0.0}
        self.sources: set[str] = set()

    def ars(self, amount: float, currency: str) -> float:
        if currency == "ARS":
            return amount
        if self.fx is None:
            self.unconverted_usd = True
            return 0.0
        return amount * self.fx["rate"]

    def add_bank_row(self, row: dict) -> None:
        amount = float(row["amount"])
        value = self.ars(amount, row["currency"])
        if row["flow_type"] == "income":
            if amount <= 0:
                return
            name = "Salary" if row["category"] == "Salary" else "Other income"
            item = self.received.setdefault(
                (name, row["currency"]),
                {"name": name, "currency": row["currency"], "native": 0.0, "amount": 0.0},
            )
            item["native"] += amount
            item["amount"] += value
        elif row["flow_type"] not in ("expense", "refund"):
            return
        elif row["category"] == HOUSE_LOAN:
            self.loan -= value
        else:
            self.not_counted -= value
            return
        self.note(row, value)

    def note(self, row: dict, value: float) -> None:
        self.sources.add(row["file_name"])
        if row["category"] == UNCATEGORIZED and not row["manual_override"]:
            self.review["count"] += 1
            self.review["amount"] += abs(value)

    def add_bill(self, payments: list[dict], statements: list[dict]) -> None:
        """One card's bill, or one bank's when a payment does not say which card it is for."""
        lines: dict[str, float] = defaultdict(float)
        saved: dict[tuple, float] = defaultdict(float)
        for row in (r for s in statements for r in s["rows"]):
            value = -self.ars(float(row["amount"]), row["currency"])
            if row["macro_group"] == SAVINGS_GROUP:
                saved[(row["category"], row["normalized_merchant"] or row["description"])] += value
            else:
                lines[row["category"]] += value
            self.note(row, value)

        detail = sum(lines.values()) + sum(saved.values())
        total = max(0.0, detail)
        if payments:
            total = sum(self.ars(p["amount"], p["currency"]) for p in payments)
            self.sources.update(p["file"] for p in payments)
            lines[STATEMENT_GAP if statements else NO_STATEMENT] += total - detail
        self.cards_status.add(
            "estimated" if not payments else "paid" if statements else "no_statement"
        )

        saved = {key: value for key, value in saved.items() if value > 0}
        if (saved_total := sum(saved.values())) > total:
            # Less was paid than the savings charges alone: only what was paid counts
            saved = {key: value * total / saved_total for key, value in saved.items()}
        for key, value in saved.items():
            self.set_aside[key] += value
        self.cards_total += total
        for name, value in lines.items():
            self.card_lines[name] += value

    def summary(self) -> dict:
        set_aside = sum(self.set_aside.values())
        cards = self.cards_total - set_aside
        spent = self.loan + cards
        received = sum(i["amount"] for i in self.received.values())

        special = {NO_STATEMENT, STATEMENT_GAP}
        ranked = sorted(
            ((n, v) for n, v in self.card_lines.items() if n not in special and n != UNCATEGORIZED),
            key=lambda item: (-item[1], item[0]),
        )
        shown = [(n, v) for n, v in ranked[:TOP_CATEGORIES] if v >= 1]
        shown += [
            (n, self.card_lines[n]) for n in (UNCATEGORIZED, NO_STATEMENT, STATEMENT_GAP)
            if abs(self.card_lines.get(n, 0.0)) >= max(1.0, 0.01 * self.cards_total)
        ]
        rest = cards - sum(v for _, v in shown)
        if abs(rest) >= 1:
            shown.append(("Everything else", rest))

        def items(pairs):
            return [{"name": n, "amount": round(v, 2)} for n, v in pairs]

        return {
            "month": self.month,
            "received": round(received, 2),
            "spent": round(spent, 2),
            "set_aside": round(set_aside, 2),
            "left_over": round(received - spent - set_aside, 2),
            "received_items": [
                {**i, "native": round(i["native"], 2), "amount": round(i["amount"], 2)}
                for i in sorted(self.received.values(), key=lambda i: (i["name"] != "Salary", i["currency"]))
            ],
            "house_loan": round(self.loan, 2),
            "cards": {
                "spent": round(cards, 2),
                "bill": round(self.cards_total, 2),
                "status": sorted(self.cards_status),
                "lines": items(shown),
            },
            "set_aside_items": [
                {"category": c, "name": n, "amount": round(v, 2)}
                for (c, n), v in sorted(self.set_aside.items(), key=lambda kv: (-kv[1], kv[0]))
            ],
            "not_counted": round(self.not_counted, 2),
            "review": {**self.review, "amount": round(self.review["amount"], 2)},
            "fx": self.fx,
            "fx_missing": self.unconverted_usd,
            "sources": sorted(s for s in self.sources if s),
        }


def get_month_overview(conn, month: str | None = None, history: int = 6) -> dict:
    """Return the selected month, the months with data, and a short history ending there."""
    if month is not None and (_day(f"{month}-01") is None or len(month) != 7):
        raise ValueError(f"Invalid month '{month}'. Expected YYYY-MM.")

    rates = _Rates(conn)
    months: dict[str, _Month] = {}

    def at(key: str) -> _Month:
        if key not in months:
            months[key] = _Month(key, rates.for_month(key))
        return months[key]

    rows = _load_rows(conn)
    for row in rows:
        if not row["is_card"] and row["counts"]:
            at(row["day"].isoformat()[:7]).add_bank_row(row)

    payments = _card_payments(rows)
    bills: dict[tuple, dict[str, list]] = defaultdict(lambda: {"payments": [], "statements": []})
    for p in payments:
        bills[(p["day"].isoformat()[:7], p["bank"])]["payments"].append(p)
    for s in _card_statements(rows):
        bills[(_month_paid(s, payments), s["bank"])]["statements"].append(s)
    for (key, _), bill in sorted(bills.items()):
        networks = {p["network"] for p in bill["payments"]}
        if None in networks:
            at(key).add_bill(bill["payments"], bill["statements"])
            continue
        for network in sorted(networks | {s["network"] for s in bill["statements"]}, key=str):
            at(key).add_bill(
                [p for p in bill["payments"] if p["network"] == network],
                [s for s in bill["statements"] if s["network"] == network],
            )

    summaries = {key: months[key].summary() for key in sorted(months)}
    if month is None:
        # Open on the latest month that has both the salary and the bills it pays
        with_income = [k for k, s in summaries.items() if s["received"] > 0]
        complete = [k for k in with_income if summaries[k]["cards"]["bill"] > 0]
        month = next(
            (keys[-1] for keys in (complete, with_income, list(summaries)) if keys),
            datetime.date.today().isoformat()[:7],
        )
    selected = summaries.get(month) or _Month(month, rates.for_month(month)).summary()
    return {
        "currency": "ARS",
        "months": list(summaries),
        "selected": selected,
        "history": [
            {k: s[k] for k in ("month", "received", "spent", "set_aside", "left_over")}
            for key, s in summaries.items() if key <= month
        ][-history:],
    }
