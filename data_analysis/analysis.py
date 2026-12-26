"""
data_analysis/analysis.py — Data Analysis Middleware.

Sits between the database (relational + vector store) and the UI dashboard.
Never modifies data — only queries, aggregates, and shapes it into UI-ready JSON.

TIER 1: Layout & Budgeting Queries (100% deterministic SQL, no LLM reasoning)
  - get_monthly_expenses()
  - get_macro_groups()
  - get_category_sunburst()
  - get_installments()
  - get_cash_flow_summary()
  - get_budget_status()
  - get_active_installment_ledger()
  - get_cost_of_debt()
  - get_uva_loan_monitor()
  - get_debt_summary()
  - get_net_worth()
  - get_investment_portfolio_summary()
  - semantic_search_transactions()
  - suggest_category_for_transaction()
  - get_money_leakage()

TIER 2: Natural-Language Insight Queries (Hybrid SQL + vector + LLM judgment)
  - query_insights()
  - answer_chat_query()
"""

import calendar
import math
import os
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta
from typing import Any

from data_analysis.card_debt import get_card_balances, load_card_history
from data_load.embeddings import (
    encode_text,
    encode_transaction,
    get_embedding_backend,
)
from db.db import (
    get_latest_fx_rate,
    get_latest_uva_rate,
    get_transaction_vector,
    is_vec0_enabled,
    list_accounts,
    list_budget_targets,
    list_debts,
    list_fx_rates,
    list_investments,
    list_leakage_acknowledgments,
    list_uva_rates,
    search_transaction_vectors,
)

try:
    from google import genai
except ImportError:
    genai = None

MODEL_NAME = "gemini-3.5-flash"
SUPPORTED_CURRENCIES = ("ARS", "USD")
VALID_ACCOUNT_SCOPES = ("all", "tdc")
VALID_WEALTH_SCOPES = ("total", "liquid")
BUDGET_MONTH_EXPR = (
    "strftime('%Y-%m', CASE WHEN account_type = 'tdc' THEN COALESCE(close_date, date) ELSE date END)"
)
CANONICAL_MACRO_GROUPS: tuple[tuple[str, float], ...] = (
    ("70% Needs/Fixed Pays", 70.0),
    ("20% Savings & Invest", 20.0),
    ("10% Leisure & Others", 10.0),
)
DEFAULT_CATEGORY_MACRO_MAP: dict[str, str] = {
    "Supermarket": "70% Needs/Fixed Pays",
    "Utilities": "70% Needs/Fixed Pays",
    "Insurance": "70% Needs/Fixed Pays",
    "Housing/Rent": "70% Needs/Fixed Pays",
    "Health": "70% Needs/Fixed Pays",
    "Taxes/Fees": "70% Needs/Fixed Pays",
    "Savings": "20% Savings & Invest",
    "Investment": "20% Savings & Invest",
    "Leisure": "10% Leisure & Others",
    "Streaming": "10% Leisure & Others",
    "Food Delivery": "10% Leisure & Others",
    "Other/Uncategorized": "10% Leisure & Others",
}
_ISO_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")
_client: Any = None


def get_client() -> Any:
    global _client
    if genai is None:
        return None
    if _client is None:
        api_key = os.environ.get("GEMINI_API_KEY")
        if api_key:
            _client = genai.Client(api_key=api_key)
    return _client


# =====================================================================
# FX Conversion Helpers (INV-01, INV-04)
# =====================================================================

def resolve_fx_context(conn, convert_to: str | None = None) -> dict:
    """
    Resolve multi-currency display/conversion context (INV-01, INV-04).

    - None / "" -> native mode (separate ARS & USD series, no conversion).
    - "USD" / "ARS" -> converted mode using the latest manual MEP FX rate from fx_rates.
      If fx_rates is empty, degrades gracefully to native mode with fx_missing=True.
    - Unsupported currency string -> raises ValueError.
    """
    if convert_to is None:
        return {
            "mode": "native",
            "currency": None,
            "fx_applied": None,
            "fx_missing": False,
        }
    if not isinstance(convert_to, str):
        raise ValueError(f"Unsupported currency: {convert_to!r}")

    target = convert_to.strip().upper()
    if target == "":
        return {
            "mode": "native",
            "currency": None,
            "fx_applied": None,
            "fx_missing": False,
        }
    if target not in SUPPORTED_CURRENCIES:
        raise ValueError(
            f"Unsupported currency '{convert_to}'. Supported currencies: {', '.join(SUPPORTED_CURRENCIES)}."
        )

    try:
        latest = get_latest_fx_rate(conn)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            latest = None
        else:
            raise

    if latest is None or latest.get("ars_per_usd_mep") is None:
        return {
            "mode": "native",
            "currency": None,
            "fx_applied": None,
            "fx_missing": True,
        }

    rate = float(latest["ars_per_usd_mep"])
    if not math.isfinite(rate) or rate <= 0:
        return {
            "mode": "native",
            "currency": None,
            "fx_applied": None,
            "fx_missing": True,
        }

    return {
        "mode": "converted",
        "currency": target,
        "fx_applied": {
            "rate": rate,
            "as_of_date": latest["as_of_date"],
            "target_currency": target,
            "rate_type": "mep",
        },
        "fx_missing": False,
    }


def convert_amount(
    amount: float,
    from_currency: str,
    target_currency: str,
    ars_per_usd: float,
) -> float:
    """Deterministically convert a monetary amount between ARS and USD (INV-01, INV-04)."""
    src = (from_currency or "").strip().upper()
    dst = (target_currency or "").strip().upper()
    if src not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Unsupported source currency: '{from_currency}'")
    if dst not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Unsupported target currency: '{target_currency}'")

    rate = float(ars_per_usd)
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError("ars_per_usd must be a finite positive number")

    val = float(amount)
    if src == dst:
        return val
    if src == "ARS" and dst == "USD":
        return val / rate
    return val * rate


# =====================================================================
# Shared Scope & Period Helpers
# =====================================================================

def _normalize_account_scope(account_scope: str | None) -> str:
    if account_scope is None:
        return "all"
    if not isinstance(account_scope, str):
        raise ValueError(f"Unsupported account_scope: {account_scope!r}")
    cleaned = account_scope.strip().lower()
    if cleaned not in VALID_ACCOUNT_SCOPES:
        raise ValueError(
            f"Unsupported account_scope '{account_scope}'. Expected one of: {', '.join(VALID_ACCOUNT_SCOPES)}."
        )
    return cleaned


def _validate_month_filter(month: str | None) -> str | None:
    if month is None:
        return None
    if not isinstance(month, str):
        raise ValueError(f"month must be a YYYY-MM string, got {month!r}")
    cleaned = month.strip()
    if cleaned == "":
        return None
    if not _ISO_MONTH_RE.match(cleaned):
        raise ValueError(f"Invalid month '{month}'. Expected YYYY-MM.")
    try:
        datetime.strptime(cleaned, "%Y-%m")
    except ValueError as exc:
        raise ValueError(f"Invalid calendar month '{month}'. Expected YYYY-MM.") from exc
    return cleaned


def _compute_savings_rate(income: float, net_savings: float) -> float | None:
    if income <= 0.0:
        return None
    return round((net_savings / income) * 100.0, 2)


def _evaluate_burn_status(
    macro_group: str,
    target: float | None,
    pct_used: float | None,
) -> str:
    if target is None or pct_used is None:
        return "no_target"
    if macro_group == "20% Savings & Invest":
        if pct_used >= 100.0:
            return "on_track"
        if pct_used >= 70.0:
            return "watch"
        return "behind"
    if pct_used > 100.0:
        return "over_budget"
    if pct_used >= 80.0:
        return "watch"
    return "on_track"


# =====================================================================
# TIER 1: Layout Queries (deterministic, no LLM reasoning)
# =====================================================================

def get_monthly_expenses(
    conn,
    month: str | None = None,
    macro_group: str | None = None,
    convert_to: str | None = None,
    account_scope: str = "all",
) -> dict:
    """
    Tier 1 Function: get_monthly_expenses()
    Groups net spend (expenses netted with refunds) by canonical budget month
    and native currency across all accounts (or TDC-only when account_scope='tdc'),
    optionally converting via the latest manual FX rate.
    """
    scope = _normalize_account_scope(account_scope)
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)

    query = f"""
        SELECT {BUDGET_MONTH_EXPR} AS month_key,
               UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
               MAX(0.0, ROUND(-SUM(amount), 2)) AS total
        FROM transactions
        WHERE excluded_from_budget = 0
          AND COALESCE(category, '') != 'Payment'
          AND COALESCE(flow_type, 'expense') IN ('expense', 'refund')
    """
    params: list[Any] = []
    if scope == "tdc":
        query += " AND account_type = 'tdc'"
    if month:
        query += f" AND {BUDGET_MONTH_EXPR} = ?"
        params.append(month)
    if macro_group:
        query += " AND macro_group = ?"
        params.append(macro_group)

    query += " GROUP BY month_key, currency ORDER BY month_key ASC, currency ASC"

    rows = conn.execute(query, params).fetchall()
    native_rows = [
        (r["month_key"], r["currency"], float(r["total"] or 0.0))
        for r in rows
        if r["month_key"] and float(r["total"] or 0.0) > 0.0
    ]

    if fx_ctx["mode"] == "converted":
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        converted_by_month: dict[str, float] = {}
        for month_key, curr, total in native_rows:
            converted_by_month[month_key] = converted_by_month.get(month_key, 0.0) + convert_amount(
                total, curr, target, rate
            )

        data = [
            {"month": m, "currency": target, "total": round(val, 2)}
            for m, val in sorted(converted_by_month.items())
            if round(val, 2) > 0.0
        ]
        by_currency = (
            {target: [{"month": d["month"], "total": d["total"]} for d in data]}
            if data
            else {}
        )
    else:
        data = [
            {"month": month_key, "currency": curr, "total": total}
            for month_key, curr, total in native_rows
        ]
        by_currency: dict[str, list[dict]] = {}
        for month_key, curr, total in native_rows:
            by_currency.setdefault(curr, []).append({"month": month_key, "total": total})

    return {
        "chart": "monthly_expenses",
        "filter_applied": {"month": month, "macro_group": macro_group, "account_scope": scope},
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "data": data,
        "by_currency": by_currency,
    }


def get_macro_groups(
    conn,
    month: str | None = None,
    convert_to: str | None = None,
    account_scope: str = "all",
) -> dict:
    """
    Tier 1 Function: get_macro_groups()
    Groups net spend (expenses netted with refunds) by macro_group and native currency
    across all accounts (or TDC-only when account_scope='tdc'), optionally converting
    via the latest manual FX rate.
    """
    scope = _normalize_account_scope(account_scope)
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)

    query = """
        SELECT macro_group,
               UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
               MAX(0.0, ROUND(-SUM(amount), 2)) AS total
        FROM transactions
        WHERE excluded_from_budget = 0
          AND COALESCE(category, '') != 'Payment'
          AND COALESCE(flow_type, 'expense') IN ('expense', 'refund')
    """
    params: list[Any] = []
    if scope == "tdc":
        query += " AND account_type = 'tdc'"
    if month:
        query += f" AND {BUDGET_MONTH_EXPR} = ?"
        params.append(month)

    query += " GROUP BY macro_group, currency ORDER BY currency ASC, total DESC, macro_group ASC"

    rows = conn.execute(query, params).fetchall()
    native_rows = [
        (r["macro_group"], r["currency"], float(r["total"] or 0.0))
        for r in rows
        if r["macro_group"] and float(r["total"] or 0.0) > 0.0
    ]

    if fx_ctx["mode"] == "converted":
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        converted_by_macro: dict[str, float] = {}
        for macro, curr, total in native_rows:
            converted_by_macro[macro] = converted_by_macro.get(macro, 0.0) + convert_amount(
                total, curr, target, rate
            )

        sorted_macros = sorted(
            ((macro, round(val, 2)) for macro, val in converted_by_macro.items() if round(val, 2) > 0.0),
            key=lambda item: (-item[1], item[0]),
        )
        data = [
            {"macro_group": macro, "currency": target, "total": total}
            for macro, total in sorted_macros
        ]
        by_currency = (
            {target: [{"macro_group": d["macro_group"], "total": d["total"]} for d in data]}
            if data
            else {}
        )
    else:
        data = [
            {"macro_group": macro, "currency": curr, "total": total}
            for macro, curr, total in native_rows
        ]
        by_currency = {}
        for macro, curr, total in native_rows:
            by_currency.setdefault(curr, []).append({"macro_group": macro, "total": total})

    return {
        "chart": "macro_groups",
        "filter_applied": {"month": month, "account_scope": scope},
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "data": data,
        "by_currency": by_currency,
    }


def _build_sunburst_hierarchy(
    entries: list[tuple[str, str, float]],
    root_prefix: str = "",
    root_parent: str = "",
) -> tuple[dict, float]:
    """
    Build a deterministic 2-level Plotly sunburst (category -> description) from
    (category, description, signed_net_spend) entries, netting refunds cleanly
    so parent totals always match the sum of their direct children (INV-02).
    """
    cat_desc_totals: dict[str, dict[str, float]] = {}
    for cat, desc, raw_net in entries:
        cat_bucket = cat_desc_totals.setdefault(cat, {})
        cat_bucket[desc] = cat_bucket.get(desc, 0.0) + raw_net

    valid_categories: list[tuple[str, float, list[tuple[str, float]]]] = []
    for cat, desc_map in cat_desc_totals.items():
        cat_net = round(sum(desc_map.values()), 2)
        if cat_net <= 0.0:
            continue

        pos_items = sorted(
            ((desc, val) for desc, val in desc_map.items() if val > 0.0),
            key=lambda item: (-item[1], item[0]),
        )
        if not pos_items:
            continue

        pos_sum = sum(val for _, val in pos_items)
        if pos_sum > cat_net + 1e-9:
            scale = cat_net / pos_sum
            leaves = [(desc, round(val * scale, 2)) for desc, val in pos_items]
        else:
            leaves = [(desc, round(val, 2)) for desc, val in pos_items]

        leaves = [(desc, val) for desc, val in leaves if val > 0.0]
        if not leaves:
            leaves = [(pos_items[0][0], cat_net)]
        else:
            residual = round(cat_net - sum(val for _, val in leaves), 2)
            if residual != 0.0:
                leaves[0] = (leaves[0][0], round(leaves[0][1] + residual, 2))

        valid_categories.append((cat, cat_net, leaves))

    valid_categories.sort(key=lambda item: (-item[1], item[0]))

    ids: list[str] = []
    labels: list[str] = []
    parents: list[str] = []
    values: list[float] = []
    seen_ids: set[str] = set()

    for cat, cat_net, leaves in valid_categories:
        cat_id = f"{root_prefix}{cat}"
        ids.append(cat_id)
        labels.append(cat)
        parents.append(root_parent)
        values.append(cat_net)
        seen_ids.add(cat_id)

        for desc, desc_val in leaves:
            clean_desc = re.sub(r"[^a-zA-Z0-9_-]", "_", desc)[:30]
            leaf_id = f"{cat_id}-{clean_desc}"
            counter = 1
            original_leaf_id = leaf_id
            while leaf_id in seen_ids:
                leaf_id = f"{original_leaf_id}_{counter}"
                counter += 1
            seen_ids.add(leaf_id)

            ids.append(leaf_id)
            labels.append(desc)
            parents.append(cat_id)
            values.append(desc_val)

    hierarchy_total = round(sum(cat_net for _, cat_net, _ in valid_categories), 2)
    return (
        {
            "ids": ids,
            "labels": labels,
            "parents": parents,
            "values": values,
        },
        hierarchy_total,
    )


def get_category_sunburst(
    conn,
    month: str | None = None,
    macro_group: str | None = None,
    convert_to: str | None = None,
    account_scope: str = "all",
) -> dict:
    """
    Tier 1 Function: get_category_sunburst()
    Multi-currency category -> description sunburst for net spend (refunds netted)
    across all accounts (or TDC-only when account_scope='tdc').
    Never sums raw ARS and USD together in native mode.
    """
    scope = _normalize_account_scope(account_scope)
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)

    query = """
        SELECT COALESCE(NULLIF(TRIM(category), ''), 'Other/Uncategorized') AS category,
               COALESCE(NULLIF(TRIM(description), ''), 'Unknown') AS description,
               UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
               ROUND(-SUM(amount), 2) AS raw_net
        FROM transactions
        WHERE excluded_from_budget = 0
          AND COALESCE(category, '') != 'Payment'
          AND COALESCE(flow_type, 'expense') IN ('expense', 'refund')
    """
    params: list[Any] = []
    if scope == "tdc":
        query += " AND account_type = 'tdc'"
    if month:
        query += f" AND {BUDGET_MONTH_EXPR} = ?"
        params.append(month)
    if macro_group:
        query += " AND macro_group = ?"
        params.append(macro_group)

    query += " GROUP BY category, description, currency ORDER BY currency ASC, category ASC, raw_net DESC"

    rows = conn.execute(query, params).fetchall()

    if fx_ctx["mode"] == "converted":
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        converted_entries = [
            (
                r["category"] or "Other/Uncategorized",
                r["description"] or "Unknown",
                convert_amount(float(r["raw_net"] or 0.0), r["currency"], target, rate),
            )
            for r in rows
        ]
        data, _ = _build_sunburst_hierarchy(converted_entries)
        by_currency = {target: data} if data["ids"] else {}
    else:
        entries_by_currency: dict[str, list[tuple[str, str, float]]] = {}
        for r in rows:
            curr = r["currency"]
            entries_by_currency.setdefault(curr, []).append(
                (
                    r["category"] or "Other/Uncategorized",
                    r["description"] or "Unknown",
                    float(r["raw_net"] or 0.0),
                )
            )

        by_currency: dict[str, dict] = {}
        currency_totals: dict[str, float] = {}
        for curr in sorted(entries_by_currency.keys()):
            curr_data, curr_total = _build_sunburst_hierarchy(entries_by_currency[curr])
            if curr_total > 0.0 and curr_data["ids"]:
                by_currency[curr] = curr_data
                currency_totals[curr] = curr_total

        if not by_currency:
            data = {"ids": [], "labels": [], "parents": [], "values": []}
        elif len(by_currency) == 1:
            only_curr = next(iter(by_currency))
            data = by_currency[only_curr]
        else:
            ids: list[str] = []
            labels: list[str] = []
            parents: list[str] = []
            values: list[float] = []
            for curr in sorted(by_currency.keys()):
                ids.append(curr)
                labels.append(curr)
                parents.append("")
                values.append(currency_totals[curr])
                sub_data, _ = _build_sunburst_hierarchy(
                    entries_by_currency[curr],
                    root_prefix=f"{curr}::",
                    root_parent=curr,
                )
                ids.extend(sub_data["ids"])
                labels.extend(sub_data["labels"])
                parents.extend(sub_data["parents"])
                values.extend(sub_data["values"])
            data = {
                "ids": ids,
                "labels": labels,
                "parents": parents,
                "values": values,
            }

    return {
        "chart": "category_sunburst",
        "filter_applied": {"month": month, "macro_group": macro_group, "account_scope": scope},
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "data": data,
        "by_currency": by_currency,
    }


def get_installments(
    conn,
    month: str | None = None,
    convert_to: str | None = None,
) -> dict:
    """
    Tier 1 Function: get_installments()
    Historical billed credit card installments (netted with refunds) + upcoming
    projected installments using latest-snapshot semantics per card (INV-07).
    """
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)
    native_entries: list[dict[str, Any]] = []

    # Historical billed TDC installments (net spend per month and currency)
    query_billed = """
        SELECT strftime('%Y-%m', COALESCE(close_date, date)) AS month_key,
               UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
               MAX(0.0, ROUND(-SUM(amount), 2)) AS total
        FROM transactions
        WHERE excluded_from_budget = 0
          AND account_type = 'tdc'
          AND COALESCE(category, '') != 'Payment'
          AND COALESCE(flow_type, 'expense') IN ('expense', 'refund')
          AND (installment IS NOT NULL OR description LIKE '%C.%/%')
    """
    params_billed: list[Any] = []
    if month:
        query_billed += " AND strftime('%Y-%m', COALESCE(close_date, date)) = ?"
        params_billed.append(month)

    query_billed += " GROUP BY month_key, currency ORDER BY month_key ASC, currency ASC"

    billed_rows = conn.execute(query_billed, params_billed).fetchall()
    for r in billed_rows:
        total = float(r["total"] or 0.0)
        if r["month_key"] and total > 0.0:
            native_entries.append({
                "month": r["month_key"],
                "amount": total,
                "type": "billed",
                "currency": r["currency"],
            })

    # Projected upcoming installments — latest statement snapshot per card only (INV-07)
    query_upcoming = """
        WITH latest_snapshots AS (
            SELECT bank,
                   COALESCE(account_id, 0) AS account_key,
                   MAX(COALESCE(statement_close_date, '')) AS latest_close_date
            FROM upcoming_installments
            GROUP BY bank, COALESCE(account_id, 0)
        )
        SELECT u.month AS month_key,
               UPPER(COALESCE(NULLIF(TRIM(u.currency), ''), 'ARS')) AS currency,
               ROUND(SUM(ABS(u.amount)), 2) AS total
        FROM upcoming_installments u
        JOIN latest_snapshots ls
          ON u.bank = ls.bank
         AND COALESCE(u.account_id, 0) = ls.account_key
         AND COALESCE(u.statement_close_date, '') = ls.latest_close_date
    """
    params_upcoming: list[Any] = []
    if month:
        query_upcoming += " WHERE u.month = ?"
        params_upcoming.append(month)

    query_upcoming += " GROUP BY u.month, currency ORDER BY u.month ASC, currency ASC"

    try:
        upcoming_rows = conn.execute(query_upcoming, params_upcoming).fetchall()
        for r in upcoming_rows:
            total = float(r["total"] or 0.0)
            if r["month_key"] and total > 0.0:
                native_entries.append({
                    "month": r["month_key"],
                    "amount": total,
                    "type": "upcoming",
                    "currency": r["currency"],
                })
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise

    if fx_ctx["mode"] == "converted":
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        converted_totals: dict[tuple[str, str], float] = {}
        for item in native_entries:
            key = (item["month"], item["type"])
            converted_totals[key] = converted_totals.get(key, 0.0) + convert_amount(
                item["amount"], item["currency"], target, rate
            )

        data = [
            {
                "month": m,
                "amount": round(val, 2),
                "type": item_type,
                "currency": target,
            }
            for (m, item_type), val in sorted(converted_totals.items())
            if round(val, 2) > 0.0
        ]
        by_currency = (
            {
                target: [
                    {"month": d["month"], "amount": d["amount"], "type": d["type"]}
                    for d in data
                ]
            }
            if data
            else {}
        )
    else:
        data = sorted(
            native_entries,
            key=lambda x: (x["month"], x["type"], x["currency"]),
        )
        by_currency = {}
        for item in data:
            by_currency.setdefault(item["currency"], []).append({
                "month": item["month"],
                "amount": item["amount"],
                "type": item["type"],
            })

    return {
        "chart": "installments_over_time",
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "data": data,
        "by_currency": by_currency,
    }


# =====================================================================
# Cash Flow & 20/70/10 Budgeting (INT-003, INV-01..04)
# =====================================================================

def get_cash_flow_summary(
    conn,
    month: str | None = None,
    convert_to: str | None = None,
) -> dict:
    """
    Aggregate unified monthly cash flow across all accounts (bank accounts, wallets,
    credit cards, and manual entries), strictly excluding internal transfers (INV-03)
    and netting refunds against expenses (INV-02).
    """
    clean_month = _validate_month_filter(month)
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)

    query = f"""
        SELECT {BUDGET_MONTH_EXPR} AS month_key,
               UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
               ROUND(
                   SUM(
                       CASE
                           WHEN COALESCE(flow_type, 'expense') = 'income' AND amount > 0
                           THEN amount
                           ELSE 0.0
                       END
                   ),
                   2
               ) AS income,
               MAX(
                   0.0,
                   ROUND(
                       -SUM(
                           CASE
                               WHEN COALESCE(flow_type, 'expense') IN ('expense', 'refund')
                                    AND COALESCE(category, '') != 'Payment'
                               THEN amount
                               ELSE 0.0
                           END
                       ),
                       2
                   )
               ) AS expenses
        FROM transactions
        WHERE excluded_from_budget = 0
          AND COALESCE(flow_type, 'expense') != 'transfer'
    """
    params: list[Any] = []
    if clean_month:
        query += f" AND {BUDGET_MONTH_EXPR} = ?"
        params.append(clean_month)

    query += " GROUP BY month_key, currency ORDER BY month_key ASC, currency ASC"

    rows = conn.execute(query, params).fetchall()
    native_rows = [
        (
            r["month_key"],
            r["currency"],
            float(r["income"] or 0.0),
            float(r["expenses"] or 0.0),
        )
        for r in rows
        if r["month_key"] and (float(r["income"] or 0.0) > 0.0 or float(r["expenses"] or 0.0) > 0.0)
    ]

    if fx_ctx["mode"] == "converted":
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        month_income: dict[str, float] = {}
        month_expenses: dict[str, float] = {}
        for month_key, curr, inc, exp in native_rows:
            month_income[month_key] = month_income.get(month_key, 0.0) + convert_amount(
                inc, curr, target, rate
            )
            month_expenses[month_key] = month_expenses.get(month_key, 0.0) + convert_amount(
                exp, curr, target, rate
            )

        monthly: list[dict[str, Any]] = []
        for month_key in sorted(set(month_income.keys()) | set(month_expenses.keys())):
            inc = round(month_income.get(month_key, 0.0), 2)
            exp = round(month_expenses.get(month_key, 0.0), 2)
            net = round(inc - exp, 2)
            monthly.append({
                "month": month_key,
                "currency": target,
                "income": inc,
                "expenses": exp,
                "net_savings": net,
                "savings_rate": _compute_savings_rate(inc, net),
            })

        by_currency: dict[str, list[dict[str, Any]]] = {target: list(monthly)} if monthly else {}
        tot_inc = round(sum(month_income.values()), 2)
        tot_exp = round(sum(month_expenses.values()), 2)
        tot_net = round(tot_inc - tot_exp, 2)
        tot_rate = _compute_savings_rate(tot_inc, tot_net)
        totals: dict[str, Any] = {
            "currency": target,
            "income": tot_inc,
            "expenses": tot_exp,
            "net_savings": tot_net,
            "savings_rate": tot_rate,
            "by_currency": (
                {
                    target: {
                        "income": tot_inc,
                        "expenses": tot_exp,
                        "net_savings": tot_net,
                        "savings_rate": tot_rate,
                    }
                }
                if monthly
                else {}
            ),
        }
    else:
        monthly = []
        by_currency = {}
        curr_inc: dict[str, float] = {}
        curr_exp: dict[str, float] = {}
        for month_key, curr, inc, exp in native_rows:
            net = round(inc - exp, 2)
            entry = {
                "month": month_key,
                "currency": curr,
                "income": inc,
                "expenses": exp,
                "net_savings": net,
                "savings_rate": _compute_savings_rate(inc, net),
            }
            monthly.append(entry)
            by_currency.setdefault(curr, []).append(entry)
            curr_inc[curr] = curr_inc.get(curr, 0.0) + inc
            curr_exp[curr] = curr_exp.get(curr, 0.0) + exp

        totals_by_curr: dict[str, dict[str, Any]] = {}
        for curr in sorted(set(curr_inc.keys()) | set(curr_exp.keys())):
            inc = round(curr_inc.get(curr, 0.0), 2)
            exp = round(curr_exp.get(curr, 0.0), 2)
            net = round(inc - exp, 2)
            totals_by_curr[curr] = {
                "income": inc,
                "expenses": exp,
                "net_savings": net,
                "savings_rate": _compute_savings_rate(inc, net),
            }
        totals = {"by_currency": totals_by_curr}

    return {
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "filter_applied": {"month": clean_month, "convert_to": convert_to},
        "monthly": monthly,
        "by_currency": by_currency,
        "totals": totals,
    }


def _resolve_budget_target_month(conn, month: str | None) -> str:
    clean_month = _validate_month_filter(month)
    if clean_month is not None:
        return clean_month

    row = conn.execute(
        f"""
        SELECT MAX({BUDGET_MONTH_EXPR}) AS latest_month
        FROM transactions
        WHERE excluded_from_budget = 0
          AND COALESCE(flow_type, 'expense') != 'transfer'
        """
    ).fetchone()
    if row and row["latest_month"]:
        return str(row["latest_month"])

    fallback_row = conn.execute(
        f"SELECT MAX({BUDGET_MONTH_EXPR}) AS latest_month FROM transactions"
    ).fetchone()
    if fallback_row and fallback_row["latest_month"]:
        return str(fallback_row["latest_month"])

    return datetime.now().strftime("%Y-%m")


def _compute_elapsed_pct(target_month: str) -> float:
    today = datetime.now()
    current_month = today.strftime("%Y-%m")
    if target_month < current_month:
        return 100.0
    if target_month > current_month:
        return 0.0
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    return round((today.day / days_in_month) * 100.0, 1)


def get_budget_status(
    conn,
    month: str | None = None,
    convert_to: str | None = None,
) -> dict:
    """
    Evaluate 20/70/10 monthly budget vs. actual unified net spend across all accounts
    for target_month, merging explicit budget_targets (explicit month overrides 'default')
    with income-derived 20/70/10 targets when no explicit macro target exists (INT-003).
    """
    target_month = _resolve_budget_target_month(conn, month)
    elapsed_pct = _compute_elapsed_pct(target_month)
    cash_flow = get_cash_flow_summary(conn, month=target_month, convert_to=convert_to)
    mode = cash_flow["mode"]
    target_currency = cash_flow["currency"]
    fx_applied = cash_flow["fx_applied"]
    fx_missing = cash_flow["fx_missing"]

    # Load effective budget targets: explicit target_month overrides 'default'
    try:
        raw_targets = list_budget_targets(conn, month=target_month)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            raw_targets = []
        else:
            raise

    effective_targets: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in raw_targets:
        curr = (row.get("currency") or "ARS").strip().upper()
        key = (row["scope_type"], row["scope_name"], curr)
        existing = effective_targets.get(key)
        if existing is None or (row["month"] == target_month and existing["month"] != target_month):
            effective_targets[key] = row

    # Net actuals by (category, macro_group, currency): spending net of refunds, plus
    # investment contributions minus redemptions. Investment moves always belong to the
    # savings group. Savings amounts keep their sign until the end so that redemptions can
    # offset contributions; every reported actual is clamped at 0.
    savings_macro = "20% Savings & Invest"
    net_rows = [
        (r["category"], r["macro_group"], r["currency"], float(r["net"] or 0.0))
        for r in conn.execute(
            f"""
            SELECT COALESCE(NULLIF(TRIM(category), ''), 'Other/Uncategorized') AS category,
                   CASE WHEN flow_type = 'investment_move' THEN '{savings_macro}'
                        ELSE COALESCE(NULLIF(TRIM(macro_group), ''), '10% Leisure & Others')
                   END AS macro_group,
                   UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
                   ROUND(-SUM(amount), 2) AS net
            FROM transactions
            WHERE excluded_from_budget = 0
              AND COALESCE(category, '') != 'Payment'
              AND COALESCE(flow_type, 'expense') IN ('expense', 'refund', 'investment_move')
              AND {BUDGET_MONTH_EXPR} = ?
            GROUP BY 1, 2, 3
            """,
            (target_month,),
        )
    ]

    # Standalone investment events (INT-008: events linked to a bank row never count twice)
    try:
        net_rows.extend(
            ("Investment", savings_macro, r["currency"], float(r["net"] or 0.0))
            for r in conn.execute(
                """
                SELECT UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
                       ROUND(SUM(CASE event_type WHEN 'contribution' THEN amount ELSE -amount END), 2) AS net
                FROM investment_events
                WHERE event_type IN ('contribution', 'withdrawal')
                  AND linked_transaction_id IS NULL
                  AND strftime('%Y-%m', event_date) = ?
                GROUP BY 1
                """,
                (target_month,),
            )
        )
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise

    macro_actuals: dict[tuple[str, str], float] = {}
    cat_macro_net: dict[tuple[str, str, str], float] = {}
    for cat, macro, curr, net in net_rows:
        macro_actuals[(macro, curr)] = round(macro_actuals.get((macro, curr), 0.0) + net, 2)
        key = (cat, macro, curr)
        cat_macro_net[key] = round(cat_macro_net.get(key, 0.0) + net, 2)
    macro_actuals = {
        key: val for key, val in macro_actuals.items() if val > 0.0 or key[0] == savings_macro
    }

    cat_actuals: dict[tuple[str, str], float] = {}
    cat_macro_best: dict[tuple[str, str], tuple[float, str]] = {}
    cat_macro_any: dict[str, tuple[float, str]] = {}
    for (cat, macro, curr), val in cat_macro_net.items():
        if val <= 0.0 and macro != savings_macro:
            continue
        cat_actuals[(cat, curr)] = round(cat_actuals.get((cat, curr), 0.0) + val, 2)
        prev = cat_macro_best.get((cat, curr))
        if prev is None or val > prev[0]:
            cat_macro_best[(cat, curr)] = (val, macro)
        prev_any = cat_macro_any.get(cat)
        if prev_any is None or val > prev_any[0]:
            cat_macro_any[cat] = (val, macro)

    macro_results: list[dict[str, Any]] = []
    category_results: list[dict[str, Any]] = []

    if mode == "converted" and target_currency is not None and fx_applied is not None:
        rate = fx_applied["rate"]
        total_income = float(cash_flow["totals"].get("income", 0.0))

        for macro_name, share_pct in CANONICAL_MACRO_GROUPS:
            actual_converted = 0.0
            for (m_name, curr), val in macro_actuals.items():
                if m_name == macro_name:
                    actual_converted += convert_amount(val, curr, target_currency, rate)
            actual_val = max(0.0, round(actual_converted, 2))

            matching_targets = [
                row
                for (s_type, s_name, _curr), row in effective_targets.items()
                if s_type == "macro_group" and s_name == macro_name
            ]
            if matching_targets:
                target_converted = sum(
                    convert_amount(
                        float(t["target_amount"]),
                        (t.get("currency") or "ARS").strip().upper(),
                        target_currency,
                        rate,
                    )
                    for t in matching_targets
                )
                target_val: float | None = round(target_converted, 2)
                target_source = "explicit"
                same_curr_target = next(
                    (
                        t
                        for t in matching_targets
                        if (t.get("currency") or "ARS").strip().upper() == target_currency
                    ),
                    None,
                )
                if same_curr_target is not None:
                    target_id: int | None = int(same_curr_target["id"])
                elif len(matching_targets) == 1:
                    target_id = int(matching_targets[0]["id"])
                else:
                    target_id = None
            elif total_income > 0.0:
                target_val = round(total_income * share_pct / 100.0, 2)
                target_source = "income_20_70_10"
                target_id = None
            else:
                target_val = None
                target_source = "none"
                target_id = None

            remaining = round(target_val - actual_val, 2) if target_val is not None else None
            pct_used = (
                round((actual_val / target_val) * 100.0, 2)
                if (target_val is not None and target_val > 0.0)
                else None
            )
            pct_of_income = (
                round((actual_val / total_income) * 100.0, 2) if total_income > 0.0 else None
            )
            macro_results.append({
                "macro_group": macro_name,
                "share_pct": share_pct,
                "currency": target_currency,
                "target": target_val,
                "target_source": target_source,
                "target_id": target_id,
                "actual": actual_val,
                "remaining": remaining,
                "pct_used": pct_used,
                "pct_of_income": pct_of_income,
                "burn_status": _evaluate_burn_status(macro_name, target_val, pct_used),
            })

        all_categories = sorted(
            {cat for (cat, _curr) in cat_actuals.keys()}
            | {
                s_name
                for (s_type, s_name, _curr) in effective_targets.keys()
                if s_type == "category"
            }
        )
        for cat in all_categories:
            actual_converted = sum(
                convert_amount(val, curr, target_currency, rate)
                for (c_name, curr), val in cat_actuals.items()
                if c_name == cat
            )
            actual_val = max(0.0, round(actual_converted, 2))
            matching_targets = [
                row
                for (s_type, s_name, _curr), row in effective_targets.items()
                if s_type == "category" and s_name == cat
            ]
            if matching_targets:
                target_converted = sum(
                    convert_amount(
                        float(t["target_amount"]),
                        (t.get("currency") or "ARS").strip().upper(),
                        target_currency,
                        rate,
                    )
                    for t in matching_targets
                )
                target_val = round(target_converted, 2)
                same_curr_target = next(
                    (
                        t
                        for t in matching_targets
                        if (t.get("currency") or "ARS").strip().upper() == target_currency
                    ),
                    None,
                )
                if same_curr_target is not None:
                    target_id = int(same_curr_target["id"])
                elif len(matching_targets) == 1:
                    target_id = int(matching_targets[0]["id"])
                else:
                    target_id = None
            else:
                target_val = None
                target_id = None

            if actual_val <= 0.0 and target_val is None:
                continue

            cat_macro = (
                cat_macro_any[cat][1]
                if cat in cat_macro_any
                else DEFAULT_CATEGORY_MACRO_MAP.get(cat, "10% Leisure & Others")
            )
            remaining = round(target_val - actual_val, 2) if target_val is not None else None
            pct_used = (
                round((actual_val / target_val) * 100.0, 2)
                if (target_val is not None and target_val > 0.0)
                else None
            )
            category_results.append({
                "category": cat,
                "macro_group": cat_macro,
                "currency": target_currency,
                "target": target_val,
                "target_id": target_id,
                "actual": actual_val,
                "remaining": remaining,
                "pct_used": pct_used,
                "burn_status": _evaluate_burn_status(cat_macro, target_val, pct_used),
            })

        category_results.sort(
            key=lambda item: (-item["actual"], -(item["target"] or 0.0), item["category"])
        )
    else:
        cf_by_curr = cash_flow["totals"].get("by_currency", {})
        active_currencies = sorted(
            set(cf_by_curr.keys())
            | {curr for (_m, curr) in macro_actuals.keys()}
            | {curr for (_c, curr) in cat_actuals.keys()}
            | {curr for (_st, _sn, curr) in effective_targets.keys()}
        )

        for curr in active_currencies:
            curr_income = float(cf_by_curr.get(curr, {}).get("income", 0.0))
            for macro_name, share_pct in CANONICAL_MACRO_GROUPS:
                actual_val = max(0.0, round(macro_actuals.get((macro_name, curr), 0.0), 2))
                explicit = effective_targets.get(("macro_group", macro_name, curr))
                if explicit is not None:
                    target_val = round(float(explicit["target_amount"]), 2)
                    target_source = "explicit"
                    target_id = int(explicit["id"])
                elif curr_income > 0.0:
                    target_val = round(curr_income * share_pct / 100.0, 2)
                    target_source = "income_20_70_10"
                    target_id = None
                else:
                    target_val = None
                    target_source = "none"
                    target_id = None

                remaining = round(target_val - actual_val, 2) if target_val is not None else None
                pct_used = (
                    round((actual_val / target_val) * 100.0, 2)
                    if (target_val is not None and target_val > 0.0)
                    else None
                )
                pct_of_income = (
                    round((actual_val / curr_income) * 100.0, 2) if curr_income > 0.0 else None
                )
                macro_results.append({
                    "macro_group": macro_name,
                    "share_pct": share_pct,
                    "currency": curr,
                    "target": target_val,
                    "target_source": target_source,
                    "target_id": target_id,
                    "actual": actual_val,
                    "remaining": remaining,
                    "pct_used": pct_used,
                    "pct_of_income": pct_of_income,
                    "burn_status": _evaluate_burn_status(macro_name, target_val, pct_used),
                })

        cat_curr_pairs = set(cat_actuals.keys()) | {
            (s_name, curr)
            for (s_type, s_name, curr) in effective_targets.keys()
            if s_type == "category"
        }
        for cat, curr in cat_curr_pairs:
            actual_val = max(0.0, round(cat_actuals.get((cat, curr), 0.0), 2))
            explicit = effective_targets.get(("category", cat, curr))
            if explicit is not None:
                target_val = round(float(explicit["target_amount"]), 2)
                target_id = int(explicit["id"])
            else:
                target_val = None
                target_id = None

            if actual_val <= 0.0 and target_val is None:
                continue

            if (cat, curr) in cat_macro_best:
                cat_macro = cat_macro_best[(cat, curr)][1]
            elif cat in cat_macro_any:
                cat_macro = cat_macro_any[cat][1]
            else:
                cat_macro = DEFAULT_CATEGORY_MACRO_MAP.get(cat, "10% Leisure & Others")

            remaining = round(target_val - actual_val, 2) if target_val is not None else None
            pct_used = (
                round((actual_val / target_val) * 100.0, 2)
                if (target_val is not None and target_val > 0.0)
                else None
            )
            category_results.append({
                "category": cat,
                "macro_group": cat_macro,
                "currency": curr,
                "target": target_val,
                "target_id": target_id,
                "actual": actual_val,
                "remaining": remaining,
                "pct_used": pct_used,
                "burn_status": _evaluate_burn_status(cat_macro, target_val, pct_used),
            })

        category_results.sort(
            key=lambda item: (item["currency"], -item["actual"], -(item["target"] or 0.0), item["category"])
        )

    return {
        "month": target_month,
        "elapsed_pct": elapsed_pct,
        "mode": mode,
        "currency": target_currency,
        "fx_applied": fx_applied,
        "fx_missing": fx_missing,
        "cash_flow": cash_flow,
        "macro_groups": macro_results,
        "categories": category_results,
    }


# =====================================================================
# Debt Aggregation, Active Installment Ledger & UVA Monitoring (INT-004)
# =====================================================================

_INSTALLMENT_COL_RE = re.compile(r"^\s*(\d{1,2})\s*/\s*(\d{1,2})\s*$")
_INSTALLMENT_DESC_RE = re.compile(
    r"(?:C\.|CUOTA|CTA\.?)\s*(\d{1,2})\s*/\s*(\d{1,2})",
    re.IGNORECASE,
)
_COST_OF_DEBT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "financing_interest",
        re.compile(
            r"intereses?\s*(de\s*)?(financiaci[oó]n|punitorios|compensatorios|por\s*mora)|int\.?\s*(financ|punit)|iva\s*s/?\s*int",
            re.IGNORECASE,
        ),
    ),
    (
        "stamp_tax",
        re.compile(r"imp(uesto)?\.?\s*(de\s*)?sellos|sellados", re.IGNORECASE),
    ),
    (
        "card_maintenance",
        re.compile(
            r"mantenimiento\s*(de\s*)?(cuenta|tarjeta)|comisi[oó]n\s*(de\s*)?(mantenimiento|renovaci[oó]n|resumen)|renovaci[oó]n\s*anual|administraci[oó]n\s*de\s*cuenta",
            re.IGNORECASE,
        ),
    ),
)


def _add_months(ym: str, delta: int) -> str:
    year_str, month_str = ym.split("-")
    total_months = (int(year_str) * 12 + (int(month_str) - 1)) + int(delta)
    new_year, zero_month = divmod(total_months, 12)
    return f"{new_year:04d}-{zero_month + 1:02d}"


def _parse_installment_cuotas(
    installment: str | None,
    description: str | None,
) -> tuple[int, int] | None:
    match = None
    if installment:
        match = _INSTALLMENT_COL_RE.match(str(installment)) or _INSTALLMENT_DESC_RE.search(str(installment))
    if match is None and description:
        match = _INSTALLMENT_DESC_RE.search(str(description))
    if match is None:
        return None
    current_cuota = int(match.group(1))
    total_cuotas = int(match.group(2))
    if current_cuota < 1 or total_cuotas < 2 or current_cuota > total_cuotas:
        return None
    return current_cuota, total_cuotas


def _classify_cost_of_debt(description: str | None) -> str | None:
    text = str(description or "")
    if not text:
        return None
    for cost_type, pattern in _COST_OF_DEBT_PATTERNS:
        if pattern.search(text):
            return cost_type
    return None


def _build_currency_summary(
    amounts_by_currency: dict[str, float],
    fx_ctx: dict,
) -> dict[str, Any]:
    clean_native = {
        curr: round(val, 2)
        for curr, val in sorted(amounts_by_currency.items())
        if round(val, 2) > 0.0
    }
    if fx_ctx["mode"] == "converted" and fx_ctx["currency"] and fx_ctx["fx_applied"]:
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        total_converted = round(
            sum(convert_amount(val, curr, target, rate) for curr, val in clean_native.items()),
            2,
        )
        return {
            "currency": target,
            "total": total_converted,
            "by_currency": {target: total_converted} if total_converted > 0.0 else {},
        }
    return {
        "by_currency": clean_native,
    }


def get_active_installment_ledger(
    conn,
    convert_to: str | None = None,
) -> dict:
    """
    Build the Active Installment Ledger from each credit card's latest statement cycle
    (INV-01, INV-04, INV-07), tracking remaining cuotas, payoff month, remaining principal,
    and cash flow freed next month from finishing plans.
    """
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)
    rows = conn.execute(
        """
        WITH latest_card_cycles AS (
            SELECT bank,
                   COALESCE(account_id, 0) AS account_key,
                   COALESCE(card_network, '') AS network_key,
                   MAX(COALESCE(close_date, date)) AS latest_cycle_date
            FROM transactions
            WHERE account_type = 'tdc'
            GROUP BY bank, COALESCE(account_id, 0), COALESCE(card_network, '')
        )
        SELECT t.id,
               t.bank,
               t.account_id,
               t.card_network,
               t.close_date,
               t.date,
               t.description,
               COALESCE(NULLIF(TRIM(t.normalized_merchant), ''), t.description) AS normalized_merchant,
               UPPER(COALESCE(NULLIF(TRIM(t.currency), ''), 'ARS')) AS currency,
               t.amount,
               t.installment,
               t.file_name
        FROM transactions t
        JOIN latest_card_cycles lc
          ON t.bank = lc.bank
         AND COALESCE(t.account_id, 0) = lc.account_key
         AND COALESCE(t.card_network, '') = lc.network_key
         AND COALESCE(t.close_date, t.date) = lc.latest_cycle_date
        WHERE t.account_type = 'tdc'
          AND t.excluded_from_budget = 0
          AND COALESCE(t.flow_type, 'expense') = 'expense'
          AND t.amount < 0
        ORDER BY t.id ASC
        """
    ).fetchall()

    plans: list[dict[str, Any]] = []
    freed_by_curr: dict[str, float] = {}
    monthly_by_curr: dict[str, float] = {}
    remaining_by_curr: dict[str, float] = {}

    is_converted = (
        fx_ctx["mode"] == "converted"
        and fx_ctx["currency"] is not None
        and fx_ctx["fx_applied"] is not None
    )
    target_curr = fx_ctx["currency"]
    fx_rate = fx_ctx["fx_applied"]["rate"] if is_converted else None

    for r in rows:
        parsed = _parse_installment_cuotas(r["installment"], r["description"])
        if parsed is None:
            continue
        current_cuota, total_cuotas = parsed
        remaining_cuotas = total_cuotas - current_cuota
        finishing_this_cycle = remaining_cuotas == 0
        cycle_date = str(r["close_date"] or r["date"] or "")
        if len(cycle_date) < 7:
            continue
        statement_month = cycle_date[:7]
        payoff_month = _add_months(statement_month, remaining_cuotas)
        monthly_amount = round(abs(float(r["amount"])), 2)
        remaining_principal = round(monthly_amount * remaining_cuotas, 2)
        curr = r["currency"]

        plan: dict[str, Any] = {
            "id": int(r["id"]),
            "bank": r["bank"],
            "account_id": r["account_id"],
            "card_network": r["card_network"],
            "normalized_merchant": r["normalized_merchant"],
            "description": r["description"],
            "currency": curr,
            "file_name": r["file_name"],
            "statement_month": statement_month,
            "current_cuota": current_cuota,
            "total_cuotas": total_cuotas,
            "remaining_cuotas": remaining_cuotas,
            "finishing_this_cycle": finishing_this_cycle,
            "payoff_month": payoff_month,
            "monthly_amount": monthly_amount,
            "remaining_principal": remaining_principal,
        }
        if is_converted and target_curr and fx_rate:
            plan["converted_monthly_amount"] = round(
                convert_amount(monthly_amount, curr, target_curr, fx_rate), 2
            )
            plan["converted_remaining_principal"] = round(
                convert_amount(remaining_principal, curr, target_curr, fx_rate), 2
            )
        plans.append(plan)

        monthly_by_curr[curr] = monthly_by_curr.get(curr, 0.0) + monthly_amount
        remaining_by_curr[curr] = remaining_by_curr.get(curr, 0.0) + remaining_principal
        if finishing_this_cycle:
            freed_by_curr[curr] = freed_by_curr.get(curr, 0.0) + monthly_amount

    plans.sort(
        key=lambda p: (
            not p["finishing_this_cycle"],
            p["remaining_cuotas"],
            -p["monthly_amount"],
            p["normalized_merchant"],
        )
    )

    return {
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "plans": plans,
        "freed_next_month": _build_currency_summary(freed_by_curr, fx_ctx),
        "total_monthly_cuotas": _build_currency_summary(monthly_by_curr, fx_ctx),
        "total_remaining_principal": _build_currency_summary(remaining_by_curr, fx_ctx),
    }


def get_cost_of_debt(
    conn,
    month: str | None = None,
    convert_to: str | None = None,
) -> dict:
    """
    Aggregate financing interest, stamp taxes (impuesto de sellos), and card/account
    maintenance fees per month (INV-01, INV-02, INV-04, INV-05).
    """
    clean_month = _validate_month_filter(month)
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)

    query = f"""
        SELECT {BUDGET_MONTH_EXPR} AS month_key,
               description,
               UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
               amount,
               file_name
        FROM transactions
        WHERE excluded_from_budget = 0
          AND COALESCE(flow_type, 'expense') IN ('expense', 'refund')
          AND COALESCE(category, '') != 'Payment'
    """
    params: list[Any] = []
    if clean_month:
        query += f" AND {BUDGET_MONTH_EXPR} = ?"
        params.append(clean_month)

    rows = conn.execute(query, params).fetchall()

    raw_net: dict[tuple[str, str, str], float] = {}
    bucket_sources: dict[tuple[str, str, str], set[str]] = {}
    for r in rows:
        cost_type = _classify_cost_of_debt(r["description"])
        if cost_type is None or not r["month_key"]:
            continue
        key = (r["month_key"], cost_type, r["currency"])
        raw_net[key] = raw_net.get(key, 0.0) + (-float(r["amount"] or 0.0))
        if r["file_name"]:
            bucket_sources.setdefault(key, set()).add(str(r["file_name"]))

    native_buckets: list[tuple[str, str, str, float]] = []
    source_files: set[str] = set()
    totals_by_curr: dict[str, float] = {}
    for (m_key, c_type, curr), signed_total in sorted(raw_net.items()):
        net_val = max(0.0, round(signed_total, 2))
        if net_val <= 0.0:
            continue
        native_buckets.append((m_key, c_type, curr, net_val))
        totals_by_curr[curr] = totals_by_curr.get(curr, 0.0) + net_val
        source_files.update(bucket_sources.get((m_key, c_type, curr), set()))

    if fx_ctx["mode"] == "converted" and fx_ctx["currency"] and fx_ctx["fx_applied"]:
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        conv_monthly: dict[tuple[str, str], float] = {}
        conv_by_type: dict[str, float] = {}
        for m_key, c_type, curr, val in native_buckets:
            conv_val = convert_amount(val, curr, target, rate)
            conv_monthly[(m_key, c_type)] = conv_monthly.get((m_key, c_type), 0.0) + conv_val
            conv_by_type[c_type] = conv_by_type.get(c_type, 0.0) + conv_val

        monthly = [
            {
                "month": m_key,
                "cost_type": c_type,
                "currency": target,
                "total": round(val, 2),
            }
            for (m_key, c_type), val in sorted(conv_monthly.items())
            if round(val, 2) > 0.0
        ]
        by_type = [
            {
                "cost_type": c_type,
                "currency": target,
                "total": round(val, 2),
            }
            for c_type, val in sorted(conv_by_type.items(), key=lambda item: (-item[1], item[0]))
            if round(val, 2) > 0.0
        ]
    else:
        monthly = [
            {
                "month": m_key,
                "cost_type": c_type,
                "currency": curr,
                "total": val,
            }
            for m_key, c_type, curr, val in native_buckets
        ]
        type_curr_map: dict[tuple[str, str], float] = {}
        for _m_key, c_type, curr, val in native_buckets:
            type_curr_map[(c_type, curr)] = type_curr_map.get((c_type, curr), 0.0) + val
        by_type = [
            {
                "cost_type": c_type,
                "currency": curr,
                "total": round(val, 2),
            }
            for (c_type, curr), val in sorted(
                type_curr_map.items(),
                key=lambda item: (item[0][1], -item[1], item[0][0]),
            )
            if round(val, 2) > 0.0
        ]

    return {
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "filter_applied": {"month": clean_month, "convert_to": convert_to},
        "monthly": monthly,
        "by_type": by_type,
        "totals": _build_currency_summary(totals_by_curr, fx_ctx),
        "source_files": sorted(source_files),
    }


def _safe_list_debts(conn, active_only: bool = True) -> list[dict]:
    try:
        return list_debts(conn, active_only=active_only)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def _safe_list_uva_rates(conn, limit: int = 500) -> list[dict]:
    try:
        return list_uva_rates(conn, limit=limit)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def _safe_list_fx_rates(conn, limit: int = 500) -> list[dict]:
    try:
        return list_fx_rates(conn, limit=limit)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def _safe_get_latest_fx_rate(conn, on_or_before: str | None = None) -> dict | None:
    try:
        return get_latest_fx_rate(conn, on_or_before=on_or_before)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def get_uva_loan_monitor(
    conn,
    convert_to: str | None = None,
) -> dict:
    """
    Monitor UVA-indexed loans: computes ARS principal, projected next payment,
    TNA monthly interest, ARS UVA indexation growth, and real-terms USD change
    versus USD MEP movement to flag UVA leakage (INV-01, INV-04).
    """
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)
    active_debts = _safe_list_debts(conn, active_only=True)
    uva_debts = [
        d
        for d in active_debts
        if bool(d.get("is_uva_indexed"))
        or (d.get("principal_unit") or "").strip().upper() == "UVA"
    ]

    uva_rows = _safe_list_uva_rates(conn, limit=500)
    fx_rows = _safe_list_fx_rates(conn, limit=500)

    latest_uva = uva_rows[0] if uva_rows else None
    uva_missing = latest_uva is None

    base_uva: dict | None = None
    if latest_uva is not None and len(uva_rows) >= 2:
        latest_dt = datetime.strptime(latest_uva["as_of_date"], "%Y-%m-%d")
        cutoff_str = (latest_dt - timedelta(days=90)).strftime("%Y-%m-%d")
        for row in uva_rows[1:]:
            if row["as_of_date"] <= cutoff_str:
                base_uva = row
                break
        if base_uva is None:
            base_uva = uva_rows[-1]

    latest_mep_row: dict | None = None
    base_mep_row: dict | None = None
    if latest_uva is not None:
        latest_mep_row = _safe_get_latest_fx_rate(
            conn, on_or_before=latest_uva["as_of_date"]
        ) or _safe_get_latest_fx_rate(conn)
    if base_uva is not None:
        base_mep_row = _safe_get_latest_fx_rate(conn, on_or_before=base_uva["as_of_date"])
        if base_mep_row is None and fx_rows:
            base_mep_row = fx_rows[-1]

    latest_uva_val = float(latest_uva["ars_per_uva"]) if latest_uva is not None else None
    base_uva_val = float(base_uva["ars_per_uva"]) if base_uva is not None else None
    latest_mep = (
        float(latest_mep_row["ars_per_usd_mep"])
        if latest_mep_row is not None and latest_mep_row.get("ars_per_usd_mep")
        else None
    )
    base_mep = (
        float(base_mep_row["ars_per_usd_mep"])
        if base_mep_row is not None and base_mep_row.get("ars_per_usd_mep")
        else None
    )

    loans: list[dict[str, Any]] = []
    for debt in uva_debts:
        principal_uva = float(debt["principal_remaining"])
        original_uva = float(debt["original_principal"])
        tna = float(debt.get("interest_rate_tna") or 0.0)
        monthly_units = (
            float(debt["monthly_payment_units"])
            if debt.get("monthly_payment_units") is not None
            else None
        )

        entry: dict[str, Any] = {
            "id": int(debt["id"]),
            "name": debt["name"],
            "lender": debt["lender"],
            "debt_type": debt["debt_type"],
            "principal_remaining_uva": round(principal_uva, 4),
            "original_principal_uva": round(original_uva, 4),
            "interest_rate_tna": tna,
            "monthly_payment_units": monthly_units,
            "remaining_installments": debt.get("remaining_installments"),
            "start_date": debt.get("start_date"),
            "notes": debt.get("notes"),
            "latest_uva_rate": latest_uva_val,
            "latest_uva_as_of_date": latest_uva["as_of_date"] if latest_uva else None,
            "current_ars_principal": None,
            "estimated_next_payment_ars": None,
            "monthly_tna_interest_ars": None,
            "baseline_as_of_date": None,
            "baseline_uva_rate": None,
            "baseline_ars_principal": None,
            "ars_indexation_growth": None,
            "uva_growth_pct": None,
            "base_mep_rate": None,
            "latest_mep_rate": latest_mep,
            "base_usd_principal": None,
            "current_usd_principal": None,
            "real_usd_change": None,
            "real_usd_change_pct": None,
            "mep_growth_pct": None,
            "uva_leakage_alert": False,
        }

        if latest_uva_val is not None:
            current_ars = round(principal_uva * latest_uva_val, 2)
            entry["current_ars_principal"] = current_ars
            if monthly_units is not None:
                entry["estimated_next_payment_ars"] = round(monthly_units * latest_uva_val, 2)
            entry["monthly_tna_interest_ars"] = round(
                current_ars * (tna / 100.0) / 12.0, 2
            )
            if latest_mep is not None and latest_mep > 0:
                entry["current_usd_principal"] = round(current_ars / latest_mep, 2)

            if base_uva is not None and base_uva_val is not None and base_uva_val > 0:
                baseline_ars = round(principal_uva * base_uva_val, 2)
                entry["baseline_as_of_date"] = base_uva["as_of_date"]
                entry["baseline_uva_rate"] = base_uva_val
                entry["baseline_ars_principal"] = baseline_ars
                entry["ars_indexation_growth"] = round(current_ars - baseline_ars, 2)
                entry["uva_growth_pct"] = round(
                    ((latest_uva_val - base_uva_val) / base_uva_val) * 100.0, 2
                )

                if (
                    latest_mep is not None
                    and latest_mep > 0
                    and base_mep is not None
                    and base_mep > 0
                ):
                    base_usd = round(baseline_ars / base_mep, 2)
                    current_usd = round(current_ars / latest_mep, 2)
                    real_usd_change = round(current_usd - base_usd, 2)
                    entry["base_mep_rate"] = base_mep
                    entry["base_usd_principal"] = base_usd
                    entry["current_usd_principal"] = current_usd
                    entry["real_usd_change"] = real_usd_change
                    entry["real_usd_change_pct"] = (
                        round((real_usd_change / base_usd) * 100.0, 2)
                        if base_usd > 0
                        else None
                    )
                    entry["mep_growth_pct"] = round(
                        ((latest_mep - base_mep) / base_mep) * 100.0, 2
                    )
                    entry["uva_leakage_alert"] = real_usd_change > 0

        loans.append(entry)

    return {
        "latest_uva": latest_uva,
        "uva_missing": uva_missing,
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "loans": loans,
    }


def _unpaid_by_currency(cards: list[dict[str, Any]]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for card in cards:
        if card["unpaid"] > 0.0:
            totals[card["currency"]] = totals.get(card["currency"], 0.0) + card["unpaid"]
    return totals


def _upcoming_installments_as_of(conn, as_of_date: str | None = None) -> dict[str, float]:
    """Future installments from each card's latest statement on or before a date (INV-07)."""
    try:
        rows = conn.execute(
            """
            WITH known AS (
                SELECT bank,
                       COALESCE(account_id, 0) AS account_key,
                       COALESCE(statement_close_date, '') AS close_date,
                       UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
                       amount
                FROM upcoming_installments
                WHERE :as_of IS NULL OR COALESCE(statement_close_date, '') <= :as_of
            )
            SELECT k.currency, ROUND(SUM(ABS(k.amount)), 2) AS total
            FROM known k
            JOIN (SELECT bank, account_key, MAX(close_date) AS close_date
                  FROM known GROUP BY bank, account_key) latest
              ON k.bank = latest.bank
             AND k.account_key = latest.account_key
             AND k.close_date = latest.close_date
            GROUP BY k.currency
            """,
            {"as_of": as_of_date},
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return {}
        raise
    return {r["currency"]: float(r["total"]) for r in rows if float(r["total"] or 0.0) > 0.0}


def get_debt_summary(
    conn,
    convert_to: str | None = None,
) -> dict:
    """
    Unified Debt Summary combining:
      (a) unpaid credit card balances after payments,
      (b) latest-snapshot remaining upcoming credit card installments (INV-07), and
      (c) active manually tracked loans (standard ARS/USD + UVA-indexed loans).
    Embeds enriched debts, uva_monitor, installment_ledger, and cost_of_debt (INT-004).
    """
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)

    # (a) Card balances: statements minus payments, per card and currency (INT-004 c2)
    card_status = get_card_balances(conn)
    card_bal_by_curr = _unpaid_by_currency(card_status["cards"])

    # (b) Upcoming installments: latest statement snapshot per card (INV-07)
    upcoming_by_curr = _upcoming_installments_as_of(conn)

    # (c) Manual loans (ARS, USD, and UVA valued at latest_uva)
    uva_monitor = get_uva_loan_monitor(conn, convert_to=convert_to)
    uva_by_id = {loan["id"]: loan for loan in uva_monitor["loans"]}
    latest_uva = uva_monitor["latest_uva"]
    latest_uva_val = float(latest_uva["ars_per_uva"]) if latest_uva is not None else None
    latest_fx_row = _safe_get_latest_fx_rate(conn)
    latest_mep = (
        float(latest_fx_row["ars_per_usd_mep"])
        if latest_fx_row is not None and latest_fx_row.get("ars_per_usd_mep")
        else None
    )

    active_debts = _safe_list_debts(conn, active_only=True)
    manual_by_curr: dict[str, float] = {}
    enriched_debts: list[dict[str, Any]] = []
    has_active_uva = False

    for debt in active_debts:
        unit = (debt.get("principal_unit") or "ARS").strip().upper()
        is_uva = bool(debt.get("is_uva_indexed")) or unit == "UVA"
        principal = float(debt["principal_remaining"])
        current_ars_value: float | None = None
        current_usd_value: float | None = None

        if is_uva:
            has_active_uva = True
            if latest_uva_val is not None:
                current_ars_value = round(principal * latest_uva_val, 2)
                manual_by_curr["ARS"] = manual_by_curr.get("ARS", 0.0) + current_ars_value
                if latest_mep is not None and latest_mep > 0:
                    current_usd_value = round(current_ars_value / latest_mep, 2)
        elif unit == "ARS":
            current_ars_value = round(principal, 2)
            manual_by_curr["ARS"] = manual_by_curr.get("ARS", 0.0) + current_ars_value
            if latest_mep is not None and latest_mep > 0:
                current_usd_value = round(current_ars_value / latest_mep, 2)
        elif unit == "USD":
            current_usd_value = round(principal, 2)
            manual_by_curr["USD"] = manual_by_curr.get("USD", 0.0) + current_usd_value
            if latest_mep is not None and latest_mep > 0:
                current_ars_value = round(current_usd_value * latest_mep, 2)

        enriched = dict(debt)
        enriched["current_ars_value"] = current_ars_value
        enriched["current_usd_value"] = current_usd_value
        enriched["uva_metrics"] = uva_by_id.get(debt["id"]) if is_uva else None
        enriched_debts.append(enriched)

    uva_missing = bool(has_active_uva and latest_uva is None)

    total_by_curr: dict[str, float] = {}
    for source_map in (card_bal_by_curr, upcoming_by_curr, manual_by_curr):
        for curr, val in source_map.items():
            total_by_curr[curr] = total_by_curr.get(curr, 0.0) + val

    card_balances = _build_currency_summary(card_bal_by_curr, fx_ctx)
    upcoming_installments = _build_currency_summary(upcoming_by_curr, fx_ctx)
    manual_loans = _build_currency_summary(manual_by_curr, fx_ctx)
    total_debt = _build_currency_summary(total_by_curr, fx_ctx)

    installment_ledger = get_active_installment_ledger(conn, convert_to=convert_to)
    cost_of_debt = get_cost_of_debt(conn, convert_to=convert_to)

    return {
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "uva_missing": uva_missing,
        "latest_uva": latest_uva,
        "total_debt": total_debt,
        "components": {
            "card_balances": card_balances,
            "upcoming_installments": upcoming_installments,
            "manual_loans": manual_loans,
        },
        "card_balances": card_balances,
        "cards": card_status["cards"],
        "unallocated_payments": card_status["unallocated_payments"],
        "upcoming_installments": upcoming_installments,
        "manual_loans": manual_loans,
        "debts": enriched_debts,
        "uva_monitor": uva_monitor,
        "installment_ledger": installment_ledger,
        "cost_of_debt": cost_of_debt,
    }


# =====================================================================
# Liquid + Investments - Debt Net Worth & Timeline (INT-005)
# =====================================================================

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_iso_date_filter(as_of_date: str | None) -> str | None:
    if as_of_date is None:
        return None
    if not isinstance(as_of_date, str):
        raise ValueError(f"as_of_date must be a YYYY-MM-DD string, got {as_of_date!r}")
    cleaned = as_of_date.strip()
    if cleaned == "":
        return None
    if not _ISO_DATE_RE.match(cleaned):
        raise ValueError(f"Invalid as_of_date '{as_of_date}'. Expected YYYY-MM-DD.")
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Invalid calendar date '{as_of_date}'. Expected YYYY-MM-DD.") from exc
    return cleaned


def _month_end_date(ym: str, cutoff_date: str) -> str:
    year_str, month_str = ym.split("-")
    year_int = int(year_str)
    month_int = int(month_str)
    last_day = calendar.monthrange(year_int, month_int)[1]
    end_str = f"{year_int:04d}-{month_int:02d}-{last_day:02d}"
    return min(cutoff_date, end_str)


def _safe_list_accounts(conn, active_only: bool = True) -> list[dict]:
    try:
        return list_accounts(conn, active_only=active_only)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def _safe_get_latest_uva_rate(conn, on_or_before: str | None = None) -> dict | None:
    try:
        return get_latest_uva_rate(conn, on_or_before=on_or_before)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def _build_signed_currency_summary(
    amounts_by_currency: dict[str, float],
    fx_ctx: dict,
    *,
    currencies: list[str] | None = None,
) -> dict[str, Any]:
    """
    Format signed monetary summaries (preserving negative values and 0.0 cleanly).
    - Native mode: {"by_currency": {curr: round(val, 2)}}
    - Converted mode: {"currency": target, "total": round(val, 2), "by_currency": {target: round(val, 2)}}
    """
    ordered_currencies = (
        sorted(set(currencies))
        if currencies is not None
        else sorted(amounts_by_currency.keys())
    )
    native_map = {
        curr: round(float(amounts_by_currency.get(curr, 0.0)), 2)
        for curr in ordered_currencies
    }

    if fx_ctx["mode"] == "converted" and fx_ctx["currency"] and fx_ctx["fx_applied"]:
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        total_converted = round(
            sum(
                convert_amount(float(amounts_by_currency.get(curr, 0.0)), curr, target, rate)
                for curr in ordered_currencies
            ),
            2,
        )
        return {
            "currency": target,
            "total": total_converted,
            "by_currency": {target: total_converted},
        }
    return {
        "by_currency": native_map,
    }


def _normalize_wealth_scope(scope: str | None) -> str:
    if scope is None:
        return "total"
    if not isinstance(scope, str):
        raise ValueError(f"Unsupported scope: {scope!r}")
    cleaned = scope.strip().lower()
    if cleaned not in VALID_WEALTH_SCOPES:
        raise ValueError(
            f"Unsupported scope '{scope}'. Expected one of: {', '.join(VALID_WEALTH_SCOPES)}."
        )
    return cleaned


def _safe_list_investments(conn, active_only: bool = True) -> list[dict]:
    try:
        return list_investments(conn, active_only=active_only)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def _latest_asset_balances_as_of(
    conn,
    cutoff_date: str,
    exclude_account_ids: set[int] | None = None,
) -> tuple[dict[str, float], dict[str, float], dict[int, list[dict[str, Any]]]]:
    """
    Compute latest balance snapshot per active liquid/investment (account_id, currency)
    on or before cutoff_date (INV-07). Strictly excludes illiquid & liability accounts,
    plus any account_ids linked to active investments rows to prevent double-counting.
    """
    liquid_by_curr: dict[str, float] = {}
    inv_by_curr: dict[str, float] = {}
    snapshots_by_account: dict[int, list[dict[str, Any]]] = {}
    excluded = exclude_account_ids or set()

    try:
        rows = conn.execute(
            """
            WITH ranked AS (
                SELECT s.id,
                       s.account_id,
                       s.as_of_date,
                       s.balance,
                       UPPER(COALESCE(NULLIF(TRIM(s.currency), ''), 'ARS')) AS currency,
                       s.source,
                       s.note,
                       a.asset_class,
                       ROW_NUMBER() OVER (
                           PARTITION BY s.account_id, UPPER(COALESCE(NULLIF(TRIM(s.currency), ''), 'ARS'))
                           ORDER BY s.as_of_date DESC, s.id DESC
                       ) AS rn
                FROM balance_snapshots s
                JOIN accounts a ON a.id = s.account_id
                WHERE a.is_active = 1
                  AND a.asset_class IN ('liquid', 'investment')
                  AND s.as_of_date <= ?
            )
            SELECT id, account_id, as_of_date, balance, currency, source, note, asset_class
            FROM ranked
            WHERE rn = 1
            ORDER BY account_id ASC, currency ASC
            """,
            (cutoff_date,),
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return liquid_by_curr, inv_by_curr, snapshots_by_account
        raise

    for r in rows:
        acct_id = int(r["account_id"])
        curr = r["currency"]
        bal = round(float(r["balance"] or 0.0), 2)
        snapshots_by_account.setdefault(acct_id, []).append({
            "id": int(r["id"]),
            "currency": curr,
            "balance": bal,
            "as_of_date": r["as_of_date"],
            "source": r["source"],
            "note": r["note"],
        })
        if acct_id in excluded:
            continue
        if r["asset_class"] == "liquid":
            liquid_by_curr[curr] = liquid_by_curr.get(curr, 0.0) + bal
        elif r["asset_class"] == "investment":
            inv_by_curr[curr] = inv_by_curr.get(curr, 0.0) + bal

    return liquid_by_curr, inv_by_curr, snapshots_by_account


def _latest_investment_balances_as_of(
    conn,
    active_investments: list[dict[str, Any]],
    cutoff_date: str,
    scope: str,
) -> tuple[dict[str, float], dict[str, float], dict[str, float], dict[str, float], dict[str, float]]:
    """
    Value active investments as of cutoff_date using latest 'valuation' event <= cutoff_date
    (falling back to current_value only if holding.as_of_date <= cutoff_date) (INV-07).

    Returns:
      (scoped_inv_by_curr, scoped_re_by_curr, market_inv_by_curr, retirement_by_curr, re_gross_by_curr)
    """
    scoped_inv: dict[str, float] = {}
    scoped_re: dict[str, float] = {}
    market_inv: dict[str, float] = {}
    retirement_inv: dict[str, float] = {}
    re_gross: dict[str, float] = {}

    if not active_investments:
        return scoped_inv, scoped_re, market_inv, retirement_inv, re_gross

    val_by_inv: dict[int, tuple[int, str, float, str]] = {}
    post_val_events_by_inv: dict[int, list[tuple[int, str, str, float]]] = {}
    try:
        rows = conn.execute(
            """
            WITH ranked AS (
                SELECT id,
                       investment_id,
                       event_date,
                       amount,
                       UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'USD')) AS currency,
                       ROW_NUMBER() OVER (
                           PARTITION BY investment_id
                           ORDER BY event_date DESC, id DESC
                       ) AS rn
                FROM investment_events
                WHERE event_type = 'valuation'
                  AND event_date <= ?
            )
            SELECT id, investment_id, event_date, amount, currency
            FROM ranked
            WHERE rn = 1
            """,
            (cutoff_date,),
        ).fetchall()
        for r in rows:
            val_by_inv[int(r["investment_id"])] = (
                int(r["id"]),
                str(r["event_date"]),
                round(float(r["amount"] or 0.0), 2),
                str(r["currency"]),
            )
        delta_rows = conn.execute(
            """
            SELECT id, investment_id, event_date, event_type, amount
            FROM investment_events
            WHERE event_type IN ('contribution', 'withdrawal', 'fee')
              AND event_date <= ?
            ORDER BY event_date ASC, id ASC
            """,
            (cutoff_date,),
        ).fetchall()
        for dr in delta_rows:
            post_val_events_by_inv.setdefault(int(dr["investment_id"]), []).append((
                int(dr["id"]),
                str(dr["event_date"]),
                str(dr["event_type"]),
                float(dr["amount"] or 0.0),
            ))
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise

    for h in active_investments:
        hid = int(h["id"])
        tier = str(h.get("liquidity_tier") or "market_liquid")
        h_curr = (h.get("currency") or "USD").strip().upper()
        h_as_of = str(h.get("as_of_date") or "")

        if h_as_of and cutoff_date >= h_as_of:
            # At or after the holding's latest as_of_date, current_value already
            # reflects the latest valuation plus all contributions/withdrawals/fees.
            val = round(float(h.get("current_value") or 0.0), 2)
            val_curr = h_curr
        elif hid in val_by_inv:
            val_id, val_date, base_val, val_curr = val_by_inv[hid]
            adj_val = base_val
            for ev_id, ev_date, ev_type, ev_amt in post_val_events_by_inv.get(hid, []):
                if (ev_date, ev_id) <= (val_date, val_id):
                    continue
                if ev_type == "contribution":
                    adj_val += ev_amt
                elif ev_type in ("withdrawal", "fee"):
                    adj_val = max(0.0, adj_val - ev_amt)
            val = round(adj_val, 2)
        else:
            continue

        if val <= 0.0:
            continue

        if tier == "market_liquid":
            market_inv[val_curr] = market_inv.get(val_curr, 0.0) + val
            scoped_inv[val_curr] = scoped_inv.get(val_curr, 0.0) + val
        elif tier == "long_term_locked":
            retirement_inv[val_curr] = retirement_inv.get(val_curr, 0.0) + val
            if scope == "total":
                scoped_inv[val_curr] = scoped_inv.get(val_curr, 0.0) + val
        elif tier == "illiquid_equity":
            re_gross[val_curr] = re_gross.get(val_curr, 0.0) + val
            if scope == "total":
                scoped_re[val_curr] = scoped_re.get(val_curr, 0.0) + val

    return scoped_inv, scoped_re, market_inv, retirement_inv, re_gross


def _load_loan_payments(conn) -> dict[int, list[dict[str, Any]]]:
    """Return every recorded loan payment, oldest first, keyed by loan ID."""
    payments: dict[int, list[dict[str, Any]]] = {}
    try:
        rows = conn.execute(
            "SELECT debt_id, payment_date, principal_reduced_units FROM debt_payments "
            "ORDER BY payment_date ASC, id ASC"
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return payments
        raise
    for r in rows:
        payments.setdefault(int(r["debt_id"]), []).append(dict(r))
    return payments


def _loan_principal_as_of(
    debt: dict[str, Any], payments: list[dict[str, Any]], as_of_date: str
) -> tuple[float, bool]:
    """
    Return (principal owed on a date, whether it is exact).

    Only today's principal is stored, so a past one is rebuilt by adding back the principal
    paid since then. It is exact when the recorded payments cover that whole period.
    """
    current = float(debt["principal_remaining"])
    start_date = str(debt.get("start_date") or "")[:10]
    if start_date and as_of_date < start_date:
        return 0.0, True

    later = [p["principal_reduced_units"] for p in payments if str(p["payment_date"])[:10] > as_of_date]
    original = float(debt["original_principal"])
    principal = min(max(original, current), current + sum(float(v or 0.0) for v in later))
    if None in later:
        return principal, False
    if as_of_date >= str(debt.get("updated_at") or "9999")[:10]:
        return principal, True
    if not payments:
        return principal, False
    all_reduced = sum(float(p["principal_reduced_units"] or 0.0) for p in payments)
    explains_whole_loan = abs(original - all_reduced - current) <= 0.01
    return principal, explains_whole_loan or as_of_date >= str(payments[0]["payment_date"])[:10]


def _loan_debt_as_of(
    debts: list[dict[str, Any]],
    payments_by_debt: dict[int, list[dict[str, Any]]],
    as_of_date: str,
    uva_row: dict | None,
) -> tuple[dict[str, float], list[str]]:
    """Value loans on a date. Returns (total by currency, names of loans that are estimated)."""
    totals: dict[str, float] = {}
    estimated: list[str] = []
    for debt in debts:
        principal, exact = _loan_principal_as_of(
            debt, payments_by_debt.get(int(debt["id"]), []), as_of_date
        )
        if principal <= 0.0 and exact:
            continue
        unit = (debt.get("principal_unit") or "ARS").strip().upper()
        if bool(debt.get("is_uva_indexed")) or unit == "UVA":
            if uva_row is None:
                continue
            # Without an older UVA rate, a later one is used
            exact = exact and str(uva_row["as_of_date"])[:10] <= as_of_date
            unit, value = "ARS", round(principal * float(uva_row["ars_per_uva"]), 2)
        else:
            value = round(principal, 2)
        totals[unit] = totals.get(unit, 0.0) + value
        if not exact:
            estimated.append(str(debt["name"]))
    return totals, estimated


def _extract_savings_rate(cf_payload: dict) -> tuple[float | None, dict[str, float]]:
    if cf_payload["mode"] == "converted":
        target = cf_payload.get("currency")
        sr = cf_payload.get("totals", {}).get("savings_rate")
        by_curr = {target: sr} if (target and sr is not None) else {}
        return sr, by_curr

    cf_by_curr = cf_payload.get("totals", {}).get("by_currency", {})
    by_curr = {
        curr: info["savings_rate"]
        for curr, info in sorted(cf_by_curr.items())
        if info.get("savings_rate") is not None
    }
    if not by_curr:
        return None, {}
    if len(by_curr) == 1:
        return next(iter(by_curr.values())), by_curr
    if "ARS" in by_curr:
        return by_curr["ARS"], by_curr
    return next(iter(by_curr.values())), by_curr


def get_net_worth(
    conn,
    as_of_date: str | None = None,
    convert_to: str | None = None,
    scope: str = "total",
) -> dict:
    """
    Compute Two-Tier Net Worth using latest balance_snapshots and investment valuations
    on or before cutoff_date (INV-01, INV-04, INV-07, INT-005, INT-008):
      - scope='total': Liquid Cash + Market Investments + Retirement + Real Estate - Total Debt
      - scope='liquid': Liquid Cash + Market Investments - Non-Mortgage Debt
    """
    clean_scope = _normalize_wealth_scope(scope)
    clean_as_of = _validate_iso_date_filter(as_of_date)
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)

    active_investments = _safe_list_investments(conn, active_only=True)
    linked_account_ids = {
        int(h["account_id"])
        for h in active_investments
        if h.get("account_id") is not None
    }
    linked_mortgage_debt_ids = {
        int(h["linked_debt_id"])
        for h in active_investments
        if str(h.get("vehicle_type")) == "real_estate" and h.get("linked_debt_id") is not None
    }

    if clean_as_of is not None:
        cutoff_date = clean_as_of
    else:
        candidate_dates: list[str] = []
        try:
            if linked_account_ids:
                placeholders = ", ".join("?" for _ in linked_account_ids)
                row = conn.execute(
                    f"""
                    SELECT MAX(s.as_of_date) AS latest_date
                    FROM balance_snapshots s
                    JOIN accounts a ON a.id = s.account_id
                    WHERE a.is_active = 1
                      AND a.asset_class IN ('liquid', 'investment')
                      AND s.account_id NOT IN ({placeholders})
                    """,
                    sorted(linked_account_ids),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT MAX(s.as_of_date) AS latest_date
                    FROM balance_snapshots s
                    JOIN accounts a ON a.id = s.account_id
                    WHERE a.is_active = 1
                      AND a.asset_class IN ('liquid', 'investment')
                    """
                ).fetchone()
            if row and row["latest_date"]:
                candidate_dates.append(str(row["latest_date"]))
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise

        scoped_holdings_for_dates = [
            h
            for h in active_investments
            if clean_scope == "total" or str(h.get("liquidity_tier")) == "market_liquid"
        ]
        for h in scoped_holdings_for_dates:
            if h.get("as_of_date"):
                candidate_dates.append(str(h["as_of_date"]))
        if scoped_holdings_for_dates:
            try:
                tier_clause = (
                    " AND i.liquidity_tier = 'market_liquid'"
                    if clean_scope == "liquid"
                    else ""
                )
                ev_row = conn.execute(
                    f"""
                    SELECT MAX(e.event_date) AS latest_date
                    FROM investment_events e
                    JOIN investments i ON i.id = e.investment_id
                    WHERE i.is_active = 1{tier_clause}
                    """
                ).fetchone()
                if ev_row and ev_row["latest_date"]:
                    candidate_dates.append(str(ev_row["latest_date"]))
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc).lower():
                    raise

        cutoff_date = max(candidate_dates) if candidate_dates else datetime.now().strftime("%Y-%m-%d")

    liquid_by_curr, snap_inv_by_curr, snapshots_by_account = _latest_asset_balances_as_of(
        conn, cutoff_date, exclude_account_ids=linked_account_ids
    )
    (
        inv_holdings_by_curr,
        re_by_curr,
        market_holdings_by_curr,
        retirement_by_curr,
        re_gross_by_curr,
    ) = _latest_investment_balances_as_of(conn, active_investments, cutoff_date, clean_scope)

    inv_by_curr: dict[str, float] = dict(snap_inv_by_curr)
    for curr, val in inv_holdings_by_curr.items():
        inv_by_curr[curr] = inv_by_curr.get(curr, 0.0) + val

    market_investments_tier_by_curr: dict[str, float] = dict(snap_inv_by_curr)
    for curr, val in market_holdings_by_curr.items():
        market_investments_tier_by_curr[curr] = (
            market_investments_tier_by_curr.get(curr, 0.0) + val
        )

    # Debt as known on each date: cards, installments, and loans (INT-005 c2)
    active_debts = _safe_list_debts(conn, active_only=True)
    linked_debts = [d for d in active_debts if int(d["id"]) in linked_mortgage_debt_ids]
    scoped_debts = (
        [d for d in active_debts if int(d["id"]) not in linked_mortgage_debt_ids]
        if clean_scope == "liquid"
        else active_debts
    )
    loan_payments = _load_loan_payments(conn)
    card_history = load_card_history(conn)
    fallback_uva_row = _safe_get_latest_uva_rate(conn)

    def debt_as_of(date: str) -> tuple[dict[str, float], list[str], dict | None]:
        uva_row = _safe_get_latest_uva_rate(conn, on_or_before=date) or fallback_uva_row
        totals, estimated = _loan_debt_as_of(scoped_debts, loan_payments, date, uva_row)
        for source in (
            _unpaid_by_currency(get_card_balances(conn, date, history=card_history)["cards"]),
            _upcoming_installments_as_of(conn, date),
        ):
            for curr, val in source.items():
                totals[curr] = totals.get(curr, 0.0) + val
        return totals, estimated, uva_row

    debt_by_curr, estimated_loans, cutoff_uva_row = debt_as_of(cutoff_date)
    re_linked_debt_by_curr, _ = _loan_debt_as_of(
        linked_debts, loan_payments, cutoff_date, cutoff_uva_row
    )
    uva_missing = cutoff_uva_row is None and any(
        bool(d.get("is_uva_indexed")) or (d.get("principal_unit") or "").strip().upper() == "UVA"
        for d in scoped_debts
    )

    active_currencies = sorted(
        set(liquid_by_curr.keys())
        | set(inv_by_curr.keys())
        | set(re_by_curr.keys())
        | set(debt_by_curr.keys())
    )
    total_assets_by_curr = {
        curr: (
            liquid_by_curr.get(curr, 0.0)
            + inv_by_curr.get(curr, 0.0)
            + re_by_curr.get(curr, 0.0)
        )
        for curr in active_currencies
    }
    net_worth_by_curr = {
        curr: total_assets_by_curr.get(curr, 0.0) - debt_by_curr.get(curr, 0.0)
        for curr in active_currencies
    }

    liquid_assets = _build_signed_currency_summary(
        liquid_by_curr, fx_ctx, currencies=active_currencies
    )
    investment_assets = _build_signed_currency_summary(
        inv_by_curr, fx_ctx, currencies=active_currencies
    )
    real_estate_assets = _build_signed_currency_summary(
        re_by_curr, fx_ctx, currencies=active_currencies
    )
    total_assets = _build_signed_currency_summary(
        total_assets_by_curr, fx_ctx, currencies=active_currencies
    )
    total_debt = _build_signed_currency_summary(
        debt_by_curr, fx_ctx, currencies=active_currencies
    )
    net_worth = _build_signed_currency_summary(
        net_worth_by_curr, fx_ctx, currencies=active_currencies
    )

    re_equity_currencies = sorted(set(re_gross_by_curr.keys()) | set(re_linked_debt_by_curr.keys()))
    re_net_equity_by_curr = {
        curr: re_gross_by_curr.get(curr, 0.0) - re_linked_debt_by_curr.get(curr, 0.0)
        for curr in re_equity_currencies
    }
    wealth_tiers = {
        "liquid_cash": _build_signed_currency_summary(liquid_by_curr, fx_ctx),
        "market_investments": _build_signed_currency_summary(
            market_investments_tier_by_curr, fx_ctx
        ),
        "retirement_locked": _build_signed_currency_summary(retirement_by_curr, fx_ctx),
        "real_estate_gross": _build_signed_currency_summary(re_gross_by_curr, fx_ctx),
        "real_estate_linked_debt": _build_signed_currency_summary(re_linked_debt_by_curr, fx_ctx),
        "real_estate_net_equity": _build_signed_currency_summary(
            re_net_equity_by_curr, fx_ctx, currencies=re_equity_currencies
        ),
    }

    # Monthly Net Worth timeline (most recent 12 snapshot/valuation months <= cutoff_date)
    snapshot_months_set: set[str] = set()
    try:
        if linked_account_ids:
            placeholders = ", ".join("?" for _ in linked_account_ids)
            month_rows = conn.execute(
                f"""
                SELECT DISTINCT strftime('%Y-%m', s.as_of_date) AS month_key
                FROM balance_snapshots s
                JOIN accounts a ON a.id = s.account_id
                WHERE a.is_active = 1
                  AND a.asset_class IN ('liquid', 'investment')
                  AND s.as_of_date <= ?
                  AND s.account_id NOT IN ({placeholders})
                """,
                [cutoff_date, *sorted(linked_account_ids)],
            ).fetchall()
        else:
            month_rows = conn.execute(
                """
                SELECT DISTINCT strftime('%Y-%m', s.as_of_date) AS month_key
                FROM balance_snapshots s
                JOIN accounts a ON a.id = s.account_id
                WHERE a.is_active = 1
                  AND a.asset_class IN ('liquid', 'investment')
                  AND s.as_of_date <= ?
                """,
                (cutoff_date,),
            ).fetchall()
        snapshot_months_set.update(str(r["month_key"]) for r in month_rows if r["month_key"])
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise

    if active_investments:
        for h in active_investments:
            if clean_scope == "liquid" and str(h.get("liquidity_tier")) != "market_liquid":
                continue
            h_date = str(h.get("as_of_date") or "")
            if h_date and h_date <= cutoff_date and len(h_date) >= 7:
                snapshot_months_set.add(h_date[:7])
        try:
            tier_clause = (
                " AND i.liquidity_tier = 'market_liquid'"
                if clean_scope == "liquid"
                else ""
            )
            inv_m_rows = conn.execute(
                f"""
                SELECT DISTINCT strftime('%Y-%m', e.event_date) AS month_key
                FROM investment_events e
                JOIN investments i ON i.id = e.investment_id
                WHERE i.is_active = 1{tier_clause}
                  AND e.event_date <= ?
                """,
                (cutoff_date,),
            ).fetchall()
            snapshot_months_set.update(str(r["month_key"]) for r in inv_m_rows if r["month_key"])
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise

    snapshot_months = sorted(snapshot_months_set)
    if len(snapshot_months) > 12:
        snapshot_months = snapshot_months[-12:]

    timeline: list[dict[str, Any]] = []
    prev_entry: dict[str, Any] | None = None

    for m in snapshot_months:
        month_end = _month_end_date(m, cutoff_date)
        m_liq, m_snap_inv, _ = _latest_asset_balances_as_of(
            conn, month_end, exclude_account_ids=linked_account_ids
        )
        m_inv_h, m_re, _, _, _ = _latest_investment_balances_as_of(
            conn, active_investments, month_end, clean_scope
        )
        m_inv = dict(m_snap_inv)
        for curr, val in m_inv_h.items():
            m_inv[curr] = m_inv.get(curr, 0.0) + val

        m_debt_map, m_estimated_loans, _ = debt_as_of(month_end)

        m_currencies = sorted(
            set(m_liq.keys()) | set(m_inv.keys()) | set(m_re.keys()) | set(m_debt_map.keys())
        )
        m_total_assets_map = {
            curr: m_liq.get(curr, 0.0) + m_inv.get(curr, 0.0) + m_re.get(curr, 0.0)
            for curr in m_currencies
        }
        m_nw_map = {
            curr: m_total_assets_map.get(curr, 0.0) - m_debt_map.get(curr, 0.0)
            for curr in m_currencies
        }

        m_liquid_summary = _build_signed_currency_summary(m_liq, fx_ctx, currencies=m_currencies)
        m_invest_summary = _build_signed_currency_summary(m_inv, fx_ctx, currencies=m_currencies)
        m_re_summary = _build_signed_currency_summary(m_re, fx_ctx, currencies=m_currencies)
        m_assets_summary = _build_signed_currency_summary(
            m_total_assets_map, fx_ctx, currencies=m_currencies
        )
        m_debt_summary = _build_signed_currency_summary(
            m_debt_map, fx_ctx, currencies=m_currencies
        )
        m_nw_summary = _build_signed_currency_summary(m_nw_map, fx_ctx, currencies=m_currencies)

        delta_vs_prev: dict[str, Any] | None = None
        if prev_entry is not None:
            if fx_ctx["mode"] == "converted" and fx_ctx["currency"]:
                target = fx_ctx["currency"]
                prev_total = float(prev_entry["net_worth"]["total"])
                curr_total = float(m_nw_summary["total"])
                diff = round(curr_total - prev_total, 2)
                pct = round((diff / abs(prev_total)) * 100.0, 2) if prev_total != 0.0 else None
                delta_vs_prev = {
                    "currency": target,
                    "amount": diff,
                    "pct": pct,
                    "by_currency": {target: diff},
                }
            else:
                prev_by_curr = prev_entry["net_worth"].get("by_currency", {})
                curr_by_curr = m_nw_summary.get("by_currency", {})
                delta_currencies = sorted(set(prev_by_curr.keys()) | set(curr_by_curr.keys()))
                delta_vs_prev = {
                    "by_currency": {
                        curr: round(
                            float(curr_by_curr.get(curr, 0.0)) - float(prev_by_curr.get(curr, 0.0)),
                            2,
                        )
                        for curr in delta_currencies
                    }
                }

        m_cf = get_cash_flow_summary(conn, month=m, convert_to=convert_to)
        m_sr, m_sr_by_curr = _extract_savings_rate(m_cf)

        entry = {
            "month": m,
            "as_of_date": month_end,
            "liquid_assets": m_liquid_summary,
            "investment_assets": m_invest_summary,
            "real_estate_assets": m_re_summary,
            "total_assets": m_assets_summary,
            "total_debt": m_debt_summary,
            "net_worth": m_nw_summary,
            "delta_vs_prev": delta_vs_prev,
            "savings_rate": m_sr,
            "savings_rate_by_currency": m_sr_by_curr,
            "estimated": bool(m_estimated_loans),
            "estimated_loans": m_estimated_loans,
        }
        timeline.append(entry)
        prev_entry = entry

    mom_delta = timeline[-1]["delta_vs_prev"] if len(timeline) >= 2 else None

    # Latest savings rate (cutoff month first, else latest available cash-flow month)
    cutoff_cf = get_cash_flow_summary(conn, month=cutoff_date[:7], convert_to=convert_to)
    latest_savings_rate, _ = _extract_savings_rate(cutoff_cf)
    if latest_savings_rate is None:
        all_cf = get_cash_flow_summary(conn, convert_to=convert_to)
        for m_row in reversed(all_cf.get("monthly", [])):
            if m_row.get("savings_rate") is not None:
                latest_savings_rate = m_row["savings_rate"]
                break

    # Active liquid & investment accounts with their latest snapshots <= cutoff_date
    all_active_accounts = _safe_list_accounts(conn, active_only=True)
    asset_accounts = [
        acct
        for acct in all_active_accounts
        if (acct.get("asset_class") or "").strip().lower() in ("liquid", "investment")
    ]
    asset_accounts.sort(
        key=lambda a: (
            (a.get("asset_class") or "").lower(),
            (a.get("name") or "").lower(),
            int(a["id"]),
        )
    )
    accounts_latest = [
        {
            "account_id": int(a["id"]),
            "name": a["name"],
            "bank": a["bank"],
            "account_type": a["account_type"],
            "asset_class": a["asset_class"],
            "currency": (a.get("currency") or "ARS").strip().upper(),
            "latest_snapshots": snapshots_by_account.get(int(a["id"]), []),
        }
        for a in asset_accounts
    ]

    return {
        "as_of_date": cutoff_date,
        "scope": clean_scope,
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "uva_missing": uva_missing,
        "latest_uva": cutoff_uva_row,
        "liquid_assets": liquid_assets,
        "investment_assets": investment_assets,
        "real_estate_assets": real_estate_assets,
        "total_assets": total_assets,
        "total_debt": total_debt,
        "net_worth": net_worth,
        "wealth_tiers": wealth_tiers,
        "mom_delta": mom_delta,
        "latest_savings_rate": latest_savings_rate,
        "accounts_latest": accounts_latest,
        "estimated": bool(estimated_loans),
        "estimated_loans": estimated_loans,
        "timeline": timeline,
    }


# =====================================================================
# Investments & Two-Tier Wealth Portfolio Summary (INT-008)
# =====================================================================

def get_investment_portfolio_summary(
    conn,
    *,
    month: str | None = None,
    convert_to: str | None = None,
    scope: str = "total",
) -> dict:
    """
    Deterministic multi-vehicle Investments & Wealth Portfolio summary (INT-008):
      - Stocks/ETFs/CEDEARs, Bonds/ONs/Treasuries, Offshore Retirement, Real Estate
      - Separates Net Contributed Cost Basis from Unrealized P&L + Realized Yield (INV-04)
      - Computes Home Equity Bridge for real_estate linked to active debts (incl. UVA)
      - Tracks ongoing DCA/retirement contributions, streaks, fee drag, & 20% budget progress
    """
    clean_scope = _normalize_wealth_scope(scope)
    clean_month = _validate_month_filter(month)
    target_month = clean_month or datetime.now().strftime("%Y-%m")
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)

    target_year, target_m_num = map(int, target_month.split("-"))
    last_day = calendar.monthrange(target_year, target_m_num)[1]
    target_month_end = f"{target_year:04d}-{target_m_num:02d}-{last_day:02d}"
    trailing_12m_start = f"{_add_months(target_month, -11)}-01"

    active_holdings = _safe_list_investments(conn, active_only=True)
    events_by_inv: dict[int, list[dict[str, Any]]] = {}
    all_events_enriched: list[dict[str, Any]] = []
    try:
        ev_rows = conn.execute(
            """
            SELECT e.*,
                   i.name AS investment_name,
                   i.vehicle_type AS vehicle_type,
                   i.liquidity_tier AS liquidity_tier,
                   i.ticker AS ticker,
                   t.file_name AS txn_file_name,
                   t.source_file_id AS txn_source_file_id,
                   t.description AS txn_description
            FROM investment_events e
            JOIN investments i ON i.id = e.investment_id
            LEFT JOIN transactions t ON t.id = e.linked_transaction_id
            WHERE i.is_active = 1
            ORDER BY e.event_date DESC, e.id DESC
            """
        ).fetchall()
        for r in ev_rows:
            ev = dict(r)
            if ev.get("linked_transaction_id") is not None:
                src = _resolve_source_file({
                    "file_name": ev.get("txn_file_name"),
                    "source_file_id": ev.get("txn_source_file_id"),
                })
            else:
                src = "manual_investment"
            ev_item = {
                "id": int(ev["id"]),
                "investment_id": int(ev["investment_id"]),
                "investment_name": ev["investment_name"],
                "vehicle_type": ev["vehicle_type"],
                "liquidity_tier": ev["liquidity_tier"],
                "ticker": ev["ticker"],
                "event_date": ev["event_date"],
                "event_type": ev["event_type"],
                "amount": round(float(ev["amount"] or 0.0), 2),
                "currency": (ev.get("currency") or "USD").strip().upper(),
                "quantity_delta": ev.get("quantity_delta"),
                "unit_price": ev.get("unit_price"),
                "linked_transaction_id": ev.get("linked_transaction_id"),
                "linked_transaction_description": ev.get("txn_description"),
                "source_file": src,
                "note": ev.get("note"),
                "created_at": ev.get("created_at"),
            }
            events_by_inv.setdefault(int(ev["investment_id"]), []).append(ev_item)
            all_events_enriched.append(ev_item)
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise

    debt_summary = get_debt_summary(conn, convert_to=None)
    debts_by_id = {int(d["id"]): d for d in debt_summary.get("debts", [])}

    latest_fx_row = _safe_get_latest_fx_rate(conn)
    latest_mep = (
        float(latest_fx_row["ars_per_usd_mep"])
        if latest_fx_row is not None and latest_fx_row.get("ars_per_usd_mep")
        else None
    )
    is_converted = (
        fx_ctx["mode"] == "converted"
        and fx_ctx["currency"] is not None
        and fx_ctx["fx_applied"] is not None
    )
    target_curr = fx_ctx["currency"]
    fx_rate = fx_ctx["fx_applied"]["rate"] if is_converted else None

    scoped_holdings: list[dict[str, Any]] = []
    net_val_by_curr: dict[str, float] = {}
    gross_val_by_curr: dict[str, float] = {}
    linked_mortgage_by_curr: dict[str, float] = {}
    cost_basis_by_curr: dict[str, float] = {}
    unrealized_pnl_by_curr: dict[str, float] = {}
    realized_yield_by_curr: dict[str, float] = {}
    total_return_by_curr: dict[str, float] = {}
    passive_income_by_curr: dict[str, float] = {}

    by_vehicle_raw: dict[str, dict[str, float]] = {}
    by_liquidity_raw: dict[str, dict[str, float]] = {}
    by_jurisdiction_raw: dict[str, dict[str, float]] = {}
    by_currency_raw: dict[str, dict[str, float]] = {}

    ongoing_plan_entries: list[dict[str, Any]] = []
    scheduled_by_curr: dict[str, float] = {}
    funded_by_curr: dict[str, float] = {}
    scoped_ids: set[int] = set()

    for h in active_holdings:
        l_tier = str(h.get("liquidity_tier") or "market_liquid")
        if clean_scope == "liquid" and l_tier != "market_liquid":
            continue

        hid = int(h["id"])
        scoped_ids.add(hid)
        curr = (h.get("currency") or "USD").strip().upper()
        v_type = str(h["vehicle_type"])
        jurisdiction = str(h.get("jurisdiction") or "onshore")
        cost_basis = round(float(h.get("cost_basis") or 0.0), 2)
        current_value = round(float(h.get("current_value") or 0.0), 2)
        unrealized_pnl = round(current_value - cost_basis, 2)
        unrealized_pnl_pct = (
            round((unrealized_pnl / cost_basis) * 100.0, 2) if cost_basis > 0.0 else None
        )

        h_events = events_by_inv.get(hid, [])
        realized_yield_total = round(
            sum(e["amount"] for e in h_events if e["event_type"] == "dividend_coupon"),
            2,
        )
        realized_yield_12m = round(
            sum(
                e["amount"]
                for e in h_events
                if e["event_type"] == "dividend_coupon"
                and trailing_12m_start <= str(e["event_date"])[:10] <= target_month_end
            ),
            2,
        )
        total_return = round(unrealized_pnl + realized_yield_total, 2)

        coupon_rate = h.get("coupon_rate_pct")
        qty = h.get("quantity")
        if coupon_rate is not None and float(coupon_rate) > 0.0:
            base_for_coupon = (
                float(qty)
                if (v_type == "bond" and qty is not None and float(qty) > 0.0)
                else current_value
            )
            est_annual_passive = round(base_for_coupon * float(coupon_rate) / 100.0, 2)
        else:
            est_annual_passive = realized_yield_12m

        # Home Equity Bridge for real_estate holdings
        linked_debt_info: dict[str, Any] | None = None
        linked_debt_in_holding_curr: float | None = None
        debt_fx_missing = False
        net_equity: float | None = None
        equity_pct: float | None = None
        ltv_pct: float | None = None

        if v_type == "real_estate":
            net_equity = current_value
            equity_pct = 100.0 if current_value > 0.0 else None
            ltv_pct = 0.0 if current_value > 0.0 else None
            if h.get("linked_debt_id") is not None:
                debt = debts_by_id.get(int(h["linked_debt_id"]))
                if debt is not None:
                    d_unit = (debt.get("principal_unit") or "ARS").strip().upper()
                    d_is_uva = bool(debt.get("is_uva_indexed")) or d_unit == "UVA"
                    if d_is_uva:
                        d_native_curr = "ARS"
                        d_uva_missing = debt.get("current_ars_value") is None
                        d_native_amt = (
                            round(float(debt["current_ars_value"]), 2)
                            if not d_uva_missing
                            else 0.0
                        )
                    elif d_unit == "USD":
                        d_native_curr = "USD"
                        d_uva_missing = False
                        d_native_amt = round(float(debt["principal_remaining"]), 2)
                    else:
                        d_native_curr = "ARS"
                        d_uva_missing = False
                        d_native_amt = round(float(debt["principal_remaining"]), 2)

                    if not d_uva_missing and d_native_amt > 0.0:
                        linked_mortgage_by_curr[d_native_curr] = (
                            linked_mortgage_by_curr.get(d_native_curr, 0.0) + d_native_amt
                        )

                    if d_uva_missing:
                        linked_debt_in_holding_curr = None
                        net_equity = current_value
                        equity_pct = None
                        ltv_pct = None
                    elif d_native_curr == curr:
                        linked_debt_in_holding_curr = round(d_native_amt, 2)
                        net_equity = round(current_value - linked_debt_in_holding_curr, 2)
                        if current_value > 0.0:
                            equity_pct = round((net_equity / current_value) * 100.0, 2)
                            ltv_pct = round(
                                (linked_debt_in_holding_curr / current_value) * 100.0, 2
                            )
                    else:
                        if latest_mep is not None and latest_mep > 0.0:
                            linked_debt_in_holding_curr = round(
                                convert_amount(d_native_amt, d_native_curr, curr, latest_mep),
                                2,
                            )
                            net_equity = round(current_value - linked_debt_in_holding_curr, 2)
                            if current_value > 0.0:
                                equity_pct = round((net_equity / current_value) * 100.0, 2)
                                ltv_pct = round(
                                    (linked_debt_in_holding_curr / current_value) * 100.0, 2
                                )
                        else:
                            debt_fx_missing = True
                            linked_debt_in_holding_curr = None
                            net_equity = current_value
                            equity_pct = None
                            ltv_pct = None

                    linked_debt_info = {
                        "debt_id": int(debt["id"]),
                        "name": debt["name"],
                        "lender": debt["lender"],
                        "is_uva_indexed": d_is_uva,
                        "principal_unit": d_unit,
                        "principal_remaining": float(debt["principal_remaining"]),
                        "native_currency": d_native_curr,
                        "native_amount": d_native_amt,
                        "amount_in_holding_currency": linked_debt_in_holding_curr,
                        "debt_fx_missing": debt_fx_missing,
                        "uva_missing": d_uva_missing,
                    }
            net_value = net_equity if net_equity is not None else current_value
        else:
            net_value = current_value

        # Ongoing DCA / Retirement Tracking
        rec_target = (
            round(float(h["recurring_target_amount"]), 2)
            if (h.get("recurring_target_amount") is not None and float(h["recurring_target_amount"]) > 0.0)
            else None
        )
        contrib_events = [e for e in h_events if e["event_type"] == "contribution"]
        funded_this_month = round(
            sum(e["amount"] for e in contrib_events if str(e["event_date"])[:7] == target_month),
            2,
        )
        ytd_contributions = round(
            sum(
                e["amount"]
                for e in contrib_events
                if str(e["event_date"])[:4] == target_month[:4]
                and str(e["event_date"])[:7] <= target_month
            ),
            2,
        )
        contrib_months_set = {
            str(e["event_date"])[:7] for e in contrib_events if e.get("event_date")
        }
        prev_target_month = _add_months(target_month, -1)
        if target_month in contrib_months_set:
            anchor_m: str | None = target_month
        elif prev_target_month in contrib_months_set:
            anchor_m = prev_target_month
        else:
            anchor_m = None
        streak_months = 0
        while anchor_m is not None and anchor_m in contrib_months_set:
            streak_months += 1
            anchor_m = _add_months(anchor_m, -1)

        is_funded_this_month = bool(rec_target is not None and funded_this_month >= rec_target)
        annual_fee_pct = (
            float(h["annual_fee_pct"]) if h.get("annual_fee_pct") is not None else None
        )
        estimated_annual_fee = (
            round(current_value * annual_fee_pct / 100.0, 2)
            if annual_fee_pct is not None
            else None
        )
        fee_drag_alert = bool(annual_fee_pct is not None and annual_fee_pct > 1.25)

        enriched: dict[str, Any] = dict(h)
        enriched.update({
            "currency": curr,
            "cost_basis": cost_basis,
            "current_value": current_value,
            "net_value": round(net_value, 2),
            "unrealized_pnl": unrealized_pnl,
            "unrealized_pnl_pct": unrealized_pnl_pct,
            "realized_yield_total": realized_yield_total,
            "realized_yield_12m": realized_yield_12m,
            "total_return": total_return,
            "estimated_annual_passive_income": est_annual_passive,
            "net_equity": net_equity,
            "equity_pct": equity_pct,
            "ltv_pct": ltv_pct,
            "linked_debt": linked_debt_info,
            "linked_debt_in_holding_currency": linked_debt_in_holding_curr,
            "debt_fx_missing": debt_fx_missing,
            "funded_this_month": funded_this_month,
            "is_funded_this_month": is_funded_this_month,
            "ytd_contributions": ytd_contributions,
            "streak_months": streak_months,
            "estimated_annual_fee": estimated_annual_fee,
            "fee_drag_alert": fee_drag_alert,
        })
        if is_converted and target_curr and fx_rate:
            enriched["converted_currency"] = target_curr
            enriched["converted_current_value"] = round(
                convert_amount(current_value, curr, target_curr, fx_rate), 2
            )
            enriched["converted_net_value"] = round(
                convert_amount(net_value, curr, target_curr, fx_rate), 2
            )
            enriched["converted_cost_basis"] = round(
                convert_amount(cost_basis, curr, target_curr, fx_rate), 2
            )
            enriched["converted_unrealized_pnl"] = round(
                convert_amount(unrealized_pnl, curr, target_curr, fx_rate), 2
            )

        scoped_holdings.append(enriched)

        if rec_target is not None:
            scheduled_by_curr[curr] = round(scheduled_by_curr.get(curr, 0.0) + rec_target, 2)
            funded_by_curr[curr] = round(funded_by_curr.get(curr, 0.0) + funded_this_month, 2)
            ongoing_plan_entries.append({
                "investment_id": hid,
                "name": h["name"],
                "vehicle_type": v_type,
                "jurisdiction": jurisdiction,
                "currency": curr,
                "recurring_target_amount": rec_target,
                "recurring_frequency": h.get("recurring_frequency") or "monthly",
                "funded_this_month": funded_this_month,
                "is_funded_this_month": is_funded_this_month,
                "ytd_contributions": ytd_contributions,
                "streak_months": streak_months,
                "annual_fee_pct": annual_fee_pct,
                "estimated_annual_fee": estimated_annual_fee,
                "fee_drag_alert": fee_drag_alert,
            })

        net_val_by_curr[curr] = net_val_by_curr.get(curr, 0.0) + net_value
        gross_val_by_curr[curr] = gross_val_by_curr.get(curr, 0.0) + current_value
        cost_basis_by_curr[curr] = cost_basis_by_curr.get(curr, 0.0) + cost_basis
        unrealized_pnl_by_curr[curr] = unrealized_pnl_by_curr.get(curr, 0.0) + unrealized_pnl
        realized_yield_by_curr[curr] = realized_yield_by_curr.get(curr, 0.0) + realized_yield_total
        total_return_by_curr[curr] = total_return_by_curr.get(curr, 0.0) + total_return
        passive_income_by_curr[curr] = passive_income_by_curr.get(curr, 0.0) + est_annual_passive

        by_vehicle_raw.setdefault(v_type, {})[curr] = (
            by_vehicle_raw.get(v_type, {}).get(curr, 0.0) + net_value
        )
        by_liquidity_raw.setdefault(l_tier, {})[curr] = (
            by_liquidity_raw.get(l_tier, {}).get(curr, 0.0) + net_value
        )
        by_jurisdiction_raw.setdefault(jurisdiction, {})[curr] = (
            by_jurisdiction_raw.get(jurisdiction, {}).get(curr, 0.0) + net_value
        )
        by_currency_raw.setdefault(curr, {})[curr] = (
            by_currency_raw.get(curr, {}).get(curr, 0.0) + net_value
        )

    all_currencies = sorted(
        set(net_val_by_curr.keys())
        | set(gross_val_by_curr.keys())
        | set(cost_basis_by_curr.keys())
        | set(realized_yield_by_curr.keys())
    )

    by_vehicle = {
        k: _build_signed_currency_summary(v, fx_ctx)
        for k, v in sorted(by_vehicle_raw.items())
    }
    by_liquidity = {
        k: _build_signed_currency_summary(v, fx_ctx)
        for k, v in sorted(by_liquidity_raw.items())
    }
    by_jurisdiction = {
        k: _build_signed_currency_summary(v, fx_ctx)
        for k, v in sorted(by_jurisdiction_raw.items())
    }
    by_currency = {
        k: _build_signed_currency_summary(v, fx_ctx)
        for k, v in sorted(by_currency_raw.items())
    }

    budget_status = get_budget_status(conn, month=target_month, convert_to=convert_to)
    budget_20_pct = [
        m for m in budget_status.get("macro_groups", []) if m["macro_group"] == "20% Savings & Invest"
    ]
    ongoing_plans = {
        "plans": ongoing_plan_entries,
        "funded_count": sum(1 for p in ongoing_plan_entries if p["is_funded_this_month"]),
        "total_plans": len(ongoing_plan_entries),
        "scheduled_by_currency": {k: v for k, v in sorted(scheduled_by_curr.items())},
        "funded_by_currency": {k: v for k, v in sorted(funded_by_curr.items())},
        "budget_20_pct": budget_20_pct,
    }

    recent_events = [
        ev for ev in all_events_enriched if ev["investment_id"] in scoped_ids
    ][:25]

    return {
        "scope": clean_scope,
        "month": target_month,
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "portfolio_net_value": _build_signed_currency_summary(
            net_val_by_curr, fx_ctx, currencies=all_currencies
        ),
        "gross_assets_value": _build_signed_currency_summary(
            gross_val_by_curr, fx_ctx, currencies=all_currencies
        ),
        "linked_mortgage_debt": _build_signed_currency_summary(linked_mortgage_by_curr, fx_ctx),
        "cost_basis": _build_signed_currency_summary(
            cost_basis_by_curr, fx_ctx, currencies=all_currencies
        ),
        "unrealized_pnl": _build_signed_currency_summary(
            unrealized_pnl_by_curr, fx_ctx, currencies=all_currencies
        ),
        "realized_yield_total": _build_signed_currency_summary(
            realized_yield_by_curr, fx_ctx, currencies=all_currencies
        ),
        "total_return": _build_signed_currency_summary(
            total_return_by_curr, fx_ctx, currencies=all_currencies
        ),
        "estimated_annual_passive_income": _build_signed_currency_summary(
            passive_income_by_curr, fx_ctx, currencies=all_currencies
        ),
        "by_vehicle": by_vehicle,
        "by_liquidity": by_liquidity,
        "by_jurisdiction": by_jurisdiction,
        "by_currency": by_currency,
        "ongoing_plans": ongoing_plans,
        "holdings": scoped_holdings,
        "recent_events": recent_events,
    }


# =====================================================================
# Proactive Money Leakage & Local Semantic Search (INT-006, INV-05, INV-09)
# =====================================================================

_LEAKAGE_INSTALLMENT_RE = re.compile(
    r"\b(?:C\.\d{1,2}/\d{1,2}|CUOTA\s+\d{1,2}\s*/\s*\d{1,2})\b",
    re.IGNORECASE,
)
_FX_TAX_PERCEPTION_RE = re.compile(
    r"DB\.?\s*RG\s*4815|RG\s*4815|RG\s*5617|IMP\.?\s*PAIS|IMPUESTO\s+PAIS|PERCEP\.?\s*RG|PERCEPCION",
    re.IGNORECASE,
)
_FEES_INTEREST_FX_RE = re.compile(
    r"DB\.?\s*RG\s*4815|RG\s*4815|RG\s*5617|IMP\.?\s*PAIS|IMPUESTO\s+PAIS|PERCEP\.?\s*RG|PERCEPCION"
    r"|IMPUESTO\s+DE\s+SELLOS|SELLOS|COMISION\s+MANTENIMIENTO|MANTENIMIENTO\s+DE\s+CUENTA"
    r"|MANTENIMIENTO\s+DE\s+TARJETA|INTERESES\s+FINANCIACION|INTERESES\s+PUNITORIOS"
    r"|RECARGO\s+FINANCIERO|GESTION\s+DE\s+MORA",
    re.IGNORECASE,
)
_GASTOS_HORMIGA_RE = re.compile(
    r"starbucks|caf[eé]|cafeter[ií]a|kiosco|havanna|mart[ií]nez|rappi|pedidos\s*ya|uber\s*eats|helader[ií]a",
    re.IGNORECASE,
)
_GASTOS_HORMIGA_THRESHOLDS: dict[str, float] = {
    "ARS": 35000.0,
    "USD": 25.0,
}
_SEVERITY_RANK: dict[str, int] = {
    "high": 0,
    "medium": 1,
    "low": 2,
}


def _resolve_source_file(row: dict | sqlite3.Row) -> str:
    keys = row.keys() if hasattr(row, "keys") else ()
    src_id = str(row["source_file_id"] or "").strip() if "source_file_id" in keys else ""
    fname = str(row["file_name"] or "").strip() if "file_name" in keys else ""
    if src_id == "manual" or fname == "manual_entry":
        return "manual"
    return fname or src_id or "manual"


def _slugify_key(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    ascii_only = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    slug = re.sub(r"[^a-z0-9]+", "_", ascii_only.lower()).strip("_")
    return slug or "unknown"


def _fold_search_text(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(ch for ch in normalized if not unicodedata.combining(ch)).lower().strip()


def _cosine_similarity_and_distance(
    vec_a: list[float],
    vec_b: list[float],
) -> tuple[float, float]:
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0, math.sqrt(2.0)
    sim = max(-1.0, min(1.0, dot / (norm_a * norm_b)))
    dist = math.sqrt(max(0.0, 2.0 - 2.0 * sim))
    return sim, dist


def _month_diff(m_later: str, m_earlier: str) -> int:
    y1, mo1 = map(int, m_later.split("-"))
    y2, mo2 = map(int, m_earlier.split("-"))
    return (y1 * 12 + mo1) - (y2 * 12 + mo2)


def _safe_search_vectors(
    conn,
    query_vec: list[float],
    top_k: int = 50,
) -> list[dict]:
    try:
        return search_transaction_vectors(conn, query_vec, top_k=top_k)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise


def _safe_get_transaction_vector(conn, txn_id: int) -> list[float] | None:
    try:
        return get_transaction_vector(conn, txn_id)
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return None
        raise


def _safe_list_leakage_acks(conn) -> dict[str, dict[str, Any]]:
    ack_map: dict[str, dict[str, Any]] = {}
    try:
        for row in list_leakage_acknowledgments(conn):
            ack_map[row["fingerprint"]] = {
                "status": row["status"],
                "note": row.get("note"),
                "updated_at": row.get("updated_at"),
            }
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise
    return ack_map


def semantic_search_transactions(
    conn,
    query: str,
    month: str | None = None,
    currency: str | None = None,
    account_type: str | None = None,
    category: str | None = None,
    limit: int = 50,
    min_similarity: float = 0.15,
) -> dict:
    """
    Hybrid local vector KNN (sqlite-vec) + SQL metadata semantic search over transactions
    with zero external API calls (INV-01, INV-02, INV-03, INV-04, INV-05, INV-09).
    """
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    clean_query = query.strip()

    clean_month = _validate_month_filter(month)

    clean_currency: str | None = None
    if currency is not None:
        if not isinstance(currency, str):
            raise ValueError(f"Unsupported currency: {currency!r}")
        stripped_curr = currency.strip().upper()
        if stripped_curr != "":
            if stripped_curr not in SUPPORTED_CURRENCIES:
                raise ValueError(
                    f"Unsupported currency '{currency}'. Supported currencies: {', '.join(SUPPORTED_CURRENCIES)}."
                )
            clean_currency = stripped_curr

    clean_account_type: str | None = None
    if account_type is not None:
        if not isinstance(account_type, str):
            raise ValueError(f"account_type must be a string, got {account_type!r}")
        stripped_acct = account_type.strip().lower()
        clean_account_type = stripped_acct or None

    clean_category: str | None = None
    if category is not None:
        if not isinstance(category, str):
            raise ValueError(f"category must be a string, got {category!r}")
        stripped_cat = category.strip()
        clean_category = stripped_cat or None

    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
        raise ValueError("limit must be an integer between 1 and 500")

    query_vec = encode_text(clean_query)
    knn_hits = _safe_search_vectors(conn, query_vec, top_k=max(limit * 6, 200))
    score_by_id: dict[int, tuple[float, float]] = {
        int(hit["id"]): (float(hit["similarity"]), float(hit["distance"]))
        for hit in knn_hits
    }

    existing_vec_ids: set[int] = set()
    try:
        existing_vec_ids = {
            int(r[0]) for r in conn.execute("SELECT id FROM transaction_vectors").fetchall()
        }
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc).lower():
            raise

    sql_query = f"""
        SELECT id,
               source_file_id,
               file_name,
               bank,
               account_type,
               close_date,
               date,
               description,
               COALESCE(NULLIF(TRIM(normalized_merchant), ''), description) AS normalized_merchant,
               amount,
               UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
               COALESCE(NULLIF(TRIM(category), ''), 'Other/Uncategorized') AS category,
               COALESCE(NULLIF(TRIM(macro_group), ''), '10% Leisure & Others') AS macro_group,
               COALESCE(flow_type, 'expense') AS flow_type,
               COALESCE(excluded_from_budget, 0) AS excluded_from_budget,
               notes
        FROM transactions
        WHERE 1=1
    """
    params: list[Any] = []
    if clean_month is not None:
        sql_query += f" AND {BUDGET_MONTH_EXPR} = ?"
        params.append(clean_month)
    if clean_currency is not None:
        sql_query += " AND UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) = ?"
        params.append(clean_currency)
    if clean_account_type is not None:
        sql_query += " AND LOWER(account_type) = ?"
        params.append(clean_account_type)
    if clean_category is not None:
        sql_query += " AND COALESCE(NULLIF(TRIM(category), ''), 'Other/Uncategorized') = ?"
        params.append(clean_category)

    rows = conn.execute(sql_query, params).fetchall()
    folded_query = _fold_search_text(clean_query)

    matched: list[tuple[dict[str, Any], int]] = []
    for r in rows:
        txn_id = int(r["id"])
        norm_merchant = r["normalized_merchant"] or r["description"]
        searchable = " ".join(
            part
            for part in (
                norm_merchant,
                r["description"],
                r["category"],
                r["notes"] or "",
            )
            if part
        )
        is_exact_substring = bool(folded_query and folded_query in _fold_search_text(searchable))

        if txn_id in score_by_id:
            sim, dist = score_by_id[txn_id]
        elif txn_id not in existing_vec_ids:
            # Read-only fallback for legacy rows missing from transaction_vectors
            row_vec = encode_transaction(dict(r))
            sim, dist = _cosine_similarity_and_distance(query_vec, row_vec)
        elif is_exact_substring:
            stored_vec = _safe_get_transaction_vector(conn, txn_id)
            if stored_vec is not None and len(stored_vec) == len(query_vec):
                sim, dist = _cosine_similarity_and_distance(query_vec, stored_vec)
            else:
                row_vec = encode_transaction(dict(r))
                sim, dist = _cosine_similarity_and_distance(query_vec, row_vec)
        else:
            continue

        if sim < min_similarity and not is_exact_substring:
            continue

        item = {
            "id": txn_id,
            "date": r["date"],
            "close_date": r["close_date"],
            "description": r["description"],
            "normalized_merchant": norm_merchant,
            "amount": float(r["amount"]),
            "currency": r["currency"],
            "category": r["category"],
            "macro_group": r["macro_group"],
            "flow_type": r["flow_type"],
            "account_type": r["account_type"],
            "bank": r["bank"],
            "source_file": _resolve_source_file(r),
            "notes": r["notes"],
            "similarity": round(sim, 4),
            "distance": round(dist, 4),
        }
        matched.append((item, int(r["excluded_from_budget"] or 0)))

    # Stable descending sort: similarity DESC, date DESC, id DESC
    matched.sort(key=lambda pair: (pair[0]["date"] or "", pair[0]["id"]), reverse=True)
    matched.sort(key=lambda pair: pair[0]["similarity"], reverse=True)
    top_matched = matched[:limit]

    results = [pair[0] for pair in top_matched]

    net_signed_by_curr: dict[str, float] = {}
    gross_exp_by_curr: dict[str, float] = {}
    income_by_curr: dict[str, float] = {}
    source_files: set[str] = set()

    for item, excluded_flag in top_matched:
        curr = item["currency"]
        amt = float(item["amount"])
        flow = item["flow_type"]
        cat = item["category"]
        if item["source_file"]:
            source_files.add(item["source_file"])

        if excluded_flag == 0 and cat != "Payment":
            if flow in ("expense", "refund"):
                net_signed_by_curr[curr] = net_signed_by_curr.get(curr, 0.0) + (-amt)
            if flow == "expense" and amt < 0:
                gross_exp_by_curr[curr] = gross_exp_by_curr.get(curr, 0.0) + abs(amt)
            if flow == "income" and amt > 0:
                income_by_curr[curr] = income_by_curr.get(curr, 0.0) + amt

    net_spend_by_currency = {
        curr: max(0.0, round(val, 2))
        for curr, val in sorted(net_signed_by_curr.items())
        if max(0.0, round(val, 2)) > 0.0
    }
    gross_expense_by_currency = {
        curr: round(val, 2)
        for curr, val in sorted(gross_exp_by_curr.items())
        if round(val, 2) > 0.0
    }
    total_income_by_currency = {
        curr: round(val, 2)
        for curr, val in sorted(income_by_curr.items())
        if round(val, 2) > 0.0
    }

    return {
        "query": clean_query,
        "filters": {
            "month": clean_month,
            "currency": clean_currency,
            "account_type": clean_account_type,
            "category": clean_category,
        },
        "engine": {
            "vector_store": "sqlite_vec_vec0" if is_vec0_enabled(conn) else "sqlite_table_fallback",
            "embedding_backend": get_embedding_backend(),
            "zero_external_api_calls": True,
        },
        "count": len(results),
        "totals": {
            "net_spend_by_currency": net_spend_by_currency,
            "gross_expense_by_currency": gross_expense_by_currency,
            "total_income_by_currency": total_income_by_currency,
        },
        "source_files": sorted(source_files),
        "results": results,
    }


def suggest_category_for_transaction(
    conn,
    txn: dict | int,
    top_k: int = 5,
    min_similarity: float = 0.20,
) -> dict | None:
    """
    Local nearest-neighbor category suggestion from previously labeled transactions
    using transaction_vectors (INV-09). Returns None if no similar labeled neighbors exist.
    """
    if isinstance(txn, bool):
        raise ValueError("txn must be a transaction dict or integer id")

    txn_id: int | None = None
    if isinstance(txn, int):
        txn_id = txn
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
        if row is None:
            return None
        txn_dict = dict(row)
    elif isinstance(txn, dict):
        txn_dict = txn
        raw_id = txn.get("id")
        if raw_id is not None and not isinstance(raw_id, bool):
            txn_id = int(raw_id)
    else:
        raise ValueError("txn must be a transaction dict or integer id")

    # Encode clean merchant/description/notes context only so placeholder
    # category/macro_group labels never create spurious baseline similarity.
    clean_context = {
        "normalized_merchant": txn_dict.get("normalized_merchant"),
        "description": txn_dict.get("description"),
        "notes": txn_dict.get("notes"),
    }
    vec = encode_transaction(clean_context)

    knn_hits = _safe_search_vectors(conn, vec, top_k=max(top_k * 12, 100))
    candidate_hits = [
        hit
        for hit in knn_hits
        if int(hit["id"]) != txn_id and float(hit["similarity"]) >= min_similarity
    ]
    if not candidate_hits:
        return None

    candidate_ids = [int(hit["id"]) for hit in candidate_hits]
    placeholders = ", ".join("?" for _ in candidate_ids)
    meta_rows = conn.execute(
        f"""
        SELECT id,
               category,
               macro_group,
               COALESCE(flow_type, 'expense') AS flow_type,
               COALESCE(NULLIF(TRIM(normalized_merchant), ''), description) AS normalized_merchant
        FROM transactions
        WHERE id IN ({placeholders})
          AND category IS NOT NULL
          AND TRIM(category) != ''
          AND category != 'Other/Uncategorized'
          AND COALESCE(flow_type, 'expense') != 'transfer'
        """,
        candidate_ids,
    ).fetchall()
    meta_by_id = {int(r["id"]): dict(r) for r in meta_rows}

    # Deduplicate labeled neighbors by (merchant_key, category) keeping highest similarity
    # so repeated transactions from one merchant cannot flood votes.
    best_by_merchant_cat: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
    for hit in candidate_hits:
        hit_id = int(hit["id"])
        meta = meta_by_id.get(hit_id)
        if meta is None:
            continue
        sim = float(hit["similarity"])
        cat = str(meta["category"])
        m_key = _slugify_key(meta.get("normalized_merchant"))
        dedup_key = (m_key, cat)
        existing = best_by_merchant_cat.get(dedup_key)
        if existing is None or sim > existing[0]:
            best_by_merchant_cat[dedup_key] = (sim, meta)

    labeled_neighbors = sorted(
        best_by_merchant_cat.values(),
        key=lambda pair: (-pair[0], str(pair[1].get("normalized_merchant") or "")),
    )[:top_k]

    if not labeled_neighbors:
        return None

    cat_weight: dict[str, float] = {}
    cat_top_sim: dict[str, float] = {}
    cat_macro_weights: dict[str, dict[str, float]] = {}
    cat_merchants: dict[str, list[str]] = {}
    total_weight = 0.0

    for sim, meta in labeled_neighbors:
        cat = str(meta["category"])
        macro = str(
            meta.get("macro_group") or DEFAULT_CATEGORY_MACRO_MAP.get(cat, "10% Leisure & Others")
        )
        merchant = str(meta.get("normalized_merchant") or "").strip()
        weight = sim * sim
        cat_weight[cat] = cat_weight.get(cat, 0.0) + weight
        if sim > cat_top_sim.get(cat, 0.0):
            cat_top_sim[cat] = sim
        macro_bucket = cat_macro_weights.setdefault(cat, {})
        macro_bucket[macro] = macro_bucket.get(macro, 0.0) + weight
        if merchant and merchant not in cat_merchants.setdefault(cat, []):
            cat_merchants[cat].append(merchant)
        total_weight += weight

    best_cat = sorted(cat_weight.keys(), key=lambda c: (-cat_weight[c], c))[0]
    best_macro = sorted(
        cat_macro_weights[best_cat].keys(),
        key=lambda m: (-cat_macro_weights[best_cat][m], m),
    )[0]
    vote_share = cat_weight[best_cat] / total_weight if total_weight > 0 else 0.0
    confidence = round(min(1.0, max(0.0, vote_share * cat_top_sim[best_cat])), 3)

    return {
        "category": best_cat,
        "macro_group": best_macro,
        "confidence": confidence,
        "sample_merchants": cat_merchants.get(best_cat, [])[:3],
    }


def _make_leakage_signal(
    *,
    signal_type: str,
    fingerprint: str,
    severity: str,
    title: str,
    summary: str,
    monthly_impact: float,
    annualized_impact: float,
    currency: str,
    evidence: dict | list,
    source_files: list[str] | set[str],
    ack_map: dict[str, dict[str, Any]],
    fx_ctx: dict,
) -> dict[str, Any]:
    curr = (currency or "ARS").strip().upper()
    monthly_val = round(float(monthly_impact), 2)
    annualized_val = round(float(annualized_impact), 2)

    conv_monthly: float | None = None
    conv_annualized: float | None = None
    conv_currency: str | None = None
    if fx_ctx["mode"] == "converted" and fx_ctx["currency"] and fx_ctx["fx_applied"]:
        conv_currency = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        conv_monthly = round(convert_amount(monthly_val, curr, conv_currency, rate), 2)
        conv_annualized = round(convert_amount(annualized_val, curr, conv_currency, rate), 2)

    return {
        "signal_type": signal_type,
        "fingerprint": fingerprint,
        "severity": severity,
        "title": title,
        "summary": summary,
        "monthly_impact": monthly_val,
        "annualized_impact": annualized_val,
        "currency": curr,
        "converted_monthly_impact": conv_monthly,
        "converted_annualized_impact": conv_annualized,
        "converted_currency": conv_currency,
        "evidence": evidence,
        "source_files": sorted({str(s).strip() for s in source_files if str(s or "").strip()}),
        "acknowledgment": ack_map.get(fingerprint),
    }


def get_money_leakage(
    conn,
    convert_to: str | None = None,
    include_acknowledged: bool = False,
    uva_income_threshold_pct: float = 15.0,
) -> dict:
    """
    Proactive deterministic Money Leakage Engine (INT-006, INV-01..05, INV-09).
    Detects 7 signal types:
      1. uva_drag
      2. active_subscription (+ stopped_subscriptions)
      3. price_creep
      4. duplicate_charge
      5. fees_fx_tax (fx_tax_perception + bank_fees_interest)
      6. uncategorized_blind_spot (with nearest-neighbor category suggestions)
      7. gastos_hormiga
    """
    fx_ctx = resolve_fx_context(conn, convert_to=convert_to)
    ack_map = _safe_list_leakage_acks(conn)
    all_signals: list[dict[str, Any]] = []
    stopped_subscriptions: list[dict[str, Any]] = []

    # -----------------------------------------------------------------
    # Signal 1: UVA Loan Real-Cost Drag
    # -----------------------------------------------------------------
    uva_monitor = get_uva_loan_monitor(conn)
    cash_flow = get_cash_flow_summary(conn)
    latest_ars_income = 0.0
    for m_row in reversed(cash_flow.get("by_currency", {}).get("ARS", [])):
        if float(m_row.get("income") or 0.0) > 0.0:
            latest_ars_income = float(m_row["income"])
            break

    for loan in uva_monitor.get("loans", []):
        monthly_tna = float(loan.get("monthly_tna_interest_ars") or 0.0)
        monthly_indexation = 0.0
        if (
            loan.get("ars_indexation_growth") is not None
            and loan.get("baseline_as_of_date")
            and loan.get("latest_uva_as_of_date")
        ):
            try:
                d_base = datetime.strptime(str(loan["baseline_as_of_date"]), "%Y-%m-%d")
                d_latest = datetime.strptime(str(loan["latest_uva_as_of_date"]), "%Y-%m-%d")
                elapsed_months = max(1.0, (d_latest - d_base).days / 30.0)
                monthly_indexation = max(0.0, float(loan["ars_indexation_growth"]) / elapsed_months)
            except ValueError:
                monthly_indexation = 0.0

        effective_monthly_drag = round(monthly_tna + monthly_indexation, 2)
        next_payment = float(loan.get("estimated_next_payment_ars") or 0.0)
        payment_or_drag = max(effective_monthly_drag, next_payment)
        income_share_pct = (
            round((payment_or_drag / latest_ars_income) * 100.0, 2)
            if latest_ars_income > 0.0
            else None
        )
        uva_alert = bool(loan.get("uva_leakage_alert"))
        exceeds_income_share = (
            income_share_pct is not None and income_share_pct >= float(uva_income_threshold_pct)
        )

        if uva_alert or exceeds_income_share or effective_monthly_drag > 0.0:
            severity = "high" if (uva_alert or exceeds_income_share) else "medium"
            monthly_imp = effective_monthly_drag if effective_monthly_drag > 0.0 else round(next_payment, 2)
            reasons: list[str] = []
            if uva_alert:
                real_pct = loan.get("real_usd_change_pct")
                reasons.append(
                    f"UVA rose faster than USD MEP (+{real_pct}% real USD debt)"
                    if real_pct is not None
                    else "UVA rose faster than USD MEP"
                )
            if exceeds_income_share:
                reasons.append(
                    f"absorbs {income_share_pct}% of monthly ARS income (threshold {uva_income_threshold_pct}%)"
                )
            if not reasons:
                reasons.append("ongoing TNA interest + UVA indexation drag")

            all_signals.append(
                _make_leakage_signal(
                    signal_type="uva_drag",
                    fingerprint=f"uva_drag:debt_{loan['id']}",
                    severity=severity,
                    title=f"UVA Loan Drag: {loan['name']}",
                    summary=f"{loan['name']} ({loan['lender']}): {'; '.join(reasons)}.",
                    monthly_impact=monthly_imp,
                    annualized_impact=round(monthly_imp * 12.0, 2),
                    currency="ARS",
                    evidence={
                        "debt_id": loan["id"],
                        "name": loan["name"],
                        "lender": loan["lender"],
                        "principal_remaining_uva": loan["principal_remaining_uva"],
                        "current_ars_principal": loan["current_ars_principal"],
                        "monthly_tna_interest_ars": round(monthly_tna, 2),
                        "monthly_indexation_ars": round(monthly_indexation, 2),
                        "effective_monthly_drag_ars": effective_monthly_drag,
                        "ars_indexation_growth": loan["ars_indexation_growth"],
                        "uva_growth_pct": loan["uva_growth_pct"],
                        "mep_growth_pct": loan["mep_growth_pct"],
                        "real_usd_change": loan["real_usd_change"],
                        "real_usd_change_pct": loan["real_usd_change_pct"],
                        "uva_leakage_alert": uva_alert,
                        "estimated_next_payment_ars": loan["estimated_next_payment_ars"],
                        "income_share_pct": income_share_pct,
                    },
                    source_files=["manual_debt"],
                    ack_map=ack_map,
                    fx_ctx=fx_ctx,
                )
            )

    # -----------------------------------------------------------------
    # Single read-only scan of eligible non-transfer expenses for Signals 2..7
    # -----------------------------------------------------------------
    expense_rows = conn.execute(
        f"""
        SELECT id,
               date,
               close_date,
               {BUDGET_MONTH_EXPR} AS budget_month,
               description,
               COALESCE(NULLIF(TRIM(normalized_merchant), ''), description) AS normalized_merchant,
               amount,
               UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
               installment,
               COALESCE(NULLIF(TRIM(category), ''), 'Other/Uncategorized') AS category,
               COALESCE(NULLIF(TRIM(macro_group), ''), '10% Leisure & Others') AS macro_group,
               account_type,
               bank,
               source_file_id,
               file_name,
               notes
        FROM transactions
        WHERE COALESCE(flow_type, 'expense') = 'expense'
          AND COALESCE(excluded_from_budget, 0) = 0
          AND COALESCE(category, '') != 'Payment'
          AND amount < 0
        ORDER BY date ASC, id ASC
        """
    ).fetchall()

    all_budget_months = sorted({str(r["budget_month"]) for r in expense_rows if r["budget_month"]})
    latest_month = all_budget_months[-1] if all_budget_months else None
    num_active_months = max(1, len(all_budget_months))

    # -----------------------------------------------------------------
    # Signals 2 & 3: Active Subscriptions (+ Stopped) & Price Creep
    # -----------------------------------------------------------------
    sub_groups: dict[tuple[str, str], dict[str, Any]] = {}
    for r in expense_rows:
        desc = str(r["description"] or "")
        norm_m = str(r["normalized_merchant"] or desc)
        cat = str(r["category"])
        b_month = str(r["budget_month"] or "")
        if not b_month:
            continue
        if r["installment"] or _LEAKAGE_INSTALLMENT_RE.search(desc):
            continue
        if cat == "Taxes/Fees" or _FEES_INTEREST_FX_RE.search(desc) or _FEES_INTEREST_FX_RE.search(norm_m):
            continue

        m_slug = _slugify_key(norm_m)
        curr = str(r["currency"])
        grp = sub_groups.setdefault(
            (m_slug, curr),
            {
                "display_merchant": norm_m,
                "months": {},
                "counts": {},
                "categories": {},
                "source_files": set(),
            },
        )
        amt = abs(float(r["amount"]))
        grp["months"][b_month] = round(grp["months"].get(b_month, 0.0) + amt, 2)
        grp["counts"][b_month] = grp["counts"].get(b_month, 0) + 1
        grp["categories"][cat] = grp["categories"].get(cat, 0) + 1
        grp["source_files"].add(_resolve_source_file(r))

    for (m_slug, curr), grp in sorted(sub_groups.items()):
        months = sorted(grp["months"].keys())
        if len(months) < 2 or latest_month is None:
            continue

        month_totals = grp["months"]
        month_counts = grp["counts"]
        display_merchant = grp["display_merchant"]
        primary_category = sorted(
            grp["categories"].keys(), key=lambda c: (-grp["categories"][c], c)
        )[0]
        last_seen = months[-1]
        months_since_last = _month_diff(latest_month, last_seen)

        # Trailing consecutive monthly streak (max 2 charges/month so daily kiosks are excluded)
        streak_months: list[str] = []
        if month_counts[last_seen] <= 2:
            streak_months = [last_seen]
            idx = len(months) - 1
            while idx > 0:
                prev_m = months[idx - 1]
                curr_m = months[idx]
                if _month_diff(curr_m, prev_m) == 1 and month_counts[prev_m] <= 2:
                    streak_months.append(prev_m)
                    idx -= 1
                else:
                    break
            streak_months.reverse()

        is_active_sub = len(streak_months) >= 2 and months_since_last <= 1
        if is_active_sub:
            latest_amount = round(month_totals[last_seen], 2)
            annualized = round(latest_amount * 12.0, 2)
            high_annual = (curr == "ARS" and annualized >= 120000.0) or (
                curr == "USD" and annualized >= 120.0
            )
            severity = "medium" if (primary_category == "Streaming" or high_annual) else "low"
            all_signals.append(
                _make_leakage_signal(
                    signal_type="active_subscription",
                    fingerprint=f"active_subscription:{m_slug}:{curr}",
                    severity=severity,
                    title=f"Recurring Subscription: {display_merchant}",
                    summary=(
                        f"{display_merchant} billed for {len(streak_months)} consecutive months "
                        f"at {curr} {latest_amount:,.2f}/mo ({curr} {annualized:,.2f}/yr)."
                    ),
                    monthly_impact=latest_amount,
                    annualized_impact=annualized,
                    currency=curr,
                    evidence={
                        "merchant": display_merchant,
                        "category": primary_category,
                        "streak_months": len(streak_months),
                        "months": streak_months,
                        "latest_month": last_seen,
                        "latest_amount": latest_amount,
                        "monthly_history": [
                            {"month": m, "amount": month_totals[m]} for m in streak_months
                        ],
                    },
                    source_files=grp["source_files"],
                    ack_map=ack_map,
                    fx_ctx=fx_ctx,
                )
            )
        elif months_since_last >= 2:
            # Check if merchant had any historical consecutive 2+ month subscription run
            has_prior_streak = any(
                _month_diff(months[i], months[i - 1]) == 1
                and month_counts[months[i]] <= 2
                and month_counts[months[i - 1]] <= 2
                for i in range(1, len(months))
            )
            if has_prior_streak:
                stopped_subscriptions.append({
                    "merchant": display_merchant,
                    "currency": curr,
                    "category": primary_category,
                    "last_month": last_seen,
                    "last_amount": round(month_totals[last_seen], 2),
                    "months_charged": len(months),
                    "source_files": sorted(grp["source_files"]),
                })

        # Signal 3: Price Creep (>= 3 distinct recurring months, latest >= +15% vs prior baseline)
        if len(months) >= 3 and max(month_counts[m] for m in months[-4:]) <= 2:
            ordered_totals = [month_totals[m] for m in months]
            prior_totals = ordered_totals[-4:-1]
            baseline = sum(prior_totals) / len(prior_totals)
            latest_val = ordered_totals[-1]
            if baseline > 0.0 and ((latest_val - baseline) / baseline) >= 0.15:
                pct_increase = round(((latest_val - baseline) / baseline) * 100.0, 2)
                delta_monthly = round(latest_val - baseline, 2)
                delta_annual = round(delta_monthly * 12.0, 2)
                severity = "high" if pct_increase >= 25.0 else "medium"
                all_signals.append(
                    _make_leakage_signal(
                        signal_type="price_creep",
                        fingerprint=f"price_creep:{m_slug}:{curr}:{last_seen}",
                        severity=severity,
                        title=f"Price Creep: {display_merchant} (+{pct_increase:.1f}%)",
                        summary=(
                            f"{display_merchant} jumped {pct_increase:.1f}% to {curr} {latest_val:,.2f} "
                            f"in {last_seen} vs baseline {curr} {baseline:,.2f}."
                        ),
                        monthly_impact=delta_monthly,
                        annualized_impact=delta_annual,
                        currency=curr,
                        evidence={
                            "merchant": display_merchant,
                            "baseline_amount": round(baseline, 2),
                            "latest_amount": round(latest_val, 2),
                            "pct_increase": pct_increase,
                            "months_history": [
                                {"month": m, "amount": month_totals[m]} for m in months[-4:]
                            ],
                        },
                        source_files=grp["source_files"],
                        ack_map=ack_map,
                        fx_ctx=fx_ctx,
                    )
                )

    stopped_subscriptions.sort(key=lambda s: (s["last_month"], s["merchant"]), reverse=True)

    # -----------------------------------------------------------------
    # Signal 4: Potential Duplicate Charges (<= 48h / 2 calendar days)
    # -----------------------------------------------------------------
    dup_groups: dict[tuple[str, float, str], list[sqlite3.Row]] = {}
    for r in expense_rows:
        m_slug = _slugify_key(r["normalized_merchant"])
        abs_amt = round(abs(float(r["amount"])), 2)
        curr = str(r["currency"])
        dup_groups.setdefault((m_slug, abs_amt, curr), []).append(r)

    for (m_slug, abs_amt, curr), grp_rows in sorted(dup_groups.items()):
        if len(grp_rows) < 2:
            continue
        grp_rows.sort(key=lambda row: (str(row["date"] or ""), int(row["id"])))
        i = 0
        while i + 1 < len(grp_rows):
            r1 = grp_rows[i]
            r2 = grp_rows[i + 1]
            d1_str = str(r1["date"] or "")[:10]
            d2_str = str(r2["date"] or "")[:10]
            try:
                d1 = datetime.strptime(d1_str, "%Y-%m-%d")
                d2 = datetime.strptime(d2_str, "%Y-%m-%d")
            except ValueError:
                i += 1
                continue
            days_apart = abs((d2 - d1).days)
            if days_apart <= 2:
                display_merchant = str(r1["normalized_merchant"] or r1["description"])
                s1 = _resolve_source_file(r1)
                s2 = _resolve_source_file(r2)
                all_signals.append(
                    _make_leakage_signal(
                        signal_type="duplicate_charge",
                        fingerprint=f"duplicate_charge:{m_slug}:{curr}:{abs_amt:.2f}:{d1_str}:{d2_str}",
                        severity="high",
                        title=f"Possible Duplicate Charge: {display_merchant}",
                        summary=(
                            f"Two identical {curr} {abs_amt:,.2f} charges for {display_merchant} "
                            f"within {days_apart} day(s) ({d1_str} and {d2_str})."
                        ),
                        monthly_impact=abs_amt,
                        annualized_impact=abs_amt,
                        currency=curr,
                        evidence={
                            "merchant": display_merchant,
                            "days_apart": days_apart,
                            "transactions": [
                                {
                                    "id": int(r1["id"]),
                                    "date": d1_str,
                                    "description": r1["description"],
                                    "amount": abs_amt,
                                    "source_file": s1,
                                },
                                {
                                    "id": int(r2["id"]),
                                    "date": d2_str,
                                    "description": r2["description"],
                                    "amount": abs_amt,
                                    "source_file": s2,
                                },
                            ],
                        },
                        source_files=[s1, s2],
                        ack_map=ack_map,
                        fx_ctx=fx_ctx,
                    )
                )
                i += 2
            else:
                i += 1

    # -----------------------------------------------------------------
    # Signal 5: Fees, Financing Interest & Argentina FX Tax Leakage
    # -----------------------------------------------------------------
    fx_tax_by_curr: dict[str, list[sqlite3.Row]] = {}
    bank_fees_by_curr: dict[str, list[sqlite3.Row]] = {}
    for r in expense_rows:
        desc = str(r["description"] or "")
        norm_m = str(r["normalized_merchant"] or desc)
        cat = str(r["category"])
        is_fx_tax = bool(_FX_TAX_PERCEPTION_RE.search(desc) or _FX_TAX_PERCEPTION_RE.search(norm_m))
        is_fee_or_tax = is_fx_tax or cat == "Taxes/Fees" or bool(
            _FEES_INTEREST_FX_RE.search(desc) or _FEES_INTEREST_FX_RE.search(norm_m)
        )
        if not is_fee_or_tax:
            continue
        curr = str(r["currency"])
        if is_fx_tax:
            fx_tax_by_curr.setdefault(curr, []).append(r)
        else:
            bank_fees_by_curr.setdefault(curr, []).append(r)

    for curr, bucket_rows in sorted(fx_tax_by_curr.items()):
        total = round(sum(abs(float(r["amount"])) for r in bucket_rows), 2)
        if total <= 0.0:
            continue
        monthly_imp = round(total / num_active_months, 2)
        annual_imp = round(monthly_imp * 12.0, 2)
        top_items = sorted(bucket_rows, key=lambda r: abs(float(r["amount"])), reverse=True)[:8]
        all_signals.append(
            _make_leakage_signal(
                signal_type="fees_fx_tax",
                fingerprint=f"fees_fx_tax:fx_tax:{curr}",
                severity="high",
                title=f"USD-on-ARS FX Tax Perceptions ({curr})",
                summary=(
                    f"Detected {len(bucket_rows)} FX tax perception charge(s) totaling {curr} {total:,.2f}. "
                    "Paying USD credit card balances directly with MEP dollars avoids these USD-on-ARS tax perceptions."
                ),
                monthly_impact=monthly_imp,
                annualized_impact=annual_imp,
                currency=curr,
                evidence={
                    "subtype": "fx_tax_perception",
                    "count": len(bucket_rows),
                    "total": total,
                    "months_observed": num_active_months,
                    "items": [
                        {
                            "id": int(r["id"]),
                            "date": r["date"],
                            "description": r["description"],
                            "amount": round(abs(float(r["amount"])), 2),
                            "source_file": _resolve_source_file(r),
                        }
                        for r in top_items
                    ],
                },
                source_files=[_resolve_source_file(r) for r in bucket_rows],
                ack_map=ack_map,
                fx_ctx=fx_ctx,
            )
        )

    for curr, bucket_rows in sorted(bank_fees_by_curr.items()):
        total = round(sum(abs(float(r["amount"])) for r in bucket_rows), 2)
        if total <= 0.0:
            continue
        monthly_imp = round(total / num_active_months, 2)
        annual_imp = round(monthly_imp * 12.0, 2)
        top_items = sorted(bucket_rows, key=lambda r: abs(float(r["amount"])), reverse=True)[:8]
        all_signals.append(
            _make_leakage_signal(
                signal_type="fees_fx_tax",
                fingerprint=f"fees_fx_tax:fees_interest:{curr}",
                severity="medium",
                title=f"Bank/Card Fees & Financing Interest ({curr})",
                summary=(
                    f"Detected {len(bucket_rows)} bank/card fee, stamp tax, or financing interest "
                    f"charge(s) totaling {curr} {total:,.2f} ({curr} {monthly_imp:,.2f}/mo avg)."
                ),
                monthly_impact=monthly_imp,
                annualized_impact=annual_imp,
                currency=curr,
                evidence={
                    "subtype": "bank_fees_interest",
                    "count": len(bucket_rows),
                    "total": total,
                    "months_observed": num_active_months,
                    "items": [
                        {
                            "id": int(r["id"]),
                            "date": r["date"],
                            "description": r["description"],
                            "amount": round(abs(float(r["amount"])), 2),
                            "source_file": _resolve_source_file(r),
                        }
                        for r in top_items
                    ],
                },
                source_files=[_resolve_source_file(r) for r in bucket_rows],
                ack_map=ack_map,
                fx_ctx=fx_ctx,
            )
        )

    # -----------------------------------------------------------------
    # Signal 6: Uncategorized Blind Spots (with local vector category suggestions)
    # -----------------------------------------------------------------
    uncat_by_curr: dict[str, list[sqlite3.Row]] = {}
    for r in expense_rows:
        if str(r["category"]) == "Other/Uncategorized":
            uncat_by_curr.setdefault(str(r["currency"]), []).append(r)

    for curr, uncat_rows in sorted(uncat_by_curr.items()):
        total = round(sum(abs(float(r["amount"])) for r in uncat_rows), 2)
        if total <= 0.0:
            continue
        monthly_imp = round(total / num_active_months, 2)
        annual_imp = round(monthly_imp * 12.0, 2)
        top_rows = sorted(uncat_rows, key=lambda r: abs(float(r["amount"])), reverse=True)[:5]
        top_items = [
            {
                "id": int(r["id"]),
                "date": r["date"],
                "description": r["description"],
                "normalized_merchant": r["normalized_merchant"],
                "amount": round(abs(float(r["amount"])), 2),
                "source_file": _resolve_source_file(r),
                "suggested_category": suggest_category_for_transaction(conn, dict(r)),
            }
            for r in top_rows
        ]
        all_signals.append(
            _make_leakage_signal(
                signal_type="uncategorized_blind_spot",
                fingerprint=f"uncategorized_blind_spot:{curr}",
                severity="medium" if len(uncat_rows) >= 3 else "low",
                title=f"Uncategorized Spending Blind Spot ({curr})",
                summary=(
                    f"{len(uncat_rows)} uncategorized expense(s) totaling {curr} {total:,.2f} "
                    "lack a category rule or manual classification."
                ),
                monthly_impact=monthly_imp,
                annualized_impact=annual_imp,
                currency=curr,
                evidence={
                    "transaction_count": len(uncat_rows),
                    "total_amount": total,
                    "top_items": top_items,
                },
                source_files=[_resolve_source_file(r) for r in uncat_rows],
                ack_map=ack_map,
                fx_ctx=fx_ctx,
            )
        )

    # -----------------------------------------------------------------
    # Signal 7: Annualized Gastos Hormiga (top 5 frequent low-ticket discretionary)
    # -----------------------------------------------------------------
    hormiga_groups: dict[tuple[str, str], list[sqlite3.Row]] = {}
    for r in expense_rows:
        curr = str(r["currency"])
        threshold = _GASTOS_HORMIGA_THRESHOLDS.get(curr)
        if threshold is None:
            continue
        abs_amt = abs(float(r["amount"]))
        if abs_amt > threshold:
            continue
        desc = str(r["description"] or "")
        norm_m = str(r["normalized_merchant"] or desc)
        cat = str(r["category"])
        matches_hormiga = (
            cat in ("Food Delivery", "Leisure")
            or bool(_GASTOS_HORMIGA_RE.search(desc))
            or bool(_GASTOS_HORMIGA_RE.search(norm_m))
        )
        if not matches_hormiga:
            continue
        m_slug = _slugify_key(norm_m)
        hormiga_groups.setdefault((m_slug, curr), []).append(r)

    hormiga_candidates: list[dict[str, Any]] = []
    for (m_slug, curr), grp_rows in hormiga_groups.items():
        if len(grp_rows) < 3:
            continue
        total_spend = round(sum(abs(float(r["amount"])) for r in grp_rows), 2)
        count = len(grp_rows)
        avg_ticket = round(total_spend / count, 2)
        months_obs = len({str(r["budget_month"]) for r in grp_rows if r["budget_month"]})
        monthly_imp = round(total_spend / num_active_months, 2)
        annual_imp = round(monthly_imp * 12.0, 2)
        display_merchant = str(grp_rows[0]["normalized_merchant"] or grp_rows[0]["description"])
        hormiga_candidates.append(
            _make_leakage_signal(
                signal_type="gastos_hormiga",
                fingerprint=f"gastos_hormiga:{m_slug}:{curr}",
                severity="medium" if count >= 6 else "low",
                title=f"Gastos Hormiga: {display_merchant} ({count}x)",
                summary=(
                    f"{count} small-ticket purchases at {display_merchant} averaging "
                    f"{curr} {avg_ticket:,.2f} add up to {curr} {annual_imp:,.2f}/yr."
                ),
                monthly_impact=monthly_imp,
                annualized_impact=annual_imp,
                currency=curr,
                evidence={
                    "merchant": display_merchant,
                    "count": count,
                    "avg_ticket": avg_ticket,
                    "total_spend": total_spend,
                    "months_observed": months_obs,
                },
                source_files=[_resolve_source_file(r) for r in grp_rows],
                ack_map=ack_map,
                fx_ctx=fx_ctx,
            )
        )

    hormiga_candidates.sort(
        key=lambda s: (
            -(
                s["converted_annualized_impact"]
                if s["converted_annualized_impact"] is not None
                else s["annualized_impact"]
            ),
            s["fingerprint"],
        )
    )
    all_signals.extend(hormiga_candidates[:5])

    # -----------------------------------------------------------------
    # Signals 8 & 9 (INT-008): Investment Fee Drag & Bond Maturity Upcoming
    # -----------------------------------------------------------------
    active_investments = _safe_list_investments(conn, active_only=True)
    today_date = datetime.now().date()
    for holding in active_investments:
        hid = int(holding["id"])
        curr = (holding.get("currency") or "USD").strip().upper()
        cur_val = round(float(holding.get("current_value") or 0.0), 2)

        # Signal 8: investment_fee_drag (annual_fee_pct > 1.25% & current_value > 0)
        raw_fee_pct = holding.get("annual_fee_pct")
        if raw_fee_pct is not None and float(raw_fee_pct) > 1.25 and cur_val > 0.0:
            fee_pct = float(raw_fee_pct)
            annual_fee = round(cur_val * fee_pct / 100.0, 2)
            monthly_fee = round(annual_fee / 12.0, 2)
            all_signals.append(
                _make_leakage_signal(
                    signal_type="investment_fee_drag",
                    fingerprint=f"investment_fee_drag:inv_{hid}",
                    severity="high" if fee_pct >= 2.0 else "medium",
                    title=f"High Investment Fee Drag: {holding['name']} ({fee_pct:.2f}%/yr)",
                    summary=(
                        f"{holding['name']} charges {fee_pct:.2f}%/yr in annual fees, "
                        f"costing ~{curr} {annual_fee:,.2f}/yr ({curr} {monthly_fee:,.2f}/mo)."
                    ),
                    monthly_impact=monthly_fee,
                    annualized_impact=annual_fee,
                    currency=curr,
                    evidence={
                        "investment_id": hid,
                        "name": holding["name"],
                        "vehicle_type": holding["vehicle_type"],
                        "custodian": holding.get("custodian"),
                        "current_value": cur_val,
                        "annual_fee_pct": fee_pct,
                        "estimated_annual_fee": annual_fee,
                    },
                    source_files=["manual_investment"],
                    ack_map=ack_map,
                    fx_ctx=fx_ctx,
                )
            )

        # Signal 9: bond_maturity_upcoming (bond maturing in 0..60 days)
        if str(holding.get("vehicle_type")) == "bond" and holding.get("maturity_date"):
            mat_str = str(holding["maturity_date"])[:10]
            try:
                mat_date = datetime.strptime(mat_str, "%Y-%m-%d").date()
            except ValueError:
                mat_date = None
            if mat_date is not None:
                days_to_mat = (mat_date - today_date).days
                if 0 <= days_to_mat <= 60:
                    all_signals.append(
                        _make_leakage_signal(
                            signal_type="bond_maturity_upcoming",
                            fingerprint=f"bond_maturity:inv_{hid}:{mat_str}",
                            severity="high" if days_to_mat <= 15 else "medium",
                            title=f"Upcoming Bond Maturity: {holding['name']} ({days_to_mat}d)",
                            summary=(
                                f"Bond {holding['name']} matures on {mat_str} (in {days_to_mat} day(s)); "
                                f"plan reinvestment of {curr} {cur_val:,.2f} principal to avoid idle cash drag."
                            ),
                            monthly_impact=0.0,
                            annualized_impact=0.0,
                            currency=curr,
                            evidence={
                                "investment_id": hid,
                                "name": holding["name"],
                                "ticker": holding.get("ticker"),
                                "custodian": holding.get("custodian"),
                                "maturity_date": mat_str,
                                "days_to_maturity": days_to_mat,
                                "maturity_value": cur_val,
                                "coupon_rate_pct": holding.get("coupon_rate_pct"),
                            },
                            source_files=["manual_investment"],
                            ack_map=ack_map,
                            fx_ctx=fx_ctx,
                        )
                    )

    # -----------------------------------------------------------------
    # Partition Active vs Acknowledged, Sort, and Summarize
    # -----------------------------------------------------------------
    def _signal_sort_key(sig: dict[str, Any]) -> tuple[int, float, str]:
        impact = (
            sig["converted_annualized_impact"]
            if sig["converted_annualized_impact"] is not None
            else sig["annualized_impact"]
        )
        return (_SEVERITY_RANK.get(sig["severity"], 9), -float(impact), sig["fingerprint"])

    active_alerts = sorted(
        (s for s in all_signals if s["acknowledgment"] is None),
        key=_signal_sort_key,
    )
    acknowledged_alerts = sorted(
        (s for s in all_signals if s["acknowledgment"] is not None),
        key=_signal_sort_key,
    )

    monthly_by_curr: dict[str, float] = {}
    annualized_by_curr: dict[str, float] = {}
    counts_by_severity = {"high": 0, "medium": 0, "low": 0}
    counts_by_type: dict[str, int] = {}

    for sig in active_alerts:
        curr = sig["currency"]
        monthly_by_curr[curr] = round(monthly_by_curr.get(curr, 0.0) + sig["monthly_impact"], 2)
        annualized_by_curr[curr] = round(
            annualized_by_curr.get(curr, 0.0) + sig["annualized_impact"], 2
        )
        sev = sig["severity"]
        if sev in counts_by_severity:
            counts_by_severity[sev] += 1
        s_type = sig["signal_type"]
        counts_by_type[s_type] = counts_by_type.get(s_type, 0) + 1

    summary: dict[str, Any] = {
        "active_count": len(active_alerts),
        "acknowledged_count": len(acknowledged_alerts),
        "counts_by_severity": counts_by_severity,
        "counts_by_type": counts_by_type,
        "monthly_by_currency": {k: v for k, v in sorted(monthly_by_curr.items())},
        "annualized_by_currency": {k: v for k, v in sorted(annualized_by_curr.items())},
    }
    if fx_ctx["mode"] == "converted" and fx_ctx["currency"] and fx_ctx["fx_applied"]:
        target = fx_ctx["currency"]
        rate = fx_ctx["fx_applied"]["rate"]
        summary["currency"] = target
        summary["monthly_total"] = round(
            sum(convert_amount(val, curr, target, rate) for curr, val in monthly_by_curr.items()),
            2,
        )
        summary["annualized_total"] = round(
            sum(
                convert_amount(val, curr, target, rate)
                for curr, val in annualized_by_curr.items()
            ),
            2,
        )

    return {
        "mode": fx_ctx["mode"],
        "currency": fx_ctx["currency"],
        "fx_applied": fx_ctx["fx_applied"],
        "fx_missing": fx_ctx["fx_missing"],
        "summary": summary,
        "alerts": active_alerts,
        "acknowledged_alerts": acknowledged_alerts if include_acknowledged else [],
        "stopped_subscriptions": stopped_subscriptions,
    }


# =====================================================================
# TIER 2: Natural-Language Insight Queries (hybrid SQL + vector + LLM)
# =====================================================================

def query_insights(conn, query: str) -> dict:
    """
    Tier 2 Function: query_insights()
    Routes questions to SQL only, SQL + recurrence, or Hybrid LLM judgment.
    Always includes 'answer_summary' and 'supporting_data'.
    """
    q_lower = (query or "").lower().strip()

    # Route 1: Stopped charges / cadence changes ("stopped", "no longer", "used to", "dejo de")
    if any(kw in q_lower for kw in ["stopped", "no longer", "used to", "dejo de", "ya no"]):
        return _route_stopped_charges(conn, query)

    # Route 2: Single deterministic fact ("largest", "highest", "uncategorized", "max", "sin categoria")
    if any(kw in q_lower for kw in ["largest", "highest", "max", "biggest", "uncategorized", "no category", "sin categoria"]):
        return _route_largest_uncategorized(conn, query)

    # Route 3: Hierarchical cut review (macro group -> category -> stored description)
    if _chat_requests_spend_review(q_lower):
        review = _answer_spend_review(conn, query, q_lower)
        return {
            "query": query,
            "route": "spend_review",
            "answer_summary": review["answer"],
            "supporting_data": review["supporting_data"],
        }

    # Route 4: Hybrid judgment ("leisure", "remove", "easier to remove", "cut", "reduce", "discretionary")
    if any(kw in q_lower for kw in ["leisure", "remove", "cut", "easier", "eliminate", "discretionary", "gastos"]):
        return _route_leisure_removal_insights(conn, query)

    # Default fallback Tier 2 query handler
    return _route_general_insight(conn, query)


def answer_chat_query(conn, query: str, history: list | None = None) -> dict:
    """Answer a chat question from read-only TDC transaction data."""
    question = (query or "").strip()
    normalized = _normalize_chat_text(question)
    if normalized in {"hi", "hello", "hey", "hola", "buenos dias", "buenas"}:
        answer = "Hi. Ask me about your credit-card leisure or uncategorized spending."
        return {"reply": answer, "answer": answer, "sources": [], "supporting_data": []}

    if _chat_requests_spend_review(normalized):
        return _answer_spend_review(conn, query, normalized)

    effective_question, context_used = _resolve_chat_follow_up(question, history or [])
    normalized = _normalize_chat_text(effective_question)
    if not context_used and _asks_for_non_tdc_data(normalized):
        answer = "I can currently answer questions about credit-card (TDC) transactions only."
        return {"reply": answer, "answer": answer, "sources": [], "supporting_data": []}
    if not context_used and not _is_supported_spending_question(normalized):
        answer = "I can answer questions about TDC spending, including leisure, uncategorized items, totals, and transaction details. What would you like to check?"
        return {"reply": answer, "answer": answer, "sources": [], "supporting_data": []}

    category_names, macro_group = _chat_category_scope(normalized)
    month = _chat_month_filter(normalized)

    where = [
        "account_type = 'tdc'",
        "excluded_from_budget = 0",
        "COALESCE(category, '') != 'Payment'",
        "COALESCE(flow_type, 'expense') IN ('expense', 'refund')",
    ]
    params: list[str] = []
    if category_names:
        placeholders = ", ".join("?" for _ in category_names)
        where.append(f"COALESCE(category, 'Other/Uncategorized') IN ({placeholders})")
        params.extend(category_names)
    elif macro_group:
        where.append("macro_group = ?")
        params.append(macro_group)
    if month:
        where.append("strftime('%Y-%m', COALESCE(close_date, date)) = ?")
        params.append(month)
    where_sql = " AND ".join(where)

    totals = conn.execute(
        f"""SELECT UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
                   MAX(0.0, ROUND(-SUM(amount), 2)) AS total,
                   COUNT(*) AS count
            FROM transactions
            WHERE {where_sql}
            GROUP BY UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS'))
            HAVING MAX(0.0, ROUND(-SUM(amount), 2)) > 0
            ORDER BY currency""",
        params,
    ).fetchall()
    if not totals:
        scope_label = _chat_scope_label(category_names, macro_group)
        period_label = f" in {month}" if month else ""
        answer = f"I couldn't find eligible TDC charges for {scope_label}{period_label}."
        return {
            "reply": answer,
            "answer": answer,
            "filters_applied": {"account_type": "tdc", "categories": category_names, "macro_group": macro_group, "month": month},
            "sources": [],
            "supporting_data": [],
            "conversation_context_used": context_used,
        }

    items = conn.execute(
        f"""SELECT COALESCE(category, 'Other/Uncategorized') AS category,
                   description,
                   UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
                   MAX(0.0, ROUND(-SUM(amount), 2)) AS total,
                   COUNT(*) AS count,
                   GROUP_CONCAT(DISTINCT file_name) AS source_files
            FROM transactions
            WHERE {where_sql}
            GROUP BY category, description, UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS'))
            HAVING MAX(0.0, ROUND(-SUM(amount), 2)) > 0
            ORDER BY total DESC LIMIT 8""",
        params,
    ).fetchall()
    sources = conn.execute(
        f"SELECT DISTINCT file_name FROM transactions WHERE {where_sql} ORDER BY file_name",
        params,
    ).fetchall()
    source_names = [row["file_name"] for row in sources if row["file_name"]]
    total_labels = [f"{row['currency']} {float(row['total'] or 0):,.2f}" for row in totals]
    total_count = sum(int(row["count"] or 0) for row in totals)
    scope_label = _chat_scope_label(category_names, macro_group)
    period_label = f" for {month}" if month else ""
    answer = f"Your TDC {scope_label} charges{period_label} total {', '.join(total_labels)} across {total_count} transactions."

    if _chat_requests_details(normalized):
        item_labels = [
            f"{row['description']} ({row['currency']} {float(row['total'] or 0):,.2f})"
            for row in items[:5]
        ]
        if item_labels:
            answer += " Top items: " + "; ".join(item_labels) + "."
    if source_names:
        shown_sources = source_names[:3]
        answer += " Source statement" + ("s" if len(shown_sources) != 1 else "") + ": " + ", ".join(shown_sources)
        if len(source_names) > len(shown_sources):
            answer += f" and {len(source_names) - len(shown_sources)} more"
        answer += "."

    return {
        "reply": answer,
        "answer": answer,
        "filters_applied": {"account_type": "tdc", "categories": category_names, "macro_group": macro_group, "month": month},
        "sources": source_names,
        "supporting_data": {
            "totals": [
                {"currency": row["currency"], "total": float(row["total"] or 0), "count": int(row["count"] or 0)}
                for row in totals
            ],
            "items": [
                {
                    "category": row["category"],
                    "description": row["description"],
                    "currency": row["currency"],
                    "total": float(row["total"] or 0),
                    "count": int(row["count"] or 0),
                    "source_files": (row["source_files"] or "").split(",") if row["source_files"] else [],
                }
                for row in items
            ],
        },
        "conversation_context_used": context_used,
    }


def _normalize_chat_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value or "")
    return "".join(char for char in normalized if not unicodedata.combining(char)).lower().strip()


def _chat_category_scope(query: str) -> tuple[list[str], str | None]:
    has_leisure = any(word in query for word in ("leisure", "ocio", "streaming", "food delivery", "delivery", "discretionary"))
    has_other = any(word in query for word in ("uncategorized", "uncategorised", "sin categoria", "sin categorizar", "other/uncategorized", "other expenses", "other category", "otros"))
    if any(word in query for word in ("10%", "leisure & others", "leisure and others", "macro group")):
        return [], "10% Leisure & Others"
    categories = []
    if has_leisure:
        categories.extend(("Leisure", "Streaming", "Food Delivery"))
    if has_other:
        categories.append("Other/Uncategorized")
    return categories, None


def _chat_scope_label(categories: list[str], macro_group: str | None) -> str:
    if macro_group:
        return "10% Leisure & Others"
    if categories:
        if "Other/Uncategorized" in categories and len(categories) > 1:
            return "leisure and uncategorized"
        if "Other/Uncategorized" in categories:
            return "uncategorized"
        return "leisure"
    return "credit-card"


def _chat_month_filter(query: str) -> str | None:
    today = datetime.now()
    if any(phrase in query for phrase in ("last month", "previous month", "past month", "mes pasado", "mes anterior")):
        month_number = today.month - 1 or 12
        year = today.year - (1 if today.month == 1 else 0)
        return f"{year:04d}-{month_number:02d}"
    if any(phrase in query for phrase in ("this month", "current month", "este mes")):
        return today.strftime("%Y-%m")

    explicit_months = re.findall(r"\b(20\d{2})-(0[1-9]|1[0-2])\b", query)
    if explicit_months:
        year, month = explicit_months[-1]
        return f"{year}-{month}"

    month_numbers = {
        "january": 1, "jan": 1, "enero": 1,
        "february": 2, "feb": 2, "febrero": 2,
        "march": 3, "mar": 3, "marzo": 3,
        "april": 4, "apr": 4, "abril": 4,
        "may": 5, "mayo": 5,
        "june": 6, "jun": 6, "junio": 6,
        "july": 7, "jul": 7, "julio": 7,
        "august": 8, "aug": 8, "agosto": 8, "ago": 8,
        "september": 9, "sep": 9, "septiembre": 9, "setiembre": 9,
        "october": 10, "oct": 10, "octubre": 10,
        "november": 11, "nov": 11, "noviembre": 11,
        "december": 12, "dec": 12, "diciembre": 12,
    }
    mentioned_months = [(match.start(), month_numbers[match.group()]) for match in re.finditer(r"\b(?:" + "|".join(sorted(month_numbers, key=len, reverse=True)) + r")\b", query) if match.group() in month_numbers]
    if mentioned_months:
        month_number = mentioned_months[-1][1]
        years = re.findall(r"\b(20\d{2})\b", query)
        year = int(years[-1]) if years else datetime.now().year
        return f"{year:04d}-{month_number:02d}"

    return None


def _resolve_chat_follow_up(query: str, history: list) -> tuple[str, bool]:
    normalized = _normalize_chat_text(query)
    follow_up = any(
        phrase in normalized
        for phrase in ("what about", "how about", "and ", "those", "these", "them", "show me", "list them", "what were")
    )
    if not follow_up or _chat_category_scope(normalized)[0] or _chat_category_scope(normalized)[1]:
        return query, False
    for message in reversed(history[-12:]):
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        previous = str(message.get("text") or message.get("content") or "").strip()
        if _chat_category_scope(_normalize_chat_text(previous))[0] or _chat_category_scope(_normalize_chat_text(previous))[1]:
            return f"{previous} {query}", True
    return query, False


def _chat_requests_details(query: str) -> bool:
    return any(word in query for word in ("show", "list", "which", "breakdown", "details", "transactions", "items", "largest", "biggest", "top"))


def _asks_for_non_tdc_data(query: str) -> bool:
    return any(phrase in query for phrase in ("checking account", "bank account", "savings account", "account statement", "debit card"))


def _is_supported_spending_question(query: str) -> bool:
    if _chat_category_scope(query)[0] or _chat_category_scope(query)[1] or _chat_month_filter(query):
        return True
    return any(
        word in query
        for word in (
            "spend", "spent", "spending", "expense", "expenses", "transaction", "transactions",
            "charge", "charges", "merchant", "category", "categories", "budget", "total", "amount",
            "paid", "purchase", "purchases", "consumo", "consumos", "gasto", "gastos", "pague",
        )
    )


def _route_stopped_charges(conn, query: str) -> dict:
    """Route: SQL + recurrence check for stopped charges on TDC."""
    latest_row = conn.execute("SELECT MAX(date) as max_d FROM transactions WHERE account_type = 'tdc'").fetchone()
    latest_date_str = latest_row["max_d"] if latest_row and latest_row["max_d"] else datetime.now().strftime("%Y-%m-%d")

    rows = conn.execute("""
        SELECT description, category, COUNT(*) as frequency,
               MAX(date) as last_date, ROUND(SUM(ABS(amount)), 2) as total_amount
        FROM transactions
        WHERE excluded_from_budget = 0 AND account_type = 'tdc'
        GROUP BY description
        HAVING frequency >= 2
        ORDER BY last_date ASC
    """).fetchall()

    stopped = []
    latest_dt = datetime.strptime(latest_date_str, "%Y-%m-%d") if len(latest_date_str) == 10 else datetime.now()

    for r in rows:
        last_dt_str = r["last_date"]
        if len(last_dt_str) == 10:
            last_dt = datetime.strptime(last_dt_str, "%Y-%m-%d")
            days_ago = (latest_dt - last_dt).days
            if days_ago >= 45:
                stopped.append({
                    "description": r["description"],
                    "category": r["category"],
                    "frequency": int(r["frequency"]),
                    "last_charged": r["last_date"],
                    "total_amount": float(r["total_amount"]),
                })

    if stopped:
        summary = f"Identified {len(stopped)} recurring credit card charges that have stopped appearing in recent cycles."
    else:
        summary = "No recurring credit card charges appear to have stopped recently."

    return {
        "query": query,
        "route": "sql_recurrence",
        "answer_summary": summary,
        "supporting_data": stopped,
    }


def _route_largest_uncategorized(conn, query: str) -> dict:
    """Route: SQL only for largest uncategorized spend on TDC."""
    row = conn.execute("""
        SELECT description, category, ROUND(ABS(amount), 2) as amount, date, bank
        FROM transactions
        WHERE excluded_from_budget = 0 AND account_type = 'tdc' AND (category = 'Other/Uncategorized' OR category IS NULL)
        ORDER BY ABS(amount) DESC
        LIMIT 1
    """).fetchone()

    if row:
        summary = f"The largest uncategorized credit card expense is '{row['description']}' for ${float(row['amount']):.2f} on {row['date']}."
        data = [{
            "description": row["description"],
            "category": row["category"] or "Other/Uncategorized",
            "amount": float(row["amount"]),
            "date": row["date"],
            "bank": row["bank"],
        }]
    else:
        summary = "No uncategorized credit card spend records were found."
        data = []

    return {
        "query": query,
        "route": "sql_only",
        "answer_summary": summary,
        "supporting_data": data,
    }


def _route_leisure_removal_insights(conn, query: str) -> dict:
    """Route: Hybrid SQL + Vector grouping + LLM judgment on TDC discretionary spend."""
    rows = conn.execute("""
        SELECT description, category, COUNT(*) as frequency, ROUND(SUM(ABS(amount)), 2) as total_amount
        FROM transactions
        WHERE excluded_from_budget = 0 AND account_type = 'tdc' AND macro_group = '10% Leisure & Others'
        GROUP BY description
        ORDER BY total_amount DESC
    """).fetchall()

    supporting_data = []
    for r in rows:
        freq = int(r["frequency"])
        cat = r["category"]
        if cat in ["Food Delivery", "Leisure"]:
            ease = "easy"
        elif cat == "Streaming":
            ease = "medium"
        else:
            ease = "easy" if freq < 3 else "medium"

        supporting_data.append({
            "description": r["description"],
            "category": cat,
            "frequency": freq,
            "total_amount": float(r["total_amount"]),
            "removal_ease": ease,
        })

    client = get_client()
    summary = "Discretionary food delivery and dining out expenses on credit cards are easiest to remove immediately."
    if client and supporting_data:
        try:
            items_desc = ", ".join([f"{item['description']} (${item['total_amount']:.2f})" for item in supporting_data[:5]])
            prompt = (
                f"User asked: '{query}'.\n"
                f"Top leisure items: {items_desc}.\n"
                "Give a concise 1-2 sentence recommendation on which items are easiest to eliminate to save money."
            )
            response = client.models.generate_content(
                model=MODEL_NAME,
                contents=prompt,
            )
            summary = (response.text or "").strip()
        except Exception:
            pass

    return {
        "query": query,
        "route": "hybrid",
        "answer_summary": summary,
        "supporting_data": supporting_data,
    }


def _route_general_insight(conn, query: str) -> dict:
    """Fallback Tier 2 route for general questions on TDC spend."""
    rows = conn.execute("""
        SELECT category, ROUND(SUM(ABS(amount)), 2) as total_amount, COUNT(*) as count
        FROM transactions
        WHERE excluded_from_budget = 0 AND account_type = 'tdc'
        GROUP BY category
        ORDER BY total_amount DESC
    """).fetchall()

    data = [{"category": r["category"], "total_amount": float(r["total_amount"]), "count": int(r["count"])} for r in rows]
    summary = f"Summary of credit card spending across {len(data)} active categories."

    return {
        "query": query,
        "route": "sql_only",
        "answer_summary": summary,
        "supporting_data": data,
    }


def analyze_prompt(conn, prompt: str, start_date: str | None = None, end_date: str | None = None) -> dict:
    """
    Backwards-compatible prompt analyzer routing to Tier 1 or Tier 2.
    """
    p = (prompt or "").lower()

    if "monthly" in p:
        return get_monthly_expenses(conn)
    if "macro" in p:
        return get_macro_groups(conn)
    if "sunburst" in p or "category" in p:
        return get_category_sunburst(conn)
    if "installment" in p or "cuota" in p:
        return get_installments(conn)

    return query_insights(conn, prompt)


def _chat_requests_spend_review(query: str) -> bool:
    return any(phrase in query for phrase in (
        "where am i spending", "where i'm spending", "out of the plan", "outside the plan",
        "could be cut", "can be cut", "reduce spending", "cut spending", "where to cut",
        "what should i cut", "donde puedo recortar", "gastos para recortar", "fuera del plan",
    ))


def _answer_spend_review(conn, original_query: str, normalized_query: str) -> dict:
    """Build a macro-group -> category -> description spending review."""
    month = _chat_month_filter(normalized_query)
    where = [
        "account_type = 'tdc'",
        "excluded_from_budget = 0",
        "COALESCE(category, '') != 'Payment'",
        "COALESCE(flow_type, 'expense') IN ('expense', 'refund')",
    ]
    params: list[str] = []
    if month:
        where.append("strftime('%Y-%m', COALESCE(close_date, date)) = ?")
        params.append(month)

    where_sql = " AND ".join(where)
    rows = conn.execute(
        f"""SELECT COALESCE(macro_group, 'Unknown') AS macro_group,
                   COALESCE(category, 'Other/Uncategorized') AS category,
                   description,
                   UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS')) AS currency,
                   ROUND(-SUM(amount), 2) AS total,
                   COUNT(*) AS count,
                   GROUP_CONCAT(DISTINCT file_name) AS source_files
            FROM transactions
            WHERE {where_sql}
            GROUP BY macro_group, category, description, UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS'))
            ORDER BY CASE macro_group
                         WHEN '10% Leisure & Others' THEN 0
                         WHEN '70% Needs/Fixed Pays' THEN 1
                         WHEN '20% Savings & Invest' THEN 2
                         ELSE 3 END,
                     total DESC""",
        params,
    ).fetchall()

    hierarchy: dict[str, dict[str, list[dict]]] = {}
    source_names: set[str] = set()
    totals: dict[tuple[str, str], float] = {}
    counts: dict[tuple[str, str], int] = {}

    for row in rows:
        macro = row["macro_group"]
        category = row["category"]
        description = row["description"] or "Unknown"
        currency = row["currency"]
        raw_total = float(row["total"] or 0)
        count = int(row["count"] or 0)
        key = (macro, currency)
        totals[key] = totals.get(key, 0.0) + raw_total
        counts[key] = counts.get(key, 0) + count
        if raw_total > 0.0:
            hierarchy.setdefault(macro, {}).setdefault(category, []).append({
                "description": description,
                "currency": currency,
                "total": raw_total,
                "count": count,
                "source_files": (row["source_files"] or "").split(",") if row["source_files"] else [],
            })
            if row["source_files"]:
                source_names.update(row["source_files"].split(","))

    macro_totals = [
        {"macro_group": macro, "currency": currency, "total": round(total, 2), "count": counts[(macro, currency)]}
        for (macro, currency), total in sorted(totals.items(), key=lambda item: item[1], reverse=True)
        if round(total, 2) > 0.0
    ]

    if not macro_totals:
        period_label = f" in {month}" if month else ""
        answer = f"I couldn't find eligible TDC charges to review{period_label}."
        return {
            "reply": answer,
            "answer": answer,
            "query": original_query,
            "route": "spend_review",
            "filters_applied": {"account_type": "tdc", "month": month},
            "sources": [],
            "supporting_data": {"hierarchy": [], "totals_by_macro_group": []},
        }

    first_items = []
    for macro, categories in hierarchy.items():
        for category, items in categories.items():
            for item in items:
                if macro == "10% Leisure & Others":
                    first_items.append((item["total"], macro, category, item))
    first_items.sort(reverse=True, key=lambda entry: entry[0])

    period_label = f" for {month}" if month else " across the stored TDC statements"
    macro_labels = [
        f"{row['macro_group']} — {row['currency']} {row['total']:,.2f}"
        for row in macro_totals[:4]
    ]
    answer = f"I found spending worth reviewing{period_label}. Start with the big groups: " + "; ".join(macro_labels) + "."

    unidentified_count = sum(
        len(items)
        for categories in hierarchy.values()
        for category, items in categories.items()
        if category in {"Other/Uncategorized", "Unknown"}
    )
    answer += f" I highlighted {unidentified_count} unidentified item groups that could affect the monthly budget."

    sources = sorted(source_names)
    review_candidates = []
    seen_candidates = set()
    for macro, categories in hierarchy.items():
        for category, items in categories.items():
            for item in items:
                unidentified = category in {"Other/Uncategorized", "Unknown"}
                discretionary = macro == "10% Leisure & Others"
                if not unidentified and not discretionary:
                    continue
                key = (item["currency"], item["description"])
                if key in seen_candidates:
                    continue
                seen_candidates.add(key)
                review_candidates.append({
                    "description": item["description"],
                    "macro_group": macro,
                    "category": category,
                    "currency": item["currency"],
                    "total": item["total"],
                    "count": item["count"],
                    "unidentified": unidentified,
                    "discretionary": discretionary,
                    "source_files": item["source_files"],
                })

    review_candidates.sort(key=lambda item: (not item["unidentified"], -item["total"]))

    return {
        "reply": answer,
        "answer": answer,
        "query": original_query,
        "route": "spend_review",
        "filters_applied": {"account_type": "tdc", "month": month},
        "sources": sources,
        "supporting_data": {
            "hierarchy": hierarchy,
            "totals_by_macro_group": macro_totals,
            "review_candidates": review_candidates,
        },
        "review_level": "macro_group->category->description",
    }
