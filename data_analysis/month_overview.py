"""
data_analysis/month_overview.py — Closing one month by hand, in pesos (INT-003 c6).

income the user entered - card statements due in the month - house loan = left over

A card statement counts, with its full amount, in the month of its payment date: purchases of
October are paid, and counted, in November. Bank-side card payments are never added (INV-03).
The user enters the income, marks what was paid, and closes the month. Read-only and
deterministic (INV-04).
"""

from __future__ import annotations

import datetime
from collections import defaultdict

from data_analysis.card_debt import USUAL_DUE_DAYS, card_aliases, is_billed
from data_load.transfers import _fold, _network
from db import db

HOUSE_LOAN = "House Loan"
UNCATEGORIZED = "Other/Uncategorized"
LOAN_ESTIMATE_MONTHS = 3
LOAN_PAID = "house_loan_paid"
# Base expenses: the categories behind each line, besides the house loan (INT-003 c9)
RETIREMENT = "Retirement plans"
BASE_LINES = {
    "Utilities": "Utilities",
    "Supermarket": "Supermarket",
    RETIREMENT: "Retirement & Life Insurance",
    "Toyota Plan": "Car Plan",
}
CHECKS = {
    "statements_loaded": "All my card statements are loaded",
    "amounts_match": "Each amount matches its statement",
    "bills_paid": "Everything is paid",
    "income_complete": "All the income I used is entered",
}


class _Rates:
    """
    Pesos per dollar for each month: what the user really got at Balanz, else the last MEP rate
    entered for it, else the closest month before, else after.
    """

    def __init__(self, conn, exchanges: list[dict]):
        by_month: dict[str, list[dict]] = defaultdict(list)
        for exchange in exchanges:
            by_month[exchange["date"][:7]].append(exchange)
        self.rows = sorted(
            [
                (r["as_of_date"], float(r["ars_per_usd_mep"]), "entered")
                for r in db.list_fx_rates(conn)
                if r["as_of_date"][:7] not in by_month
            ]
            + [
                (
                    group[-1]["date"],
                    sum(e["ars_amount"] for e in group) / sum(e["usd_amount"] for e in group),
                    "balanz",
                )
                for group in by_month.values()
            ]
        )

    def for_month(self, month: str) -> dict | None:
        if not self.rows:
            return None
        until = [r for r in self.rows if r[0][:7] <= month]
        as_of, rate, source = until[-1] if until else self.rows[0]
        return {
            "rate": round(rate, 2), "as_of_date": as_of, "is_month_rate": as_of[:7] == month,
            "source": source,
        }


def _day(value) -> datetime.date | None:
    try:
        return datetime.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _bank_name(bank: str) -> str:
    return bank.upper() if len(bank) <= 4 else bank.title()


def _card_name(bank: str, network: str) -> str:
    names = {"visa": "Visa", "master": "Mastercard", "amex": "Amex"}
    return f"{_bank_name(bank)} {names.get(network, network.title()) or 'card'}"


def shift_month(month: str, count: int) -> str:
    year, index = int(month[:4]), int(month[5:]) - 1 + count
    return f"{year + index // 12:04d}-{index % 12 + 1:02d}"


def _load_bills(conn, rates: _Rates) -> list[dict]:
    """One bill per card statement: its purchases, fees, and refunds, without payments."""
    by_file: dict[tuple, list[dict]] = defaultdict(list)
    aliases = card_aliases(conn)
    for raw in conn.execute(
        "SELECT t.*, COALESCE(t.card_network, a.card_network) AS known_network "
        "FROM transactions t LEFT JOIN accounts a ON a.id = t.account_id "
        "WHERE lower(trim(t.account_type)) = 'tdc' ORDER BY t.date, t.id"
    ):
        row = dict(raw)
        if _day(row["date"]) is None or not is_billed(row):
            continue
        card = (row["bank"], row["account_id"] or 0, row["known_network"] or "")
        row["card"] = _network(_fold(aliases.get(card, card)[2])) or ""
        network = _network(_fold(row["card_network"])) or ""
        by_file[((row["bank"] or "").strip().lower(), network, row["source_file_id"])].append(row)

    statements: dict[tuple, list[dict]] = defaultdict(list)
    for (bank, network, _), rows in by_file.items():
        last = max(_day(r["date"]) for r in rows)
        for row in rows:
            close = _day(row["close_date"]) or last
            statements[(bank, network, close.isoformat())].append(row)

    states = {(s["bank"], s["network"], s["close_date"]): s for s in db.list_card_bill_states(conn)}
    bills = []
    for key, rows in statements.items():
        bank, network, close = key
        state = states.get(key, {"due_date": None, "paid": 0})
        due = state["due_date"] or (
            _day(close) + datetime.timedelta(days=USUAL_DUE_DAYS)
        ).isoformat()
        fx = rates.for_month(due[:7])
        categories: dict[str, float] = defaultdict(float)
        usd = 0.0
        for row in rows:
            value = -float(row["amount"])
            if (row["currency"] or "ARS").strip().upper() == "USD":
                usd += value
                value *= fx["rate"] if fx else 0.0
            categories[(row["category"] or "").strip() or UNCATEGORIZED] += value
        bills.append({
            "id": "|".join(key),
            "name": _card_name(bank, rows[0]["card"]),
            "bank": bank,
            "network": network,  # as loaded: identifies what the user saved about this bill
            "card": rows[0]["card"],
            "close_date": close,
            "due_date": due,
            "due_is_estimate": state["due_date"] is None,
            "month": due[:7],
            "paid": bool(state["paid"]),
            "amount": round(sum(categories.values()), 2),
            "usd": round(usd, 2),
            "categories": dict(categories),
            "files": sorted({r["file_name"] for r in rows if r["file_name"]}),
        })
    return sorted(bills, key=lambda b: (b["due_date"], b["name"]))


def list_card_bills(conn) -> list[dict]:
    return _load_bills(conn, _Rates(conn, db.list_currency_exchanges(conn)))


def _house_loans(conn, rates: _Rates) -> dict[str, dict]:
    """The loan payment of each month: what the user entered, else the bank statement debits."""
    loans: dict[str, dict] = {}
    for r in conn.execute(
        "SELECT date, amount, currency, file_name FROM transactions WHERE category = ? "
        "AND flow_type IN ('expense', 'refund') AND lower(trim(account_type)) != 'tdc'",
        (HOUSE_LOAN,),
    ):
        if _day(r["date"]) is None:
            continue
        month = r["date"][:7]
        value = -float(r["amount"])
        if (r["currency"] or "ARS").strip().upper() == "USD":
            fx = rates.for_month(month)
            value *= fx["rate"] if fx else 0.0
        loan = loans.setdefault(
            month, {"amount": 0.0, "files": set(), "entered": False}
        )
        loan["amount"] += value
        loan["files"].add(r["file_name"])
    for month, amount in db.list_month_loans(conn).items():
        loans[month] = {"amount": amount, "files": set(), "entered": True}
    return loans


def _base_paid_outside_cards(conn, rates: _Rates) -> tuple[dict, set[str]]:
    """
    Base expenses that no card bill carries: bank payments of each month, and retirement
    contributions entered by hand in Investments. Returns {(month, line): {...}} and the
    months with dollars that have no rate.
    """
    lines = {category: line for line, category in BASE_LINES.items()}
    paid: dict[tuple, dict] = {}
    no_rate: set[str] = set()

    def add(month: str, line: str, value: float, currency: str, source: str, file_name=None):
        if (currency or "ARS").strip().upper() == "USD":
            fx = rates.for_month(month)
            if fx is None:
                no_rate.add(month)
                return
            value *= fx["rate"]
        entry = paid.setdefault((month, line), {"amount": 0.0, "source": source, "files": set()})
        entry["amount"] += value
        if file_name:
            entry["files"].add(file_name)

    for r in conn.execute(
        "SELECT date, amount, currency, category, file_name FROM transactions "
        "WHERE lower(trim(account_type)) != 'tdc' AND excluded_from_budget = 0 "
        "AND flow_type IN ('expense', 'refund', 'investment_move')"
    ):
        if r["category"] in lines and _day(r["date"]) is not None:
            add(r["date"][:7], lines[r["category"]], -float(r["amount"]), r["currency"], "bank",
                r["file_name"])

    for r in conn.execute(
        "SELECT e.event_date, e.amount, e.currency FROM investment_events e "
        "JOIN investments i ON i.id = e.investment_id WHERE i.vehicle_type = 'retirement' "
        "AND e.event_type = 'contribution' AND e.linked_transaction_id IS NULL"
    ):
        month = str(r["event_date"])[:7]
        known = paid.get((month, RETIREMENT))
        if known is None or known["source"] == "investments":
            add(month, RETIREMENT, float(r["amount"]), r["currency"], "investments")
    return paid, no_rate


def get_month_overview(conn, month: str | None = None, history: int = 6) -> dict:
    """Return one month to review and close, and the latest months that have data."""
    if month is not None:
        month = db.clean_month(month)
    rates = _Rates(conn, db.list_currency_exchanges(conn))
    bills = _load_bills(conn, rates)
    loans = _house_loans(conn, rates)
    income = db.list_month_income(conn)
    checks = db.list_month_checks(conn)
    closings = db.list_month_closings(conn)
    outside, outside_no_rate = _base_paid_outside_cards(conn, rates)

    expenses = db.list_project_expenses(conn)
    project_names = {p["id"]: p["name"] for p in db.list_projects(conn)}

    def project_costs(key: str) -> dict:
        """Projects are shown beside the month, not added to what is paid (INT-009)."""
        fx = rates.for_month(key)
        totals: dict[str, float] = defaultdict(float)
        missing = False
        for e in expenses:
            if e["expense_date"][:7] != key:
                continue
            if e["currency"] == "USD" and fx is None:
                missing = True
                continue
            totals[project_names[e["project_id"]]] += e["amount"] * (fx["rate"] if e["currency"] == "USD" else 1)
        items = [{"name": n, "amount": round(v, 2)} for n, v in sorted(totals.items())]
        return {"items": items, "total": round(sum(i["amount"] for i in items), 2), "fx_missing": missing}

    def base_expenses(key: str, loan: dict | None, categories: dict[str, float]) -> dict:
        items = [{
            "name": "Mortgage",
            "amount": loan["amount"] if loan else 0.0,
            "estimated": bool(loan and loan["estimated_from"]),
            "from": ["loan"] if loan and loan["amount"] else [],
        }]
        for line, category in BASE_LINES.items():
            on_cards = categories.get(category, 0.0)
            other = outside.get((key, line))
            # A contribution typed in Investments may repeat the card charge
            if other and other["source"] == "investments" and category in categories:
                other = None
            items.append({
                "name": line,
                "amount": round(on_cards + (other["amount"] if other else 0.0), 2),
                "estimated": False,
                "from": (["cards"] if category in categories else [])
                + ([other["source"]] if other else []),
            })
        return {"items": items, "total": round(sum(i["amount"] for i in items), 2)}

    def summary(key: str) -> dict:
        due = [b for b in bills if b["month"] == key]
        entered = [i for i in income if i["month"] == key]
        loan = None
        for back in range(LOAN_ESTIMATE_MONTHS + 1):
            if found := loans.get(source := shift_month(key, -back)):
                loan = {
                    "amount": round(found["amount"], 2),
                    "estimated_from": source if back else None,
                    "entered": found["entered"] and not back,
                    "paid": (key, LOAN_PAID) in checks,
                }
                break
        to_settle = due + ([{**loan, "name": "House loan"}] if loan and loan["amount"] else [])
        received = sum(i["amount"] for i in entered)
        to_pay = sum(b["amount"] for b in to_settle)
        categories: dict[str, float] = defaultdict(float)
        for bill in due:
            for name, value in bill["categories"].items():
                categories[name] += value

        cards = {(b["bank"], b["card"]) for b in due}
        before = shift_month(key, -1)
        absent = sorted({
            b["name"] for b in bills
            if b["month"] == before and (b["bank"], b["card"]) not in cards
        })
        unpaid = [b["name"] for b in to_settle if not b["paid"]]
        notes = {}
        if absent:
            notes["statements_loaded"] = f"No statement this month for: {', '.join(absent)}"
        if unpaid:
            notes["bills_paid"] = f"Not marked as paid: {', '.join(unpaid)}"

        closing = closings.get(key)
        base = base_expenses(key, loan, categories)
        files = {f for b in due for f in b["files"]}
        files |= {f for (m, _), entry in outside.items() if m == key for f in entry["files"]}
        if loan and not loan["estimated_from"]:
            files |= loans[key]["files"]
        return {
            "month": key,
            "closed_at": closing["closed_at"] if closing else None,
            "closed_with": {k: closing[k] for k in ("received", "to_pay")} if closing and (
                abs(closing["received"] - received) >= 1 or abs(closing["to_pay"] - to_pay) >= 1
            ) else None,  # only when the data changed after closing
            "received": round(received, 2),
            "reimbursed": round(
                sum(i["amount"] for i in entered if i["income_type"] == "reimbursement"), 2
            ),
            "to_pay": round(to_pay, 2),
            "pending": round(sum(b["amount"] for b in to_settle if not b["paid"]), 2),
            "left_over": round(received - to_pay, 2),
            "income": entered,
            "bills": [{k: v for k, v in b.items() if k != "categories"} for b in due],
            "house_loan": loan,
            "base": base,
            "projects": project_costs(key),
            "categories": [
                {"name": n, "amount": round(v, 2)}
                for n, v in sorted(categories.items(), key=lambda kv: (-kv[1], kv[0]))
            ],
            "checks": [
                {"item": item, "label": label, "checked": (key, item) in checks,
                 "note": notes.get(item)}
                for item, label in CHECKS.items()
            ],
            "fx": rates.for_month(key) if any(b["usd"] for b in due) else None,
            "fx_missing": key in outside_no_rate
            or (any(b["usd"] for b in due) and rates.for_month(key) is None),
            "sources": sorted(f for f in files if f),
        }

    months = sorted({b["month"] for b in bills} | {i["month"] for i in income} | set(closings)
                    | {e["expense_date"][:7] for e in expenses})
    if month is None:
        month = max((b["month"] for b in bills), default=None) or (
            months[-1] if months else datetime.date.today().isoformat()[:7]
        )
    return {
        "currency": "ARS",
        "selected": summary(month),
        "history": [
            {**{k: s[k] for k in ("month", "closed_at", "received", "to_pay", "left_over")},
             "base": s["base"]["total"]}
            for s in map(summary, months[-history:])
        ],
    }
