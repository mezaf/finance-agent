"""
data_analysis/month_overview.py — One month at a glance, in pesos (INT-003 c3).

received - spent - set aside = left over

A credit card bill counts in the month it is paid, compared with the salary that pays it.
The bank payment gives the amount and the card statement gives the detail, so the same
purchases never count twice (INV-03). Read-only and deterministic (INV-04).

A month is a pay cycle (INT-003 c4): the salary of the first business day pays the loan and the
bills of that month. Card statements arrive before the account statements, so a month stays
provisional, with labelled estimates, until everything it needs is loaded.
"""

from __future__ import annotations

import datetime
from collections import defaultdict

from data_load.categorize import BANK_DEPOSIT_ACCOUNT_TYPES, _is_bank_card_payment_debit
from data_load.transfers import CARD_PAYMENT_MAX_DAYS, _fold, _network
from db.db import list_currency_exchanges, list_fx_rates

HOUSE_LOAN = "House Loan"
SAVINGS_GROUP = "20% Savings & Invest"
UNCATEGORIZED = "Other/Uncategorized"
NO_STATEMENT = "Statement not loaded"
STATEMENT_GAP = "Difference with the statement"
PAYMENT_WINDOW_DAYS = 35  # a payment settles a statement closed at most this long before
USUAL_DUE_DAYS = 10  # used only while the payment is not loaded
TOP_CATEGORIES = 4
SALARY_LAST_DAY = 7  # the first business day, with room for holidays; later pay is a bonus
EXCHANGE_DAYS = (-3, 35)  # dollars are exchanged this many days after the bank shows them
STATEMENT_MAX_DAYS = 35  # a monthly statement covers the days before it closes
ESTIMATE_MAX_MONTHS = 3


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
                for r in list_fx_rates(conn)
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
        row["is_broker"] = row["account_type"] == "broker"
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


def _match_exchanges(rows: list[dict], exchanges: list[dict]) -> None:
    """Give each dollar income the pesos really received for it, oldest first, salary before the rest."""
    income = [
        r for r in rows
        if r["currency"] == "USD" and r["flow_type"] == "income" and r["amount"] > 0
        and r["counts"] and not r["is_card"] and not r["is_broker"]
    ]
    for row in sorted(income, key=lambda r: (r["category"] != "Salary", r["day"], r["id"])):
        left = float(row["amount"])
        row["exchanged_usd"] = row["exchanged_ars"] = 0.0
        for exchange in exchanges:
            days = (_day(exchange["date"]) - row["day"]).days
            if not EXCHANGE_DAYS[0] <= days <= EXCHANGE_DAYS[1]:
                continue
            used = min(left, exchange["left"])
            exchange["left"] -= used
            left -= used
            row["exchanged_usd"] += used
            row["exchanged_ars"] += used * exchange["ars_amount"] / exchange["usd_amount"]


class _Coverage:
    """Which account statements are loaded, from their closing dates."""

    def __init__(self, conn, rows: list[dict]):
        self.closes: dict[tuple, set[datetime.date]] = defaultdict(set)
        by_file: dict[tuple, list[datetime.date]] = defaultdict(list)
        for r in rows:
            if not r["is_card"] and not r["is_broker"] and r["source_file_id"] != "manual":
                by_file[(r["source_file_id"], r["bank"], r["currency"])] += [
                    r["day"], _day(r["close_date"]) or r["day"],
                ]
        for (_, bank, currency), days in by_file.items():
            self.closes[(bank, currency)].add(max(days))
        for r in conn.execute(
            "SELECT s.as_of_date, s.currency FROM balance_snapshots s "
            "JOIN accounts a ON a.id = s.account_id "
            "WHERE a.account_type = 'broker' AND a.bank = 'balanz' AND s.source = 'statement'"
        ):
            if day := _day(r["as_of_date"]):
                self.closes[("balanz", "")].add(day)

    def has(self, bank: str, currency: str, day: datetime.date) -> bool:
        return any(
            0 <= (close - day).days <= STATEMENT_MAX_DAYS
            for close in self.closes.get((bank, currency), ())
        )

    def knows_bank(self, bank: str) -> bool:
        return any(key[0] == bank for key in self.closes)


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
        self.salaries: dict[tuple, dict] = {}  # what each account received, to estimate later months
        self.loans: dict[str, dict] = {}
        self.loan_estimated_from: str | None = None
        self.bills: list[dict] = []
        self.missing: dict[str, list[str]] = {}
        self.balanz: dict | None = None

    def date(self, day: int) -> datetime.date:
        return datetime.date.fromisoformat(f"{self.month}-{min(day, 28):02d}")

    def need(self, name: str, why: str) -> None:
        reasons = self.missing.setdefault(name, [])
        if why not in reasons:
            reasons.append(why)

    def add_income(
        self, name: str, currency: str, native: float, value: float, *,
        exchanged_usd: float = 0.0, exchanged_ars: float = 0.0, estimated_from: str | None = None,
    ) -> None:
        item = self.received.setdefault(
            (name, currency, estimated_from),
            {
                "name": name, "currency": currency, "native": 0.0, "amount": 0.0,
                "exchanged_usd": 0.0, "exchanged_ars": 0.0, "estimated_from": estimated_from,
            },
        )
        item["native"] += native
        item["amount"] += value
        item["exchanged_usd"] += exchanged_usd
        item["exchanged_ars"] += exchanged_ars

    def ars(self, amount: float, currency: str) -> float:
        if currency == "ARS":
            return amount
        if self.fx is None:
            self.unconverted_usd = True
            return 0.0
        return amount * self.fx["rate"]

    def add_bank_row(self, row: dict) -> None:
        amount = float(row["amount"])
        if row["flow_type"] == "income":
            if amount <= 0:
                return
            usd, ars = row.get("exchanged_usd", 0.0), row.get("exchanged_ars", 0.0)
            value = ars + (self.ars(amount - usd, row["currency"]) if amount - usd > 0.005 else 0.0)
            name = "Other income"
            if row["category"] == "Salary":
                name = "Salary" if row["day"].day <= SALARY_LAST_DAY else "Bonus"
            self.add_income(
                name, row["currency"], amount, value, exchanged_usd=usd, exchanged_ars=ars
            )
            if name == "Salary":
                paid = self.salaries.setdefault(
                    (row["bank"], row["currency"]), {"native": 0.0, "day": row["day"].day}
                )
                paid["native"] += amount
        elif row["flow_type"] not in ("expense", "refund"):
            return
        else:
            value = self.ars(amount, row["currency"])
            if row["category"] != HOUSE_LOAN:
                self.not_counted -= value
                return
            self.loan -= value
            loan = self.loans.setdefault(row["bank"], {"amount": 0.0, "day": row["day"].day})
            loan["amount"] -= value
        self.note(row, value)

    def note(self, row: dict, value: float) -> None:
        self.sources.add(row["file_name"])
        if row["category"] == UNCATEGORIZED and not row["manual_override"]:
            self.review["count"] += 1
            self.review["amount"] += abs(value)

    def add_bill(self, bank: str, payments: list[dict], statements: list[dict]) -> None:
        """One card's bill, or one bank's when a payment does not say which card it is for."""
        self.bills.append({
            "bank": bank,
            "networks": sorted(
                {x["network"] for x in payments + statements if x["network"]}
            ),
            "closed": sorted({s["close"].isoformat() for s in statements}),
            "paid": sorted({p["day"].isoformat() for p in payments}),
        })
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
            "status": "provisional" if self.missing else "complete",
            "missing": [{"name": n, "reasons": r} for n, r in sorted(self.missing.items())],
            "received": round(received, 2),
            "spent": round(spent, 2),
            "set_aside": round(set_aside, 2),
            "left_over": round(received - spent - set_aside, 2),
            "received_items": [
                {k: round(v, 2) if isinstance(v, float) else v for k, v in i.items()}
                for i in sorted(
                    self.received.values(),
                    key=lambda i: (
                        ("Salary", "Bonus", "Other income").index(i["name"]), i["currency"],
                        i["estimated_from"] or "",
                    ),
                )
            ],
            "house_loan": round(self.loan, 2),
            "house_loan_estimated_from": self.loan_estimated_from,
            "cards": {
                "spent": round(cards, 2),
                "bill": round(self.cards_total, 2),
                "status": sorted(self.cards_status),
                "bills": self.bills,
                "lines": items(shown),
            },
            "set_aside_items": [
                {"category": c, "name": n, "amount": round(v, 2)}
                for (c, n), v in sorted(self.set_aside.items(), key=lambda kv: (-kv[1], kv[0]))
            ],
            "balanz": self.balanz,
            "not_counted": round(self.not_counted, 2),
            "review": {**self.review, "amount": round(self.review["amount"], 2)},
            "fx": self.fx,
            "fx_missing": self.unconverted_usd,
            "sources": sorted(s for s in self.sources if s),
        }


def _months_back(month: str, count: int) -> str:
    year, index = int(month[:4]), int(month[5:]) - 1 - count
    return f"{year + index // 12:04d}-{index % 12 + 1:02d}"


def _estimate(month: _Month, months: dict[str, _Month], coverage: _Coverage) -> None:
    """
    Fill in what an account statement that is not loaded yet will show, from the last month
    that has it. If the statement is loaded and shows nothing, nothing is estimated.
    """
    def last_seen(kind: str):
        found, ended = {}, set()
        for count in range(1, ESTIMATE_MAX_MONTHS + 1):
            before = months.get(_months_back(month.month, count))
            if before is None:
                continue
            for key, item in getattr(before, kind).items():
                if key not in ended:
                    found.setdefault(key, (before.month, item))
            ended |= {
                (bank, currency) if kind == "salaries" else bank
                for bank, currency in coverage.closes
                if (kind == "salaries" or currency == "ARS")
                and coverage.has(bank, currency, before.date(28))
            }
        return found

    for (bank, currency), (source, item) in sorted(last_seen("salaries").items()):
        if (bank, currency) in month.salaries or coverage.has(bank, currency, month.date(item["day"])):
            continue
        month.add_income(
            "Salary", currency, item["native"], month.ars(item["native"], currency),
            estimated_from=source,
        )
        kind = "dollars" if currency == "USD" else "pesos"
        month.need(f"{bank.upper()} account statement", f"salary in {kind}")
    for bank, (source, item) in sorted(last_seen("loans").items()):
        if bank in month.loans or coverage.has(bank, "ARS", month.date(item["day"])):
            continue
        month.loan += item["amount"]
        month.loan_estimated_from = source
        month.need(f"{bank.upper()} account statement", "house loan")


def _list_missing(month: _Month, before: _Month | None, coverage: _Coverage) -> None:
    """Name the statements this month still needs."""
    def card(bank: str, networks: list[str]) -> str:
        names = " ".join(n.title() for n in networks)
        return " ".join(part for part in (bank.upper(), names, "card statement") if part)

    if not any(i["name"] == "Salary" for i in month.received.values()):
        month.need("Account statement with your salary", "salary")
    if not month.bills:
        month.need("Card statement", "the bill paid this month")
    for bill in month.bills:
        if not bill["closed"]:
            month.need(card(bill["bank"], bill["networks"]), "what the bill was for")
        elif not bill["paid"] and coverage.knows_bank(bill["bank"]):
            due = _day(bill["closed"][-1]) + datetime.timedelta(days=USUAL_DUE_DAYS)
            if not coverage.has(bill["bank"], "ARS", due):
                month.need(f"{bill['bank'].upper()} account statement", "card payment")
    for bill in before.bills if before else []:
        same_bank = [b for b in month.bills if b["bank"] == bill["bank"]]
        for network in bill["networks"]:
            if any(network in b["networks"] or not b["networks"] for b in same_bank):
                continue
            if not coverage.has(bill["bank"], "ARS", month.date(28)):
                month.need(card(bill["bank"], [network]), "not loaded or not paid yet")

    waiting = sum(
        i["native"] - i["exchanged_usd"] for i in month.received.values()
        if i["currency"] == "USD" and i["name"] != "Other income"
    )
    if waiting > 1 and not coverage.has("balanz", "", month.date(1)):
        month.need("Balanz statement", "pesos received for your dollars")


def _add_balanz(months, at, rows: list[dict], exchanges: list[dict]) -> None:
    """Show what went through Balanz. None of it is income or spending."""
    def panel(key: str) -> dict:
        month = at(key)
        if month.balanz is None:
            month.balanz = dict.fromkeys(
                ("sent_usd", "exchanged_usd", "exchanged_ars", "other_usd", "other_ars",
                 "returned_ars", "interest_usd"), 0.0)
        return month.balanz

    for r in rows:
        if not r["is_broker"] or r["bank"] != "balanz":
            continue
        data = panel(r["date"][:7])
        if r["flow_type"] == "transfer":
            if r["currency"] == "USD" and r["amount"] > 0:
                data["sent_usd"] += r["amount"]
            elif r["currency"] == "ARS" and r["amount"] < 0:
                data["returned_ars"] -= r["amount"]
        elif r["flow_type"] == "income" and r["currency"] == "USD":
            data["interest_usd"] += r["amount"]
        at(r["date"][:7]).sources.add(r["file_name"])
    for e in exchanges:
        data = panel(e["date"][:7])
        data["exchanged_usd"] += e["usd_amount"]
        data["exchanged_ars"] += e["ars_amount"]
        data["other_usd"] += e["left"]
        data["other_ars"] += e["left"] * e["ars_amount"] / e["usd_amount"]
        at(e["date"][:7]).sources.add(e["file_name"])
    for month in months.values():
        if month.balanz:
            month.balanz = {k: round(v, 2) for k, v in month.balanz.items()}


def get_month_overview(conn, month: str | None = None, history: int = 6) -> dict:
    """Return the selected month, the months with data, and a short history ending there."""
    if month is not None and (_day(f"{month}-01") is None or len(month) != 7):
        raise ValueError(f"Invalid month '{month}'. Expected YYYY-MM.")

    exchanges = [{**e, "left": float(e["usd_amount"])} for e in list_currency_exchanges(conn)]
    rates = _Rates(conn, exchanges)
    months: dict[str, _Month] = {}

    def at(key: str) -> _Month:
        if key not in months:
            months[key] = _Month(key, rates.for_month(key))
        return months[key]

    rows = _load_rows(conn)
    _match_exchanges(rows, exchanges)
    for row in rows:
        if not row["is_card"] and not row["is_broker"] and row["counts"]:
            at(row["day"].isoformat()[:7]).add_bank_row(row)

    payments = _card_payments(rows)
    bills: dict[tuple, dict[str, list]] = defaultdict(lambda: {"payments": [], "statements": []})
    for p in payments:
        bills[(p["day"].isoformat()[:7], p["bank"])]["payments"].append(p)
    for s in _card_statements(rows):
        bills[(_month_paid(s, payments), s["bank"])]["statements"].append(s)
    for (key, bank), bill in sorted(bills.items()):
        networks = {p["network"] for p in bill["payments"]}
        if None in networks:
            at(key).add_bill(bank, bill["payments"], bill["statements"])
            continue
        for network in sorted(networks | {s["network"] for s in bill["statements"]}, key=str):
            at(key).add_bill(
                bank,
                [p for p in bill["payments"] if p["network"] == network],
                [s for s in bill["statements"] if s["network"] == network],
            )

    _add_balanz(months, at, rows, exchanges)

    coverage = _Coverage(conn, rows)
    for key in sorted(months):
        _estimate(months[key], months, coverage)
        _list_missing(months[key], months.get(_months_back(key, 1)), coverage)

    summaries = {key: months[key].summary() for key in sorted(months)}
    if month is None:
        # Open on the latest month with bills and the salary, real or estimated, that pays them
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
            {k: s[k] for k in ("month", "status", "received", "spent", "set_aside", "left_over")}
            for key, s in summaries.items()
            if key == month or (key < month and s["status"] == "complete")
        ][-history:],
    }
