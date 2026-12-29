"""data_analysis/projects.py — Cost of the user's projects by month (INT-009). Read-only."""

from __future__ import annotations

from db import db


def _add(totals: dict, currency: str, amount: float) -> None:
    totals[currency] = round(totals.get(currency, 0.0) + amount, 2)


def get_projects_overview(conn) -> dict:
    """Each project with its total and cost per month, in the currency of each expense (INV-01)."""
    expenses = db.list_project_expenses(conn)
    projects = []
    for project in db.list_projects(conn):
        own = [e for e in expenses if e["project_id"] == project["id"]]
        total: dict[str, float] = {}
        months: dict[str, dict[str, float]] = {}
        unpaid: dict[str, float] = {}
        for e in own:
            if not e["paid_date"]:
                _add(unpaid, e["currency"], e["amount"])
            _add(total, e["currency"], e["amount"])
            _add(months.setdefault(e["expense_date"][:7], {}), e["currency"], e["amount"])
        projects.append({
            **project,
            "total": total,
            "unpaid": unpaid,
            "months": [{"month": m, "total": months[m]} for m in sorted(months, reverse=True)],
            "expenses": sorted(own, key=lambda e: (e["expense_date"], e["id"]), reverse=True),
        })
    return {"projects": projects}
