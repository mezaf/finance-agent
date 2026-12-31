"""
data_load/transfers.py — Own-transfer and card-payment detection across statements (INT-001 c4).

Works on stored movements, so results do not depend on which file was loaded first.
Every run starts from each row's original classification and recomputes the outcome;
rows with manual_override = 1 are never reclassified (INV-08). Equal amounts alone
never create a pair: unclear matches are flagged for Triage instead (INV-05).
"""

from __future__ import annotations

import datetime
import re
import sqlite3
import unicodedata
from collections import defaultdict

from data_load.categorize import (
    BANK_DEPOSIT_ACCOUNT_TYPES,
    BANK_INCOME_ACCOUNT_TYPES,
    _is_bank_card_payment_debit,
    _is_refund_text,
    is_card_payment_credit,
)
from db import db

OWN_TRANSFER_MAX_DAYS = 3
CARD_PAYMENT_MAX_DAYS = 7
_UNCATEGORIZED = "Other/Uncategorized"

_TRANSFER_TEXT_RE = re.compile(
    r"\b(?:transf\w*|trf|debin|credin|cbu|cvu|(?:credito|debito)\s+inmediato)\b"
)
_NOT_PRINCIPAL_RE = re.compile(
    r"\b(?:comision(?:es)?|com|impuestos?|imp|ley\s+25\.?413|iva|iibb|sellos|percepcion|"
    r"interes(?:es)?|haberes|sueldos?|jubilacion|aguinaldo)\b"
)
_CARD_PAYMENT_CREDIT_RE = re.compile(r"\b(?:pago|acreditacion)\b")
_NETWORKS = {"visa": "visa", "master": "master", "mastercard": "master", "amex": "amex"}


def _fold(text: object) -> str:
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def matches_owner_identity(description: str, identities: list[dict]) -> bool:
    """Return True when a description contains one of the user's own names or account IDs."""
    folded = _fold(description)
    words = " ".join(re.findall(r"[a-z0-9]+", folded))
    for identity in identities:
        kind, value = identity["kind"], identity["normalized"]
        if kind == "name":
            tokens = value.split()
            # Banks print either "JUAN PEREZ" or "PEREZ JUAN"
            rotations = (" ".join(tokens[i:] + tokens[:i]) for i in range(len(tokens)))
            if any(f" {name} " in f" {words} " for name in rotations):
                return True
        elif kind == "alias":
            if re.search(rf"(?<![\w.\-]){re.escape(value)}(?![\w\-]|\.\w)", folded):
                return True
        elif re.search(r"(?<!\d)" + r"[\s.\-]?".join(value) + r"(?!\d)", folded):
            return True
    return False


def _reads_as_transfer(row) -> bool:
    text = _fold(row["description"])
    return bool(
        _TRANSFER_TEXT_RE.search(text)
        and not _NOT_PRINCIPAL_RE.search(text)
        and not _is_refund_text(row["description"], row["normalized_merchant"] or "")
    )


def triage_group(row) -> str:
    """
    Triage list for a movement waiting for review (INT-001 c5).

    "spending" helps find where the money goes. "other" holds income, investment moves, and
    everything that reads as a transfer, including transfers to other people.
    """
    if row["transfer_candidate"] or row["flow_type"] not in ("expense", "refund"):
        return "other"
    account_type = (row["account_type"] or "").strip().lower()
    return "other" if account_type in BANK_INCOME_ACCOUNT_TYPES and _reads_as_transfer(row) else "spending"


def _has_iso_date(row: sqlite3.Row) -> bool:
    try:
        datetime.date.fromisoformat(str(row["date"])[:10])
        return True
    except ValueError:
        return False


class _Movement:
    """A stored transaction with its original classification restored."""

    def __init__(self, row: sqlite3.Row, identities: list[dict]):
        self.row = row
        self.id = int(row["id"])
        self.manual = bool(row["manual_override"])
        self.base_flow = (
            row["flow_type"]
            if self.manual
            else (row["pre_transfer_flow_type"] or row["flow_type"])
        )
        self.amount = float(row["amount"])
        self.date = datetime.date.fromisoformat(str(row["date"])[:10])
        self.text = _fold(row["description"])
        self.account_type = (row["account_type"] or "").strip().lower()
        self.uncategorized = row["category"] == _UNCATEGORIZED
        self.is_refund = _is_refund_text(row["description"], row["normalized_merchant"] or "")
        self.reads_as_transfer = _reads_as_transfer(row)
        # "Known" rows are transfers on their own evidence, without needing a pair
        self.known = self.base_flow == "transfer" or (
            not self.manual
            and self.account_type in BANK_INCOME_ACCOUNT_TYPES
            and self.uncategorized
            and self.reads_as_transfer
            and matches_owner_identity(row["description"], identities)
        )
        self.pair_id: int | None = None
        self.possible = False

    @property
    def sort_key(self) -> tuple:
        # Independent of load order, unlike the row ID
        return (self.date, self.row["duplicate_key"] or "", self.id)

    @property
    def open_to_pairing(self) -> bool:
        """Unknown rows may join a pair only if nothing else already explains them."""
        return self.known or (not self.manual and self.uncategorized)


def _network(text: str) -> str | None:
    found = {_NETWORKS[w] for w in re.findall(r"[a-z]+", text) if w in _NETWORKS}
    return found.pop() if len(found) == 1 else None


def _is_card_debit(m: _Movement) -> bool:
    """A bank debit that is, or could be, a credit card payment."""
    if m.account_type not in BANK_DEPOSIT_ACCOUNT_TYPES or m.amount >= 0:
        return False
    if not m.open_to_pairing or m.is_refund:
        return False
    if _is_bank_card_payment_debit(
        m.row["description"],
        m.row["normalized_merchant"] or "",
        amount=m.amount,
        account_type=m.account_type,
        matched_category=m.row["category"],
    ):
        return True
    return not _TRANSFER_TEXT_RE.search(m.text) and not _NOT_PRINCIPAL_RE.search(m.text)


def _is_card_credit(m: _Movement) -> bool:
    return (
        m.account_type == "tdc"
        and m.amount > 0
        and not m.is_refund
        and m.open_to_pairing
        and (m.known or bool(_CARD_PAYMENT_CREDIT_RE.search(m.text)))
    )


def _same_money(a: _Movement, b: _Movement, max_days: int) -> bool:
    return (
        a.row["currency"] == b.row["currency"]
        and round(abs(a.amount + b.amount), 2) <= 0.01
        and abs((a.date - b.date).days) <= max_days
    )


def _card_edge(debit: _Movement, credit: _Movement) -> bool:
    if debit.row["bank"] != credit.row["bank"]:
        return False
    named, card = _network(debit.text), _network(_fold(credit.row["card_network"]))
    if named and card and named != card:
        return False
    return _same_money(debit, credit, CARD_PAYMENT_MAX_DAYS)


def _may_involve_broker(m: _Movement) -> bool:
    """A bank movement tagged as an investment can be the other side of a broker receipt."""
    return (
        not m.manual
        and m.base_flow == "investment_move"
        and m.account_type in BANK_INCOME_ACCOUNT_TYPES
    )


def _own_transfer_edge(out: _Movement, into: _Movement) -> bool:
    brokers = (out.account_type == "broker") + (into.account_type == "broker")
    if brokers != 1 and (brokers or _may_involve_broker(out) or _may_involve_broker(into)):
        return False
    return out.row["account_id"] != into.row["account_id"] and _same_money(
        out, into, OWN_TRANSFER_MAX_DAYS
    )


def _resolve_pairs(debits: list[_Movement], credits: list[_Movement], is_edge) -> None:
    """Pair movements one-to-one; flag every member of an unclear group as possible."""
    by_amount: dict[tuple, list[_Movement]] = defaultdict(list)
    for credit in credits:
        by_amount[(credit.row["currency"], round(credit.amount * 100))].append(credit)

    links: dict[int, set[int]] = defaultdict(set)
    nodes: dict[int, _Movement] = {}
    for debit in debits:
        cents = round(-debit.amount * 100)
        for near in (cents - 1, cents, cents + 1):
            for credit in by_amount.get((debit.row["currency"], near), ()):
                if is_edge(debit, credit):
                    links[debit.id].add(credit.id)
                    links[credit.id].add(debit.id)
                    nodes[debit.id], nodes[credit.id] = debit, credit

    def pair(a: _Movement, b: _Movement) -> None:
        a.pair_id, b.pair_id = b.id, a.id
        for node in (a, b):
            for other in links.pop(node.id, set()):
                links[other].discard(node.id)

    # 1. Both sides are already transfers: linking them changes no classification,
    #    so the closest dates win.
    known_edges = sorted(
        (
            (nodes[a], nodes[b])
            for a in links
            for b in links[a]
            if nodes[a].amount < 0 and nodes[a].known and nodes[b].known
        ),
        key=lambda e: (abs((e[0].date - e[1].date).days), e[0].sort_key, e[1].sort_key),
    )
    for a, b in known_edges:
        if a.pair_id is None and b.pair_id is None:
            pair(a, b)

    # 2. A known transfer with a single possible counterpart identifies it.
    while True:
        certain = []
        for node_id in links:
            node = nodes[node_id]
            if not node.known or len(links[node_id]) != 1:
                continue
            other = nodes[next(iter(links[node_id]))]
            if sum(nodes[n].known for n in links[other.id]) == 1:
                certain.append((node, other))
        if not certain:
            break
        for node, other in certain:
            pair(node, other)

    # 3. Otherwise pair only when each side is the other's sole candidate.
    for node_id in [n for n in links if links[n]]:
        node = nodes[node_id]
        if node.pair_id is not None:
            continue
        other = nodes[next(iter(links[node_id]))]
        if len(links[node_id]) == 1 and len(links[other.id]) == 1:
            pair(node, other)
    for node_id, others in links.items():
        if others:
            nodes[node_id].possible = True


def _mark_card_payment_credits(conn: sqlite3.Connection) -> None:
    """Card payments already stored before this rule become neutral (INT-004 c2)."""
    rows = conn.execute(
        """
        SELECT id, description, normalized_merchant, amount, account_type, category,
               flow_type, excluded_from_budget
        FROM transactions
        WHERE account_type = 'tdc' AND amount > 0 AND COALESCE(manual_override, 0) = 0
        """
    ).fetchall()
    for r in rows:
        if not is_card_payment_credit(
            r["description"],
            r["normalized_merchant"] or "",
            amount=r["amount"],
            account_type=r["account_type"],
        ):
            continue
        if (r["category"], r["flow_type"], r["excluded_from_budget"]) == ("Payment", "transfer", 1):
            continue
        conn.execute(
            """
            UPDATE transactions
            SET category = 'Payment', macro_group = 'Outside Budget',
                flow_type = 'transfer', excluded_from_budget = 1
            WHERE id = ?
            """,
            (r["id"],),
        )


def reconcile_transfers(conn: sqlite3.Connection) -> dict:
    """
    Recompute own transfers, same-bank card payments and card payment credits over all
    stored movements, in one transaction. Returns counts of linked pairs, movements
    flagged for Triage, and rows changed.
    """
    already_in_tx = conn.in_transaction
    if not already_in_tx:
        conn.execute("BEGIN TRANSACTION")
    try:
        _mark_card_payment_credits(conn)
        result = _reconcile_stored_movements(conn)
        if not already_in_tx:
            conn.commit()
    except Exception:
        if not already_in_tx:
            conn.rollback()
        raise
    return result


def _reconcile_stored_movements(conn: sqlite3.Connection) -> dict:
    identities = db.list_owner_identities(conn)
    rows = conn.execute("SELECT * FROM transactions ORDER BY id").fetchall()
    movements = [_Movement(row, identities) for row in rows if _has_iso_date(row)]

    _resolve_pairs(
        [m for m in movements if _is_card_debit(m)],
        [m for m in movements if _is_card_credit(m)],
        _card_edge,
    )
    own = [
        m
        for m in movements
        if m.pair_id is None
        and not m.possible
        and (
            (m.account_type == "broker" and m.known)
            or _may_involve_broker(m)
            or (
                m.account_type in BANK_INCOME_ACCOUNT_TYPES
                and m.open_to_pairing
                and (m.reads_as_transfer or (m.manual and m.known))
            )
        )
    ]
    _resolve_pairs(
        [m for m in own if m.amount < 0], [m for m in own if m.amount > 0], _own_transfer_edge
    )

    changed = 0
    for m in movements:
        is_transfer = m.known or m.pair_id is not None
        flow = "transfer" if is_transfer and not m.manual else m.base_flow
        state = {
            "flow_type": flow,
            "pre_transfer_flow_type": m.base_flow if flow != m.base_flow else None,
            "transfer_pair_id": m.pair_id,
            "transfer_candidate": m.possible and not is_transfer and not m.manual,
        }
        if all(
            m.row[key] == (int(value) if isinstance(value, bool) else value)
            for key, value in state.items()
        ):
            continue
        db.update_transfer_state(conn, m.id, **state)
        changed += 1

    return {
        "pairs": sum(m.pair_id is not None for m in movements) // 2,
        "possible": sum(m.possible and not m.known and not m.manual for m in movements),
        "changed": changed,
    }


def restore_original_flow_types(conn: sqlite3.Connection) -> None:
    """Undo automatic transfer tags so category rules evaluate the original rows."""
    rows = conn.execute(
        "SELECT id, pre_transfer_flow_type FROM transactions "
        "WHERE pre_transfer_flow_type IS NOT NULL AND manual_override = 0"
    ).fetchall()
    for row in rows:
        db.update_transfer_state(
            conn,
            int(row["id"]),
            flow_type=row["pre_transfer_flow_type"],
            pre_transfer_flow_type=None,
            transfer_pair_id=None,
            transfer_candidate=False,
        )
