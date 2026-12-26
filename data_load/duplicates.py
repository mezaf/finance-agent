"""
data_load/duplicates.py — Card movements stored twice from different files (INT-001 c7).

The same card bill can be read slightly differently from two files (wording, closing date,
card network), so the exact key used at intake does not recognize the second copy.

Certain duplicates are removed after every load and can be restored. Unclear ones are only
listed. Movements inside one file are never compared with each other, so repeated purchases
stay; installments of different months stay too.
"""

from __future__ import annotations

import datetime
import re
import sqlite3
from collections import defaultdict
from difflib import SequenceMatcher

from data_load.transfers import _CARD_PAYMENT_CREDIT_RE, _fold, _is_refund_text, _network
from db import db

SAME_BILL_OVERLAP = 0.8  # share of the smaller copy found in the other one
SAME_BILL_MAX_CLOSE_DAYS = 10
SIMILAR_TEXT = 0.6
_INSTALLMENT_RE = re.compile(r"(?<!\d)(\d{1,2})\s*/\s*(\d{1,2})(?!\s*/?\d)")


def _installment(row) -> tuple[int, int] | None:
    match = _INSTALLMENT_RE.search(str(row["installment"] or "")) or _INSTALLMENT_RE.search(
        row["description"]
    )
    return (int(match[1]), int(match[2])) if match else None


def _similarity(a: dict, b: dict) -> float:
    if not a["words"] or not b["words"]:
        return 0.0
    if a["words"] <= b["words"] or b["words"] <= a["words"]:
        return 1.0
    return SequenceMatcher(None, a["text"], b["text"]).ratio()


def _close_gap(a: dict, b: dict) -> int | None:
    try:
        return abs((
            datetime.date.fromisoformat(a["close"]) - datetime.date.fromisoformat(b["close"])
        ).days)
    except (TypeError, ValueError):
        return None


def _load_copies(conn: sqlite3.Connection) -> list[dict]:
    """Card movements grouped by file and card, the best copy to keep first."""
    copies: dict[tuple, dict] = {}
    for raw in conn.execute(
        """
        SELECT t.*, e.id AS event_id FROM transactions t
        LEFT JOIN investment_events e ON e.linked_transaction_id = t.id
        WHERE t.account_type = 'tdc' AND t.source_file_id != 'manual'
          AND t.duplicate_key IS NOT NULL
        ORDER BY t.id
        """
    ):
        row = dict(raw)
        folded = _fold(row["description"])
        row["installment_no"] = _installment(row)
        row["words"] = frozenset(re.findall(r"[a-z0-9]+", folded))
        row["text"] = " ".join(re.findall(r"[a-z0-9]+", folded))
        row["is_payment"] = (
            row["amount"] > 0
            and bool(_CARD_PAYMENT_CREDIT_RE.search(folded))
            and not _is_refund_text(row["description"], row["normalized_merchant"] or "")
        )
        copy = copies.setdefault(
            (row["source_file_id"], row["account_id"]),
            {
                "file": row["source_file_id"], "bank": row["bank"], "close": row["close_date"],
                "network": _network(_fold(row["card_network"])), "first_id": row["id"], "rows": [],
            },
        )
        copy["rows"].append(row)
    return sorted(copies.values(), key=lambda c: (c["network"] is None, c["first_id"]))


def _pair_rows(first: list[dict], second: list[dict], exceptions: set) -> list[tuple]:
    """One-to-one pairs with the same date, currency, and amount; closest wording first."""
    by_key: dict[tuple, list[dict]] = defaultdict(list)
    for row in second:
        by_key[(row["date"], row["currency"], round(row["amount"] * 100))].append(row)
    options = []
    for a in first:
        for b in by_key.get((a["date"], a["currency"], round(a["amount"] * 100)), ()):
            if a["installment_no"] and b["installment_no"] and a["installment_no"] != b["installment_no"]:
                continue
            if frozenset((a["duplicate_key"], b["duplicate_key"])) in exceptions:
                continue
            options.append((-_similarity(a, b), a["id"], b["id"], a, b))
    used: set[int] = set()
    pairs = []
    for score, a_id, b_id, a, b in sorted(options, key=lambda o: o[:3]):
        if a_id in used or b_id in used:
            continue
        used |= {a_id, b_id}
        pairs.append((a, b, -score))
    return pairs


def _user_choice(row: dict) -> tuple:
    return (row["category"], row["macro_group"], row["flow_type"], row["excluded_from_budget"])


def _conflicting_choices(keep: dict, extra: dict) -> bool:
    return bool(
        (keep["event_id"] and extra["event_id"])
        or (
            keep["manual_override"] and extra["manual_override"]
            and _user_choice(keep) != _user_choice(extra)
        )
    )


def find_duplicates(conn: sqlite3.Connection) -> dict[str, list[tuple[dict, dict]]]:
    """Return {"certain": [(keep, extra)], "unclear": [(keep, extra)]} without changing data."""
    copies = _load_copies(conn)
    exceptions = db.list_duplicate_exceptions(conn)
    certain: list[tuple[dict, dict]] = []
    unclear: list[tuple[dict, dict]] = []
    gone: set[int] = set()

    for index, keep in enumerate(copies):
        for other in copies[index + 1:]:
            if keep["bank"] != other["bank"] or keep["file"] == other["file"]:
                continue
            if keep["network"] and other["network"] and keep["network"] != other["network"]:
                continue
            first = [r for r in keep["rows"] if r["id"] not in gone]
            second = [r for r in other["rows"] if r["id"] not in gone]
            pairs = _pair_rows(first, second, exceptions)
            if not pairs:
                continue
            gap = _close_gap(keep, other)
            same_bill = (gap is None or gap <= SAME_BILL_MAX_CLOSE_DAYS) and len(
                pairs
            ) >= SAME_BILL_OVERLAP * min(len(first), len(second))
            for a, b, similarity in pairs:
                alike = similarity >= SIMILAR_TEXT
                # One payment can only happen once, whichever bill prints it
                is_payment = (
                    a["is_payment"] and b["is_payment"] and keep["network"] == other["network"]
                )
                if (same_bill and alike or is_payment) and not _conflicting_choices(a, b):
                    certain.append((a, b))
                    gone.add(b["id"])
                elif same_bill or alike:
                    unclear.append((a, b))
    return {
        "certain": certain,
        "unclear": [(a, b) for a, b in unclear if not {a["id"], b["id"]} & gone],
    }


def clean_duplicates(conn: sqlite3.Connection) -> int:
    """Remove certain duplicates, keeping the user's own changes. Joins the caller's transaction."""
    found = find_duplicates(conn)["certain"]
    for keep, extra in found:
        db.remove_duplicate_transaction(conn, extra["id"], keep["id"])
    if found:
        _drop_repeated_forecasts(conn, found)
    return len(found)


def _drop_repeated_forecasts(conn: sqlite3.Connection, found: list[tuple[dict, dict]]) -> None:
    """A removed copy of a bill must not forecast the same upcoming installments again."""
    for keep_file, keep_account, extra_file, extra_account in {
        (k["source_file_id"], k["account_id"], e["source_file_id"], e["account_id"])
        for k, e in found
    }:
        if conn.execute(
            "SELECT 1 FROM transactions WHERE source_file_id = ? AND account_id = ?",
            (extra_file, extra_account),
        ).fetchone():
            continue
        kept = conn.execute(
            "SELECT 1 FROM upcoming_installments WHERE source_file_id = ? AND account_id = ?",
            (keep_file, keep_account),
        ).fetchone()
        if kept:
            conn.execute(
                "DELETE FROM upcoming_installments WHERE source_file_id = ? AND account_id = ?",
                (extra_file, extra_account),
            )
        else:
            conn.execute(
                "UPDATE OR IGNORE upcoming_installments SET account_id = ? "
                "WHERE source_file_id = ? AND account_id = ?",
                (keep_account, extra_file, extra_account),
            )
