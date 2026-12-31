"""
data_load/categorize.py — Task 2: Categorization, Merchant Normalization & Transfer Tagging.

Assigns normalized_merchant, category, macro_group, flow_type, and excluded_from_budget
to every transaction using persisted DB category_rules (INV-08) while preserving
raw description untouched (INV-05).

CATEGORY_TO_MACRO_GROUP below is the only list of categories (20/70/10 principle).

Fixed Invariants:
  - Food delivery (Rappi, PedidosYa, UberEats) is ALWAYS Food Delivery (10% Leisure & Others).
  - Same-bank TDC payments and owned-account transfers receive flow_type='transfer' and
    excluded_from_budget=True (INV-03).
  - Positive credits matching refund/bonification patterns or on TDC receive flow_type='refund'
    (INV-02).
  - Principal sent to or returned from a broker, fund, or plazo fijo is flow_type='investment_move'
    in bank and wallet accounts, never spending or income (INT-003 c2).
  - Rows with manual_override == 1 are never overwritten by automated rule evaluation (INV-08).
"""

from __future__ import annotations

import datetime
import re
import sqlite3

from db import db

MACRO_GROUP_NEEDS = "70% Needs/Fixed Pays"
MACRO_GROUP_SAVINGS = "20% Savings & Invest"
MACRO_GROUP_LEISURE = "10% Leisure & Others"
MACRO_GROUP_NONE = "Outside Budget"

CATEGORY_TO_MACRO_GROUP = {
    "Supermarket": MACRO_GROUP_NEEDS,
    "Utilities": MACRO_GROUP_NEEDS,
    "Insurance": MACRO_GROUP_NEEDS,
    "Housing/Rent": MACRO_GROUP_NEEDS,
    "House Loan": MACRO_GROUP_NEEDS,
    "Health": MACRO_GROUP_NEEDS,
    "Taxes/Fees": MACRO_GROUP_NEEDS,
    "Savings": MACRO_GROUP_SAVINGS,
    "Investment": MACRO_GROUP_SAVINGS,
    "Retirement & Life Insurance": MACRO_GROUP_SAVINGS,
    "Car Plan": MACRO_GROUP_SAVINGS,
    "Food Delivery": MACRO_GROUP_LEISURE,
    "Streaming": MACRO_GROUP_LEISURE,
    "Leisure": MACRO_GROUP_LEISURE,
    "Other/Uncategorized": MACRO_GROUP_LEISURE,
    "Salary": MACRO_GROUP_NONE,
    "Transfer": MACRO_GROUP_NONE,
}

# Savings even when charged to a card: they are not part of the month's expenses (INT-003 c10)
SAVINGS_PLAN_CATEGORIES = ("Retirement & Life Insurance", "Car Plan")

# Categories that say what kind of movement a row is (INT-001 c5)
CATEGORY_FLOW_TYPES = {"Salary": "income", "Transfer": "transfer"}

BANK_DEPOSIT_ACCOUNT_TYPES = frozenset({"account", "checking", "savings"})
BANK_INCOME_ACCOUNT_TYPES = frozenset({"account", "checking", "savings", "wallet"})

# Fixed domain invariant pattern: Food Delivery always maps to Leisure
_FOOD_DELIVERY_RE = re.compile(
    r"\b(rappi|pedidos\s*ya|uber\s*eats)\b",
    re.IGNORECASE,
)

# Refund / credit rebate detection (INV-02)
_REFUND_RE = re.compile(
    r"\b(refund|bonificaci[oó]n|bonif\.?|reintegro|devoluci[oó]n|devol\.?|"
    r"nota\s+de\s+cr[eé]dito|cashback|rebate|chargeback|contracargo|anulaci[oó]n)\b",
    re.IGNORECASE,
)

# Bank-side card-payment debit patterns for Same-Bank TDC Payment Rule (INV-03)
_CARD_PAYMENT_RE = re.compile(
    r"\b("
    r"pago\s+(?:de\s+)?tarjeta|"
    r"pago\s+(?:de\s+)?resumen|"
    r"pago\s+(?:visa|master(?:card)?|amex)|"
    r"debito\s+(?:automatico\s+)?(?:de\s+)?(?:tarjeta|resumen|visa|master(?:card)?|amex)|"
    r"deb\.?\s+(?:aut\.?\s+)?tarjeta|"
    r"liquidaci[oó]n\s+tarjeta|"
    r"pago\s+tdc"
    r")\b",
    re.IGNORECASE,
)
_BARE_TDC_RE = re.compile(r"\btarjeta\s+de\s+cr[eé]dito\b", re.IGNORECASE)
_CARD_FEE_GUARD_RE = re.compile(
    r"\b(comisi[oó]n|mantenimiento|impuesto|inter[eé]s|intereses|seguro|renovaci[oó]n|percepci[oó]n)\b",
    re.IGNORECASE,
)

# Own-account transfer guard for deposit accounts (INV-03), ensuring older DBs
# without the updated seeded category_rules row still exclude own-account transfers.
_OWN_ACCOUNT_TRANSFER_RE = re.compile(
    r"\btransferencia\s+(?:entre\s+cuentas|(?:a|de|desde|hacia)\s+(?:cuenta|caja\s+de\s+ahorro|cta\.?)\s+propia)\b",
    re.IGNORECASE,
)

# Merchant normalization patterns (raw description is never mutated — INV-05)
_INSTALLMENT_TAG_RE = re.compile(
    r"(?:^|\s)[\(\[]?\s*(?:cuotas?|ctas?|cuo\.?|c\.?)\s*\d{1,2}\s*/\s*\d{1,2}\s*[\)\]]?(?=\s|$|[,\.;:\-\*#])",
    re.IGNORECASE,
)
_STAR_REF_RE = re.compile(r"\*\s*\d[\w-]*", re.IGNORECASE)
_HASH_REF_RE = re.compile(r"#\s*\d[\w-]*", re.IGNORECASE)
_LABELED_REF_RE = re.compile(
    r"\b(?:ref(?:erencia)?|ticket|tkt|auth|aut(?:orizaci[oó]n)?|cod(?:igo)?|nro|"
    r"num(?:ero)?|op(?:eraci[oó]n)?|comp(?:robante)?|suc(?:ursal)?)\.?\s*[:#-]?\s*[a-z0-9-]*\d[a-z0-9-]*\b",
    re.IGNORECASE,
)
_TRAILING_NUMERIC_REF_RE = re.compile(r"(?:\s+|-)\d{4,}\s*$")


def resolve_category_flow_type(category: str | None, flow_type: str | None) -> str | None:
    """
    Return the flow type a category implies, or the given one when it implies none.

    Raises ValueError when Transfer is combined with another flow type, since that would
    leave a transfer counted as spending or income (INV-03).
    """
    implied = CATEGORY_FLOW_TYPES.get(category or "")
    if implied == "transfer" and flow_type not in (None, "transfer"):
        raise ValueError("The Transfer category requires the Transfer flow type.")
    return flow_type or implied


def normalize_merchant(description: str) -> str:
    """
    Produce a clean canonical merchant label from a raw statement description
    without mutating the input string (INV-05).

    Strips installment tags (e.g. C.03/12, C. 03/12, CUOTA 03/12, CTA 3/12),
    trailing reference/ticket/auth/branch numbers (e.g. *12345, #1234, REF 12345,
    SUC 004), and collapses extra spaces and noisy punctuation. Falls back to
    the stripped description if stripping would leave an empty string.
    """
    if not description:
        return ""

    raw_stripped = str(description).strip()
    if not raw_stripped:
        return ""

    cleaned = raw_stripped
    cleaned = _INSTALLMENT_TAG_RE.sub(" ", cleaned)
    cleaned = _STAR_REF_RE.sub(" ", cleaned)
    cleaned = _HASH_REF_RE.sub(" ", cleaned)
    cleaned = _LABELED_REF_RE.sub(" ", cleaned)

    # Replace remaining asterisk/pipe/semicolon/comma separators with spaces
    cleaned = re.sub(r"\s*[\*|,;]+\s*", " ", cleaned)
    # Collapse repeated dashes surrounded by spaces
    cleaned = re.sub(r"\s+-+\s+", " ", cleaned)
    # Strip trailing long numeric reference codes (4+ digits)
    cleaned = _TRAILING_NUMERIC_REF_RE.sub("", cleaned)
    # Strip leading/trailing noise punctuation while keeping brand '+' (e.g. STAR+)
    cleaned = re.sub(r"^[\s\-\*\/:;,\.#_|]+|[\s\-\*\/:;,\.#_|]+$", "", cleaned)
    # Collapse whitespace
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    return cleaned if cleaned else raw_stripped


def _default_rule_dicts() -> list[dict]:
    """Convert db.DEFAULT_CATEGORY_RULES tuples into normalized rule dicts."""
    return [
        {
            "id": idx + 1,
            "pattern": pattern,
            "match_type": match_type,
            "category": category,
            "macro_group": macro_group,
            "flow_type": flow_type,
            "priority": priority,
            "enabled": 1,
        }
        for idx, (pattern, match_type, category, macro_group, flow_type, priority) in enumerate(
            db.DEFAULT_CATEGORY_RULES
        )
    ]


def _prepare_rules(rules: list[dict] | None) -> list[dict]:
    """Filter enabled rules and sort deterministically by (priority, id)."""
    source = _default_rule_dicts() if rules is None else rules
    active = [r for r in source if r.get("enabled", 1)]
    return sorted(
        active,
        key=lambda r: (int(r.get("priority", 100)), int(r.get("id", 0))),
    )


def _rule_matches(
    rule: dict,
    raw_description: str,
    normalized_merchant: str,
    counterparty_id: str | None = None,
) -> bool:
    """
    Evaluate a single rule against both raw description and normalized_merchant.

    A keyword rule whose pattern is a full tax ID also matches the other party's ID.
    """
    pattern = (rule.get("pattern") or "").strip()
    if not pattern:
        return False

    match_type = (rule.get("match_type") or "regex").strip().lower()
    if (
        counterparty_id
        and match_type == "keyword"
        and re.sub(r"[\s.\-]", "", pattern) == counterparty_id
    ):
        return True
    candidates = [raw_description]
    if normalized_merchant and normalized_merchant != raw_description:
        candidates.append(normalized_merchant)

    if match_type == "regex":
        try:
            compiled = re.compile(pattern, re.IGNORECASE)
        except re.error:
            return False
        return any(compiled.search(cand) is not None for cand in candidates)

    if match_type == "keyword":
        pat_lower = pattern.lower()
        return any(pat_lower in cand.lower() for cand in candidates)

    if match_type == "merchant":
        pat_lower = pattern.lower()
        pat_norm = normalize_merchant(pattern).lower()
        for cand in candidates:
            cand_lower = cand.strip().lower()
            if cand_lower == pat_lower or (pat_norm and cand_lower == pat_norm):
                return True
        return False

    return False


_SIMPLE_PREFIX_GROUP_RE = re.compile(
    r"([A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ]+(?:\s+[A-Za-z0-9ÁÉÍÓÚÜÑáéíóúüñ]+)*)\s+\(([^()|]+(?:\|[^()|]+)+)\)"
)


def _extract_regex_literal_tokens(pattern: str) -> list[str]:
    """
    Extract candidate literal alphanumeric/space tokens (length >= 3) from a regex
    pattern so regex-vs-regex overlap can be checked deterministically.
    """
    if not pattern:
        return []

    cleaned = pattern
    # Normalize regex whitespace escapes to a literal space
    cleaned = re.sub(r"\\s(?:[*+?]?|\{\d+(?:,\d*)?\})", " ", cleaned)
    # Remove lookarounds (e.g. (?<!\w), (?!\w)) completely
    cleaned = re.sub(r"\(\?(?:<=|<!|=|!)[^)]*\)", "|", cleaned)
    # Convert non-capturing group openers '(?:' into plain '('
    cleaned = re.sub(r"\(\?:", "(", cleaned)
    # Remove remaining inline flag group prefixes like '(?i)'
    cleaned = re.sub(r"\(\?[a-zA-Z-]+\)", "", cleaned)
    # Remove word-boundary and character-class shorthand escapes
    cleaned = re.sub(r"\\[bBdDwWS]", " ", cleaned)
    # Preserve escaped literal '+' temporarily so quantifier stripping keeps it
    cleaned = cleaned.replace(r"\+", "\x00PLUS\x00")
    # Unescape common literal punctuation
    cleaned = re.sub(r"\\([./\-])", r"\1", cleaned)
    # Strip regex quantifiers {m,n} and unescaped *, +, ?
    cleaned = re.sub(r"\{\d+(?:,\d*)?\}", "", cleaned)
    cleaned = re.sub(r"[*+?]", "", cleaned)
    cleaned = cleaned.replace("\x00PLUS\x00", "+")

    # Expand simple 'prefix (a|b|c)' alternations into concrete phrases
    for _ in range(3):
        expanded = _SIMPLE_PREFIX_GROUP_RE.sub(
            lambda m: "|".join(
                f"{m.group(1)} {alt.strip()}"
                for alt in m.group(2).split("|")
                if alt.strip()
            ),
            cleaned,
        )
        if expanded == cleaned:
            break
        cleaned = expanded

    tokens: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[|()\[\]^$]+", cleaned):
        token = re.sub(r"\s+", " ", part).strip(" ,;:-")
        if len(token) < 3 or not re.search(r"[A-Za-z0-9]", token):
            continue
        key = token.lower()
        if key not in seen:
            seen.add(key)
            tokens.append(token)
    return tokens


def _normalize_rule_classification(rule: dict) -> tuple[str, str, str | None]:
    category = str(rule.get("category") or "").strip()
    macro_group = str(
        rule.get("macro_group") or CATEGORY_TO_MACRO_GROUP.get(category, "")
    ).strip()
    raw_flow = rule.get("flow_type")
    flow_type = str(raw_flow).strip() if raw_flow is not None and str(raw_flow).strip() else None
    return category, macro_group, flow_type


def detect_category_rule_conflicts(
    new_rule: dict,
    existing_rules: list[dict],
) -> list[dict]:
    """
    Detect deterministic duplicates, pattern overlaps, and classification conflicts
    between a candidate category rule and enabled existing rules (INV-04, INV-08).

    Returns conflicting existing rule summaries sorted by (priority ASC, id ASC).
    """
    new_pattern = str(new_rule.get("pattern") or "").strip()
    if not new_pattern:
        return []

    new_match_type = str(new_rule.get("match_type") or "regex").strip().lower()
    new_pat_lower = new_pattern.lower()
    new_norm_merchant = normalize_merchant(new_pattern)
    new_norm_lower = new_norm_merchant.lower()
    new_class = _normalize_rule_classification(new_rule)
    new_id = new_rule.get("id")
    new_regex_tokens = (
        _extract_regex_literal_tokens(new_pattern)
        if new_match_type == "regex"
        else []
    )

    conflicts: list[dict] = []

    for ex in existing_rules:
        if not ex.get("enabled", 1):
            continue
        if new_id is not None and ex.get("id") == new_id:
            continue

        ex_pattern = str(ex.get("pattern") or "").strip()
        if not ex_pattern:
            continue

        ex_match_type = str(ex.get("match_type") or "regex").strip().lower()
        ex_pat_lower = ex_pattern.lower()
        ex_norm_merchant = normalize_merchant(ex_pattern)
        ex_norm_lower = ex_norm_merchant.lower()

        # 1. Exact / normalized pattern match
        exact_match = new_pat_lower == ex_pat_lower
        if not exact_match and new_match_type != "regex" and ex_match_type != "regex":
            exact_match = bool(new_norm_lower and ex_norm_lower and new_norm_lower == ex_norm_lower)

        # 2. Rule-against-pattern overlap
        overlap_match = False
        if not exact_match:
            overlap_match = _rule_matches(ex, new_pattern, new_norm_merchant) or _rule_matches(
                new_rule, ex_pattern, ex_norm_merchant
            )

        # 3. Regex-vs-regex literal token overlap (witness verified against both regexes)
        if not exact_match and not overlap_match and new_match_type == "regex" and ex_match_type == "regex":
            for tok in new_regex_tokens:
                if _rule_matches(new_rule, tok, tok) and _rule_matches(ex, tok, tok):
                    overlap_match = True
                    break
            if not overlap_match:
                for tok in _extract_regex_literal_tokens(ex_pattern):
                    if _rule_matches(ex, tok, tok) and _rule_matches(new_rule, tok, tok):
                        overlap_match = True
                        break

        if not (exact_match or overlap_match):
            continue

        ex_class = _normalize_rule_classification(ex)
        if new_class != ex_class:
            conflict_reason = "classification_conflict"
        elif exact_match:
            conflict_reason = "duplicate"
        else:
            conflict_reason = "pattern_overlap"

        conflicts.append({
            "id": ex.get("id"),
            "pattern": ex["pattern"],
            "match_type": ex.get("match_type", "regex"),
            "category": ex["category"],
            "macro_group": ex["macro_group"],
            "flow_type": ex.get("flow_type"),
            "priority": ex.get("priority", 100),
            "conflict_reason": conflict_reason,
        })

    return sorted(
        conflicts,
        key=lambda c: (
            int(c.get("priority", 100)),
            int(c["id"]) if c.get("id") is not None else 0,
        ),
    )


def _is_refund_text(raw_description: str, normalized_merchant: str) -> bool:
    return bool(
        _REFUND_RE.search(raw_description)
        or (normalized_merchant and _REFUND_RE.search(normalized_merchant))
    )


def _is_food_delivery_text(raw_description: str, normalized_merchant: str) -> bool:
    return bool(
        _FOOD_DELIVERY_RE.search(raw_description)
        or (normalized_merchant and _FOOD_DELIVERY_RE.search(normalized_merchant))
    )


def _is_bank_card_payment_debit(
    raw_description: str,
    normalized_merchant: str,
    *,
    amount: float | None,
    account_type: str | None,
    matched_category: str | None = None,
) -> bool:
    """Return True when a checking/savings debit matches credit-card payment patterns."""
    acct = (account_type or "").strip().lower()
    if acct not in BANK_DEPOSIT_ACCOUNT_TYPES:
        return False
    if amount is not None and float(amount) >= 0:
        return False

    for text in (raw_description, normalized_merchant):
        if not text:
            continue
        if _CARD_PAYMENT_RE.search(text):
            return True
        if (
            _BARE_TDC_RE.search(text)
            and matched_category not in ("Taxes/Fees", "Insurance")
            and not _CARD_FEE_GUARD_RE.search(text)
        ):
            return True
    return False


def _is_own_account_transfer(
    raw_description: str,
    normalized_merchant: str,
    *,
    account_type: str | None,
) -> bool:
    """Return True when a checking/savings movement is explicitly an own-account transfer."""
    acct = (account_type or "").strip().lower()
    if acct not in BANK_DEPOSIT_ACCOUNT_TYPES:
        return False
    return bool(
        _OWN_ACCOUNT_TRANSFER_RE.search(raw_description)
        or (normalized_merchant and _OWN_ACCOUNT_TRANSFER_RE.search(normalized_merchant))
    )


def _classify_broker_cash(description: str, amount: float | None) -> tuple[str, str, str]:
    """(category, macro_group, flow_type) of cash inside a broker account (INT-001 c8)."""
    if re.match(r"(?:recibo\s+de\s+cobro|comprobante\s+de\s+pago)\b", description, re.IGNORECASE):
        return "Transfer", MACRO_GROUP_NONE, "transfer"
    if re.match(r"(?:renta|dividendos?|inter[eé]s(?:es)?)\b", description, re.IGNORECASE):
        if amount is not None and float(amount) < 0:
            return "Taxes/Fees", MACRO_GROUP_NEEDS, "expense"
        return "Investment", MACRO_GROUP_SAVINGS, "income"
    return "Investment", MACRO_GROUP_SAVINGS, "investment_move"


_CARD_PAYMENT_TEXT_RE = re.compile(r"\b(?:su\s+pago|pago|acreditacion)\b", re.IGNORECASE)


def is_card_payment_credit(
    description: str | None, normalized_merchant: str, *, amount: float | None, account_type: str | None
) -> bool:
    """
    A card's own credit that pays the card ("SU PAGO"). It repays spending already listed on
    the card, so it is never a budget item, refund or Triage item (INT-004 c2).
    """
    raw_desc = description or ""
    return (
        (account_type or "").strip().lower() == "tdc"
        and amount is not None
        and float(amount) > 0
        and bool(_CARD_PAYMENT_TEXT_RE.search(raw_desc))
        and not _is_refund_text(raw_desc, normalized_merchant)
    )


def categorize_single_transaction(
    description: str,
    *,
    amount: float | None = None,
    account_type: str | None = None,
    rules: list[dict] | None = None,
    counterparty_id: str | None = None,
) -> dict:
    """
    Classify a single transaction using ordered DB rules (or db.DEFAULT_CATEGORY_RULES).

    Backwards-compatible with single-argument calls such as
    categorize_single_transaction("RAPPI ORDER").

    Returns:
      {
        "category": str,
        "macro_group": str,
        "flow_type": str,
        "excluded_from_budget": bool,
        "normalized_merchant": str,
      }
    """
    raw_desc = "" if description is None else str(description)
    norm_merchant = normalize_merchant(raw_desc)
    active_rules = _prepare_rules(rules)

    matched_rule: dict | None = None
    for rule in active_rules:
        if _rule_matches(rule, raw_desc, norm_merchant, counterparty_id):
            matched_rule = rule
            break

    if matched_rule is not None:
        category = matched_rule.get("category") or "Other/Uncategorized"
        macro_group = (
            matched_rule.get("macro_group")
            or CATEGORY_TO_MACRO_GROUP.get(category, MACRO_GROUP_LEISURE)
        )
        rule_flow_type = matched_rule.get("flow_type") or CATEGORY_FLOW_TYPES.get(category)
        if category == "Transfer":
            rule_flow_type = "transfer"
    else:
        category = "Other/Uncategorized"
        macro_group = MACRO_GROUP_LEISURE
        rule_flow_type = None

    if matched_rule is None and (account_type or "").strip().lower() == "broker":
        category, macro_group, flow_type = _classify_broker_cash(raw_desc, amount)
        return {
            "category": category,
            "macro_group": macro_group,
            "flow_type": flow_type,
            "excluded_from_budget": flow_type == "transfer",
            "normalized_merchant": norm_merchant,
        }

    # Fixed domain invariant: Food Delivery ALWAYS stays Food Delivery / 10% Leisure & Others
    if category == "Food Delivery" or _is_food_delivery_text(raw_desc, norm_merchant):
        category = "Food Delivery"
        macro_group = MACRO_GROUP_LEISURE
        if rule_flow_type == "transfer":
            rule_flow_type = None

    acct_norm = (account_type or "").strip().lower()
    if rule_flow_type == "investment_move" and acct_norm == "tdc":
        rule_flow_type = None  # a card charge is not principal leaving a bank account
    is_transfer = (
        rule_flow_type == "transfer"
        or _is_bank_card_payment_debit(
            raw_desc,
            norm_merchant,
            amount=amount,
            account_type=acct_norm,
            matched_category=category,
        )
        or _is_own_account_transfer(
            raw_desc,
            norm_merchant,
            account_type=acct_norm,
        )
    )

    if is_card_payment_credit(
        raw_desc, norm_merchant, amount=amount, account_type=acct_norm
    ):
        return {
            "category": "Payment",
            "macro_group": MACRO_GROUP_NONE,
            "flow_type": "transfer",
            "excluded_from_budget": True,
            "normalized_merchant": norm_merchant,
        }

    if is_transfer:
        flow_type = "transfer"
        excluded_from_budget = True
    elif rule_flow_type == "investment_move":
        flow_type = "investment_move"
        excluded_from_budget = False
    elif amount is not None and float(amount) > 0:
        is_refund = acct_norm == "tdc" or (
            rule_flow_type != "income" and _is_refund_text(raw_desc, norm_merchant)
        )
        if is_refund:
            flow_type = "refund"
            excluded_from_budget = False
        elif acct_norm in BANK_INCOME_ACCOUNT_TYPES:
            flow_type = "income"
            excluded_from_budget = False
        else:
            flow_type = rule_flow_type if rule_flow_type in db.VALID_FLOW_TYPES else "income"
            excluded_from_budget = flow_type == "transfer"
    elif rule_flow_type == "income" and amount is not None:
        # Money going out is never income; keep it visible as an expense
        flow_type = "expense"
        excluded_from_budget = False
    else:
        flow_type = rule_flow_type if rule_flow_type in db.VALID_FLOW_TYPES else "expense"
        excluded_from_budget = flow_type == "transfer"

    return {
        "category": category,
        "macro_group": macro_group,
        "flow_type": flow_type,
        "excluded_from_budget": excluded_from_budget,
        "normalized_merchant": norm_merchant,
    }


def _parse_iso_date(value: object) -> datetime.date | None:
    if not value:
        return None
    text = str(value).strip()
    if len(text) < 10:
        return None
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        return None


def _apply_same_bank_tdc_transfer_rule(txns: list[dict]) -> None:
    """
    Enforce the Same-Bank TDC Payment Rule (INV-03) across a batch of transactions:
      1. Any checking/savings/account debit matching card-payment patterns is tagged
         flow_type='transfer', excluded_from_budget=True (unless manual_override == 1).
      2. Any checking/savings/account negative debit paired with a TDC positive credit
         at the SAME bank (and same currency) with matching absolute amount (<= 0.01)
         within 7 days tags BOTH as flow_type='transfer', excluded_from_budget=True
         (respecting manual_override == 1).
    """
    acct_debits: list[tuple[int, dict, datetime.date]] = []
    tdc_credits: list[tuple[int, dict, datetime.date]] = []

    for idx, txn in enumerate(txns):
        is_manual = bool(txn.get("manual_override"))
        acct_type = (txn.get("account_type") or "").strip().lower()
        raw_amount = txn.get("amount")
        amount = float(raw_amount) if raw_amount is not None else None

        if not is_manual and _is_bank_card_payment_debit(
            str(txn.get("description") or ""),
            str(txn.get("normalized_merchant") or ""),
            amount=amount,
            account_type=acct_type,
            matched_category=txn.get("category"),
        ):
            txn["flow_type"] = "transfer"
            txn["excluded_from_budget"] = True

        bank = (txn.get("bank") or "").strip().lower()
        txn_date = _parse_iso_date(txn.get("date"))
        if not bank or amount is None or txn_date is None:
            continue

        if acct_type in BANK_DEPOSIT_ACCOUNT_TYPES and amount < 0:
            acct_debits.append((idx, txn, txn_date))
        elif acct_type == "tdc" and amount > 0:
            tdc_credits.append((idx, txn, txn_date))

    matched_tdc_indices: set[int] = set()
    for _, acct_txn, acct_date in acct_debits:
        acct_bank = (acct_txn.get("bank") or "").strip().lower()
        acct_currency = (acct_txn.get("currency") or "ARS").strip().upper()
        acct_abs = abs(float(acct_txn["amount"]))

        best_match: tuple[int, int, dict] | None = None  # (day_diff, tdc_idx, tdc_txn)
        for tdc_idx, tdc_txn, tdc_date in tdc_credits:
            if tdc_idx in matched_tdc_indices:
                continue
            tdc_bank = (tdc_txn.get("bank") or "").strip().lower()
            if tdc_bank != acct_bank:
                continue
            tdc_currency = (tdc_txn.get("currency") or "ARS").strip().upper()
            if tdc_currency != acct_currency:
                continue
            tdc_abs = abs(float(tdc_txn["amount"]))
            if abs(acct_abs - tdc_abs) > 0.01:
                continue
            day_diff = abs((acct_date - tdc_date).days)
            if day_diff > 7:
                continue
            if best_match is None or day_diff < best_match[0]:
                best_match = (day_diff, tdc_idx, tdc_txn)

        if best_match is not None:
            _, tdc_idx, tdc_txn = best_match
            matched_tdc_indices.add(tdc_idx)
            if not bool(acct_txn.get("manual_override")):
                acct_txn["flow_type"] = "transfer"
                acct_txn["excluded_from_budget"] = True
            if not bool(tdc_txn.get("manual_override")):
                tdc_txn["flow_type"] = "transfer"
                tdc_txn["excluded_from_budget"] = True


def categorize_transactions(
    transactions: list[dict],
    *,
    rules: list[dict] | None = None,
    conn: sqlite3.Connection | None = None,
    pair_card_payments: bool = True,
) -> list[dict]:
    """
    Task 2: Categorization & Transfer Tagging.

    Evaluates DB category rules (loaded via conn if rules is None, else falling back
    to db.DEFAULT_CATEGORY_RULES), normalizes merchants without mutating raw description,
    preserves manual_override == 1 classifications (INV-08), and enforces the
    Same-Bank TDC Payment Rule across the batch (INV-03).

    pair_card_payments=False skips batch pairing, for callers that later run
    data_load.transfers.reconcile_transfers over all stored movements.
    """
    if rules is None and conn is not None:
        resolved_rules = db.list_category_rules(conn, enabled_only=True)
    else:
        resolved_rules = rules

    active_rules = _prepare_rules(resolved_rules)

    categorized: list[dict] = []
    for txn in transactions:
        updated_txn = dict(txn)
        if bool(updated_txn.get("manual_override")):
            if not updated_txn.get("normalized_merchant"):
                updated_txn["normalized_merchant"] = normalize_merchant(
                    str(updated_txn.get("description") or "")
                )
            categorized.append(updated_txn)
            continue

        result = categorize_single_transaction(
            str(updated_txn.get("description") or ""),
            amount=updated_txn.get("amount"),
            account_type=updated_txn.get("account_type"),
            rules=active_rules,
            counterparty_id=updated_txn.get("counterparty_id"),
        )
        updated_txn["category"] = result["category"]
        updated_txn["macro_group"] = result["macro_group"]
        updated_txn["flow_type"] = result["flow_type"]
        updated_txn["excluded_from_budget"] = result["excluded_from_budget"]
        updated_txn["normalized_merchant"] = result["normalized_merchant"]
        categorized.append(updated_txn)

    if pair_card_payments:
        _apply_same_bank_tdc_transfer_rule(categorized)
    return categorized


def reapply_category_rules(
    conn: sqlite3.Connection,
    *,
    uncategorized_only: bool = True,
    reembed: bool = True,
) -> dict:
    """
    Re-evaluate active DB category_rules against persisted transactions.

    Respects manual_override == 1 (INV-08) both in selection and via
    db.update_transaction_classification(...). Optionally re-embeds changed
    transactions locally using encode_transaction, then recomputes own transfers.
    All changes are applied in one transaction.

    Returns:
      {"checked": int, "updated": int, "skipped_manual": int}
    """
    from data_load.transfers import reconcile_transfers, restore_original_flow_types

    already_in_tx = conn.in_transaction
    if not already_in_tx:
        conn.execute("BEGIN TRANSACTION")
    try:
        restore_original_flow_types(conn)
        stats = _reapply_rules_to_rows(
            conn, uncategorized_only=uncategorized_only, reembed=reembed
        )
        reconcile_transfers(conn)
        if not already_in_tx:
            conn.commit()
    except Exception:
        if not already_in_tx:
            conn.rollback()
        raise
    return stats


def _reapply_rules_to_rows(
    conn: sqlite3.Connection, *, uncategorized_only: bool, reembed: bool
) -> dict:
    from data_load.embeddings import encode_transaction

    rules = db.list_category_rules(conn, enabled_only=True)

    if uncategorized_only:
        rows = conn.execute(
            """
            SELECT * FROM transactions
            WHERE category = 'Other/Uncategorized'
              AND excluded_from_budget = 0
              AND flow_type != 'transfer'
            ORDER BY id ASC
            """
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM transactions ORDER BY id ASC").fetchall()

    all_txns = [dict(row) for row in rows]
    skipped_manual = sum(1 for t in all_txns if bool(t.get("manual_override")))
    candidates = [t for t in all_txns if not bool(t.get("manual_override"))]

    if not candidates:
        return {
            "checked": 0,
            "updated": 0,
            "skipped_manual": skipped_manual,
        }

    reclassified = categorize_transactions(candidates, rules=rules, pair_card_payments=False)

    updated = 0
    for original, new_txn in zip(candidates, reclassified):
        orig_excluded = bool(original.get("excluded_from_budget"))
        new_excluded = bool(new_txn.get("excluded_from_budget"))
        changed = (
            original.get("category") != new_txn.get("category")
            or original.get("macro_group") != new_txn.get("macro_group")
            or original.get("flow_type") != new_txn.get("flow_type")
            or orig_excluded != new_excluded
            or (original.get("normalized_merchant") or "") != (new_txn.get("normalized_merchant") or "")
        )
        if not changed:
            continue

        embedding = encode_transaction(new_txn) if reembed else None
        did_update = db.update_transaction_classification(
            conn,
            int(original["id"]),
            category=new_txn["category"],
            macro_group=new_txn["macro_group"],
            flow_type=new_txn["flow_type"],
            excluded_from_budget=new_excluded,
            normalized_merchant=new_txn["normalized_merchant"],
            embedding=embedding,
        )
        if did_update:
            updated += 1

    return {
        "checked": len(candidates),
        "updated": updated,
        "skipped_manual": skipped_manual,
    }
