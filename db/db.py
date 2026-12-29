"""
db.py — Task 4: Database Write & Persistence layer (SQLite + sqlite-vec).

Provides CWD-independent database resolution, versioned schema migrations
(PRAGMA user_version), atomic database persistence with statement-scoped
lossless deduplication, vector upserts, and CRUD helpers for downstream modules.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import struct
import unicodedata
import uuid
from collections import Counter, defaultdict, deque
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = os.environ.get("FINANCE_DB_PATH") or str(PROJECT_ROOT / "finance.db")
EMBEDDING_DIM = 384
SCHEMA_VERSION = 20

VALID_FLOW_TYPES = ("expense", "income", "refund", "transfer", "investment_move")
VALID_MATCH_TYPES = ("regex", "keyword", "merchant")
VALID_ASSET_CLASSES = ("liquid", "investment", "liability")
VALID_ACCOUNT_TYPES = {
    "account",
    "checking",
    "savings",
    "wallet",
    "tdc",
    "broker",
    "cash",
    "crypto",
    "loan",
}
VALID_ACCOUNT_CURRENCIES = {"ARS", "USD", "MULTI"}
VALID_BALANCE_SOURCES = {"statement", "manual"}
VALID_BUDGET_SCOPE_TYPES = {"macro_group", "category"}
VALID_CURRENCIES = {"ARS", "USD"}
VALID_DEBT_TYPES = {"uva_loan", "personal_loan", "other"}
VALID_PRINCIPAL_UNITS = {"ARS", "USD", "UVA"}
VALID_IDENTITY_KINDS = ("name", "cuit", "cbu", "alias")
VALID_LEAKAGE_ACK_STATUSES = ("expected", "dismissed", "resolved")
VALID_VEHICLE_TYPES = ("stock", "bond", "retirement", "real_estate", "fund_deposit")
VALID_LIQUIDITY_TIERS = ("market_liquid", "long_term_locked", "illiquid_equity")
VALID_JURISDICTIONS = ("onshore", "offshore")
VALID_INVESTMENT_EVENT_TYPES = (
    "contribution",
    "withdrawal",
    "dividend_coupon",
    "valuation",
    "capex",
    "fee",
)
VALID_COUPON_FREQUENCIES = (
    "monthly",
    "quarterly",
    "semiannual",
    "annual",
    "at_maturity",
)
VALID_RECURRING_FREQUENCIES = ("monthly", "quarterly", "annual")

_INVESTMENT_WORDS = (
    r"plazo\s+fijo|fci|fondo\s+comun|balanz|invercap|bull\s+market|invertir\s*online|iol|"
    r"broker|cedear|caucion|bonos"
)

# Costs and yields that mention a broker or fund are not principal (INT-003 c2). No flow_type:
# the sign decides between expense and income.
_INVESTMENT_EXCEPTION_RULES: list[tuple[str, str, str, str, str | None, int]] = [
    (
        rf"^(?=.*\b(?:{_INVESTMENT_WORDS})\b)(?=.*\b(?:comisi[oó]n(?:es)?|arancel(?:es)?|custodia|"
        r"mantenimiento|impuestos?|imp|iva|sellos|percepci[oó]n|retenci[oó]n|ley\s+25\.?413)\b)",
        "regex",
        "Taxes/Fees",
        "70% Needs/Fixed Pays",
        None,
        65,
    ),
    # A credit that also mentions principal is mixed, so it stays an investment move
    (
        rf"^(?=.*\b(?:{_INVESTMENT_WORDS})\b)(?!.*(?:(?<!balanz )\bcapital|\brescate|\bvencimiento|"
        r"\bvto|\bcancelaci[oó]n|\bsuscripci[oó]n|\bconstituci[oó]n)\b)"
        r"(?=.*\b(?:inter[eé]s(?:es)?|dividendos?|cup[oó]n(?:es)?)\b)",
        "regex",
        "Investment",
        "20% Savings & Invest",
        None,
        66,
    ),
]

# Lines of the monthly overview (INT-003 c3). They run before the generic insurance rule.
_OVERVIEW_RULES: list[tuple[str, str, str, str, str | None, int]] = [
    (r"\bdebito\s+cuota\b", "regex", "House Loan", "70% Needs/Fixed Pays", None, 36),
    (r"\bzurich\b", "regex", "Retirement & Life Insurance", "20% Savings & Invest", None, 43),
    (
        r"\b(toyota\s+plan|plan\s+(de\s+ahorro\s+)?toyota)\b",
        "regex",
        "Car Plan",
        "20% Savings & Invest",
        None,
        44,
    ),
]

DEFAULT_CATEGORY_RULES: list[tuple[str, str, str, str, str | None, int]] = [
    # (pattern, match_type, category, macro_group, flow_type, priority)
    # 1. Food Delivery — ALWAYS 10% Leisure & Others (highest priority)
    (
        r"\b(rappi|pedidos\s*ya|uber\s*eats)\b",
        "regex",
        "Food Delivery",
        "10% Leisure & Others",
        None,
        10,
    ),
    # 2. Credit card payments & owned-account transfers (INV-03)
    (
        r"\b(su\s+pago|tu\s+pago|pago\s+(de\s+)?tarjeta|pago\s+(visa|master(card)?|amex)|debito\s+(automatico\s+)?tarjeta|cr\.?\s*rg)\b",
        "regex",
        "Other/Uncategorized",
        "10% Leisure & Others",
        "transfer",
        20,
    ),
    (
        r"\btransferencia\s+(entre\s+cuentas|(?:a|de|desde|hacia)\s+(?:cuenta|caja\s+de\s+ahorro|cta\.?)\s+propia)\b",
        "regex",
        "Other/Uncategorized",
        "10% Leisure & Others",
        "transfer",
        21,
    ),
    # 3. 70% Needs/Fixed Pays
    (
        r"\b(edenor|edesur|metrogas|aysa|abl|telecom|movistar|claro|tuenti|fibertel|telecentro|personal\s+(flow|pay|movil|fibertel)|axion|ypf|shell)\b",
        "regex",
        "Utilities",
        "70% Needs/Fixed Pays",
        None,
        30,
    ),
    (
        r"\b(alquiler|expensas|inmobiliaria|consorcio)\b",
        "regex",
        "Housing/Rent",
        "70% Needs/Fixed Pays",
        None,
        35,
    ),
    (
        r"\b(farmacity|farmacia|osde|swiss\s+medical|galeno|omint|medife|hospital|clinica|sanatorio)\b",
        "regex",
        "Health",
        "70% Needs/Fixed Pays",
        None,
        40,
    ),
    (
        r"\b(seguros?|la\s+caja|sancor|allianz|mapfre|federacion\s+patronal|rivadavia\s+seguros|zurich)\b",
        "regex",
        "Insurance",
        "70% Needs/Fixed Pays",
        None,
        45,
    ),
    (
        r"\b(afip|arca|arba|agip|impuesto\s+de\s+sellos|imp\.?\s*pais|percepcion\s+rg|comision\s+mantenimiento|mantenimiento\s+de\s+cuenta|intereses\s+financiacion)\b",
        "regex",
        "Taxes/Fees",
        "70% Needs/Fixed Pays",
        None,
        48,
    ),
    (
        r"\b(carrefour|coto|supermayorista|jumbo|disco|vea|dia\s+argentina|supermercado|chango\s*mas|makro|vital)\b",
        "regex",
        "Supermarket",
        "70% Needs/Fixed Pays",
        None,
        50,
    ),
    # 4. 10% Leisure & Others — Streaming
    (
        r"(?:\b(?:netflix|spotify|hbo|disney|youtube|paramount|directv|cablevision\s+flow|flow\s+(?:tv|app|streaming)|star\s*plus|prime\s*video|apple\.com/bill)\b|(?<!\w)star\s*\+(?!\w))",
        "regex",
        "Streaming",
        "10% Leisure & Others",
        None,
        60,
    ),
    *_OVERVIEW_RULES,
    # 5. 20% Savings & Invest — principal moves are neither spending nor income
    *_INVESTMENT_EXCEPTION_RULES,
    (
        r"\b(plazo\s+fijo|fci|fondo\s+comun)\b",
        "regex",
        "Savings",
        "20% Savings & Invest",
        "investment_move",
        70,
    ),
    (
        r"\b(balanz|invercap|bull\s+market|invertir\s*online|iol|broker|cedear|caucion|bonos)\b",
        "regex",
        "Investment",
        "20% Savings & Invest",
        "investment_move",
        75,
    ),
    # 6. 10% Leisure & Others — Leisure
    (
        r"\b(cine|cinemark|hoyts|restaurant(e)?|resto|cerveceria|steam|playstation|kahwa|mi\s*gusto|patisserie|tienda\s+de\s+cafe|mc\s*donalds|burger\s+king|starbucks|cafeteria|violetas|google\s+(play|one|store))\b",
        "regex",
        "Leisure",
        "10% Leisure & Others",
        None,
        80,
    ),
]


def get_db_path(db_path: str | None = None) -> str:
    """Resolve database path from explicit override or current module DB_PATH."""
    if db_path is not None:
        return str(db_path)
    return DB_PATH


def transaction_duplicate_key(
    txn: dict,
    occurrence_index: int = 0,
    account_id: int | None = None,
) -> str:
    """
    Natural deduplication key for a transaction within a statement (INV-06).

    With account_id, the key is scoped to the owning account and currency so equal
    movements in different accounts are both kept. Without it, returns the legacy
    pre-v9 format, which only schema migrations should rely on.
    occurrence_index > 0 distinguishes identical same-day rows in one statement.
    """
    if occurrence_index < 0:
        raise ValueError("occurrence_index must be >= 0")

    if account_id is None:
        parts = [
            str(txn.get("close_date") or ""),
            str(txn["date"]),
            str(txn["description"]),
            str(txn["amount"]),
        ]
    else:
        parts = ["v9", str(int(account_id)), *_movement_signature(txn)]
    if occurrence_index > 0:
        parts.append(str(occurrence_index))
    raw = "\x1f".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _movement_signature(txn) -> tuple[str, str, str, str, str]:
    """Account-independent identity of a movement: (currency, close_date, date, description, amount)."""
    return (
        str(txn["currency"] or "ARS").strip().upper(),
        str(txn["close_date"] or ""),
        str(txn["date"]),
        str(txn["description"]),
        f"{float(txn['amount']):.2f}",
    )


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with sqlite-vec loaded when available."""
    resolved_path = get_db_path(db_path)
    conn = sqlite3.connect(resolved_path)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        import sqlite_vec

        conn.enable_load_extension(True)
        try:
            sqlite_vec.load(conn)
        finally:
            conn.enable_load_extension(False)
    except Exception:
        pass
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def fresh_connection(db_path: str | None = None):
    """Guarantees a fresh connection per operation that is closed afterwards."""
    conn = get_connection(db_path)
    try:
        yield conn
    finally:
        conn.close()


def _infer_asset_class(account_type: str) -> str:
    normalized = (account_type or "").strip().lower()
    if normalized in ("tdc", "loan"):
        return "liability"
    if normalized in ("broker", "crypto"):
        return "investment"
    return "liquid"


def _default_account_name(bank: str, account_type: str, card_network: str | None) -> str:
    bank_label = (bank or "unknown").strip().upper()
    if card_network:
        return f"{bank_label} {card_network.strip().title()}"
    return f"{bank_label} {(account_type or 'account').strip().title()}"


def _is_vec0_table(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE name = 'transaction_vectors'"
    ).fetchone()
    if not row or not row["sql"]:
        return False
    return "USING VEC0" in row["sql"].upper()


def _migrate_v0_to_v1(conn: sqlite3.Connection) -> None:
    """Create core v1 tables and backfill/deduplicate legacy unversioned DBs."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS transactions (
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file_id        TEXT NOT NULL,
            file_name             TEXT NOT NULL,
            bank                  TEXT NOT NULL,
            account_type          TEXT NOT NULL,
            card_network          TEXT,
            close_date            TEXT,
            date                  TEXT NOT NULL,
            description           TEXT NOT NULL,
            amount                REAL NOT NULL,
            currency              TEXT NOT NULL DEFAULT 'ARS',
            installment           TEXT,
            category              TEXT NOT NULL,
            macro_group           TEXT NOT NULL,
            excluded_from_budget  INTEGER NOT NULL DEFAULT 0,
            duplicate_key         TEXT,
            created_at            TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS upcoming_installments (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            source_file_id TEXT NOT NULL,
            file_name      TEXT NOT NULL,
            bank           TEXT NOT NULL,
            month          TEXT NOT NULL,
            amount         REAL NOT NULL,
            created_at     TEXT DEFAULT (datetime('now'))
        )
    """)

    try:
        conn.execute(f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS transaction_vectors USING vec0(
                id INTEGER PRIMARY KEY,
                embedding FLOAT[{EMBEDDING_DIM}]
            )
        """)
    except Exception:
        # Fallback if vec0 is unsupported on local sqlite driver
        conn.execute("""
            CREATE TABLE IF NOT EXISTS transaction_vectors (
                id INTEGER PRIMARY KEY,
                embedding TEXT
            )
        """)

    existing_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()
    }
    if "duplicate_key" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN duplicate_key TEXT")

    backfill_rows = conn.execute("""
        SELECT id, close_date, date, description, amount
        FROM transactions
        WHERE duplicate_key IS NULL
    """).fetchall()
    for row in backfill_rows:
        txn = {
            "close_date": row["close_date"],
            "date": row["date"],
            "description": row["description"],
            "amount": row["amount"],
        }
        conn.execute(
            "UPDATE transactions SET duplicate_key = ? WHERE id = ?",
            (transaction_duplicate_key(txn), row["id"]),
        )

    existing_keys = conn.execute(
        "SELECT id, duplicate_key FROM transactions WHERE duplicate_key IS NOT NULL ORDER BY id"
    ).fetchall()
    seen_duplicate_keys: set[str] = set()
    duplicate_ids: list[int] = []
    for row in existing_keys:
        key = row["duplicate_key"]
        if key in seen_duplicate_keys:
            duplicate_ids.append(row["id"])
        else:
            seen_duplicate_keys.add(key)
    for duplicate_id in duplicate_ids:
        try:
            conn.execute("DELETE FROM transaction_vectors WHERE id = ?", (duplicate_id,))
        except Exception:
            pass
        conn.execute("DELETE FROM transactions WHERE id = ?", (duplicate_id,))

    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_transactions_duplicate_key
        ON transactions(duplicate_key)
        WHERE duplicate_key IS NOT NULL
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS processed_files (
            file_id      TEXT PRIMARY KEY,
            file_name    TEXT NOT NULL,
            bank         TEXT,
            processed_at TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS errors (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            file_name   TEXT,
            step        TEXT,
            message     TEXT,
            occurred_at TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("PRAGMA user_version = 1")


def _migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    """Add accounts, category_rules (seeded), and v2 transaction columns + backfill."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            name         TEXT NOT NULL,
            bank         TEXT NOT NULL,
            account_type TEXT NOT NULL,
            asset_class  TEXT NOT NULL DEFAULT 'liquid',
            card_network TEXT,
            currency     TEXT NOT NULL DEFAULT 'ARS',
            is_active    INTEGER NOT NULL DEFAULT 1,
            created_at   TEXT DEFAULT (datetime('now')),
            UNIQUE(bank, account_type, card_network, name)
        )
    """)

    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_accounts_identity
        ON accounts(bank, account_type, COALESCE(card_network, ''), name)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS category_rules (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            pattern     TEXT NOT NULL,
            match_type  TEXT NOT NULL DEFAULT 'regex'
                        CHECK(match_type IN ('regex', 'keyword', 'merchant')),
            category    TEXT NOT NULL,
            macro_group TEXT NOT NULL,
            flow_type   TEXT
                        CHECK(flow_type IS NULL OR flow_type IN ('expense', 'income', 'refund', 'transfer', 'investment_move')),
            priority    INTEGER NOT NULL DEFAULT 100,
            enabled     INTEGER NOT NULL DEFAULT 1,
            created_at  TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_category_rules_priority
        ON category_rules(enabled, priority, id)
    """)

    # Seed default rules idempotently ONLY when category_rules is empty
    rule_count = conn.execute("SELECT COUNT(*) FROM category_rules").fetchone()[0]
    if rule_count == 0:
        conn.executemany(
            """
            INSERT INTO category_rules (pattern, match_type, category, macro_group, flow_type, priority, enabled)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            DEFAULT_CATEGORY_RULES,
        )

    existing_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()
    }
    if "account_id" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN account_id INTEGER REFERENCES accounts(id)")
    if "normalized_merchant" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN normalized_merchant TEXT")
    if "flow_type" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN flow_type TEXT NOT NULL DEFAULT 'expense'")
    if "notes" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN notes TEXT")
    if "manual_override" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN manual_override INTEGER NOT NULL DEFAULT 0")

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_transactions_account_id
        ON transactions(account_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_transactions_flow_type
        ON transactions(flow_type)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_transactions_category
        ON transactions(category)
    """)

    # Backfill existing transactions once during v1 -> v2 migration
    conn.execute("""
        UPDATE transactions
        SET flow_type = CASE
            WHEN excluded_from_budget = 1 THEN 'transfer'
            WHEN excluded_from_budget = 0 AND amount > 0 THEN 'refund'
            ELSE 'expense'
        END
    """)

    conn.execute("""
        UPDATE transactions
        SET normalized_merchant = description
        WHERE normalized_merchant IS NULL
    """)

    unlinked_rows = conn.execute("""
        SELECT DISTINCT bank, account_type, card_network, currency
        FROM transactions
        WHERE account_id IS NULL
    """).fetchall()
    for row in unlinked_rows:
        account_id = get_or_create_account(
            conn,
            bank=row["bank"],
            account_type=row["account_type"],
            card_network=row["card_network"],
            currency=row["currency"] or "ARS",
        )
        conn.execute(
            """
            UPDATE transactions
            SET account_id = ?
            WHERE account_id IS NULL
              AND bank = ?
              AND account_type = ?
              AND card_network IS ?
              AND currency = ?
            """,
            (account_id, row["bank"], row["account_type"], row["card_network"], row["currency"] or "ARS"),
        )

    conn.execute("PRAGMA user_version = 2")


def _migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    """Add fx_rates, uva_rates, and upcoming_installments snapshot metadata + dedup."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS fx_rates (
            as_of_date           TEXT PRIMARY KEY,
            ars_per_usd_mep      REAL NOT NULL CHECK (ars_per_usd_mep > 0),
            ars_per_usd_official REAL CHECK (ars_per_usd_official IS NULL OR ars_per_usd_official > 0),
            note                 TEXT,
            updated_at           TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS uva_rates (
            as_of_date  TEXT PRIMARY KEY,
            ars_per_uva REAL NOT NULL CHECK (ars_per_uva > 0),
            note        TEXT,
            updated_at  TEXT DEFAULT (datetime('now'))
        )
    """)

    existing_columns = {
        row[1]
        for row in conn.execute("PRAGMA table_info(upcoming_installments)").fetchall()
    }
    if "account_id" not in existing_columns:
        conn.execute(
            "ALTER TABLE upcoming_installments ADD COLUMN account_id INTEGER REFERENCES accounts(id)"
        )
    if "statement_close_date" not in existing_columns:
        conn.execute(
            "ALTER TABLE upcoming_installments ADD COLUMN statement_close_date TEXT"
        )
    if "currency" not in existing_columns:
        conn.execute(
            "ALTER TABLE upcoming_installments ADD COLUMN currency TEXT NOT NULL DEFAULT 'ARS'"
        )

    # Backfill existing upcoming_installments once during v2 -> v3 migration
    conn.execute("""
        UPDATE upcoming_installments
        SET currency = 'ARS'
        WHERE currency IS NULL OR TRIM(currency) = ''
    """)

    conn.execute("""
        UPDATE upcoming_installments
        SET statement_close_date = COALESCE(
            (
                SELECT t.close_date
                FROM transactions t
                WHERE t.source_file_id = upcoming_installments.source_file_id
                  AND t.close_date IS NOT NULL
                  AND TRIM(t.close_date) != ''
                ORDER BY CASE WHEN LOWER(t.account_type) = 'tdc' THEN 0 ELSE 1 END, t.id ASC
                LIMIT 1
            ),
            date(created_at),
            ''
        )
        WHERE statement_close_date IS NULL
    """)

    conn.execute("""
        UPDATE upcoming_installments
        SET account_id = (
            SELECT t.account_id
            FROM transactions t
            WHERE t.source_file_id = upcoming_installments.source_file_id
              AND t.account_id IS NOT NULL
            ORDER BY CASE WHEN LOWER(t.account_type) = 'tdc' THEN 0 ELSE 1 END, t.id ASC
            LIMIT 1
        )
        WHERE account_id IS NULL
    """)

    orphan_installments = conn.execute("""
        SELECT DISTINCT bank, COALESCE(NULLIF(TRIM(currency), ''), 'ARS') AS currency
        FROM upcoming_installments
        WHERE account_id IS NULL
    """).fetchall()
    for row in orphan_installments:
        acct_id = get_or_create_account(
            conn,
            bank=row["bank"],
            account_type="tdc",
            card_network=None,
            currency=row["currency"],
        )
        conn.execute(
            """
            UPDATE upcoming_installments
            SET account_id = ?
            WHERE account_id IS NULL
              AND bank = ?
              AND COALESCE(NULLIF(TRIM(currency), ''), 'ARS') = ?
            """,
            (acct_id, row["bank"], row["currency"]),
        )

    # Deduplicate pre-existing snapshot rows keeping latest id
    conn.execute("""
        DELETE FROM upcoming_installments
        WHERE id NOT IN (
            SELECT MAX(id)
            FROM upcoming_installments
            GROUP BY bank, COALESCE(account_id, 0), COALESCE(statement_close_date, ''), month, currency
        )
    """)

    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS ux_upcoming_installments_snapshot
        ON upcoming_installments(
            bank,
            COALESCE(account_id, 0),
            COALESCE(statement_close_date, ''),
            month,
            currency
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_upcoming_installments_card_snapshot
        ON upcoming_installments(bank, account_id, statement_close_date)
    """)

    conn.execute("PRAGMA user_version = 3")


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    """Add budget_targets table and index for INT-003 20/70/10 budgeting."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS budget_targets (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            month         TEXT NOT NULL DEFAULT 'default',
            scope_type    TEXT NOT NULL CHECK (scope_type IN ('macro_group', 'category')),
            scope_name    TEXT NOT NULL,
            target_amount REAL NOT NULL CHECK (target_amount > 0),
            currency      TEXT NOT NULL DEFAULT 'ARS',
            updated_at    TEXT DEFAULT (datetime('now')),
            UNIQUE(month, scope_type, scope_name, currency)
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_budget_targets_month_scope
        ON budget_targets(month, scope_type, scope_name)
    """)

    conn.execute("PRAGMA user_version = 4")


def _migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    """Add debts and debt_payments tables and indexes for INT-004 debt & UVA monitoring."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS debts (
            id                     INTEGER PRIMARY KEY AUTOINCREMENT,
            name                   TEXT NOT NULL,
            lender                 TEXT NOT NULL,
            debt_type              TEXT NOT NULL DEFAULT 'personal_loan'
                                   CHECK (debt_type IN ('uva_loan', 'personal_loan', 'other')),
            is_uva_indexed         INTEGER NOT NULL DEFAULT 0,
            original_principal     REAL NOT NULL CHECK (original_principal > 0),
            principal_remaining    REAL NOT NULL CHECK (principal_remaining >= 0),
            principal_unit         TEXT NOT NULL DEFAULT 'ARS'
                                   CHECK (principal_unit IN ('ARS', 'USD', 'UVA')),
            interest_rate_tna      REAL NOT NULL DEFAULT 0 CHECK (interest_rate_tna >= 0),
            monthly_payment_units  REAL CHECK (monthly_payment_units IS NULL OR monthly_payment_units >= 0),
            remaining_installments INTEGER CHECK (remaining_installments IS NULL OR remaining_installments >= 0),
            start_date             TEXT,
            notes                  TEXT,
            is_active              INTEGER NOT NULL DEFAULT 1,
            updated_at             TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS debt_payments (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            debt_id                 INTEGER NOT NULL REFERENCES debts(id) ON DELETE CASCADE,
            payment_date            TEXT NOT NULL,
            amount_units            REAL NOT NULL CHECK (amount_units > 0),
            amount_currency         TEXT NOT NULL DEFAULT 'ARS'
                                    CHECK (amount_currency IN ('ARS', 'USD', 'UVA')),
            principal_reduced_units REAL CHECK (principal_reduced_units IS NULL OR principal_reduced_units >= 0),
            interest_paid_ars       REAL CHECK (interest_paid_ars IS NULL OR interest_paid_ars >= 0),
            uva_rate_used           REAL CHECK (uva_rate_used IS NULL OR uva_rate_used > 0),
            note                    TEXT,
            created_at              TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_debts_active_type
        ON debts(is_active, debt_type)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_debt_payments_debt_date
        ON debt_payments(debt_id, payment_date DESC)
    """)

    conn.execute("PRAGMA user_version = 5")


def _migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    """Add balance_snapshots table and index for INT-005 Net Worth tracking."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS balance_snapshots (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
            as_of_date TEXT NOT NULL,
            balance    REAL NOT NULL,
            currency   TEXT NOT NULL DEFAULT 'ARS' CHECK (currency IN ('ARS', 'USD')),
            source     TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('statement', 'manual')),
            note       TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(account_id, as_of_date, currency)
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_balance_snapshots_account_date
        ON balance_snapshots(account_id, as_of_date DESC, id DESC)
    """)

    conn.execute("""
        UPDATE accounts
        SET asset_class = CASE
            WHEN LOWER(account_type) IN ('tdc', 'loan') THEN 'liability'
            WHEN LOWER(account_type) IN ('broker', 'crypto') THEN 'investment'
            ELSE 'liquid'
        END
        WHERE asset_class IS NULL
           OR asset_class NOT IN ('liquid', 'investment', 'liability')
    """)

    conn.execute("PRAGMA user_version = 6")


def _migrate_v6_to_v7(conn: sqlite3.Connection) -> None:
    """Add leakage_acknowledgments table and index for INT-006 money leakage triage."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS leakage_acknowledgments (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            signal_type TEXT NOT NULL,
            fingerprint TEXT NOT NULL UNIQUE,
            status      TEXT NOT NULL CHECK (status IN ('expected', 'dismissed', 'resolved')),
            note        TEXT,
            updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_leakage_ack_type_status
        ON leakage_acknowledgments(signal_type, status)
    """)

    conn.execute("PRAGMA user_version = 7")


def _migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    """Add investments and investment_events tables and indexes for INT-008 wealth portfolio."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS investments (
            id                      INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id              INTEGER REFERENCES accounts(id) ON DELETE SET NULL,
            name                    TEXT NOT NULL,
            vehicle_type            TEXT NOT NULL CHECK (vehicle_type IN ('stock', 'bond', 'retirement', 'real_estate', 'fund_deposit')),
            liquidity_tier          TEXT NOT NULL CHECK (liquidity_tier IN ('market_liquid', 'long_term_locked', 'illiquid_equity')),
            jurisdiction            TEXT NOT NULL DEFAULT 'onshore' CHECK (jurisdiction IN ('onshore', 'offshore')),
            currency                TEXT NOT NULL DEFAULT 'USD' CHECK (currency IN ('ARS', 'USD')),
            ticker                  TEXT,
            custodian               TEXT,
            quantity                REAL,
            cost_basis              REAL NOT NULL DEFAULT 0.0 CHECK (cost_basis >= 0),
            current_value           REAL NOT NULL DEFAULT 0.0 CHECK (current_value >= 0),
            coupon_rate_pct         REAL,
            coupon_frequency        TEXT CHECK (coupon_frequency IS NULL OR coupon_frequency IN ('monthly', 'quarterly', 'semiannual', 'annual', 'at_maturity')),
            maturity_date           TEXT,
            next_payout_date        TEXT,
            recurring_target_amount REAL,
            recurring_frequency     TEXT CHECK (recurring_frequency IS NULL OR recurring_frequency IN ('monthly', 'quarterly', 'annual')),
            unlock_date             TEXT,
            annual_fee_pct          REAL,
            linked_debt_id          INTEGER REFERENCES debts(id) ON DELETE SET NULL,
            as_of_date              TEXT NOT NULL,
            notes                   TEXT,
            is_active               INTEGER NOT NULL DEFAULT 1,
            created_at              TEXT DEFAULT (datetime('now')),
            updated_at              TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS investment_events (
            id                    INTEGER PRIMARY KEY AUTOINCREMENT,
            investment_id         INTEGER NOT NULL REFERENCES investments(id) ON DELETE CASCADE,
            event_date            TEXT NOT NULL,
            event_type            TEXT NOT NULL CHECK (event_type IN ('contribution', 'withdrawal', 'dividend_coupon', 'valuation', 'capex', 'fee')),
            amount                REAL NOT NULL CHECK (amount >= 0),
            currency              TEXT NOT NULL CHECK (currency IN ('ARS', 'USD')),
            quantity_delta        REAL,
            unit_price            REAL,
            linked_transaction_id INTEGER UNIQUE REFERENCES transactions(id) ON DELETE SET NULL,
            note                  TEXT,
            created_at            TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_investments_active_type
        ON investments(is_active, vehicle_type, liquidity_tier)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_investment_events_holding_date
        ON investment_events(investment_id, event_date DESC, id DESC)
    """)

    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_investment_events_type_date
        ON investment_events(event_type, event_date DESC)
    """)

    conn.execute("PRAGMA user_version = 8")


def _migrate_v8_to_v9(conn: sqlite3.Connection) -> None:
    """
    Scope duplicate keys to the owning account and add own-transfer support (INT-001 c4).

    Re-keys statement rows in place: no row is deleted, merged, or reclassified.
    """
    existing_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()
    }
    if "transfer_pair_id" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN transfer_pair_id INTEGER")
    if "transfer_candidate" not in existing_columns:
        conn.execute(
            "ALTER TABLE transactions ADD COLUMN transfer_candidate INTEGER NOT NULL DEFAULT 0"
        )
    if "pre_transfer_flow_type" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN pre_transfer_flow_type TEXT")

    conn.execute("""
        CREATE TABLE IF NOT EXISTS owner_identities (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            kind       TEXT NOT NULL CHECK (kind IN ('name', 'cuit', 'cbu', 'alias')),
            value      TEXT NOT NULL,
            normalized TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(kind, normalized)
        )
    """)

    occurrences: Counter = Counter()
    rows = conn.execute("""
        SELECT id, account_id, currency, close_date, date, description, amount
        FROM transactions
        WHERE account_id IS NOT NULL
          AND COALESCE(duplicate_key, '') NOT LIKE 'manual:%'
        ORDER BY id
    """).fetchall()
    for row in rows:
        base = (row["account_id"], _movement_signature(row))
        conn.execute(
            "UPDATE transactions SET duplicate_key = ? WHERE id = ?",
            (
                transaction_duplicate_key(
                    row, occurrence_index=occurrences[base], account_id=row["account_id"]
                ),
                row["id"],
            ),
        )
        occurrences[base] += 1

    conn.execute("PRAGMA user_version = 9")


def _migrate_v9_to_v10(conn: sqlite3.Connection) -> None:
    """
    Make the default broker and fund rules tag principal as investment_move (INT-003 c2).

    Only rules identical to the original defaults change; edited, disabled, or deleted
    rules are the user's choice. Stored transactions are not reclassified here.
    """
    upgraded = 0
    for rule in DEFAULT_CATEGORY_RULES:
        pattern, match_type, category, macro_group, flow_type, priority = rule
        if flow_type != "investment_move":
            continue
        upgraded += conn.execute(
            """
            UPDATE category_rules SET flow_type = ?
            WHERE pattern = ? AND match_type = ? AND category = ? AND macro_group = ?
              AND flow_type IS NULL AND priority = ? AND enabled = 1
            """,
            (flow_type, pattern, match_type, category, macro_group, priority),
        ).rowcount
    if upgraded:
        conn.executemany(
            """
            INSERT INTO category_rules (pattern, match_type, category, macro_group, flow_type, priority, enabled)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            _INVESTMENT_EXCEPTION_RULES,
        )

    conn.execute("PRAGMA user_version = 10")


def _migrate_v10_to_v11(conn: sqlite3.Connection) -> None:
    """Add the other party's tax ID, when the statement prints it (INT-001 c6)."""
    existing_columns = {
        row[1] for row in conn.execute("PRAGMA table_info(transactions)").fetchall()
    }
    if "counterparty_id" not in existing_columns:
        conn.execute("ALTER TABLE transactions ADD COLUMN counterparty_id TEXT")

    conn.execute("PRAGMA user_version = 11")


def _migrate_v11_to_v12(conn: sqlite3.Connection) -> None:
    """Add the overview rules (INT-003 c3). Stored transactions are not reclassified here."""
    for rule in _OVERVIEW_RULES:
        if conn.execute("SELECT 1 FROM category_rules WHERE pattern = ?", (rule[0],)).fetchone():
            continue
        conn.execute(
            """
            INSERT INTO category_rules (pattern, match_type, category, macro_group, flow_type, priority, enabled)
            VALUES (?, ?, ?, ?, ?, ?, 1)
            """,
            rule,
        )

    conn.execute("PRAGMA user_version = 12")


def _migrate_v12_to_v13(conn: sqlite3.Connection) -> None:
    """Add the archive of removed duplicates and the pairs the user keeps (INT-001 c7)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS removed_duplicates (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            duplicate_key       TEXT NOT NULL UNIQUE,
            kept_transaction_id INTEGER NOT NULL,
            row_json            TEXT NOT NULL,
            removed_at          TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS duplicate_exceptions (
            key_a TEXT NOT NULL,
            key_b TEXT NOT NULL,
            PRIMARY KEY (key_a, key_b)
        )
    """)

    conn.execute("PRAGMA user_version = 13")


def _migrate_v13_to_v14(conn: sqlite3.Connection) -> None:
    """Add dollars exchanged for pesos, with the exact amounts of each exchange (INT-001 c8)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS currency_exchanges (
            id             INTEGER PRIMARY KEY AUTOINCREMENT,
            reference      TEXT NOT NULL UNIQUE,
            source_file_id TEXT NOT NULL,
            file_name      TEXT NOT NULL,
            date           TEXT NOT NULL,
            usd_amount     REAL NOT NULL CHECK (usd_amount > 0),
            ars_amount     REAL NOT NULL CHECK (ars_amount > 0),
            instrument     TEXT
        )
    """)

    conn.execute("PRAGMA user_version = 14")


def _migrate_v14_to_v15(conn: sqlite3.Connection) -> None:
    """Add what the user enters by hand to close a month (INT-003 c6)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS month_income (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            month       TEXT NOT NULL,
            income_type TEXT NOT NULL
                        CHECK (income_type IN ('salary', 'bonus', 'bond_coupon', 'dividend')),
            amount      REAL NOT NULL CHECK (amount > 0),
            note        TEXT,
            created_at  TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS card_bills (
            bank       TEXT NOT NULL,
            network    TEXT NOT NULL,
            close_date TEXT NOT NULL,
            due_date   TEXT,
            paid       INTEGER NOT NULL DEFAULT 0 CHECK (paid IN (0, 1)),
            PRIMARY KEY (bank, network, close_date)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS month_checks (
            month TEXT NOT NULL,
            item  TEXT NOT NULL,
            PRIMARY KEY (month, item)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS month_closings (
            month     TEXT PRIMARY KEY,
            received  REAL NOT NULL,
            to_pay    REAL NOT NULL,
            closed_at TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("PRAGMA user_version = 15")


def _migrate_v15_to_v16(conn: sqlite3.Connection) -> None:
    """Add the house loan payment the user enters for a month (INT-003 c7)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS month_loans (
            month  TEXT PRIMARY KEY,
            amount REAL NOT NULL CHECK (amount >= 0)
        )
    """)

    conn.execute("PRAGMA user_version = 16")


def _migrate_v16_to_v17(conn: sqlite3.Connection) -> None:
    """Allow reimbursements as monthly income (INT-003 c8). SQLite cannot alter a CHECK."""
    conn.execute("DROP TABLE IF EXISTS month_income_new")
    conn.execute("""
        CREATE TABLE month_income_new (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            month       TEXT NOT NULL,
            income_type TEXT NOT NULL CHECK (
                income_type IN ('salary', 'bonus', 'bond_coupon', 'dividend', 'reimbursement')
            ),
            amount      REAL NOT NULL CHECK (amount > 0),
            note        TEXT,
            created_at  TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute(
        "INSERT INTO month_income_new (id, month, income_type, amount, note, created_at) "
        "SELECT id, month, income_type, amount, note, created_at FROM month_income"
    )
    conn.execute("DROP TABLE month_income")
    conn.execute("ALTER TABLE month_income_new RENAME TO month_income")

    conn.execute("PRAGMA user_version = 17")


def _migrate_v17_to_v18(conn: sqlite3.Connection) -> None:
    """Add projects and the expenses the user confirms for them (INT-009)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS projects (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
            created_at TEXT DEFAULT (datetime('now'))
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS project_expenses (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            project_id   INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
            expense_date TEXT NOT NULL,
            amount       REAL NOT NULL CHECK (amount > 0),
            currency     TEXT NOT NULL CHECK (currency IN ('ARS', 'USD')),
            description  TEXT,
            file_hash    TEXT UNIQUE,
            file_name    TEXT,
            created_at   TEXT DEFAULT (datetime('now'))
        )
    """)

    conn.execute("PRAGMA user_version = 18")


def _migrate_v18_to_v19(conn: sqlite3.Connection) -> None:
    """Record when a project expense was paid; empty means not paid (INT-009 c2)."""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(project_expenses)")}
    if "paid_date" not in columns:
        conn.execute("ALTER TABLE project_expenses ADD COLUMN paid_date TEXT")

    conn.execute("PRAGMA user_version = 19")


def _migrate_v19_to_v20(conn: sqlite3.Connection) -> None:
    """
    Record what made each vector: the encoder and the text (INT-006 c2). Vectors stored
    before this have no record, so they are rebuilt the first time they are needed.
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS transaction_vector_state (
            id        INTEGER PRIMARY KEY,
            backend   TEXT NOT NULL,
            text_hash TEXT NOT NULL
        )
    """)

    conn.execute("PRAGMA user_version = 20")


def init_db(conn: sqlite3.Connection) -> None:
    """
    Initialize and migrate database schema gated by PRAGMA user_version.

    Fast-paths immediately when user_version >= SCHEMA_VERSION so writes never
    re-scan existing tables.
    """
    current_version = conn.execute("PRAGMA user_version").fetchone()[0]
    if current_version >= SCHEMA_VERSION:
        return

    if current_version < 1:
        _migrate_v0_to_v1(conn)
    if current_version < 2:
        _migrate_v1_to_v2(conn)
    if current_version < 3:
        _migrate_v2_to_v3(conn)
    if current_version < 4:
        _migrate_v3_to_v4(conn)
    if current_version < 5:
        _migrate_v4_to_v5(conn)
    if current_version < 6:
        _migrate_v5_to_v6(conn)
    if current_version < 7:
        _migrate_v6_to_v7(conn)
    if current_version < 8:
        _migrate_v7_to_v8(conn)
    if current_version < 9:
        _migrate_v8_to_v9(conn)
    if current_version < 10:
        _migrate_v9_to_v10(conn)
    if current_version < 11:
        _migrate_v10_to_v11(conn)
    if current_version < 12:
        _migrate_v11_to_v12(conn)
    if current_version < 13:
        _migrate_v12_to_v13(conn)
    if current_version < 14:
        _migrate_v13_to_v14(conn)
    if current_version < 15:
        _migrate_v14_to_v15(conn)
    if current_version < 16:
        _migrate_v15_to_v16(conn)
    if current_version < 17:
        _migrate_v16_to_v17(conn)
    if current_version < 18:
        _migrate_v17_to_v18(conn)
    if current_version < 19:
        _migrate_v18_to_v19(conn)
    if current_version < 20:
        _migrate_v19_to_v20(conn)

    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def is_file_processed(conn: sqlite3.Connection, file_id: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM processed_files WHERE file_id = ?", (file_id,)
    ).fetchone()
    return row is not None


def mark_file_processed(
    conn: sqlite3.Connection, file_id: str, file_name: str, bank: str | None = None
) -> None:
    already_in_tx = conn.in_transaction
    conn.execute(
        "INSERT OR REPLACE INTO processed_files (file_id, file_name, bank) VALUES (?, ?, ?)",
        (file_id, file_name, bank),
    )
    if not already_in_tx:
        conn.commit()


def list_processed_files(conn: sqlite3.Connection) -> list[dict]:
    """List loaded statements, newest first, with their stored movement count."""
    rows = conn.execute("""
        SELECT p.file_id, p.file_name, p.bank, p.processed_at,
               (SELECT COUNT(*) FROM transactions t WHERE t.source_file_id = p.file_id)
                   AS transaction_count
        FROM processed_files p
        ORDER BY p.processed_at DESC, p.file_name ASC
    """).fetchall()
    return [dict(row) for row in rows]


def log_error(conn: sqlite3.Connection, file_name: str, step: str, message: str) -> None:
    already_in_tx = conn.in_transaction
    conn.execute(
        "INSERT INTO errors (file_name, step, message) VALUES (?, ?, ?)",
        (file_name, step, message),
    )
    if not already_in_tx:
        conn.commit()


# ---------------------------------------------------------------------------
# Accounts CRUD
# ---------------------------------------------------------------------------

def get_or_create_account(
    conn: sqlite3.Connection,
    bank: str,
    account_type: str,
    card_network: str | None = None,
    currency: str = "ARS",
    name: str | None = None,
    asset_class: str | None = None,
) -> int:
    """Look up an account by (bank, account_type, card_network, name) or create it."""
    bank_norm = (bank or "unknown").strip().lower()
    account_type_norm = (account_type or "account").strip().lower()
    card_network_norm = card_network.strip().lower() if card_network else None
    currency_norm = (currency or "ARS").strip().upper()
    account_name = (name.strip() if name else None) or _default_account_name(
        bank_norm, account_type_norm, card_network_norm
    )
    resolved_asset_class = asset_class or _infer_asset_class(account_type_norm)
    if resolved_asset_class not in VALID_ASSET_CLASSES:
        raise ValueError(f"Invalid asset_class: {resolved_asset_class}")

    existing = conn.execute(
        """
        SELECT id FROM accounts
        WHERE bank = ? AND account_type = ? AND card_network IS ? AND name = ?
        """,
        (bank_norm, account_type_norm, card_network_norm, account_name),
    ).fetchone()
    if existing is not None:
        return int(existing["id"])

    already_in_tx = conn.in_transaction
    cur = conn.execute(
        """
        INSERT INTO accounts (name, bank, account_type, asset_class, card_network, currency)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            account_name,
            bank_norm,
            account_type_norm,
            resolved_asset_class,
            card_network_norm,
            currency_norm,
        ),
    )
    if not already_in_tx:
        conn.commit()
    return int(cur.lastrowid)


def list_accounts(conn: sqlite3.Connection, active_only: bool = False) -> list[dict]:
    """Return accounts ordered by bank, account_type, and name."""
    query = "SELECT * FROM accounts"
    if active_only:
        query += " WHERE is_active = 1"
    query += " ORDER BY bank ASC, account_type ASC, name ASC, id ASC"
    return [dict(row) for row in conn.execute(query).fetchall()]


_ACCOUNT_UPDATABLE_FIELDS = frozenset({
    "name",
    "bank",
    "account_type",
    "asset_class",
    "card_network",
    "currency",
    "is_active",
})


def get_account_by_id(conn: sqlite3.Connection, account_id: int) -> dict | None:
    """Fetch a single account by primary key as a dict, or None if not found."""
    row = conn.execute(
        "SELECT * FROM accounts WHERE id = ?", (account_id,)
    ).fetchone()
    return dict(row) if row is not None else None


def create_account(
    conn: sqlite3.Connection,
    *,
    name: str,
    bank: str,
    account_type: str,
    asset_class: str | None = None,
    card_network: str | None = None,
    currency: str = "ARS",
    is_active: bool = True,
) -> dict:
    """Create a user-owned financial account strictly within liquid/investment/liability classes."""
    clean_name = name.strip() if isinstance(name, str) else ""
    if not clean_name:
        raise ValueError("name must be non-empty")
    clean_bank = bank.strip().lower() if isinstance(bank, str) else ""
    if not clean_bank:
        raise ValueError("bank must be non-empty")

    clean_type = account_type.strip().lower() if isinstance(account_type, str) else ""
    if clean_type not in VALID_ACCOUNT_TYPES:
        raise ValueError(
            f"Invalid account_type '{account_type}'; expected one of {sorted(VALID_ACCOUNT_TYPES)}"
        )

    clean_currency = currency.strip().upper() if isinstance(currency, str) else ""
    if clean_currency not in VALID_ACCOUNT_CURRENCIES:
        raise ValueError(
            f"Invalid currency '{currency}'; expected one of {sorted(VALID_ACCOUNT_CURRENCIES)}"
        )

    if card_network is None:
        clean_network = None
    elif isinstance(card_network, str):
        clean_network = card_network.strip().lower() or None
    else:
        raise ValueError("card_network must be a string or None")

    if asset_class is None:
        clean_asset_class = _infer_asset_class(clean_type)
    else:
        clean_asset_class = (
            asset_class.strip().lower() if isinstance(asset_class, str) else ""
        )
    if clean_asset_class not in VALID_ASSET_CLASSES:
        raise ValueError(
            f"Invalid asset_class '{asset_class}'; expected one of {list(VALID_ASSET_CLASSES)}"
        )

    active_int = 1 if bool(is_active) else 0
    already_in_tx = conn.in_transaction
    try:
        cur = conn.execute(
            """
            INSERT INTO accounts (name, bank, account_type, asset_class, card_network, currency, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                clean_name,
                clean_bank,
                clean_type,
                clean_asset_class,
                clean_network,
                clean_currency,
                active_int,
            ),
        )
    except sqlite3.IntegrityError as exc:
        if not already_in_tx:
            conn.rollback()
        raise ValueError("Account already exists") from exc

    if not already_in_tx:
        conn.commit()
    return get_account_by_id(conn, int(cur.lastrowid))


def update_account(conn: sqlite3.Connection, account_id: int, **fields) -> dict | None:
    """Update fields on an existing account with strict validation."""
    unknown = set(fields) - _ACCOUNT_UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"Unsupported account field(s): {sorted(unknown)}")

    existing = get_account_by_id(conn, account_id)
    if existing is None:
        return None

    validated: dict[str, object] = {}

    if "name" in fields:
        val = fields["name"]
        clean = val.strip() if isinstance(val, str) else ""
        if not clean:
            raise ValueError("name must be non-empty")
        validated["name"] = clean

    if "bank" in fields:
        val = fields["bank"]
        clean = val.strip().lower() if isinstance(val, str) else ""
        if not clean:
            raise ValueError("bank must be non-empty")
        validated["bank"] = clean

    if "account_type" in fields:
        val = fields["account_type"]
        clean = val.strip().lower() if isinstance(val, str) else ""
        if clean not in VALID_ACCOUNT_TYPES:
            raise ValueError(
                f"Invalid account_type '{val}'; expected one of {sorted(VALID_ACCOUNT_TYPES)}"
            )
        validated["account_type"] = clean

    if "asset_class" in fields:
        val = fields["asset_class"]
        clean = val.strip().lower() if isinstance(val, str) else ""
        if clean not in VALID_ASSET_CLASSES:
            raise ValueError(
                f"Invalid asset_class '{val}'; expected one of {list(VALID_ASSET_CLASSES)}"
            )
        validated["asset_class"] = clean

    if "card_network" in fields:
        val = fields["card_network"]
        if val is None:
            validated["card_network"] = None
        elif isinstance(val, str):
            validated["card_network"] = val.strip().lower() or None
        else:
            raise ValueError("card_network must be a string or None")

    if "currency" in fields:
        val = fields["currency"]
        clean = val.strip().upper() if isinstance(val, str) else ""
        if clean not in VALID_ACCOUNT_CURRENCIES:
            raise ValueError(
                f"Invalid currency '{val}'; expected one of {sorted(VALID_ACCOUNT_CURRENCIES)}"
            )
        validated["currency"] = clean

    if "is_active" in fields:
        val = fields["is_active"]
        if val is None:
            raise ValueError("is_active must be a boolean")
        validated["is_active"] = 1 if bool(val) else 0

    if not validated:
        return existing

    assignments = [f"{col} = ?" for col in validated]
    params = list(validated.values()) + [account_id]

    already_in_tx = conn.in_transaction
    try:
        conn.execute(
            f"UPDATE accounts SET {', '.join(assignments)} WHERE id = ?",
            params,
        )
    except sqlite3.IntegrityError as exc:
        if not already_in_tx:
            conn.rollback()
        raise ValueError("Account already exists") from exc

    if not already_in_tx:
        conn.commit()
    return get_account_by_id(conn, account_id)


def delete_account(conn: sqlite3.Connection, account_id: int) -> bool:
    """
    Delete an account if it has no linked statement transactions or installments.

    Protects auditability (INV-05): raises ValueError if referenced by
    transactions or upcoming_installments. Cascades to balance_snapshots.
    Returns False if account does not exist, True if deleted.
    """
    if get_account_by_id(conn, account_id) is None:
        return False

    has_txns = conn.execute(
        "SELECT 1 FROM transactions WHERE account_id = ? LIMIT 1", (account_id,)
    ).fetchone()
    has_upcoming = conn.execute(
        "SELECT 1 FROM upcoming_installments WHERE account_id = ? LIMIT 1",
        (account_id,),
    ).fetchone()
    if has_txns is not None or has_upcoming is not None:
        raise ValueError(
            "Account has linked statement transactions; deactivate it instead."
        )

    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Balance Snapshots CRUD (INT-005, INV-01, INV-07)
# ---------------------------------------------------------------------------

def _validate_finite_number(value: float, field_name: str = "balance") -> float:
    """Validate that a number is finite (allows 0 and negative values; rejects bool/None/NaN/inf)."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} must be a finite number")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a finite number") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{field_name} must be a finite number")
    return numeric


def _validate_balance_source(source: str) -> str:
    clean = source.strip().lower() if isinstance(source, str) else ""
    if clean not in VALID_BALANCE_SOURCES:
        raise ValueError(
            f"Invalid source '{source}'; expected one of {sorted(VALID_BALANCE_SOURCES)}"
        )
    return clean


def upsert_balance_snapshot(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    as_of_date: str,
    balance: float,
    currency: str = "ARS",
    source: str = "manual",
    note: str | None = None,
) -> dict:
    """
    Insert or update a point-in-time balance snapshot keyed by (account_id, as_of_date, currency).

    Raises LookupError if account_id does not exist, ValueError on invalid inputs.
    Returns the saved snapshot dict enriched with account_name, bank, account_type, asset_class.
    """
    if isinstance(account_id, bool) or not isinstance(account_id, int):
        raise ValueError("account_id must be an integer")
    if get_account_by_id(conn, account_id) is None:
        raise LookupError(f"Account {account_id} not found")

    clean_date = _validate_iso_date(as_of_date, "as_of_date")
    clean_balance = _validate_finite_number(balance, "balance")
    clean_currency = _validate_currency(currency)
    clean_source = _validate_balance_source(source)
    clean_note = note.strip() if isinstance(note, str) else note

    already_in_tx = conn.in_transaction
    conn.execute(
        """
        INSERT INTO balance_snapshots (account_id, as_of_date, balance, currency, source, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(account_id, as_of_date, currency) DO UPDATE SET
            balance = excluded.balance,
            source = excluded.source,
            note = excluded.note,
            created_at = datetime('now')
        """,
        (account_id, clean_date, clean_balance, clean_currency, clean_source, clean_note),
    )
    if not already_in_tx:
        conn.commit()

    row = conn.execute(
        """
        SELECT
            s.*,
            a.name AS account_name,
            a.bank AS bank,
            a.account_type AS account_type,
            a.asset_class AS asset_class
        FROM balance_snapshots s
        JOIN accounts a ON a.id = s.account_id
        WHERE s.account_id = ? AND s.as_of_date = ? AND s.currency = ?
        """,
        (account_id, clean_date, clean_currency),
    ).fetchone()
    return dict(row)


def upsert_balance_snapshots_batch(
    conn: sqlite3.Connection,
    *,
    as_of_date: str,
    snapshots: list[dict],
    source: str = "manual",
) -> list[dict]:
    """
    Atomically upsert multiple balance snapshots for a single check-in date.

    Rolls back the entire batch if any item fails validation or references a missing account.
    """
    clean_date = _validate_iso_date(as_of_date, "as_of_date")
    clean_source = _validate_balance_source(source)
    if not isinstance(snapshots, list) or len(snapshots) == 0:
        raise ValueError("snapshots must be a non-empty list")

    already_in_tx = conn.in_transaction
    savepoint_name = f"sp_balance_batch_{uuid.uuid4().hex}"
    if already_in_tx:
        conn.execute(f"SAVEPOINT {savepoint_name}")
    else:
        conn.execute("BEGIN TRANSACTION")
    try:
        saved: list[dict] = []
        for idx, item in enumerate(snapshots):
            if not isinstance(item, dict):
                raise ValueError(f"snapshots[{idx}] must be a dict")
            if "account_id" not in item or "balance" not in item:
                raise ValueError(
                    f"snapshots[{idx}] must include 'account_id' and 'balance'"
                )
            saved_row = upsert_balance_snapshot(
                conn,
                account_id=item["account_id"],
                as_of_date=clean_date,
                balance=item["balance"],
                currency=item.get("currency", "ARS"),
                source=item.get("source", clean_source),
                note=item.get("note"),
            )
            saved.append(saved_row)
        if already_in_tx:
            conn.execute(f"RELEASE SAVEPOINT {savepoint_name}")
        else:
            conn.commit()
        return saved
    except Exception:
        if already_in_tx:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint_name}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint_name}")
        else:
            conn.rollback()
        raise


def list_balance_snapshots(
    conn: sqlite3.Connection,
    *,
    account_id: int | None = None,
    month: str | None = None,
    limit: int = 200,
) -> list[dict]:
    """List balance snapshots joined with account metadata ordered by as_of_date DESC, id DESC."""
    if limit < 0:
        raise ValueError("limit must be >= 0")

    query = """
        SELECT
            s.*,
            a.name AS account_name,
            a.bank AS bank,
            a.account_type AS account_type,
            a.asset_class AS asset_class
        FROM balance_snapshots s
        JOIN accounts a ON a.id = s.account_id
        WHERE 1=1
    """
    params: list[object] = []

    if account_id is not None:
        if isinstance(account_id, bool) or not isinstance(account_id, int):
            raise ValueError("account_id must be an integer")
        query += " AND s.account_id = ?"
        params.append(account_id)

    if month is not None:
        clean_month = _validate_budget_month(month, allow_default=False)
        query += " AND strftime('%Y-%m', s.as_of_date) = ?"
        params.append(clean_month)

    query += " ORDER BY s.as_of_date DESC, s.id DESC LIMIT ?"
    params.append(int(limit))
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def delete_balance_snapshot(conn: sqlite3.Connection, snapshot_id: int) -> bool:
    """Delete a balance snapshot by ID. Returns True if a row was deleted."""
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM balance_snapshots WHERE id = ?", (snapshot_id,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Category Rules CRUD
# ---------------------------------------------------------------------------

def list_category_rules(
    conn: sqlite3.Connection, enabled_only: bool = True
) -> list[dict]:
    """Return persisted categorization/transfer rules ordered by priority ASC, id ASC."""
    query = "SELECT * FROM category_rules"
    if enabled_only:
        query += " WHERE enabled = 1"
    query += " ORDER BY priority ASC, id ASC"
    return [dict(row) for row in conn.execute(query).fetchall()]


def create_category_rule(
    conn: sqlite3.Connection,
    pattern: str,
    category: str,
    macro_group: str,
    match_type: str = "regex",
    flow_type: str | None = None,
    priority: int = 100,
    enabled: bool = True,
) -> dict:
    """Create a new category rule after validating pattern, match_type, and flow_type."""
    cleaned_pattern = (pattern or "").strip()
    cleaned_category = (category or "").strip()
    cleaned_macro_group = (macro_group or "").strip()
    cleaned_match_type = (match_type or "regex").strip().lower()

    if not cleaned_pattern:
        raise ValueError("pattern must be non-empty")
    if not cleaned_category:
        raise ValueError("category must be non-empty")
    if not cleaned_macro_group:
        raise ValueError("macro_group must be non-empty")
    if cleaned_match_type not in VALID_MATCH_TYPES:
        raise ValueError(f"Invalid match_type: {cleaned_match_type}")
    if cleaned_match_type == "regex":
        try:
            re.compile(cleaned_pattern)
        except re.error as exc:
            raise ValueError(f"Invalid regex pattern '{cleaned_pattern}': {exc}") from exc
    if flow_type is not None and flow_type not in VALID_FLOW_TYPES:
        raise ValueError(f"Invalid flow_type: {flow_type}")

    already_in_tx = conn.in_transaction
    cur = conn.execute(
        """
        INSERT INTO category_rules (pattern, match_type, category, macro_group, flow_type, priority, enabled)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            cleaned_pattern,
            cleaned_match_type,
            cleaned_category,
            cleaned_macro_group,
            flow_type,
            int(priority),
            1 if enabled else 0,
        ),
    )
    if not already_in_tx:
        conn.commit()

    row = conn.execute(
        "SELECT * FROM category_rules WHERE id = ?", (cur.lastrowid,)
    ).fetchone()
    return dict(row)


_UNSET = object()


def update_category_rule(
    conn: sqlite3.Connection,
    rule_id: int,
    *,
    pattern: str | None = None,
    category: str | None = None,
    macro_group: str | None = None,
    match_type: str | None = None,
    flow_type: object = _UNSET,
    priority: int | None = None,
    enabled: bool | None = None,
) -> dict | None:
    """
    Update an existing category rule by ID after validating all provided fields.

    Uses module-level `_UNSET` sentinel for `flow_type` so callers can
    distinguish omitting `flow_type` from explicitly clearing it to `None`.
    Returns updated rule dict, or None if `rule_id` does not exist.
    """
    existing_row = conn.execute(
        "SELECT * FROM category_rules WHERE id = ?", (rule_id,)
    ).fetchone()
    if existing_row is None:
        return None
    existing = dict(existing_row)

    updates: dict[str, object] = {}

    if pattern is not None:
        cleaned_pattern = pattern.strip() if isinstance(pattern, str) else ""
        if not cleaned_pattern:
            raise ValueError("pattern must be non-empty")
        updates["pattern"] = cleaned_pattern

    if category is not None:
        cleaned_category = category.strip() if isinstance(category, str) else ""
        if not cleaned_category:
            raise ValueError("category must be non-empty")
        updates["category"] = cleaned_category

    if macro_group is not None:
        cleaned_macro_group = macro_group.strip() if isinstance(macro_group, str) else ""
        if not cleaned_macro_group:
            raise ValueError("macro_group must be non-empty")
        updates["macro_group"] = cleaned_macro_group

    if match_type is not None:
        cleaned_match_type = (
            match_type.strip().lower() if isinstance(match_type, str) else ""
        )
        if cleaned_match_type not in VALID_MATCH_TYPES:
            raise ValueError(f"Invalid match_type: {match_type}")
        updates["match_type"] = cleaned_match_type

    effective_match_type = str(updates.get("match_type", existing["match_type"]))
    effective_pattern = str(updates.get("pattern", existing["pattern"]))
    if effective_match_type == "regex" and (
        "pattern" in updates or "match_type" in updates
    ):
        try:
            re.compile(effective_pattern)
        except re.error as exc:
            raise ValueError(
                f"Invalid regex pattern '{effective_pattern}': {exc}"
            ) from exc

    if flow_type is not _UNSET:
        if flow_type is None:
            updates["flow_type"] = None
        else:
            cleaned_flow = flow_type.strip() if isinstance(flow_type, str) else ""
            if cleaned_flow not in VALID_FLOW_TYPES:
                raise ValueError(f"Invalid flow_type: {flow_type}")
            updates["flow_type"] = cleaned_flow

    if priority is not None:
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ValueError("priority must be an integer")
        updates["priority"] = priority

    if enabled is not None:
        if isinstance(enabled, bool):
            updates["enabled"] = 1 if enabled else 0
        elif isinstance(enabled, int) and enabled in (0, 1):
            updates["enabled"] = enabled
        else:
            raise ValueError("enabled must be a boolean")

    if not updates:
        return existing

    assignments = [f"{col} = ?" for col in updates]
    params = list(updates.values()) + [rule_id]

    already_in_tx = conn.in_transaction
    conn.execute(
        f"UPDATE category_rules SET {', '.join(assignments)} WHERE id = ?",
        params,
    )
    if not already_in_tx:
        conn.commit()

    row = conn.execute(
        "SELECT * FROM category_rules WHERE id = ?", (rule_id,)
    ).fetchone()
    return dict(row)


def delete_category_rule(conn: sqlite3.Connection, rule_id: int) -> bool:
    """Delete a category rule by ID. Returns True if a row was deleted."""
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM category_rules WHERE id = ?", (rule_id,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Manual FX & UVA Rates CRUD (INV-01, INV-09)
# ---------------------------------------------------------------------------

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_iso_date(date_str: str, field_name: str = "as_of_date") -> str:
    """Validate a strict ISO calendar date (YYYY-MM-DD)."""
    if not isinstance(date_str, str):
        raise ValueError(f"{field_name} must be an ISO YYYY-MM-DD string")
    cleaned = date_str.strip()
    if not _ISO_DATE_RE.match(cleaned):
        raise ValueError(f"{field_name} must be in YYYY-MM-DD format, got '{date_str}'")
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"{field_name} is not a valid calendar date: '{date_str}'") from exc
    return cleaned


def _validate_positive_rate(value: float, field_name: str) -> float:
    """Validate that a rate value is a finite number strictly greater than 0."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} must be a positive number")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a positive number") from exc
    if not math.isfinite(numeric) or numeric <= 0:
        raise ValueError(f"{field_name} must be > 0")
    return numeric


def list_fx_rates(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    """Return manual FX rates ordered by as_of_date DESC."""
    if limit < 0:
        raise ValueError("limit must be >= 0")
    rows = conn.execute(
        "SELECT * FROM fx_rates ORDER BY as_of_date DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(row) for row in rows]


def list_currency_exchanges(conn: sqlite3.Connection) -> list[dict]:
    """Return dollars exchanged for pesos, oldest first."""
    return [
        dict(row)
        for row in conn.execute("SELECT * FROM currency_exchanges ORDER BY date, reference")
    ]


def get_latest_fx_rate(
    conn: sqlite3.Connection, on_or_before: str | None = None
) -> dict | None:
    """Return the latest manual FX rate overall or on/before an ISO YYYY-MM-DD date."""
    if on_or_before is not None:
        target_date = _validate_iso_date(on_or_before, "on_or_before")
        row = conn.execute(
            "SELECT * FROM fx_rates WHERE as_of_date <= ? ORDER BY as_of_date DESC LIMIT 1",
            (target_date,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM fx_rates ORDER BY as_of_date DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row is not None else None


def upsert_fx_rate(
    conn: sqlite3.Connection,
    as_of_date: str,
    ars_per_usd_mep: float,
    ars_per_usd_official: float | None = None,
    note: str | None = None,
) -> dict:
    """Insert or update a manual FX rate row keyed by strict ISO as_of_date."""
    clean_date = _validate_iso_date(as_of_date)
    mep = _validate_positive_rate(ars_per_usd_mep, "ars_per_usd_mep")
    official = (
        _validate_positive_rate(ars_per_usd_official, "ars_per_usd_official")
        if ars_per_usd_official is not None
        else None
    )
    clean_note = note.strip() if isinstance(note, str) else note

    already_in_tx = conn.in_transaction
    conn.execute(
        """
        INSERT INTO fx_rates (as_of_date, ars_per_usd_mep, ars_per_usd_official, note, updated_at)
        VALUES (?, ?, ?, ?, datetime('now'))
        ON CONFLICT(as_of_date) DO UPDATE SET
            ars_per_usd_mep = excluded.ars_per_usd_mep,
            ars_per_usd_official = excluded.ars_per_usd_official,
            note = excluded.note,
            updated_at = datetime('now')
        """,
        (clean_date, mep, official, clean_note),
    )
    if not already_in_tx:
        conn.commit()

    row = conn.execute(
        "SELECT * FROM fx_rates WHERE as_of_date = ?", (clean_date,)
    ).fetchone()
    return dict(row)


def delete_fx_rate(conn: sqlite3.Connection, as_of_date: str) -> bool:
    """Delete a manual FX rate by strict ISO as_of_date. Returns True if deleted."""
    clean_date = _validate_iso_date(as_of_date)
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM fx_rates WHERE as_of_date = ?", (clean_date,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


def list_uva_rates(conn: sqlite3.Connection, limit: int = 100) -> list[dict]:
    """Return manual UVA rates ordered by as_of_date DESC."""
    if limit < 0:
        raise ValueError("limit must be >= 0")
    rows = conn.execute(
        "SELECT * FROM uva_rates ORDER BY as_of_date DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [dict(row) for row in rows]


def get_latest_uva_rate(
    conn: sqlite3.Connection, on_or_before: str | None = None
) -> dict | None:
    """Return the latest manual UVA rate overall or on/before an ISO YYYY-MM-DD date."""
    if on_or_before is not None:
        target_date = _validate_iso_date(on_or_before, "on_or_before")
        row = conn.execute(
            "SELECT * FROM uva_rates WHERE as_of_date <= ? ORDER BY as_of_date DESC LIMIT 1",
            (target_date,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM uva_rates ORDER BY as_of_date DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row is not None else None


def upsert_uva_rate(
    conn: sqlite3.Connection,
    as_of_date: str,
    ars_per_uva: float,
    note: str | None = None,
) -> dict:
    """Insert or update a manual UVA rate row keyed by strict ISO as_of_date."""
    clean_date = _validate_iso_date(as_of_date)
    uva = _validate_positive_rate(ars_per_uva, "ars_per_uva")
    clean_note = note.strip() if isinstance(note, str) else note

    already_in_tx = conn.in_transaction
    conn.execute(
        """
        INSERT INTO uva_rates (as_of_date, ars_per_uva, note, updated_at)
        VALUES (?, ?, ?, datetime('now'))
        ON CONFLICT(as_of_date) DO UPDATE SET
            ars_per_uva = excluded.ars_per_uva,
            note = excluded.note,
            updated_at = datetime('now')
        """,
        (clean_date, uva, clean_note),
    )
    if not already_in_tx:
        conn.commit()

    row = conn.execute(
        "SELECT * FROM uva_rates WHERE as_of_date = ?", (clean_date,)
    ).fetchone()
    return dict(row)


def delete_uva_rate(conn: sqlite3.Connection, as_of_date: str) -> bool:
    """Delete a manual UVA rate by strict ISO as_of_date. Returns True if deleted."""
    clean_date = _validate_iso_date(as_of_date)
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM uva_rates WHERE as_of_date = ?", (clean_date,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Budget Targets CRUD (INT-003)
# ---------------------------------------------------------------------------

_ISO_MONTH_RE = re.compile(r"^\d{4}-\d{2}$")


def _validate_budget_month(month: str, *, allow_default: bool = True) -> str:
    """Validate a strict ISO YYYY-MM month string (or 'default' when permitted)."""
    if not isinstance(month, str):
        raise ValueError("month must be a string in YYYY-MM format" + (" or 'default'" if allow_default else ""))
    cleaned = month.strip()
    if allow_default and cleaned == "default":
        return "default"
    if not _ISO_MONTH_RE.match(cleaned):
        raise ValueError(f"month must be in YYYY-MM format" + (" or 'default'" if allow_default else "") + f", got '{month}'")
    try:
        datetime.strptime(cleaned, "%Y-%m")
    except ValueError as exc:
        raise ValueError(f"month is not a valid calendar month: '{month}'") from exc
    return cleaned


def _validate_currency(currency: str) -> str:
    """Validate currency against VALID_CURRENCIES ('ARS', 'USD')."""
    if not isinstance(currency, str):
        raise ValueError(f"currency must be one of {sorted(VALID_CURRENCIES)}")
    cleaned = currency.strip().upper()
    if cleaned not in VALID_CURRENCIES:
        raise ValueError(f"Invalid currency '{currency}'; expected one of {sorted(VALID_CURRENCIES)}")
    return cleaned


def _validate_nonzero_amount(value: float, field_name: str = "amount") -> float:
    """Validate that an amount is a finite non-zero number (rejects bool/NaN/inf/0)."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} must be a non-zero number")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a non-zero number") from exc
    if not math.isfinite(numeric) or numeric == 0:
        raise ValueError(f"{field_name} must be finite and non-zero")
    return numeric


def list_budget_targets(
    conn: sqlite3.Connection, month: str | None = None
) -> list[dict]:
    """
    List budget targets.

    When month is provided ('YYYY-MM' or 'default'), returns rows for that month
    plus 'default' fallbacks with explicit month entries sorted before 'default'.
    When month is None, returns all targets ordered by month DESC, scope_type ASC,
    scope_name ASC, currency ASC.
    """
    if month is not None:
        clean_month = _validate_budget_month(month, allow_default=True)
        rows = conn.execute(
            """
            SELECT * FROM budget_targets
            WHERE month IN (?, 'default')
            ORDER BY
                scope_type ASC,
                scope_name ASC,
                CASE WHEN month = 'default' THEN 1 ELSE 0 END ASC,
                currency ASC
            """,
            (clean_month,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT * FROM budget_targets
            ORDER BY month DESC, scope_type ASC, scope_name ASC, currency ASC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def upsert_budget_target(
    conn: sqlite3.Connection,
    *,
    scope_type: str,
    scope_name: str,
    target_amount: float,
    currency: str = "ARS",
    month: str = "default",
) -> dict:
    """Insert or update a monthly or default budget target keyed by (month, scope_type, scope_name, currency)."""
    clean_month = _validate_budget_month(month, allow_default=True)
    clean_scope_type = scope_type.strip() if isinstance(scope_type, str) else ""
    if clean_scope_type not in VALID_BUDGET_SCOPE_TYPES:
        raise ValueError(
            f"Invalid scope_type '{scope_type}'; expected one of {sorted(VALID_BUDGET_SCOPE_TYPES)}"
        )
    clean_scope_name = scope_name.strip() if isinstance(scope_name, str) else ""
    if not clean_scope_name:
        raise ValueError("scope_name must be non-empty")
    amount = _validate_positive_rate(target_amount, "target_amount")
    clean_currency = _validate_currency(currency)

    already_in_tx = conn.in_transaction
    conn.execute(
        """
        INSERT INTO budget_targets (month, scope_type, scope_name, target_amount, currency, updated_at)
        VALUES (?, ?, ?, ?, ?, datetime('now'))
        ON CONFLICT(month, scope_type, scope_name, currency) DO UPDATE SET
            target_amount = excluded.target_amount,
            updated_at = datetime('now')
        """,
        (clean_month, clean_scope_type, clean_scope_name, amount, clean_currency),
    )
    if not already_in_tx:
        conn.commit()

    row = conn.execute(
        """
        SELECT * FROM budget_targets
        WHERE month = ? AND scope_type = ? AND scope_name = ? AND currency = ?
        """,
        (clean_month, clean_scope_type, clean_scope_name, clean_currency),
    ).fetchone()
    return dict(row)


def delete_budget_target(conn: sqlite3.Connection, target_id: int) -> bool:
    """Delete a budget target by ID. Returns True if a row was deleted."""
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM budget_targets WHERE id = ?", (target_id,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Debts & Debt Payments CRUD (INT-004, INV-01, INV-04)
# ---------------------------------------------------------------------------

_DEBT_UPDATABLE_FIELDS = frozenset({
    "name",
    "lender",
    "debt_type",
    "is_uva_indexed",
    "original_principal",
    "principal_remaining",
    "principal_unit",
    "interest_rate_tna",
    "monthly_payment_units",
    "remaining_installments",
    "start_date",
    "notes",
    "is_active",
})


def _validate_nonnegative_number(value: float, field_name: str) -> float:
    """Validate that a number is finite and >= 0 (rejects bool/None/NaN/inf/<0)."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field_name} must be a non-negative number")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a non-negative number") from exc
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{field_name} must be finite and >= 0")
    return numeric


def _validate_nonnegative_int(value: int, field_name: str) -> int:
    """Validate that a value is a non-negative integer (rejects bool/float/None/<0)."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be a non-negative integer")
    if value < 0:
        raise ValueError(f"{field_name} must be >= 0")
    return value


def _validate_principal_unit(unit: str, field_name: str = "principal_unit") -> str:
    """Validate unit against VALID_PRINCIPAL_UNITS ('ARS', 'USD', 'UVA')."""
    if not isinstance(unit, str):
        raise ValueError(f"{field_name} must be one of {sorted(VALID_PRINCIPAL_UNITS)}")
    cleaned = unit.strip().upper()
    if cleaned not in VALID_PRINCIPAL_UNITS:
        raise ValueError(
            f"Invalid {field_name} '{unit}'; expected one of {sorted(VALID_PRINCIPAL_UNITS)}"
        )
    return cleaned


def _validate_debt_type(debt_type: str) -> str:
    """Validate debt_type against VALID_DEBT_TYPES."""
    cleaned = debt_type.strip() if isinstance(debt_type, str) else ""
    if cleaned not in VALID_DEBT_TYPES:
        raise ValueError(
            f"Invalid debt_type '{debt_type}'; expected one of {sorted(VALID_DEBT_TYPES)}"
        )
    return cleaned


def _resolve_uva_consistency(
    debt_type: str, principal_unit: str, is_uva_indexed: bool
) -> tuple[str, str, int]:
    """Enforce UVA loan consistency: uva_loan or UVA unit => is_uva_indexed=1 & unit='UVA'."""
    uva_flag = bool(is_uva_indexed)
    if debt_type == "uva_loan":
        if principal_unit != "UVA":
            raise ValueError("UVA loans (debt_type='uva_loan') must have principal_unit='UVA'")
        uva_flag = True
    if principal_unit == "UVA":
        uva_flag = True
    if uva_flag and principal_unit != "UVA":
        raise ValueError("UVA-indexed debts (is_uva_indexed=True) must have principal_unit='UVA'")
    return debt_type, principal_unit, 1 if uva_flag else 0


def list_debts(conn: sqlite3.Connection, active_only: bool = True) -> list[dict]:
    """Return tracked debts ordered by is_active DESC, is_uva_indexed DESC, id ASC."""
    query = "SELECT * FROM debts"
    if active_only:
        query += " WHERE is_active = 1"
    query += " ORDER BY is_active DESC, is_uva_indexed DESC, id ASC"
    return [dict(row) for row in conn.execute(query).fetchall()]


def get_debt_by_id(conn: sqlite3.Connection, debt_id: int) -> dict | None:
    """Fetch a single debt by primary key as a dict, or None if not found."""
    row = conn.execute("SELECT * FROM debts WHERE id = ?", (debt_id,)).fetchone()
    return dict(row) if row is not None else None


def create_debt(
    conn: sqlite3.Connection,
    *,
    name: str,
    lender: str,
    debt_type: str = "personal_loan",
    is_uva_indexed: bool = False,
    original_principal: float,
    principal_remaining: float | None = None,
    principal_unit: str | None = None,
    interest_rate_tna: float = 0.0,
    monthly_payment_units: float | None = None,
    remaining_installments: int | None = None,
    start_date: str | None = None,
    notes: str | None = None,
) -> dict:
    """Create a manually tracked loan/debt (standard ARS/USD or UVA-indexed)."""
    clean_name = name.strip() if isinstance(name, str) else ""
    if not clean_name:
        raise ValueError("name must be non-empty")
    clean_lender = lender.strip() if isinstance(lender, str) else ""
    if not clean_lender:
        raise ValueError("lender must be non-empty")

    clean_debt_type = _validate_debt_type(debt_type)
    if principal_unit is None:
        clean_unit = "UVA" if clean_debt_type == "uva_loan" else "ARS"
    else:
        clean_unit = _validate_principal_unit(principal_unit, "principal_unit")

    clean_debt_type, clean_unit, uva_int = _resolve_uva_consistency(
        clean_debt_type, clean_unit, bool(is_uva_indexed)
    )

    clean_original = _validate_positive_rate(original_principal, "original_principal")
    clean_remaining = (
        clean_original
        if principal_remaining is None
        else _validate_nonnegative_number(principal_remaining, "principal_remaining")
    )
    clean_tna = _validate_nonnegative_number(interest_rate_tna, "interest_rate_tna")
    clean_monthly = (
        None
        if monthly_payment_units is None
        else _validate_nonnegative_number(monthly_payment_units, "monthly_payment_units")
    )
    clean_installments = (
        None
        if remaining_installments is None
        else _validate_nonnegative_int(remaining_installments, "remaining_installments")
    )
    clean_start_date = (
        None if start_date is None else _validate_iso_date(start_date, "start_date")
    )
    clean_notes = notes.strip() if isinstance(notes, str) else notes

    already_in_tx = conn.in_transaction
    cur = conn.execute(
        """
        INSERT INTO debts (
            name, lender, debt_type, is_uva_indexed,
            original_principal, principal_remaining, principal_unit,
            interest_rate_tna, monthly_payment_units, remaining_installments,
            start_date, notes, is_active, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, datetime('now'))
        """,
        (
            clean_name,
            clean_lender,
            clean_debt_type,
            uva_int,
            clean_original,
            clean_remaining,
            clean_unit,
            clean_tna,
            clean_monthly,
            clean_installments,
            clean_start_date,
            clean_notes,
        ),
    )
    if not already_in_tx:
        conn.commit()
    return get_debt_by_id(conn, int(cur.lastrowid))


def update_debt(conn: sqlite3.Connection, debt_id: int, **fields) -> dict | None:
    """Update fields on an existing debt after validating values & UVA consistency."""
    unknown = set(fields) - _DEBT_UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"Unsupported debt field(s): {sorted(unknown)}")

    existing = get_debt_by_id(conn, debt_id)
    if existing is None:
        return None

    validated: dict[str, object] = {}

    if "name" in fields:
        val = fields["name"]
        clean = val.strip() if isinstance(val, str) else ""
        if not clean:
            raise ValueError("name must be non-empty")
        validated["name"] = clean

    if "lender" in fields:
        val = fields["lender"]
        clean = val.strip() if isinstance(val, str) else ""
        if not clean:
            raise ValueError("lender must be non-empty")
        validated["lender"] = clean

    if "debt_type" in fields:
        validated["debt_type"] = _validate_debt_type(fields["debt_type"])

    if "principal_unit" in fields:
        validated["principal_unit"] = _validate_principal_unit(
            fields["principal_unit"], "principal_unit"
        )

    if "is_uva_indexed" in fields:
        val = fields["is_uva_indexed"]
        if val is None:
            raise ValueError("is_uva_indexed must be a boolean")
        validated["is_uva_indexed"] = bool(val)

    if "original_principal" in fields:
        validated["original_principal"] = _validate_positive_rate(
            fields["original_principal"], "original_principal"
        )

    if "principal_remaining" in fields:
        validated["principal_remaining"] = _validate_nonnegative_number(
            fields["principal_remaining"], "principal_remaining"
        )

    if "interest_rate_tna" in fields:
        validated["interest_rate_tna"] = _validate_nonnegative_number(
            fields["interest_rate_tna"], "interest_rate_tna"
        )

    if "monthly_payment_units" in fields:
        val = fields["monthly_payment_units"]
        validated["monthly_payment_units"] = (
            None
            if val is None
            else _validate_nonnegative_number(val, "monthly_payment_units")
        )

    if "remaining_installments" in fields:
        val = fields["remaining_installments"]
        validated["remaining_installments"] = (
            None
            if val is None
            else _validate_nonnegative_int(val, "remaining_installments")
        )

    if "start_date" in fields:
        val = fields["start_date"]
        validated["start_date"] = (
            None if val is None else _validate_iso_date(val, "start_date")
        )

    if "notes" in fields:
        val = fields["notes"]
        validated["notes"] = val.strip() if isinstance(val, str) else val

    if "is_active" in fields:
        val = fields["is_active"]
        if val is None:
            raise ValueError("is_active must be a boolean")
        validated["is_active"] = 1 if bool(val) else 0

    eff_debt_type = str(validated.get("debt_type", existing["debt_type"]))
    eff_unit = str(validated.get("principal_unit", existing["principal_unit"]))
    eff_uva = bool(validated.get("is_uva_indexed", bool(existing["is_uva_indexed"])))
    _, _, uva_int = _resolve_uva_consistency(eff_debt_type, eff_unit, eff_uva)
    if (
        "debt_type" in validated
        or "principal_unit" in validated
        or "is_uva_indexed" in validated
    ):
        validated["is_uva_indexed"] = uva_int

    if not validated:
        return existing

    assignments = [f"{col} = ?" for col in validated]
    assignments.append("updated_at = datetime('now')")
    params = list(validated.values()) + [debt_id]

    already_in_tx = conn.in_transaction
    conn.execute(
        f"UPDATE debts SET {', '.join(assignments)} WHERE id = ?",
        params,
    )
    if not already_in_tx:
        conn.commit()
    return get_debt_by_id(conn, debt_id)


def delete_debt(conn: sqlite3.Connection, debt_id: int) -> bool:
    """Delete a debt by ID (cascades to debt_payments). Returns True if deleted."""
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM debts WHERE id = ?", (debt_id,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


def record_debt_payment(
    conn: sqlite3.Connection,
    debt_id: int,
    *,
    payment_date: str,
    amount_units: float,
    amount_currency: str = "ARS",
    principal_reduced_units: float | None = None,
    interest_paid_ars: float | None = None,
    uva_rate_used: float | None = None,
    note: str | None = None,
    decrement_remaining: bool = True,
) -> dict | None:
    """
    Atomically record a debt payment and optionally decrement debt balances.

    Returns {"payment": payment_dict, "debt": updated_debt_dict}, or None if
    debt_id does not exist.
    """
    debt = get_debt_by_id(conn, debt_id)
    if debt is None:
        return None

    clean_date = _validate_iso_date(payment_date, "payment_date")
    clean_amount = _validate_positive_rate(amount_units, "amount_units")
    clean_currency = _validate_principal_unit(amount_currency, "amount_currency")
    clean_reduced = (
        None
        if principal_reduced_units is None
        else _validate_nonnegative_number(principal_reduced_units, "principal_reduced_units")
    )
    clean_interest = (
        None
        if interest_paid_ars is None
        else _validate_nonnegative_number(interest_paid_ars, "interest_paid_ars")
    )
    clean_uva = (
        None
        if uva_rate_used is None
        else _validate_positive_rate(uva_rate_used, "uva_rate_used")
    )
    clean_note = note.strip() if isinstance(note, str) else note

    already_in_tx = conn.in_transaction
    if not already_in_tx:
        conn.execute("BEGIN TRANSACTION")
    try:
        cur = conn.execute(
            """
            INSERT INTO debt_payments (
                debt_id, payment_date, amount_units, amount_currency,
                principal_reduced_units, interest_paid_ars, uva_rate_used, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                debt_id,
                clean_date,
                clean_amount,
                clean_currency,
                clean_reduced,
                clean_interest,
                clean_uva,
                clean_note,
            ),
        )
        payment_id = int(cur.lastrowid)

        if decrement_remaining:
            new_principal = float(debt["principal_remaining"])
            if clean_reduced is not None:
                new_principal = max(0.0, round(new_principal - clean_reduced, 4))

            new_installments = debt["remaining_installments"]
            if new_installments is not None and int(new_installments) > 0:
                new_installments = int(new_installments) - 1

            conn.execute(
                """
                UPDATE debts
                SET principal_remaining = ?,
                    remaining_installments = ?,
                    updated_at = datetime('now')
                WHERE id = ?
                """,
                (new_principal, new_installments, debt_id),
            )

        if not already_in_tx:
            conn.commit()
    except Exception:
        if not already_in_tx:
            conn.rollback()
        raise

    payment_row = conn.execute(
        "SELECT * FROM debt_payments WHERE id = ?", (payment_id,)
    ).fetchone()
    return {
        "payment": dict(payment_row),
        "debt": get_debt_by_id(conn, debt_id),
    }


def list_debt_payments(
    conn: sqlite3.Connection, debt_id: int, limit: int = 100
) -> list[dict]:
    """Return payment history for a debt ordered by payment_date DESC, id DESC."""
    if limit < 0:
        raise ValueError("limit must be >= 0")
    rows = conn.execute(
        """
        SELECT * FROM debt_payments
        WHERE debt_id = ?
        ORDER BY payment_date DESC, id DESC
        LIMIT ?
        """,
        (debt_id, int(limit)),
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Leakage Acknowledgments CRUD (INT-006)
# ---------------------------------------------------------------------------

def _validate_leakage_ack_status(status: str) -> str:
    cleaned = status.strip().lower() if isinstance(status, str) else ""
    if cleaned not in VALID_LEAKAGE_ACK_STATUSES:
        raise ValueError(
            f"Invalid status '{status}'; expected one of {list(VALID_LEAKAGE_ACK_STATUSES)}"
        )
    return cleaned


def upsert_leakage_acknowledgment(
    conn: sqlite3.Connection,
    signal_type: str,
    fingerprint: str,
    status: str,
    note: str | None = None,
) -> dict:
    """Insert or update a leakage acknowledgment keyed by fingerprint."""
    clean_signal_type = signal_type.strip() if isinstance(signal_type, str) else ""
    if not clean_signal_type:
        raise ValueError("signal_type must be non-empty")
    clean_fingerprint = fingerprint.strip() if isinstance(fingerprint, str) else ""
    if not clean_fingerprint:
        raise ValueError("fingerprint must be non-empty")
    clean_status = _validate_leakage_ack_status(status)
    clean_note = note.strip() if isinstance(note, str) else note

    already_in_tx = conn.in_transaction
    conn.execute(
        """
        INSERT INTO leakage_acknowledgments (signal_type, fingerprint, status, note, updated_at)
        VALUES (?, ?, ?, ?, datetime('now'))
        ON CONFLICT(fingerprint) DO UPDATE SET
            signal_type = excluded.signal_type,
            status = excluded.status,
            note = excluded.note,
            updated_at = datetime('now')
        """,
        (clean_signal_type, clean_fingerprint, clean_status, clean_note),
    )
    if not already_in_tx:
        conn.commit()

    row = conn.execute(
        "SELECT * FROM leakage_acknowledgments WHERE fingerprint = ?",
        (clean_fingerprint,),
    ).fetchone()
    return dict(row)


def list_leakage_acknowledgments(
    conn: sqlite3.Connection,
    status: str | None = None,
    signal_type: str | None = None,
) -> list[dict]:
    """List leakage acknowledgments with optional status and signal_type filters."""
    query = "SELECT * FROM leakage_acknowledgments WHERE 1=1"
    params: list[object] = []

    if status is not None:
        clean_status = _validate_leakage_ack_status(status)
        query += " AND status = ?"
        params.append(clean_status)

    if signal_type is not None:
        clean_signal_type = signal_type.strip() if isinstance(signal_type, str) else ""
        if not clean_signal_type:
            raise ValueError("signal_type filter must be non-empty")
        query += " AND signal_type = ?"
        params.append(clean_signal_type)

    query += " ORDER BY updated_at DESC, id DESC"
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def get_leakage_acknowledgment(
    conn: sqlite3.Connection, fingerprint: str
) -> dict | None:
    """Fetch a single leakage acknowledgment by fingerprint, or None if not found."""
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        return None
    row = conn.execute(
        "SELECT * FROM leakage_acknowledgments WHERE fingerprint = ?",
        (fingerprint.strip(),),
    ).fetchone()
    return dict(row) if row is not None else None


def delete_leakage_acknowledgment(
    conn: sqlite3.Connection, fingerprint: str
) -> bool:
    """Delete a leakage acknowledgment by fingerprint. Returns True if deleted."""
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        return False
    already_in_tx = conn.in_transaction
    cur = conn.execute(
        "DELETE FROM leakage_acknowledgments WHERE fingerprint = ?",
        (fingerprint.strip(),),
    )
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Vector Store Helpers (sqlite-vec vec0 + pure-Python fallback, INV-09)
# ---------------------------------------------------------------------------

def is_vec0_enabled(conn: sqlite3.Connection) -> bool:
    """Return True if transaction_vectors is backed by sqlite-vec vec0, else False."""
    return _is_vec0_table(conn)


def _decode_embedding(raw_value: object) -> list[float] | None:
    """Decode a stored vector from float32 bytes (sqlite-vec) or JSON text fallback."""
    if raw_value is None:
        return None
    if isinstance(raw_value, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(raw_value)
        if not raw_bytes or len(raw_bytes) % 4 != 0:
            return None
        count = len(raw_bytes) // 4
        return list(struct.unpack(f"<{count}f", raw_bytes))
    if isinstance(raw_value, str):
        try:
            parsed = json.loads(raw_value)
        except Exception:
            return None
        if not isinstance(parsed, list):
            return None
        try:
            return [float(x) for x in parsed]
        except (TypeError, ValueError):
            return None
    if isinstance(raw_value, (list, tuple)):
        try:
            return [float(x) for x in raw_value]
        except (TypeError, ValueError):
            return None
    return None


def upsert_transaction_vector(
    conn: sqlite3.Connection, txn_id: int, embedding: list[float]
) -> None:
    """
    Upsert a transaction embedding into transaction_vectors.

    Uses DELETE + INSERT so both sqlite-vec vec0 virtual tables and plain-table
    fallbacks behave cleanly. Participates in caller's transaction if open.

    An embedding from data_load.embeddings says which encoder and text it comes from.
    One that does not is stored without a record, and is rebuilt when next needed.
    """
    if not embedding:
        return

    already_in_tx = conn.in_transaction
    floats = [float(x) for x in embedding]

    conn.execute("DELETE FROM transaction_vectors WHERE id = ?", (txn_id,))
    if _is_vec0_table(conn):
        try:
            import sqlite_vec

            payload: bytes | str = sqlite_vec.serialize_float32(floats)
        except Exception:
            payload = json.dumps(floats)
    else:
        payload = json.dumps(floats)

    conn.execute(
        "INSERT INTO transaction_vectors (id, embedding) VALUES (?, ?)",
        (txn_id, payload),
    )
    conn.execute("DELETE FROM transaction_vector_state WHERE id = ?", (txn_id,))
    backend = getattr(embedding, "backend", None)
    text_hash = getattr(embedding, "text_hash", None)
    if backend and text_hash:
        conn.execute(
            "INSERT INTO transaction_vector_state (id, backend, text_hash) VALUES (?, ?, ?)",
            (txn_id, backend, text_hash),
        )
    if not already_in_tx:
        conn.commit()


def list_vector_ids(conn: sqlite3.Connection, backend: str | None = None) -> set[int]:
    """Transactions with a stored vector; with a backend, only those it encoded."""
    if backend is None:
        return {int(r[0]) for r in conn.execute("SELECT id FROM transaction_vectors")}
    return {
        int(r[0])
        for r in conn.execute(
            "SELECT id FROM transaction_vector_state WHERE backend = ?", (backend,)
        )
    }


def list_vector_sources(conn: sqlite3.Connection) -> list[dict]:
    """Every transaction's searchable text fields, with the record of its stored vector."""
    return [
        dict(r)
        for r in conn.execute(
            """
            SELECT t.id, t.normalized_merchant, t.description, t.category, t.macro_group,
                   t.notes, s.backend AS vector_backend, s.text_hash AS vector_text_hash
            FROM transactions t
            LEFT JOIN transaction_vector_state s ON s.id = t.id
            ORDER BY t.id
            """
        )
    ]


def delete_transaction_vector(conn: sqlite3.Connection, txn_id: int) -> bool:
    """Delete a transaction embedding by transaction ID. Participates in open tx."""
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM transaction_vectors WHERE id = ?", (txn_id,))
    conn.execute("DELETE FROM transaction_vector_state WHERE id = ?", (txn_id,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


def get_transaction_vector(
    conn: sqlite3.Connection, txn_id: int
) -> list[float] | None:
    """Read a stored transaction embedding as list[float], or None if missing."""
    row = conn.execute(
        "SELECT embedding FROM transaction_vectors WHERE id = ?", (txn_id,)
    ).fetchone()
    if row is None:
        return None
    return _decode_embedding(row["embedding"])


def search_transaction_vectors(
    conn: sqlite3.Connection,
    query_embedding: list[float],
    top_k: int = 50,
    backend: str | None = None,
) -> list[dict]:
    """
    KNN semantic search over transaction_vectors.

    Vectors of different encoders cannot be compared: pass the query's backend to
    search only the vectors it encoded.

    Uses native sqlite-vec MATCH/k query when vec0 is active; otherwise computes
    exact cosine similarity and L2 distance in pure Python over stored vectors.
    Returns [{"id": int, "distance": float, "similarity": float}, ...].
    """
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
        raise ValueError("top_k must be an integer >= 1")
    if not isinstance(query_embedding, (list, tuple)) or len(query_embedding) != EMBEDDING_DIM:
        raise ValueError(f"query_embedding must have length {EMBEDDING_DIM}")

    q_floats: list[float] = []
    for x in query_embedding:
        if isinstance(x, bool) or x is None:
            raise ValueError("query_embedding elements must be finite numbers")
        try:
            val = float(x)
        except (TypeError, ValueError) as exc:
            raise ValueError("query_embedding elements must be finite numbers") from exc
        if not math.isfinite(val):
            raise ValueError("query_embedding elements must be finite numbers")
        q_floats.append(val)

    norm_q = math.sqrt(sum(v * v for v in q_floats))

    if _is_vec0_table(conn):
        import sqlite_vec

        q_blob = sqlite_vec.serialize_float32(q_floats)
        same_backend = (
            "AND id IN (SELECT id FROM transaction_vector_state WHERE backend = ?)"
            if backend is not None else ""
        )
        rows = conn.execute(
            f"""
            SELECT id, distance
            FROM transaction_vectors
            WHERE embedding MATCH ? AND k = ? {same_backend}
            ORDER BY distance ASC
            """,
            (q_blob, top_k) if backend is None else (q_blob, top_k, backend),
        ).fetchall()

        is_unit_query = abs(norm_q - 1.0) < 1e-3
        results: list[dict] = []
        for row in rows:
            dist = float(row["distance"])
            if is_unit_query and dist <= 2.0 + 1e-6:
                sim = max(-1.0, min(1.0, 1.0 - (dist * dist) / 2.0))
            else:
                sim = 1.0 / (1.0 + max(0.0, dist))
            results.append(
                {
                    "id": int(row["id"]),
                    "distance": round(dist, 6),
                    "similarity": round(sim, 6),
                }
            )
        return results

    # Plain-table pure-Python fallback
    rows = conn.execute("SELECT id, embedding FROM transaction_vectors").fetchall()
    allowed = None if backend is None else list_vector_ids(conn, backend)
    scored: list[dict] = []
    for row in rows:
        if allowed is not None and int(row["id"]) not in allowed:
            continue
        vec = _decode_embedding(row["embedding"])
        if vec is None or len(vec) != EMBEDDING_DIM:
            continue
        dot = 0.0
        sq_v = 0.0
        sq_diff = 0.0
        for q_val, v_val in zip(q_floats, vec):
            dot += q_val * v_val
            sq_v += v_val * v_val
            diff = q_val - v_val
            sq_diff += diff * diff
        norm_v = math.sqrt(sq_v)
        dist = math.sqrt(sq_diff)
        if norm_q == 0.0 or norm_v == 0.0:
            sim = 0.0
        else:
            sim = max(-1.0, min(1.0, dot / (norm_q * norm_v)))
        scored.append(
            {
                "id": int(row["id"]),
                "distance": round(dist, 6),
                "similarity": round(sim, 6),
            }
        )

    scored.sort(key=lambda item: (-item["similarity"], item["distance"], item["id"]))
    return scored[:top_k]


# ---------------------------------------------------------------------------
# Transactions CRUD & Intake Persistence
# ---------------------------------------------------------------------------

def get_transaction_by_id(conn: sqlite3.Connection, txn_id: int) -> dict | None:
    """Fetch a single transaction by primary key as a dict, or None if not found."""
    row = conn.execute(
        "SELECT * FROM transactions WHERE id = ?", (txn_id,)
    ).fetchone()
    return dict(row) if row is not None else None


def list_transactions(
    conn: sqlite3.Connection,
    *,
    limit: int = 100,
    offset: int = 0,
    category: str | None = None,
    uncategorized_only: bool = False,
    account_type: str | None = None,
    bank: str | None = None,
) -> list[dict]:
    """List transactions with optional filters for triage and API views."""
    if limit < 0 or offset < 0:
        raise ValueError("limit and offset must be >= 0")

    query = "SELECT * FROM transactions WHERE 1=1"
    params: list[object] = []

    if category is not None:
        query += " AND category = ?"
        params.append(category)
    if uncategorized_only:
        query += (
            " AND COALESCE(manual_override, 0) = 0"
            " AND (transfer_candidate = 1"
            "      OR (flow_type = 'investment_move'"
            "          AND id NOT IN (SELECT linked_transaction_id FROM investment_events"
            "                         WHERE linked_transaction_id IS NOT NULL))"
            "      OR (category = 'Other/Uncategorized'"
            "          AND excluded_from_budget = 0"
            "          AND flow_type != 'transfer'))"
        )
    if account_type is not None:
        query += " AND account_type = ?"
        params.append(account_type)
    if bank is not None:
        query += " AND bank = ?"
        params.append(bank)

    query += " ORDER BY date DESC, id DESC LIMIT ? OFFSET ?"
    params.extend([int(limit), int(offset)])

    return [dict(row) for row in conn.execute(query, params).fetchall()]


def update_transaction_override(
    conn: sqlite3.Connection,
    txn_id: int,
    *,
    category: str | None = None,
    macro_group: str | None = None,
    flow_type: str | None = None,
    excluded_from_budget: bool | None = None,
    notes: str | None = None,
    embedding: list[float] | None = None,
) -> dict | None:
    """
    Apply a manual user override to a transaction (sets manual_override = 1).

    Updates transaction fields and transaction_vectors atomically when an
    embedding is provided. Returns updated transaction dict, or None if not found.
    """
    existing = get_transaction_by_id(conn, txn_id)
    if existing is None:
        return None

    if flow_type is not None and flow_type not in VALID_FLOW_TYPES:
        raise ValueError(f"Invalid flow_type: {flow_type}")

    # A manual decision supersedes any automatic transfer state on this row (INV-08)
    updates: list[str] = [
        "manual_override = 1",
        "transfer_candidate = 0",
        "pre_transfer_flow_type = NULL",
    ]
    params: list[object] = []

    if category is not None:
        updates.append("category = ?")
        params.append(category)
    if macro_group is not None:
        updates.append("macro_group = ?")
        params.append(macro_group)
    if flow_type is not None:
        updates.append("flow_type = ?")
        params.append(flow_type)
        if excluded_from_budget is None:
            if flow_type == "transfer":
                updates.append("excluded_from_budget = 1")
            elif existing.get("flow_type") == "transfer":
                updates.append("excluded_from_budget = 0")
    if excluded_from_budget is not None:
        updates.append("excluded_from_budget = ?")
        params.append(1 if excluded_from_budget else 0)
    if notes is not None:
        updates.append("notes = ?")
        params.append(notes)

    params.append(txn_id)

    already_in_tx = conn.in_transaction
    if not already_in_tx:
        conn.execute("BEGIN TRANSACTION")
    try:
        conn.execute(
            f"UPDATE transactions SET {', '.join(updates)} WHERE id = ?",
            params,
        )
        if embedding is not None:
            upsert_transaction_vector(conn, txn_id, embedding)
        if not already_in_tx:
            conn.commit()
    except Exception:
        if not already_in_tx:
            conn.rollback()
        raise

    return get_transaction_by_id(conn, txn_id)


def update_transaction_classification(
    conn: sqlite3.Connection,
    txn_id: int,
    *,
    category: str,
    macro_group: str,
    flow_type: str,
    excluded_from_budget: bool,
    normalized_merchant: str | None = None,
    embedding: list[float] | None = None,
) -> bool:
    """
    Re-classify a transaction ONLY when manual_override = 0 (preserves INV-08).

    Returns True if the row was updated, False if missing or manually overridden.
    """
    if flow_type not in VALID_FLOW_TYPES:
        raise ValueError(f"Invalid flow_type: {flow_type}")

    excluded_int = 1 if (excluded_from_budget or flow_type == "transfer") else 0

    already_in_tx = conn.in_transaction
    if not already_in_tx:
        conn.execute("BEGIN TRANSACTION")
    try:
        if normalized_merchant is not None:
            cur = conn.execute(
                """
                UPDATE transactions
                SET category = ?,
                    macro_group = ?,
                    flow_type = ?,
                    excluded_from_budget = ?,
                    normalized_merchant = ?
                WHERE id = ? AND manual_override = 0
                """,
                (
                    category,
                    macro_group,
                    flow_type,
                    excluded_int,
                    normalized_merchant,
                    txn_id,
                ),
            )
        else:
            cur = conn.execute(
                """
                UPDATE transactions
                SET category = ?,
                    macro_group = ?,
                    flow_type = ?,
                    excluded_from_budget = ?
                WHERE id = ? AND manual_override = 0
                """,
                (category, macro_group, flow_type, excluded_int, txn_id),
            )

        updated = cur.rowcount > 0
        if updated and embedding is not None:
            upsert_transaction_vector(conn, txn_id, embedding)
        if not already_in_tx:
            conn.commit()
        return updated
    except Exception:
        if not already_in_tx:
            conn.rollback()
        raise


def update_transfer_state(
    conn: sqlite3.Connection,
    txn_id: int,
    *,
    flow_type: str,
    pre_transfer_flow_type: str | None,
    transfer_pair_id: int | None,
    transfer_candidate: bool,
) -> bool:
    """
    Persist automatic own-transfer detection for one transaction.

    Manually overridden rows keep their classification; only the pair link is stored.
    """
    if flow_type not in VALID_FLOW_TYPES:
        raise ValueError(f"Invalid flow_type: {flow_type}")
    cur = conn.execute(
        """
        UPDATE transactions
        SET transfer_pair_id = ?,
            flow_type = CASE WHEN manual_override = 1 THEN flow_type ELSE ? END,
            excluded_from_budget = CASE WHEN manual_override = 1 THEN excluded_from_budget ELSE ? END,
            pre_transfer_flow_type = CASE WHEN manual_override = 1 THEN NULL ELSE ? END,
            transfer_candidate = CASE WHEN manual_override = 1 THEN 0 ELSE ? END
        WHERE id = ?
        """,
        (
            transfer_pair_id,
            flow_type,
            1 if flow_type == "transfer" else 0,
            pre_transfer_flow_type,
            1 if transfer_candidate else 0,
            txn_id,
        ),
    )
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Owner Identities (INT-001 c4) — local only, never log these values
# ---------------------------------------------------------------------------

def _normalize_identity(kind: str, value: str) -> tuple[str, str, str]:
    """Validate an identity and return (kind, display value, normalized value)."""
    clean_kind = kind.strip().lower() if isinstance(kind, str) else ""
    if clean_kind not in VALID_IDENTITY_KINDS:
        raise ValueError(f"kind must be one of: {', '.join(VALID_IDENTITY_KINDS)}")
    clean_value = re.sub(r"\s+", " ", value).strip() if isinstance(value, str) else ""
    if not clean_value:
        raise ValueError("value must be non-empty")

    if clean_kind in ("cuit", "cbu"):
        expected = 11 if clean_kind == "cuit" else 22
        digits = re.sub(r"[\s.\-]", "", clean_value)
        if not re.fullmatch(rf"[0-9]{{{expected}}}", digits):
            raise ValueError(f"{clean_kind} must have {expected} digits")
        return clean_kind, clean_value, digits

    if clean_kind == "alias":
        if not re.fullmatch(r"[A-Za-z0-9.\-]{6,20}", clean_value):
            raise ValueError("alias must have 6 to 20 letters, digits, dots, or hyphens")
        return clean_kind, clean_value, clean_value.lower()

    folded = "".join(
        ch for ch in unicodedata.normalize("NFKD", clean_value) if not unicodedata.combining(ch)
    )
    words = re.findall(r"[a-z0-9]+", folded.lower())
    if len(words) < 2:
        raise ValueError("name must include first and last name")
    return clean_kind, clean_value, " ".join(words)


def list_owner_identities(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM owner_identities ORDER BY kind, id").fetchall()
    return [dict(row) for row in rows]


def create_owner_identity(conn: sqlite3.Connection, kind: str, value: str) -> dict:
    """Store an owner identity; storing the same one again returns the existing row."""
    clean_kind, clean_value, normalized = _normalize_identity(kind, value)
    already_in_tx = conn.in_transaction
    conn.execute(
        "INSERT INTO owner_identities (kind, value, normalized) VALUES (?, ?, ?) "
        "ON CONFLICT(kind, normalized) DO NOTHING",
        (clean_kind, clean_value, normalized),
    )
    if not already_in_tx:
        conn.commit()
    row = conn.execute(
        "SELECT * FROM owner_identities WHERE kind = ? AND normalized = ?",
        (clean_kind, normalized),
    ).fetchone()
    return dict(row)


def delete_owner_identity(conn: sqlite3.Connection, identity_id: int) -> bool:
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM owner_identities WHERE id = ?", (identity_id,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


def _adopt_generic_account_rows(
    conn: sqlite3.Connection, bank: str, incoming: list[dict]
) -> None:
    """
    Move rows stored under an undetermined account to the specific account now known.

    Older extractions stored deposit rows as plain 'account' and card rows without a
    network. When every such row of a stored statement also appears in the incoming
    one, it is the same statement: re-home the rows instead of duplicating them.
    """
    def _kind(account_type: str) -> str:
        return "tdc" if account_type == "tdc" else "deposit"

    available: dict[tuple, deque] = defaultdict(deque)
    for item in incoming:
        acct_type = item["account_type"]
        is_specific = (
            item["card_network"] is not None
            if acct_type == "tdc"
            else acct_type in ("checking", "savings", "wallet")
        )
        if is_specific:
            available[(_kind(acct_type), item["signature"])].append(item)
    if not available:
        return

    generic_rows = conn.execute(
        """
        SELECT t.id, t.source_file_id, t.account_id, t.account_type, t.currency,
               t.close_date, t.date, t.description, t.amount
        FROM transactions t
        WHERE t.bank = ?
          AND COALESCE(t.duplicate_key, '') NOT LIKE 'manual:%'
          AND (t.account_type = 'account'
               OR (t.account_type = 'tdc' AND t.card_network IS NULL))
        ORDER BY t.id
        """,
        (bank,),
    ).fetchall()
    by_statement: dict[tuple, list] = defaultdict(list)
    for row in generic_rows:
        by_statement[(row["source_file_id"], row["account_id"])].append(row)

    for (source_file_id, old_account_id), rows in by_statement.items():
        needed = Counter((_kind(row["account_type"]), _movement_signature(row)) for row in rows)
        if any(len(available.get(sig, ())) < count for sig, count in needed.items()):
            continue
        new_account_ids: set[int] = set()
        for row in rows:
            item = available[(_kind(row["account_type"]), _movement_signature(row))].popleft()
            taken = conn.execute(
                "SELECT 1 FROM transactions WHERE duplicate_key = ?", (item["duplicate_key"],)
            ).fetchone()
            if taken is not None:
                continue
            conn.execute(
                """
                UPDATE transactions
                SET account_id = ?, account_type = ?, card_network = ?, duplicate_key = ?
                WHERE id = ?
                """,
                (
                    item["account_id"],
                    item["account_type"],
                    item["card_network"],
                    item["duplicate_key"],
                    row["id"],
                ),
            )
            new_account_ids.add(item["account_id"])
        if len(new_account_ids) == 1:
            conn.execute(
                "UPDATE OR IGNORE upcoming_installments SET account_id = ? "
                "WHERE source_file_id = ? AND account_id = ?",
                (new_account_ids.pop(), source_file_id, old_account_id),
            )


def _resolve_flow_type(txn: dict) -> str:
    raw_flow = txn.get("flow_type")
    if raw_flow is not None:
        if raw_flow not in VALID_FLOW_TYPES:
            raise ValueError(f"Invalid flow_type: {raw_flow}")
        return raw_flow
    if txn.get("excluded_from_budget"):
        return "transfer"
    if float(txn["amount"]) > 0:
        return "refund"
    return "expense"


def write_intake_payload(
    file_name: str,
    bank: str,
    transactions: list[dict],
    upcoming_installments: list[dict] | None = None,
    file_id: str | None = None,
    db_path: str | None = None,
    close_date: str | None = None,
    balance_snapshots: list[dict] | None = None,
    reprocess: bool = False,
    on_persisted: Callable[[sqlite3.Connection], dict] | None = None,
    currency_exchanges: list[dict] | None = None,
) -> dict:
    """
    Task 4: Database Write.

    Atomically persists accounts, categorized transactions, upcoming installments,
    statement balance snapshots, and vector embeddings inside one SQLite
    transaction. Uses statement-scoped occurrence indexing so legitimate
    identical same-day charges both persist while re-ingesting the same
    statement remains idempotent (INV-06).
    Marks source file as processed only after successful commit.

    reprocess=True loads an already processed statement again and adds only the
    movements that are missing. on_persisted runs inside the same transaction, after
    all rows are stored and before commit; its result is returned as "transfers".

    Returns:
      {
        "file": file_name,
        "bank": bank,
        "transactions_written": count,
        "transactions_skipped": rows already stored, never dropped silently,
        "balance_snapshots_written": snap_count,
        "status": "committed",
      }
    """
    target_file_id = file_id or file_name
    upcoming = upcoming_installments or []
    snapshots = balance_snapshots or []

    with fresh_connection(db_path) as conn:
        init_db(conn)

        if is_file_processed(conn, target_file_id) and not reprocess:
            return {
                "file": file_name,
                "bank": bank,
                "transactions_written": 0,
                "transactions_skipped": len(transactions),
                "balance_snapshots_written": 0,
                "status": "already_processed",
            }

        try:
            conn.execute("BEGIN TRANSACTION")

            written_count = 0
            skipped_count = 0
            occurrence_counts: Counter = Counter()
            prepared: list[dict] = []
            tdc_account_by_network: dict[str | None, int] = {}
            default_tdc_account_id: int | None = None
            first_tdc_close_date: str | None = None
            first_any_close_date: str | None = None

            for txn in transactions:
                account_id = txn.get("account_id")
                if account_id is None:
                    account_id = get_or_create_account(
                        conn,
                        bank=bank,
                        account_type=txn["account_type"],
                        card_network=txn.get("card_network"),
                        currency=txn.get("currency", "ARS"),
                        name=txn.get("account_name"),
                    )

                signature = _movement_signature({
                    "currency": txn.get("currency"),
                    "close_date": txn.get("close_date"),
                    "date": txn["date"],
                    "description": txn["description"],
                    "amount": txn["amount"],
                })
                occurrence_index = occurrence_counts[(account_id, signature)]
                occurrence_counts[(account_id, signature)] += 1
                currency, sig_close_date, *_ = signature
                prepared.append({
                    "txn": txn,
                    "account_id": account_id,
                    "account_type": (txn["account_type"] or "").strip().lower(),
                    "card_network": txn.get("card_network"),
                    "signature": signature,
                    "duplicate_key": transaction_duplicate_key(
                        {**txn, "currency": currency, "close_date": sig_close_date},
                        occurrence_index=occurrence_index,
                        account_id=account_id,
                    ),
                })

                txn_close_date = str(txn.get("close_date") or "").strip() or None
                if txn_close_date and first_any_close_date is None:
                    first_any_close_date = txn_close_date
                if (txn.get("account_type") or "").strip().lower() == "tdc":
                    net_key = (
                        txn["card_network"].strip().lower()
                        if txn.get("card_network")
                        else None
                    )
                    tdc_account_by_network.setdefault(net_key, account_id)
                    if default_tdc_account_id is None:
                        default_tdc_account_id = account_id
                    if txn_close_date and first_tdc_close_date is None:
                        first_tdc_close_date = txn_close_date

            _adopt_generic_account_rows(conn, bank, prepared)

            # When reprocessing, a model may word a stored movement differently. Match
            # leftovers of this same file by account, date, and amount before inserting.
            reworded: Counter = Counter()
            if reprocess:
                incoming_keys = {item["duplicate_key"] for item in prepared}
                for row in conn.execute(
                    "SELECT account_id, currency, date, amount, duplicate_key "
                    "FROM transactions WHERE source_file_id = ?",
                    (target_file_id,),
                ).fetchall():
                    if row["duplicate_key"] not in incoming_keys:
                        reworded[
                            (row["account_id"], row["currency"], row["date"], f"{row['amount']:.2f}")
                        ] += 1

            for item in prepared:
                txn = item["txn"]
                account_id = item["account_id"]
                duplicate_key = item["duplicate_key"]
                if conn.execute(
                    "SELECT 1 FROM transactions WHERE duplicate_key = ?", (duplicate_key,)
                ).fetchone():
                    if txn.get("counterparty_id"):
                        # Rows stored before v11 learn it when the statement is read again
                        conn.execute(
                            "UPDATE transactions SET counterparty_id = ? "
                            "WHERE duplicate_key = ? AND counterparty_id IS NULL",
                            (txn["counterparty_id"], duplicate_key),
                        )
                    skipped_count += 1
                    continue
                currency, _, sig_date, _, sig_amount = item["signature"]
                loose_key = (account_id, currency, sig_date, sig_amount)
                if reworded[loose_key] > 0:
                    reworded[loose_key] -= 1
                    skipped_count += 1
                    continue

                flow_type = _resolve_flow_type(txn)
                excluded = 1 if (txn.get("excluded_from_budget") or flow_type == "transfer") else 0
                normalized_merchant = txn.get("normalized_merchant") or txn["description"]
                notes = txn.get("notes")
                manual_override = 1 if txn.get("manual_override") else 0

                cur = conn.execute(
                    """
                    INSERT INTO transactions (
                        source_file_id, file_name, bank, account_type, card_network,
                        account_id, close_date, date, description, normalized_merchant,
                        amount, currency, installment, category, macro_group,
                        flow_type, excluded_from_budget, notes, manual_override, duplicate_key,
                        counterparty_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_file_id,
                        file_name,
                        bank,
                        txn["account_type"],
                        txn.get("card_network"),
                        account_id,
                        txn.get("close_date"),
                        txn["date"],
                        txn["description"],
                        normalized_merchant,
                        txn["amount"],
                        txn.get("currency", "ARS"),
                        txn.get("installment"),
                        txn["category"],
                        txn["macro_group"],
                        flow_type,
                        excluded,
                        notes,
                        manual_override,
                        duplicate_key,
                        txn.get("counterparty_id"),
                    ),
                )
                txn_id = cur.lastrowid

                # Write embedding to vector store in the same transaction
                embedding = txn.get("embedding")
                if embedding:
                    upsert_transaction_vector(conn, txn_id, embedding)
                written_count += 1

            for inst in upcoming:
                inst_currency = str(inst.get("currency") or "ARS").strip().upper() or "ARS"
                inst_close_date = str(
                    inst.get("statement_close_date")
                    or close_date
                    or first_tdc_close_date
                    or first_any_close_date
                    or ""
                ).strip()

                inst_account_id = inst.get("account_id")
                if inst_account_id is None:
                    inst_network = inst.get("card_network")
                    inst_network_norm = (
                        inst_network.strip().lower() if inst_network else None
                    )
                    if inst_network_norm is not None:
                        inst_account_id = tdc_account_by_network.get(inst_network_norm)
                        if inst_account_id is None:
                            inst_account_id = get_or_create_account(
                                conn,
                                bank=bank,
                                account_type="tdc",
                                card_network=inst_network_norm,
                                currency=inst_currency,
                            )
                    elif default_tdc_account_id is not None:
                        inst_account_id = default_tdc_account_id
                    else:
                        inst_account_id = get_or_create_account(
                            conn,
                            bank=bank,
                            account_type="tdc",
                            card_network=None,
                            currency=inst_currency,
                        )

                conn.execute(
                    """
                    INSERT OR IGNORE INTO upcoming_installments (
                        source_file_id, file_name, bank, account_id,
                        statement_close_date, month, amount, currency
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        target_file_id,
                        file_name,
                        bank,
                        inst_account_id,
                        inst_close_date,
                        inst["month"],
                        inst["amount"],
                        inst_currency,
                    ),
                )

            balance_snapshots_written = 0
            for snap in snapshots:
                snap_account_id = snap.get("account_id")
                if snap_account_id is None:
                    snap_account_id = get_or_create_account(
                        conn,
                        bank=bank,
                        account_type=snap.get("account_type") or "savings",
                        card_network=snap.get("card_network"),
                        currency=snap.get("currency", "ARS"),
                        name=snap.get("account_name"),
                    )
                if reprocess and conn.execute(
                    "SELECT 1 FROM balance_snapshots WHERE account_id = ? AND as_of_date = ? "
                    "AND currency = ? AND source = 'manual'",
                    (snap_account_id, snap["as_of_date"], snap.get("currency", "ARS")),
                ).fetchone():
                    continue  # keep the user's corrected balance
                upsert_balance_snapshot(
                    conn,
                    account_id=snap_account_id,
                    as_of_date=snap["as_of_date"],
                    balance=snap["balance"],
                    currency=snap.get("currency", "ARS"),
                    source=snap.get("source") or "statement",
                    note=snap.get("note"),
                )
                balance_snapshots_written += 1

            for exchange in currency_exchanges or []:
                # Numbered by the broker, so overlapping statements do not repeat it (INV-06)
                conn.execute(
                    """
                    INSERT INTO currency_exchanges (
                        reference, source_file_id, file_name, date, usd_amount, ars_amount, instrument
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(reference) DO UPDATE SET
                        date = excluded.date, usd_amount = excluded.usd_amount,
                        ars_amount = excluded.ars_amount, instrument = excluded.instrument
                    """,
                    (
                        exchange["reference"], target_file_id, file_name, exchange["date"],
                        exchange["usd_amount"], exchange["ars_amount"], exchange.get("instrument"),
                    ),
                )

            # Mark source file as processed inside the same transaction
            conn.execute(
                "INSERT OR REPLACE INTO processed_files (file_id, file_name, bank) VALUES (?, ?, ?)",
                (target_file_id, file_name, bank),
            )

            transfer_stats = on_persisted(conn) if on_persisted is not None else {}

            conn.commit()

            return {
                "file": file_name,
                "bank": bank,
                "transactions_written": written_count,
                "transactions_skipped": skipped_count,
                "transfers": transfer_stats,
                "balance_snapshots_written": balance_snapshots_written,
                "currency_exchanges": len(currency_exchanges or []),
                "status": "committed",
            }
        except Exception as e:
            conn.rollback()
            log_error(conn, file_name, "Task 4 Database Write", str(e))
            raise RuntimeError(f"Database write failed for file '{file_name}': {e}") from e


# ---------------------------------------------------------------------------
# Manual Cash-Flow Transactions CRUD (INT-003, INV-03, INV-05)
# ---------------------------------------------------------------------------

def create_manual_transaction(
    conn: sqlite3.Connection,
    *,
    date: str,
    description: str,
    amount: float,
    currency: str = "ARS",
    flow_type: str = "income",
    category: str = "Other/Uncategorized",
    macro_group: str = "10% Leisure & Others",
    account_type: str = "checking",
    bank: str = "manual",
    notes: str | None = None,
    normalized_merchant: str | None = None,
    embedding: list[float] | None = None,
) -> dict:
    """
    Insert a manual cash-flow entry (source_file_id='manual', file_name='manual_entry').

    Enforces canonical sign convention from intent/domain.md:
      - expense -> -abs(amount)
      - income, refund -> +abs(amount)
      - transfer, investment_move -> caller sign preserved
    Sets excluded_from_budget=1 for transfers (INV-03) and manual_override=1.
    """
    clean_date = _validate_iso_date(date, "date")
    clean_description = description.strip() if isinstance(description, str) else ""
    if not clean_description:
        raise ValueError("description must be non-empty")
    numeric_amount = _validate_nonzero_amount(amount, "amount")
    clean_currency = _validate_currency(currency)

    clean_flow_type = flow_type.strip() if isinstance(flow_type, str) else ""
    if clean_flow_type not in VALID_FLOW_TYPES:
        raise ValueError(f"Invalid flow_type: {flow_type}")

    clean_category = category.strip() if isinstance(category, str) else ""
    if not clean_category:
        raise ValueError("category must be non-empty")
    clean_macro_group = macro_group.strip() if isinstance(macro_group, str) else ""
    if not clean_macro_group:
        raise ValueError("macro_group must be non-empty")
    clean_account_type = account_type.strip().lower() if isinstance(account_type, str) else ""
    if not clean_account_type:
        raise ValueError("account_type must be non-empty")
    clean_bank = bank.strip().lower() if isinstance(bank, str) else ""
    if not clean_bank:
        raise ValueError("bank must be non-empty")

    clean_notes = notes.strip() if isinstance(notes, str) else notes
    clean_merchant = (
        normalized_merchant.strip()
        if isinstance(normalized_merchant, str) and normalized_merchant.strip()
        else clean_description
    )

    if clean_flow_type == "expense":
        signed_amount = -abs(numeric_amount)
    elif clean_flow_type in ("income", "refund"):
        signed_amount = abs(numeric_amount)
    else:
        signed_amount = numeric_amount

    excluded_int = 1 if clean_flow_type == "transfer" else 0
    duplicate_key = f"manual:{uuid.uuid4().hex}"

    already_in_tx = conn.in_transaction
    if not already_in_tx:
        conn.execute("BEGIN TRANSACTION")
    try:
        account_id = get_or_create_account(
            conn,
            bank=clean_bank,
            account_type=clean_account_type,
            card_network=None,
            currency=clean_currency,
        )
        cur = conn.execute(
            """
            INSERT INTO transactions (
                source_file_id, file_name, bank, account_type, card_network,
                account_id, close_date, date, description, normalized_merchant,
                amount, currency, installment, category, macro_group,
                flow_type, excluded_from_budget, notes, manual_override, duplicate_key
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "manual",
                "manual_entry",
                clean_bank,
                clean_account_type,
                None,
                account_id,
                None,
                clean_date,
                clean_description,
                clean_merchant,
                signed_amount,
                clean_currency,
                None,
                clean_category,
                clean_macro_group,
                clean_flow_type,
                excluded_int,
                clean_notes,
                1,
                duplicate_key,
            ),
        )
        txn_id = int(cur.lastrowid)
        if embedding:
            upsert_transaction_vector(conn, txn_id, embedding)
        if not already_in_tx:
            conn.commit()
    except Exception:
        if not already_in_tx:
            conn.rollback()
        raise

    return get_transaction_by_id(conn, txn_id)


def list_manual_transactions(
    conn: sqlite3.Connection,
    *,
    month: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """List manual cash-flow transactions (source_file_id='manual'), optionally filtered by YYYY-MM."""
    if limit < 0:
        raise ValueError("limit must be >= 0")

    query = "SELECT * FROM transactions WHERE source_file_id = 'manual'"
    params: list[object] = []
    if month is not None:
        clean_month = _validate_budget_month(month, allow_default=False)
        query += " AND strftime('%Y-%m', date) = ?"
        params.append(clean_month)
    query += " ORDER BY date DESC, id DESC LIMIT ?"
    params.append(int(limit))
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def delete_manual_transaction(conn: sqlite3.Connection, txn_id: int) -> bool:
    """
    Delete a manual cash-flow transaction and its vector row atomically.

    Refuses to delete statement-ingested rows (enforces source_file_id = 'manual', INV-05).
    Returns True if deleted, False if missing or not a manual entry.
    """
    already_in_tx = conn.in_transaction
    if not already_in_tx:
        conn.execute("BEGIN TRANSACTION")
    try:
        cur = conn.execute(
            "DELETE FROM transactions WHERE id = ? AND source_file_id = 'manual'",
            (txn_id,),
        )
        deleted = cur.rowcount > 0
        if deleted:
            delete_transaction_vector(conn, txn_id)
        if not already_in_tx:
            conn.commit()
        return deleted
    except Exception:
        if not already_in_tx:
            conn.rollback()
        raise


# ---------------------------------------------------------------------------
# Duplicate Movements (INT-001 c7) — removals are archived and reversible
# These helpers never commit: the caller owns the transaction.
# ---------------------------------------------------------------------------

def list_duplicate_exceptions(conn: sqlite3.Connection) -> set[frozenset[str]]:
    """Pairs of movements, by duplicate_key, that the user decided to keep."""
    return {
        frozenset((row["key_a"], row["key_b"]))
        for row in conn.execute("SELECT key_a, key_b FROM duplicate_exceptions")
    }


def add_duplicate_exception(conn: sqlite3.Connection, key_a: str, key_b: str) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO duplicate_exceptions (key_a, key_b) VALUES (?, ?)",
        tuple(sorted((key_a, key_b))),
    )


def remove_duplicate_transaction(
    conn: sqlite3.Connection, removed_id: int, kept_id: int
) -> None:
    """
    Archive and delete a duplicate. The kept row inherits the user's own changes
    (classification, notes, and investment link) when it has none.
    """
    removed = get_transaction_by_id(conn, removed_id)
    kept = get_transaction_by_id(conn, kept_id)
    if removed is None or kept is None or removed_id == kept_id:
        raise LookupError("Movement not found.")

    if removed["manual_override"] and not kept["manual_override"]:
        conn.execute(
            """
            UPDATE transactions
            SET category = ?, macro_group = ?, flow_type = ?, excluded_from_budget = ?,
                manual_override = 1, transfer_candidate = 0, pre_transfer_flow_type = NULL
            WHERE id = ?
            """,
            (
                removed["category"], removed["macro_group"], removed["flow_type"],
                removed["excluded_from_budget"], kept_id,
            ),
        )
    if removed["notes"] and not kept["notes"]:
        conn.execute("UPDATE transactions SET notes = ? WHERE id = ?", (removed["notes"], kept_id))
    if not conn.execute(
        "SELECT 1 FROM investment_events WHERE linked_transaction_id = ?", (kept_id,)
    ).fetchone():
        conn.execute(
            "UPDATE investment_events SET linked_transaction_id = ? WHERE linked_transaction_id = ?",
            (kept_id, removed_id),
        )

    conn.execute(
        "INSERT OR REPLACE INTO removed_duplicates (duplicate_key, kept_transaction_id, row_json) "
        "VALUES (?, ?, ?)",
        (removed["duplicate_key"], kept_id, json.dumps(removed)),
    )
    conn.execute(
        "UPDATE removed_duplicates SET kept_transaction_id = ? WHERE kept_transaction_id = ?",
        (kept_id, removed_id),
    )
    delete_transaction_vector(conn, removed_id)
    conn.execute("DELETE FROM transactions WHERE id = ?", (removed_id,))


def list_removed_duplicates(conn: sqlite3.Connection, limit: int = 200) -> list[dict]:
    """Return removed duplicates, newest first, with the file of the movement that was kept."""
    rows = conn.execute(
        """
        SELECT r.id, r.removed_at, r.row_json, t.file_name AS kept_file_name
        FROM removed_duplicates r
        LEFT JOIN transactions t ON t.id = r.kept_transaction_id
        ORDER BY r.id DESC LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [
        {
            "id": row["id"], "removed_at": row["removed_at"],
            "kept_file_name": row["kept_file_name"], "transaction": json.loads(row["row_json"]),
        }
        for row in rows
    ]


def restore_duplicate_transaction(conn: sqlite3.Connection, removal_id: int) -> dict:
    """Put a removed movement back and remember that both must stay. Returns the row."""
    removal = conn.execute(
        "SELECT * FROM removed_duplicates WHERE id = ?", (removal_id,)
    ).fetchone()
    if removal is None:
        raise LookupError("Removed movement not found.")
    row = json.loads(removal["row_json"])
    if conn.execute(
        "SELECT 1 FROM transactions WHERE duplicate_key = ?", (row["duplicate_key"],)
    ).fetchone():
        raise ValueError("This movement is already stored again.")

    row["transfer_pair_id"] = None
    columns = [r[1] for r in conn.execute("PRAGMA table_info(transactions)") if r[1] in row]
    conn.execute(
        f"INSERT INTO transactions ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))})",
        [row[column] for column in columns],
    )
    kept = get_transaction_by_id(conn, removal["kept_transaction_id"])
    if kept is not None:
        add_duplicate_exception(conn, row["duplicate_key"], kept["duplicate_key"])
    conn.execute("DELETE FROM removed_duplicates WHERE id = ?", (removal_id,))
    return row


def get_all_transactions(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM transactions").fetchall()


def totals_by_macro_group(
    conn: sqlite3.Connection,
    start_date: str | None = None,
    end_date: str | None = None,
) -> list[sqlite3.Row]:
    query = """
        SELECT macro_group, category, SUM(amount) AS total, COUNT(*) AS txn_count
        FROM transactions
        WHERE excluded_from_budget = 0
    """
    params: list[object] = []
    if start_date and end_date:
        query += " AND date BETWEEN ? AND ?"
        params.extend([start_date, end_date])
    query += " GROUP BY macro_group, category"
    return conn.execute(query, params).fetchall()


# ---------------------------------------------------------------------------
# Investments & Investment Events CRUD (INT-008, INV-01, INV-04, INV-06, INV-07)
# ---------------------------------------------------------------------------

_INVESTMENT_UPDATABLE_FIELDS = frozenset({
    "account_id",
    "name",
    "vehicle_type",
    "liquidity_tier",
    "jurisdiction",
    "currency",
    "ticker",
    "custodian",
    "quantity",
    "cost_basis",
    "current_value",
    "coupon_rate_pct",
    "coupon_frequency",
    "maturity_date",
    "next_payout_date",
    "recurring_target_amount",
    "recurring_frequency",
    "unlock_date",
    "annual_fee_pct",
    "linked_debt_id",
    "as_of_date",
    "notes",
    "is_active",
})


@contextmanager
def _atomic_tx(conn: sqlite3.Connection, prefix: str = "sp_tx"):
    """Transaction context manager using SAVEPOINT when nested inside an open transaction."""
    already_in_tx = conn.in_transaction
    sp_name = f"{prefix}_{uuid.uuid4().hex}"
    if already_in_tx:
        conn.execute(f"SAVEPOINT {sp_name}")
    else:
        conn.execute("BEGIN TRANSACTION")
    try:
        yield
        if already_in_tx:
            conn.execute(f"RELEASE SAVEPOINT {sp_name}")
        else:
            conn.commit()
    except Exception:
        if already_in_tx:
            conn.execute(f"ROLLBACK TO SAVEPOINT {sp_name}")
            conn.execute(f"RELEASE SAVEPOINT {sp_name}")
        else:
            conn.rollback()
        raise


def _infer_liquidity_tier(vehicle_type: str) -> str:
    if vehicle_type == "real_estate":
        return "illiquid_equity"
    if vehicle_type == "retirement":
        return "long_term_locked"
    return "market_liquid"


def _validate_enum(value: object, valid_values: tuple[str, ...], field_name: str) -> str:
    cleaned = value.strip().lower() if isinstance(value, str) else ""
    if cleaned not in valid_values:
        raise ValueError(
            f"Invalid {field_name} '{value}'; expected one of {list(valid_values)}"
        )
    return cleaned


def _validate_optional_str(value: object, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string or None")
    cleaned = value.strip()
    return cleaned or None


def _validate_int_id(value: object, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field_name} must be an integer")
    return value


def _fetch_enriched_investment_event(
    conn: sqlite3.Connection, event_id: int
) -> dict | None:
    row = conn.execute(
        """
        SELECT
            e.*,
            i.name AS investment_name,
            i.vehicle_type AS vehicle_type,
            i.ticker AS ticker
        FROM investment_events e
        JOIN investments i ON i.id = e.investment_id
        WHERE e.id = ?
        """,
        (event_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def get_investment_by_id(conn: sqlite3.Connection, investment_id: int) -> dict | None:
    """Fetch a single investment holding by primary key as a dict, or None if not found."""
    row = conn.execute(
        "SELECT * FROM investments WHERE id = ?", (investment_id,)
    ).fetchone()
    return dict(row) if row is not None else None


def create_investment(
    conn: sqlite3.Connection,
    *,
    name: str,
    vehicle_type: str,
    currency: str = "USD",
    liquidity_tier: str | None = None,
    jurisdiction: str = "onshore",
    account_id: int | None = None,
    ticker: str | None = None,
    custodian: str | None = None,
    quantity: float | None = None,
    cost_basis: float = 0.0,
    current_value: float = 0.0,
    coupon_rate_pct: float | None = None,
    coupon_frequency: str | None = None,
    maturity_date: str | None = None,
    next_payout_date: str | None = None,
    recurring_target_amount: float | None = None,
    recurring_frequency: str | None = None,
    unlock_date: str | None = None,
    annual_fee_pct: float | None = None,
    linked_debt_id: int | None = None,
    as_of_date: str | None = None,
    notes: str | None = None,
    is_active: bool = True,
) -> dict:
    """Create an investment holding and its initial valuation event atomically."""
    clean_name = name.strip() if isinstance(name, str) else ""
    if not clean_name:
        raise ValueError("name must be non-empty")

    clean_vehicle = _validate_enum(vehicle_type, VALID_VEHICLE_TYPES, "vehicle_type")
    clean_tier = (
        _infer_liquidity_tier(clean_vehicle)
        if liquidity_tier is None
        else _validate_enum(liquidity_tier, VALID_LIQUIDITY_TIERS, "liquidity_tier")
    )
    clean_jurisdiction = _validate_enum(jurisdiction, VALID_JURISDICTIONS, "jurisdiction")
    clean_currency = _validate_currency(currency)

    clean_account_id: int | None = None
    if account_id is not None:
        clean_account_id = _validate_int_id(account_id, "account_id")
        if get_account_by_id(conn, clean_account_id) is None:
            raise LookupError(f"Account {clean_account_id} not found")

    clean_debt_id: int | None = None
    if linked_debt_id is not None:
        clean_debt_id = _validate_int_id(linked_debt_id, "linked_debt_id")
        if get_debt_by_id(conn, clean_debt_id) is None:
            raise LookupError(f"Debt {clean_debt_id} not found")

    clean_ticker = _validate_optional_str(ticker, "ticker")
    clean_custodian = _validate_optional_str(custodian, "custodian")
    clean_notes = _validate_optional_str(notes, "notes")

    clean_quantity = (
        None
        if quantity is None
        else _validate_nonnegative_number(quantity, "quantity")
    )
    clean_cost_basis = _validate_nonnegative_number(cost_basis, "cost_basis")
    clean_current_value = _validate_nonnegative_number(current_value, "current_value")
    clean_coupon_rate = (
        None
        if coupon_rate_pct is None
        else _validate_nonnegative_number(coupon_rate_pct, "coupon_rate_pct")
    )
    clean_coupon_freq = (
        None
        if coupon_frequency is None
        else _validate_enum(
            coupon_frequency, VALID_COUPON_FREQUENCIES, "coupon_frequency"
        )
    )
    clean_maturity = (
        None
        if maturity_date is None
        else _validate_iso_date(maturity_date, "maturity_date")
    )
    clean_next_payout = (
        None
        if next_payout_date is None
        else _validate_iso_date(next_payout_date, "next_payout_date")
    )
    clean_recurring_amt = (
        None
        if recurring_target_amount is None
        else _validate_nonnegative_number(
            recurring_target_amount, "recurring_target_amount"
        )
    )
    clean_recurring_freq = (
        None
        if recurring_frequency is None
        else _validate_enum(
            recurring_frequency, VALID_RECURRING_FREQUENCIES, "recurring_frequency"
        )
    )
    clean_unlock = (
        None
        if unlock_date is None
        else _validate_iso_date(unlock_date, "unlock_date")
    )
    clean_fee_pct = (
        None
        if annual_fee_pct is None
        else _validate_nonnegative_number(annual_fee_pct, "annual_fee_pct")
    )
    clean_as_of = (
        datetime.now().strftime("%Y-%m-%d")
        if as_of_date is None
        else _validate_iso_date(as_of_date, "as_of_date")
    )
    active_int = 1 if bool(is_active) else 0

    with _atomic_tx(conn, "sp_create_inv"):
        cur = conn.execute(
            """
            INSERT INTO investments (
                account_id, name, vehicle_type, liquidity_tier, jurisdiction,
                currency, ticker, custodian, quantity, cost_basis, current_value,
                coupon_rate_pct, coupon_frequency, maturity_date, next_payout_date,
                recurring_target_amount, recurring_frequency, unlock_date,
                annual_fee_pct, linked_debt_id, as_of_date, notes, is_active,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
            """,
            (
                clean_account_id,
                clean_name,
                clean_vehicle,
                clean_tier,
                clean_jurisdiction,
                clean_currency,
                clean_ticker,
                clean_custodian,
                clean_quantity,
                clean_cost_basis,
                clean_current_value,
                clean_coupon_rate,
                clean_coupon_freq,
                clean_maturity,
                clean_next_payout,
                clean_recurring_amt,
                clean_recurring_freq,
                clean_unlock,
                clean_fee_pct,
                clean_debt_id,
                clean_as_of,
                clean_notes,
                active_int,
            ),
        )
        inv_id = int(cur.lastrowid)
        conn.execute(
            """
            INSERT INTO investment_events (
                investment_id, event_date, event_type, amount, currency, note
            ) VALUES (?, ?, 'valuation', ?, ?, ?)
            """,
            (inv_id, clean_as_of, clean_current_value, clean_currency, "Initial valuation"),
        )

    return get_investment_by_id(conn, inv_id)


def list_investments(
    conn: sqlite3.Connection,
    *,
    active_only: bool = True,
    vehicle_type: str | None = None,
    liquidity_tier: str | None = None,
) -> list[dict]:
    """List investment holdings with optional active, vehicle_type, and liquidity_tier filters."""
    query = "SELECT * FROM investments WHERE 1=1"
    params: list[object] = []

    if active_only:
        query += " AND is_active = 1"
    if vehicle_type is not None:
        clean_vehicle = _validate_enum(vehicle_type, VALID_VEHICLE_TYPES, "vehicle_type")
        query += " AND vehicle_type = ?"
        params.append(clean_vehicle)
    if liquidity_tier is not None:
        clean_tier = _validate_enum(liquidity_tier, VALID_LIQUIDITY_TIERS, "liquidity_tier")
        query += " AND liquidity_tier = ?"
        params.append(clean_tier)

    query += " ORDER BY is_active DESC, vehicle_type ASC, name ASC, id ASC"
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def update_investment(
    conn: sqlite3.Connection, investment_id: int, **fields
) -> dict | None:
    """Update fields on an existing investment holding with strict validation."""
    unknown = set(fields) - _INVESTMENT_UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"Unsupported investment field(s): {sorted(unknown)}")

    existing = get_investment_by_id(conn, investment_id)
    if existing is None:
        return None

    validated: dict[str, object] = {}

    for key, val in fields.items():
        if val is _UNSET:
            continue
        if key == "name":
            clean = val.strip() if isinstance(val, str) else ""
            if not clean:
                raise ValueError("name must be non-empty")
            validated["name"] = clean
        elif key == "vehicle_type":
            validated["vehicle_type"] = _validate_enum(
                val, VALID_VEHICLE_TYPES, "vehicle_type"
            )
        elif key == "liquidity_tier":
            validated["liquidity_tier"] = _validate_enum(
                val, VALID_LIQUIDITY_TIERS, "liquidity_tier"
            )
        elif key == "jurisdiction":
            validated["jurisdiction"] = _validate_enum(
                val, VALID_JURISDICTIONS, "jurisdiction"
            )
        elif key == "currency":
            validated["currency"] = _validate_currency(val)
        elif key == "account_id":
            if val is None:
                validated["account_id"] = None
            else:
                acct_id = _validate_int_id(val, "account_id")
                if get_account_by_id(conn, acct_id) is None:
                    raise LookupError(f"Account {acct_id} not found")
                validated["account_id"] = acct_id
        elif key == "linked_debt_id":
            if val is None:
                validated["linked_debt_id"] = None
            else:
                debt_id = _validate_int_id(val, "linked_debt_id")
                if get_debt_by_id(conn, debt_id) is None:
                    raise LookupError(f"Debt {debt_id} not found")
                validated["linked_debt_id"] = debt_id
        elif key in ("ticker", "custodian", "notes"):
            validated[key] = _validate_optional_str(val, key)
        elif key in ("cost_basis", "current_value"):
            validated[key] = _validate_nonnegative_number(val, key)
        elif key in (
            "quantity",
            "coupon_rate_pct",
            "recurring_target_amount",
            "annual_fee_pct",
        ):
            validated[key] = (
                None if val is None else _validate_nonnegative_number(val, key)
            )
        elif key == "coupon_frequency":
            validated[key] = (
                None
                if val is None
                else _validate_enum(val, VALID_COUPON_FREQUENCIES, "coupon_frequency")
            )
        elif key == "recurring_frequency":
            validated[key] = (
                None
                if val is None
                else _validate_enum(
                    val, VALID_RECURRING_FREQUENCIES, "recurring_frequency"
                )
            )
        elif key in ("maturity_date", "next_payout_date", "unlock_date"):
            validated[key] = None if val is None else _validate_iso_date(val, key)
        elif key == "as_of_date":
            validated[key] = _validate_iso_date(val, "as_of_date")
        elif key == "is_active":
            if val is None:
                raise ValueError("is_active must be a boolean")
            validated["is_active"] = 1 if bool(val) else 0

    if not validated:
        return existing

    assignments = [f"{col} = ?" for col in validated]
    assignments.append("updated_at = datetime('now')")
    params = list(validated.values()) + [investment_id]

    already_in_tx = conn.in_transaction
    conn.execute(
        f"UPDATE investments SET {', '.join(assignments)} WHERE id = ?",
        params,
    )
    if not already_in_tx:
        conn.commit()
    return get_investment_by_id(conn, investment_id)


def delete_investment(conn: sqlite3.Connection, investment_id: int) -> bool:
    """Delete an investment holding (cascades to investment_events). Returns True if deleted."""
    already_in_tx = conn.in_transaction
    cur = conn.execute("DELETE FROM investments WHERE id = ?", (investment_id,))
    if not already_in_tx:
        conn.commit()
    return cur.rowcount > 0


def record_investment_event(
    conn: sqlite3.Connection,
    *,
    investment_id: int,
    event_date: str,
    event_type: str,
    amount: float | None = None,
    currency: str | None = None,
    quantity_delta: float | None = None,
    unit_price: float | None = None,
    linked_transaction_id: int | None = None,
    note: str | None = None,
) -> dict:
    """
    Record an investment lifecycle event and atomically update the parent holding.

    Raises LookupError if investment_id (or linked_transaction_id) is missing.
    Raises ValueError on currency mismatch (INV-01) or invalid field values.
    """
    clean_inv_id = _validate_int_id(investment_id, "investment_id")
    holding = get_investment_by_id(conn, clean_inv_id)
    if holding is None:
        raise LookupError(f"Investment {clean_inv_id} not found")

    clean_txn_id: int | None = None
    if linked_transaction_id is not None:
        clean_txn_id = _validate_int_id(linked_transaction_id, "linked_transaction_id")
        if get_transaction_by_id(conn, clean_txn_id) is None:
            raise LookupError(f"Transaction {clean_txn_id} not found")

    clean_date = _validate_iso_date(event_date, "event_date")
    clean_event_type = _validate_enum(
        event_type, VALID_INVESTMENT_EVENT_TYPES, "event_type"
    )
    clean_currency = (
        str(holding["currency"])
        if currency is None
        else _validate_currency(currency)
    )
    if clean_currency != holding["currency"]:
        raise ValueError(
            f"Event currency '{clean_currency}' does not match holding currency '{holding['currency']}'"
        )

    clean_unit_price = (
        None
        if unit_price is None
        else _validate_nonnegative_number(unit_price, "unit_price")
    )
    clean_qty_delta = (
        None
        if quantity_delta is None
        else _validate_finite_number(quantity_delta, "quantity_delta")
    )

    resolved_amount = amount
    if (
        clean_event_type == "valuation"
        and resolved_amount is None
        and clean_unit_price is not None
        and holding.get("quantity") is not None
    ):
        resolved_amount = round(float(holding["quantity"]) * clean_unit_price, 2)

    clean_amount = _validate_nonnegative_number(resolved_amount, "amount")
    clean_note = _validate_optional_str(note, "note")

    new_cost = float(holding["cost_basis"])
    new_val = float(holding["current_value"])
    new_qty = float(holding["quantity"]) if holding["quantity"] is not None else None
    new_as_of = str(holding["as_of_date"])

    if clean_event_type == "contribution":
        new_cost = round(new_cost + clean_amount, 2)
        new_val = round(new_val + clean_amount, 2)
        if clean_qty_delta is not None:
            new_qty = round((new_qty or 0.0) + abs(clean_qty_delta), 8)
        new_as_of = max(new_as_of, clean_date)
    elif clean_event_type == "capex":
        new_cost = round(new_cost + clean_amount, 2)
    elif clean_event_type == "fee":
        new_val = max(0.0, round(new_val - clean_amount, 2))
    elif clean_event_type == "withdrawal":
        if new_val > 0:
            ratio = min(1.0, clean_amount / new_val)
            new_cost = max(0.0, round(new_cost * (1.0 - ratio), 2))
        else:
            new_cost = max(0.0, round(new_cost - clean_amount, 2))
        new_val = max(0.0, round(new_val - clean_amount, 2))
        if clean_qty_delta is not None:
            new_qty = max(0.0, round((new_qty or 0.0) - abs(clean_qty_delta), 8))
    elif clean_event_type == "valuation":
        if clean_date >= new_as_of:
            new_val = round(clean_amount, 2)
            new_as_of = clean_date
    # dividend_coupon leaves cost_basis and current_value unchanged

    with _atomic_tx(conn, "sp_inv_event"):
        try:
            cur = conn.execute(
                """
                INSERT INTO investment_events (
                    investment_id, event_date, event_type, amount, currency,
                    quantity_delta, unit_price, linked_transaction_id, note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_inv_id,
                    clean_date,
                    clean_event_type,
                    clean_amount,
                    clean_currency,
                    clean_qty_delta,
                    clean_unit_price,
                    clean_txn_id,
                    clean_note,
                ),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(
                "Transaction is already linked to an investment event"
            ) from exc

        event_id = int(cur.lastrowid)
        conn.execute(
            """
            UPDATE investments
            SET cost_basis = ?,
                current_value = ?,
                quantity = ?,
                as_of_date = ?,
                updated_at = datetime('now')
            WHERE id = ?
            """,
            (new_cost, new_val, new_qty, new_as_of, clean_inv_id),
        )

    return _fetch_enriched_investment_event(conn, event_id)


def link_transaction_to_investment(
    conn: sqlite3.Connection,
    *,
    txn_id: int,
    investment_id: int | None,
    note: str | None = None,
) -> dict | None:
    """
    Idempotently link (or unlink when investment_id=None) a transaction to an investment holding.
    Money leaving the bank is a contribution; money coming back is a withdrawal.

    Enforces native currency equality (INV-01) and idempotent re-linking (INV-06).
    """
    clean_txn_id = _validate_int_id(txn_id, "txn_id")
    clean_note = _validate_optional_str(note, "note")

    with _atomic_tx(conn, "sp_link_txn"):
        existing_row = conn.execute(
            "SELECT * FROM investment_events WHERE linked_transaction_id = ?",
            (clean_txn_id,),
        ).fetchone()
        existing = dict(existing_row) if existing_row is not None else None

        if investment_id is None:
            if existing is not None:
                delete_investment_event(conn, int(existing["id"]))
            return None

        clean_inv_id = _validate_int_id(investment_id, "investment_id")
        txn = get_transaction_by_id(conn, clean_txn_id)
        if txn is None:
            raise LookupError(f"Transaction {clean_txn_id} not found")
        holding = get_investment_by_id(conn, clean_inv_id)
        if holding is None:
            raise LookupError(f"Investment {clean_inv_id} not found")

        txn_currency = (txn.get("currency") or "ARS").strip().upper()
        if txn_currency != holding["currency"]:
            raise ValueError(
                f"Currency mismatch: transaction is {txn_currency}, holding is {holding['currency']}"
            )

        target_amount = round(abs(float(txn["amount"])), 2)
        target_type = "withdrawal" if float(txn["amount"]) > 0 else "contribution"
        target_date = str(txn["date"])

        if (
            existing is not None
            and str(existing["event_type"]) == target_type
            and int(existing["investment_id"]) == clean_inv_id
            and abs(float(existing["amount"]) - target_amount) < 1e-6
            and str(existing["event_date"]) == target_date
        ):
            if note is not None:
                conn.execute(
                    "UPDATE investment_events SET note = ? WHERE id = ?",
                    (clean_note, int(existing["id"])),
                )
            return _fetch_enriched_investment_event(conn, int(existing["id"]))

        if existing is not None:
            delete_investment_event(conn, int(existing["id"]))

        return record_investment_event(
            conn,
            investment_id=clean_inv_id,
            event_date=target_date,
            event_type=target_type,
            amount=target_amount,
            currency=txn_currency,
            linked_transaction_id=clean_txn_id,
            note=clean_note,
        )


def get_transaction_investment_link(
    conn: sqlite3.Connection, txn_id: int
) -> dict | None:
    """Return the linked investment_events row (with investment_name) for a transaction, or None."""
    clean_txn_id = _validate_int_id(txn_id, "txn_id")
    row = conn.execute(
        """
        SELECT
            e.*,
            i.name AS investment_name,
            i.vehicle_type AS vehicle_type,
            i.ticker AS ticker
        FROM investment_events e
        JOIN investments i ON i.id = e.investment_id
        WHERE e.linked_transaction_id = ?
        """,
        (clean_txn_id,),
    ).fetchone()
    return dict(row) if row is not None else None


def batch_checkin_investment_valuations(
    conn: sqlite3.Connection,
    *,
    as_of_date: str,
    valuations: list[dict],
) -> list[dict]:
    """
    Atomically record valuation check-in events for multiple holdings on as_of_date.

    Rolls back the entire batch on any ValueError or LookupError.
    """
    clean_date = _validate_iso_date(as_of_date, "as_of_date")
    if not isinstance(valuations, list) or len(valuations) == 0:
        raise ValueError("valuations must be a non-empty list")

    with _atomic_tx(conn, "sp_inv_checkin"):
        saved: list[dict] = []
        for idx, item in enumerate(valuations):
            if not isinstance(item, dict):
                raise ValueError(f"valuations[{idx}] must be a dict")
            if "investment_id" not in item:
                raise ValueError(f"valuations[{idx}] must include 'investment_id'")
            ev = record_investment_event(
                conn,
                investment_id=item["investment_id"],
                event_date=clean_date,
                event_type="valuation",
                amount=item.get("current_value"),
                unit_price=item.get("unit_price"),
                note=item.get("note"),
            )
            saved.append(ev)
        return saved


def list_investment_events(
    conn: sqlite3.Connection,
    *,
    investment_id: int | None = None,
    event_type: str | None = None,
    month: str | None = None,
    limit: int = 100,
) -> list[dict]:
    """List investment events joined with holding metadata, ordered event_date DESC, id DESC."""
    if limit < 0:
        raise ValueError("limit must be >= 0")

    query = """
        SELECT
            e.*,
            i.name AS investment_name,
            i.vehicle_type AS vehicle_type,
            i.ticker AS ticker
        FROM investment_events e
        JOIN investments i ON i.id = e.investment_id
        WHERE 1=1
    """
    params: list[object] = []

    if investment_id is not None:
        clean_inv_id = _validate_int_id(investment_id, "investment_id")
        query += " AND e.investment_id = ?"
        params.append(clean_inv_id)

    if event_type is not None:
        clean_type = _validate_enum(
            event_type, VALID_INVESTMENT_EVENT_TYPES, "event_type"
        )
        query += " AND e.event_type = ?"
        params.append(clean_type)

    if month is not None:
        clean_month = _validate_budget_month(month, allow_default=False)
        query += " AND strftime('%Y-%m', e.event_date) = ?"
        params.append(clean_month)

    query += " ORDER BY e.event_date DESC, e.id DESC LIMIT ?"
    params.append(int(limit))
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def delete_investment_event(conn: sqlite3.Connection, event_id: int) -> bool:
    """
    Delete an investment event and reverse its holding mutations for
    contribution, capex, fee, and withdrawal events atomically.
    """
    clean_event_id = _validate_int_id(event_id, "event_id")

    with _atomic_tx(conn, "sp_del_inv_event"):
        ev_row = conn.execute(
            "SELECT * FROM investment_events WHERE id = ?", (clean_event_id,)
        ).fetchone()
        if ev_row is None:
            return False
        ev = dict(ev_row)

        holding = get_investment_by_id(conn, int(ev["investment_id"]))
        if holding is not None:
            ev_type = str(ev["event_type"])
            ev_amt = float(ev["amount"])
            ev_qty = (
                abs(float(ev["quantity_delta"]))
                if ev["quantity_delta"] is not None
                else None
            )
            cur_cost = float(holding["cost_basis"])
            cur_val = float(holding["current_value"])
            cur_qty = (
                float(holding["quantity"]) if holding["quantity"] is not None else None
            )

            if ev_type == "contribution":
                new_cost = max(0.0, round(cur_cost - ev_amt, 2))
                new_val = max(0.0, round(cur_val - ev_amt, 2))
                new_qty = (
                    max(0.0, round((cur_qty or 0.0) - ev_qty, 8))
                    if ev_qty is not None
                    else cur_qty
                )
                conn.execute(
                    """
                    UPDATE investments
                    SET cost_basis = ?, current_value = ?, quantity = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (new_cost, new_val, new_qty, int(ev["investment_id"])),
                )
            elif ev_type == "capex":
                new_cost = max(0.0, round(cur_cost - ev_amt, 2))
                conn.execute(
                    """
                    UPDATE investments
                    SET cost_basis = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (new_cost, int(ev["investment_id"])),
                )
            elif ev_type == "fee":
                new_val = round(cur_val + ev_amt, 2)
                conn.execute(
                    """
                    UPDATE investments
                    SET current_value = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (new_val, int(ev["investment_id"])),
                )
            elif ev_type == "withdrawal":
                new_val = round(cur_val + ev_amt, 2)
                if cur_val > 0 and new_val > 0 and cur_cost > 0:
                    remaining_ratio = cur_val / new_val
                    new_cost = round(cur_cost / remaining_ratio, 2)
                else:
                    new_cost = round(cur_cost + ev_amt, 2)
                new_qty = (
                    round((cur_qty or 0.0) + ev_qty, 8)
                    if ev_qty is not None
                    else cur_qty
                )
                conn.execute(
                    """
                    UPDATE investments
                    SET cost_basis = ?, current_value = ?, quantity = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (new_cost, new_val, new_qty, int(ev["investment_id"])),
                )

        conn.execute("DELETE FROM investment_events WHERE id = ?", (clean_event_id,))
        return True


INCOME_TYPES = ("salary", "bonus", "bond_coupon", "dividend", "reimbursement")


def clean_month(value) -> str:
    text = str(value or "").strip()
    if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", text) or text < "1900":
        raise ValueError(f"Invalid month '{text}'. Expected YYYY-MM.")
    return text


def list_month_income(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM month_income ORDER BY month, id")]


def create_month_income(
    conn: sqlite3.Connection, month: str, income_type: str, amount, note: str | None = None
) -> dict:
    """Store pesos the user received to pay for a month. The caller commits."""
    if income_type not in INCOME_TYPES:
        raise ValueError(f"type must be one of: {', '.join(INCOME_TYPES)}")
    try:
        value = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("amount must be a number") from None
    if isinstance(amount, bool) or not 0 < value < 1e15:
        raise ValueError("amount must be greater than zero")
    cur = conn.execute(
        "INSERT INTO month_income (month, income_type, amount, note) VALUES (?, ?, ?, ?)",
        (clean_month(month), income_type, value, str(note or "").strip()[:200] or None),
    )
    return dict(conn.execute("SELECT * FROM month_income WHERE id = ?", (cur.lastrowid,)).fetchone())


def delete_month_income(conn: sqlite3.Connection, income_id: int) -> None:
    conn.execute("DELETE FROM month_income WHERE id = ?", (income_id,))


def list_projects(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT id, name FROM projects ORDER BY name")]


def list_project_expenses(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM project_expenses ORDER BY expense_date, id")]


def create_project_expense(
    conn: sqlite3.Connection, project: str, expense_date: str, amount, currency: str,
    description: str | None = None, file_hash: str | None = None, file_name: str | None = None,
) -> None:
    """Store a confirmed expense, creating its project by name. The caller commits."""
    name = " ".join(str(project or "").split())[:80]
    if not name:
        raise ValueError("Enter the name of the project.")
    day = _validate_iso_date(expense_date)
    try:
        value = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("amount must be a number") from None
    if isinstance(amount, bool) or not 0 < value < 1e15:
        raise ValueError("amount must be greater than zero")
    if currency not in ("ARS", "USD"):
        raise ValueError("currency must be ARS or USD")
    if file_hash and conn.execute(
        "SELECT 1 FROM project_expenses WHERE file_hash = ?", (file_hash,)
    ).fetchone():
        raise ValueError("This PDF is already loaded.")
    conn.execute("INSERT OR IGNORE INTO projects (name) VALUES (?)", (name,))
    project_id = conn.execute("SELECT id FROM projects WHERE name = ?", (name,)).fetchone()[0]
    conn.execute(
        "INSERT INTO project_expenses (project_id, expense_date, amount, currency, description, "
        "file_hash, file_name) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (project_id, day, value, currency, str(description or "").strip()[:200] or None,
         file_hash, file_name if file_hash else None),
    )


def set_project_expense_paid(conn: sqlite3.Connection, expense_id: int, paid_date: str | None) -> bool:
    """Store the payment date of an expense; None marks it as not paid. The caller commits."""
    day = None if paid_date is None else _validate_iso_date(paid_date)
    return conn.execute(
        "UPDATE project_expenses SET paid_date = ? WHERE id = ?", (day, expense_id)
    ).rowcount > 0


def delete_project_expense(conn: sqlite3.Connection, expense_id: int) -> bool:
    """Remove one expense, and its project once it has none. The caller commits."""
    removed = conn.execute("DELETE FROM project_expenses WHERE id = ?", (expense_id,)).rowcount
    conn.execute("DELETE FROM projects WHERE id NOT IN (SELECT project_id FROM project_expenses)")
    return removed > 0


def list_month_loans(conn: sqlite3.Connection) -> dict[str, float]:
    return {r["month"]: r["amount"] for r in conn.execute("SELECT * FROM month_loans")}


def set_month_loan(conn: sqlite3.Connection, month: str, amount) -> None:
    """Store the loan payment of a month; None removes it. The caller commits."""
    if amount is None:
        conn.execute("DELETE FROM month_loans WHERE month = ?", (month,))
        return
    try:
        value = round(float(amount), 2)
    except (TypeError, ValueError):
        raise ValueError("amount must be a number") from None
    if isinstance(amount, bool) or not 0 <= value < 1e15:
        raise ValueError("amount must be zero or more")
    conn.execute(
        "INSERT INTO month_loans (month, amount) VALUES (?, ?) "
        "ON CONFLICT(month) DO UPDATE SET amount = excluded.amount",
        (month, value),
    )


def list_card_bill_states(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM card_bills")]


def save_card_bill_state(
    conn: sqlite3.Connection, bank: str, network: str, close_date: str,
    *, due_date: str | None, paid: bool,
) -> None:
    """Store the payment date and the paid mark of one card statement. The caller commits."""
    conn.execute(
        "INSERT INTO card_bills (bank, network, close_date, due_date, paid) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(bank, network, close_date) DO UPDATE "
        "SET due_date = excluded.due_date, paid = excluded.paid",
        (bank, network, close_date, due_date, int(paid)),
    )


def list_month_checks(conn: sqlite3.Connection) -> set[tuple[str, str]]:
    return {(r["month"], r["item"]) for r in conn.execute("SELECT month, item FROM month_checks")}


def set_month_check(conn: sqlite3.Connection, month: str, item: str, checked: bool) -> None:
    if checked:
        conn.execute("INSERT OR IGNORE INTO month_checks (month, item) VALUES (?, ?)", (month, item))
    else:
        conn.execute("DELETE FROM month_checks WHERE month = ? AND item = ?", (month, item))


def list_month_closings(conn: sqlite3.Connection) -> dict[str, dict]:
    return {r["month"]: dict(r) for r in conn.execute("SELECT * FROM month_closings")}


def create_month_closing(conn: sqlite3.Connection, month: str, received: float, to_pay: float) -> None:
    conn.execute(
        "INSERT INTO month_closings (month, received, to_pay) VALUES (?, ?, ?)",
        (month, received, to_pay),
    )


def delete_month_closing(conn: sqlite3.Connection, month: str) -> None:
    conn.execute("DELETE FROM month_closings WHERE month = ?", (month,))
