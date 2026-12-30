"""
Local financial assistant (INT-007 c2).

A question is read with a closed vocabulary in Spanish and English. Every word must be a known
topic, category, filter, period, or filler word. If any word is left over, the assistant says
which one and gives no total, instead of answering a different question. All numbers come from
SQL or from the functions behind the dashboard; no LLM is involved.
"""

from __future__ import annotations

import calendar
import re
import sqlite3
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from data_analysis.analysis import (
    NOT_A_SAVINGS_PLAN,
    BUDGET_MONTH_EXPR,
    CANONICAL_MACRO_GROUPS,
    get_budget_status,
    get_cash_flow_summary,
    get_debt_summary,
    get_net_worth,
)
from data_load.categorize import CATEGORY_TO_MACRO_GROUP, SAVINGS_PLAN_CATEGORIES

NEEDS, SAVINGS_GROUP, LEISURE_GROUP = (name for name, _ in CANONICAL_MACRO_GROUPS)
UNCATEGORIZED = "Other/Uncategorized"
CARD = "tdc"
UNSPECIFIED_BANK_TYPE = "account"
BANK_ACCOUNT_TYPES = (UNSPECIFIED_BANK_TYPE, "checking", "savings")
STOPPED_AFTER_DAYS = 45

SPEND_WHERE = (
    "excluded_from_budget = 0 AND COALESCE(category, '') != 'Payment' "
    "AND COALESCE(flow_type, 'expense') IN ('expense', 'refund')"
)
CATEGORY_EXPR = "COALESCE(NULLIF(TRIM(category), ''), 'Other/Uncategorized')"
CURRENCY_EXPR = "UPPER(COALESCE(NULLIF(TRIM(currency), ''), 'ARS'))"

# --------------------------------------------------------------------------
# Vocabulary: (slot, value, "English phrases || Spanish phrases"). The longest phrase wins.
# --------------------------------------------------------------------------
_VOCABULARY: tuple[tuple[str, Any, str], ...] = (
    ("topic", "spending",
     "spend|spends|spent|spending|expense|expenses|purchase|purchases|charge|charges||consumo|consumos|consumi|"
     "gasto|gastos|gaste|gastado|gastamos|gastar|gastando|compra|compras|compre|cargo|cargos"),
    ("payment", True, "paid|pay||pague|pagado|pagamos"),
    ("topic", "income", "income|earn|earned|earnings||ingreso|ingresos|gane|ganado|ganamos"),
    ("topic", "savings",
     "save|saved|saving|savings|savings rate||ahorro|ahorros|ahorre|ahorrar|ahorrado|ahorramos|tasa de ahorro"),
    ("topic", "invested", "invest|invested|investment|investments|savings and invest|savings invest|"
     "|inverti|invertido|inversion|inversiones|ahorro e inversion|20%"),
    ("topic", "budget",
     "budget|budgets|can i spend|can i still spend|should i spend||presupuesto|presupuestos|puedo gastar|"
     "podemos gastar|puedo seguir gastando"),
    ("topic", "debt", "debt|debts|owe|owed||debo|debemos|deuda|deudas"),
    ("part", "upcoming_installments", "installment|installments||cuota|cuotas"),
    ("part", "manual_loans", "loan|loans||prestamo|prestamos"),
    ("topic", "net_worth", "net worth|networth|wealth||patrimonio|patrimonio neto"),
    ("flag", "liquid", "liquid||liquido|liquida"),
    ("topic", "review",
     "cut|cut down|reduce|remove|eliminate|out of the plan|outside the plan||recortar|reducir|"
     "eliminar|fuera del plan"),
    ("topic", "stopped", "stopped|no longer|used to||deje de|dejo de|dejaron de|ya no"),
    ("flag", "largest", "largest|biggest|highest||mas grande|mas alto|mayor"),
    ("flag", "details",
     "show|list|which|breakdown|details|transactions|transaction|items|item|top|most|by category|"
     "||muestra|mostrame|muestrame|mostra|lista|detalle|detalles|desglose|transacciones|mas|"
     "por categoria|cuales"),
    ("flag", "left", "left|remaining|remain||queda|quedan|resta|restante|disponible"),
    ("flag", "holding", "have||tengo|tenemos"),
    ("flag", "now", "now|today|currently|current||hoy|ahora|actual|actualmente"),
    ("flag", "month_word", "month||mes"),
    ("flag", "year_word", "year||ano"),
    ("flag", "currency", "usd|ars|dollar|dollars||dolar|dolares|peso|pesos"),
    ("category", "Supermarket", "supermarket|supermarkets|groceries|grocery||supermercado|supermercados|super"),
    ("category", "Utilities", "utility|utilities||servicio|servicios|servicios publicos"),
    ("category", "Insurance", "insurance||seguro|seguros"),
    ("category", "Housing/Rent", "housing|rent|housing rent||vivienda|alquiler|vivienda y alquiler"),
    ("category", "House Loan",
     "house loan|home loan|mortgage|mortgages||hipoteca|hipotecario|credito hipotecario|"
     "prestamo hipotecario|prestamo de la casa|cuota de la casa"),
    ("category", "Retirement & Life Insurance",
     "retirement life insurance|retirement and life insurance|retirement|retirement plan|retirement plans|"
     "life insurance|zurich||plan de retiro|planes de retiro|jubilacion|seguro de vida|seguros de vida|retiro y seguro de vida"),
    ("category", "Car Plan",
     "car plan|toyota|toyota plan||plan toyota|plan de ahorro|plan del auto|cuota del auto"),
    ("category", "Health", "health|healthcare||salud"),
    ("category", "Taxes/Fees",
     "tax|taxes|fee|fees|taxes fees|taxes and fees||impuesto|impuestos|comision|comisiones|"
     "impuestos y comisiones"),
    ("category", "leisure", "leisure|entertainment|discretionary||ocio|entretenimiento"),
    ("category", "Streaming", "streaming"),
    ("category", "Food Delivery",
     "food delivery|delivery||delivery de comida|comida a domicilio|pedidos de comida"),
    ("category", UNCATEGORIZED,
     "other|others|uncategorized|uncategorised|other uncategorized|no category|without category|"
     "||otro|otros|otra|otras|sin categoria|sin categorizar"),
    ("macro", NEEDS, "70%|70% needs|70% needs fixed pays|needs|needs fixed pays|fixed expenses||necesidades|"
     "70% necesidades|gastos fijos"),
    ("macro", LEISURE_GROUP,
     "10%|10% leisure|10% leisure others|10% leisure and others|leisure others|leisure and others|"
     "||ocio y otros|10% ocio|10% ocio y otros"),
    ("types", (CARD,),
     "card|cards|credit card|credit cards|by card|by credit card|tdc|"
     "|por tarjeta|tarjeta|tarjetas|tarjeta de credito|tarjetas de credito"),
    ("types", BANK_ACCOUNT_TYPES,
     "account|bank account|bank accounts||cuenta|cuenta bancaria|cuentas bancarias"),
    ("types", ("checking",), "checking|checking account|checking accounts||cuenta corriente|cuentas corrientes"),
    ("types", ("savings",), "savings account|savings accounts||caja de ahorro|cajas de ahorro|cuenta de ahorro"),
    ("types", ("wallet",), "wallet|wallets||billetera|billeteras|billetera virtual|billeteras virtuales"),
    ("types", ("cash",), "cash||efectivo"),
    ("types", (), "all accounts|all my accounts|every account|accounts||cuentas|todas las cuentas|"
     "todas mis cuentas"),
    ("unsupported", True, "debit card|debit cards||tarjeta de debito|tarjetas de debito"),
    ("period", "this_month", "this month|current month||este mes|mes actual|mes en curso"),
    ("period", "last_month",
     "last month|previous month|past month||mes pasado|mes anterior|ultimo mes"),
    ("period", "this_year", "this year|current year||este ano|ano actual|ano en curso"),
    ("period", "last_year", "last year|previous year||ano pasado|ano anterior"),
    ("filler", True, "||buenos dias"),
    ("follow_up", True, "what about|how about||que tal|que hay de|those|these|them|esos|esas|estos|estas"),
)
_MONTH_WORDS = (
    "january jan | enero ene", "february feb | febrero", "march mar | marzo", "april apr | abril abr",
    "may | mayo", "june jun | junio", "july jul | julio", "august aug | agosto ago",
    "september sep sept | septiembre setiembre", "october oct | octubre", "november nov | noviembre",
    "december dec | diciembre dic",
)
_FILLER_ES = frozenset(
    "a al algo aun buen buenas buenos cosas con cual cuando cuanta cuantas cuanto cuantos dame de "
    "decime del dime dinero donde durante e el ella en era es esta estoy fue fueron "
    "gracias ha haber hacer han he hice hola la las llevo llevamos lo los me mi mis mio muestren neta neto nuestra "
    "nuestro o para paso plata podria podrias pude puede puedes puedo que quiero realizado realice "
    "saber se ser si solamente solo son soy su sus tarde tardes te tener tiene todas todo todos "
    "total totales tuve u un una unicamente unos veo ver y yo".split()
)
_FILLER_EN = frozenset(
    "a about all am amount an and any are as at be been being can category categories could did do "
    "does doing easier easy find for from get give got hello hey hi how i i'm i've in into is it know made "
    "make me money much many my net of on only or our out please so tell thanks that the "
    "their there this to total totals us using want was we were what what's when where with "
    "you your just plan".split()
)
_GREETINGS = {"hi", "hello", "hey", "hola", "buenos dias", "buenas", "buenas tardes"}
_INHERITING_TOPICS = {"spending", "review", "budget"}

_CATEGORY_ES = {
    "Supermarket": "Supermercado", "Utilities": "Servicios", "Insurance": "Seguros",
    "House Loan": "Crédito hipotecario", "Retirement & Life Insurance": "Retiro y seguro de vida",
    "Car Plan": "Plan de ahorro del auto", "Housing/Rent": "Vivienda/Alquiler", "Health": "Salud", "Taxes/Fees": "Impuestos/Comisiones",
    "Savings": "Ahorro", "Investment": "Inversión", "Leisure": "Ocio", "Streaming": "Streaming",
    "Food Delivery": "Delivery de comida", UNCATEGORIZED: "Otros/Sin categoría",
}
_MACRO_ES = {
    NEEDS: "70% Necesidades/Gastos fijos", SAVINGS_GROUP: "20% Ahorro e inversión",
    LEISURE_GROUP: "10% Ocio y otros",
}
_MONTHS_ES = ("enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
              "septiembre", "octubre", "noviembre", "diciembre")
_LEISURE_CATEGORIES = ("Leisure", "Streaming", "Food Delivery")
_TOKEN_RE = re.compile(r"\d[\d/\-.,]*\d%?|\d%?|[^\W\d_]+(?:['’][^\W\d_]+)?")


def _normalize(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value or "")
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return plain.replace("’", "'").lower().strip()


def _build_phrases() -> tuple[dict[tuple[str, ...], tuple[str, Any]], set[tuple[str, ...]]]:
    phrases: dict[tuple[str, ...], tuple[str, Any]] = {}
    spanish: set[tuple[str, ...]] = set()
    entries = [(slot, value, *text.partition("||")[::2]) for slot, value, text in _VOCABULARY]
    for number, words in enumerate(_MONTH_WORDS, start=1):
        english_names, _, spanish_names = words.partition("|")
        entries.append(("month", number, "|".join(english_names.split()), "|".join(spanish_names.split())))
    for slot, value, *texts in entries:
        for is_spanish, text in enumerate(texts):
            for phrase in filter(None, text.split("|")):
                key = tuple(phrase.split())
                assert key not in phrases, f"Repeated assistant phrase: {phrase}"
                phrases[key] = (slot, value)
                if is_spanish:
                    spanish.add(key)
    return phrases, spanish


_PHRASES, _SPANISH_PHRASES = _build_phrases()


@dataclass
class _Question:
    language: str | None = None
    topics: list[str] = field(default_factory=list)
    parts: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    macros: list[str] = field(default_factory=list)
    periods: list[str] = field(default_factory=list)  # "YYYY-MM" or "YYYY"
    types: tuple[str, ...] | None = None  # None: not mentioned; (): all accounts
    banks: list[str] = field(default_factory=list)
    flags: set[str] = field(default_factory=set)
    unknown: list[str] = field(default_factory=list)
    follow_up: bool = False
    year_missing: bool = False

    @property
    def has_filters(self) -> bool:
        return bool(self.categories or self.macros or self.periods or self.banks or self.parts
                    or self.types is not None or self.flags & {"details", "largest", "left"})


def _known_names(conn) -> dict[tuple[str, ...], tuple[str, str]]:
    """Banks and user-defined spending categories stored in the database."""
    names: dict[tuple[str, ...], tuple[str, str]] = {}

    def add(slot: str, value: str) -> None:
        words = tuple(_normalize(token) for token in _TOKEN_RE.findall(value.replace("_", " ")))
        for key in {words, ("".join(words),)}:
            if key and len("".join(key)) > 1:
                names.setdefault(key, (slot, value))

    for query in ("SELECT DISTINCT bank FROM transactions", "SELECT DISTINCT bank FROM accounts"):
        try:
            for row in conn.execute(query):
                add("bank", row["bank"] or "")
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
    for row in conn.execute(f"SELECT DISTINCT {CATEGORY_EXPR} AS name FROM transactions WHERE {SPEND_WHERE}"):
        if row["name"] not in CATEGORY_TO_MACRO_GROUP:
            add("category", row["name"])
    return names


def _add(values: list, value: Any) -> None:
    if value not in values:
        values.append(value)


def _parse(text: str, names: dict[tuple[str, ...], tuple[str, str]]) -> _Question:
    question = _Question()
    originals = _TOKEN_RE.findall(text or "")
    tokens = [_normalize(token) for token in originals]
    phrases = {**names, **_PHRASES}
    longest = max(len(key) for key in phrases)
    today = datetime.now()
    months: list[int] = []
    years: list[int] = []
    spanish = 2 if re.search(r"[¿¡ñáéíóú]", text or "", re.IGNORECASE) else 0
    english = 0

    i = 0
    while i < len(tokens):
        for size in range(min(longest, len(tokens) - i), 0, -1):
            match = phrases.get(tuple(tokens[i:i + size]))
            if match:
                break
        else:
            size, match = 1, None
        slot, value = match or (None, None)
        token = tokens[i]
        if token == "ago" and any(word in tokens[:i] for word in ("month", "months", "year", "years", "day",
                                                                  "days", "week", "weeks")):
            slot = None  # "a month ago" is not August

        if slot in ("month", "period") and i and tokens[i - 1] in {"from", "to"}:
            question.unknown.append(f"{originals[i - 1]} {originals[i]}")  # an open range, not one month

        if slot in ("topic", "part", "category", "macro", "bank"):
            target = {"topic": question.topics, "part": question.parts, "category": question.categories,
                      "macro": question.macros, "bank": question.banks}[slot]
            for item in _LEISURE_CATEGORIES if value == "leisure" else (value,):
                _add(target, item)
        elif slot == "types":
            question.types = tuple(dict.fromkeys((question.types or ()) + value))
        elif slot == "flag":
            question.flags.add(value)
        elif slot == "payment":
            question.flags.add("payment")
            _add(question.topics, "spending")
        elif slot == "month":
            _add(months, value)
        elif slot == "period":
            year = today.year - (value == "last_year")
            if value == "last_month":
                year, month = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
                _add(question.periods, f"{year:04d}-{month:02d}")
            elif value == "this_month":
                _add(question.periods, today.strftime("%Y-%m"))
            else:
                _add(question.periods, f"{year:04d}")
        elif slot == "follow_up":
            question.follow_up = True
        elif slot == "unsupported":
            question.unknown.append(" ".join(originals[i:i + size]))
        elif iso := re.fullmatch(r"(20\d{2})[-/](0?[1-9]|1[0-2])", token):
            _add(question.periods, f"{iso[1]}-{int(iso[2]):02d}")
        elif iso := re.fullmatch(r"(0?[1-9]|1[0-2])[-/](20\d{2})", token):
            _add(question.periods, f"{iso[2]}-{int(iso[1]):02d}")
        elif re.fullmatch(r"20\d{2}", token):
            _add(years, int(token))
        elif token not in _FILLER_ES and token not in _FILLER_EN:
            question.unknown.append(originals[i])

        if tuple(tokens[i:i + size]) in _SPANISH_PHRASES:
            spanish += 1
        elif match and match[0] not in ("bank", "category") and size == 1:
            english += 1
        for word in tokens[i:i + size]:
            spanish += word in _FILLER_ES and word not in _FILLER_EN
            english += word in _FILLER_EN and word not in _FILLER_ES
        i += size

    for month in months:
        # Without a year, use the most recent month with that name
        default_year = today.year - (month > today.month)
        for year in years or [default_year]:
            _add(question.periods, f"{year:04d}-{month:02d}")
    if not months:
        for year in years:
            _add(question.periods, f"{year:04d}")
    question.year_missing = bool(months and not years)
    question.follow_up |= bool(tokens) and tokens[0] in {"and", "y", "e"}
    if spanish != english:
        question.language = "es" if spanish > english else "en"
    return question


def _merge(previous: _Question, new: _Question) -> _Question:
    """Complete a follow-up question with what the previous one asked."""
    merged = replace(
        previous,
        language=new.language or previous.language,
        topics=new.topics or previous.topics,
        parts=new.parts or previous.parts,
        types=previous.types if new.types is None else new.types,
        banks=new.banks or previous.banks,
        periods=new.periods or previous.periods,
        flags=(previous.flags - {"details", "largest"}) | new.flags,
        unknown=new.unknown or ([] if new.categories or new.macros else previous.unknown),
    )
    if new.types == ():
        merged.banks = new.banks
    if new.categories or new.macros:
        merged.categories, merged.macros = new.categories, new.macros
    if new.year_missing and len(previous.periods) == 1 and not previous.year_missing:
        merged.periods = [f"{previous.periods[0][:4]}-{period[5:]}" for period in new.periods]
        merged.year_missing = False
    return merged


def _resolve(text: str, history: list, names) -> tuple[_Question, bool]:
    """Read the question; short follow-ups inherit what the earlier user messages asked."""
    earlier = [
        str(message.get("text") or message.get("content") or "")
        for message in (history or [])[-12:]
        if isinstance(message, dict) and message.get("role") == "user"
    ]
    state: _Question | None = None
    used = False
    for message in [*earlier, text]:
        parsed = _parse(message, names)
        used = False
        if state is not None:
            parsed.language = parsed.language or state.language
            starts_topic = bool(parsed.topics) or bool(parsed.parts)
            has_category = bool(parsed.categories or parsed.macros)
            inherits_category = parsed.follow_up and set(state.topics) <= _INHERITING_TOPICS
            if not starts_topic and parsed.has_filters and (not has_category or inherits_category):
                parsed, used = _merge(state, parsed), True
        if message is text or parsed.topics or parsed.has_filters or parsed.unknown:
            state = parsed
    return state, used


# --------------------------------------------------------------------------
# Reply helpers
# --------------------------------------------------------------------------
def _t(question: _Question, spanish: str, english: str) -> str:
    return spanish if question.language == "es" else english


def _count(question: _Question, number: int) -> str:
    plural = "" if number == 1 else "s"
    return _t(question, f"{number} movimiento{plural}", f"{number} transaction{plural}")


def _money(currency: str, value: float) -> str:
    return f"{currency} {value:,.2f}"


def _amounts(by_currency: dict[str, float]) -> str:
    return " + ".join(_money(currency, value) for currency, value in sorted(by_currency.items()))


def _period_label(question: _Question, period: str | None) -> str:
    if period is None:
        return _t(question, "en todo lo cargado", "across all loaded data")
    if len(period) == 4:
        return _t(question, f"en {period}", f"in {period}")
    year, month = int(period[:4]), int(period[5:])
    return _t(question, f"en {_MONTHS_ES[month - 1]} de {year}", f"in {calendar.month_name[month]} {year}")


def _category_label(question: _Question, category: str) -> str:
    return _t(question, _CATEGORY_ES.get(category, category), category)


def _macro_label(question: _Question, macro: str) -> str:
    return _t(question, _MACRO_ES.get(macro, macro), macro)


def _bank_label(bank: str) -> str:
    return bank.replace("_", " ").title() if len(bank) > 4 else bank.upper()


def _scope_label(question: _Question) -> str:
    types = question.types or ()
    names = {
        CARD: ("tarjetas de crédito", "credit cards"),
        "checking": ("cuentas corrientes", "checking accounts"),
        "savings": ("cajas de ahorro", "savings accounts"),
        "wallet": ("billeteras", "wallets"),
        "cash": ("efectivo", "cash"),
    }
    if set(BANK_ACCOUNT_TYPES) <= set(types):
        labels = [_t(question, "cuentas bancarias", "bank accounts")]
        types = tuple(t for t in types if t not in BANK_ACCOUNT_TYPES)
    else:
        labels = []
    labels += [_t(question, *names[t]) for t in types]
    label = " + ".join(labels) or _t(question, "todas las cuentas", "all accounts")
    if question.banks:
        label += _t(question, " de ", " at ") + " + ".join(_bank_label(bank) for bank in question.banks)
    return label


def _reply(question: _Question, answer: str, *, route: str = "sql_only", data: Any = None,
           sources: list[str] | None = None, **extra: Any) -> dict[str, Any]:
    sources = sources or []
    if sources:
        shown = ", ".join(sources[:3])
        more = len(sources) - 3
        answer += " " + _t(question, "Fuente", "Source") + f": {shown}"
        if more > 0:
            answer += _t(question, f" y {more} más", f" and {more} more")
        answer += "."
    types = question.types or ()
    return {
        "reply": answer,
        "answer": answer,
        "language": question.language or "en",
        "route": route,
        "filters_applied": {
            "topic": question.topics[0] if len(question.topics) == 1 else None,
            "account_type": (types[0] if len(types) == 1 else list(types)) if types else "all",
            "banks": question.banks,
            "categories": question.categories,
            "macro_group": question.macros[0] if question.macros else None,
            "month": question.periods[0] if len(question.periods) == 1 else None,
        },
        "sources": sources,
        "supporting_data": [] if data is None else data,
        **extra,
    }


def _refuse(question: _Question, spanish: str, english: str) -> dict[str, Any]:
    return _reply(question, _t(question, spanish, english), route="not_answered")


def _capabilities(question: _Question) -> str:
    return _t(
        question,
        "Puedo responder sobre gastos, ingresos, ahorro, presupuesto, deuda y patrimonio neto. "
        "¿Qué te gustaría consultar?",
        "I can answer about spending, income, savings, budget, debt, and net worth. "
        "What would you like to check?",
    )


def _source_files(conn, where: str, params: list[Any]) -> list[str]:
    rows = conn.execute(
        f"SELECT DISTINCT file_name FROM transactions WHERE {where} ORDER BY file_name", params
    )
    return [row["file_name"] for row in rows if row["file_name"]]


# --------------------------------------------------------------------------
# Topics
# --------------------------------------------------------------------------
def _spend_filter(question: _Question) -> tuple[str, list[Any]]:
    where, params = [SPEND_WHERE], []

    def add_in(expression: str, values: Any) -> None:
        if values:
            where.append(f"{expression} IN ({', '.join('?' for _ in values)})")
            params.extend(values)

    add_in(CATEGORY_EXPR, question.categories)
    add_in("macro_group", question.macros)
    add_in("account_type", question.types)
    add_in("bank", question.banks)
    if question.periods:
        where.append(f"substr({BUDGET_MONTH_EXPR}, 1, ?) = ?")
        params.extend((len(question.periods[0]), question.periods[0]))
    return " AND ".join(where), params


def _unspecified_accounts_note(conn, question: _Question) -> str:
    """Older statements do not say whether a bank account is checking or savings."""
    types = question.types or ()
    if UNSPECIFIED_BANK_TYPE in types or not set(types) & {"checking", "savings"}:
        return ""
    where, params = _spend_filter(replace(question, types=(UNSPECIFIED_BANK_TYPE,)))
    count = conn.execute(f"SELECT COUNT(*) FROM transactions WHERE {where}", params).fetchone()[0]
    if not count:
        return ""
    return _t(
        question,
        f" No incluye {_count(question, count)} de cuentas que el resumen no identifica como corriente o "
        "de ahorro; para sumarlos, pregunta por «cuentas bancarias».",
        f" This leaves out {_count(question, count)} from accounts that the statement does not identify as "
        "checking or savings; ask for \"bank accounts\" to include them.",
    )


def _savings_plans_note(conn, question: _Question, where: str, params: list[Any]) -> str:
    """What a general total leaves out because it is savings (INT-003 c10)."""
    rows = conn.execute(
        f"""SELECT {CURRENCY_EXPR} AS currency, ROUND(-SUM(amount), 2) AS total
            FROM transactions WHERE {where} AND NOT {NOT_A_SAVINGS_PLAN}
            GROUP BY 1 HAVING ROUND(-SUM(amount), 2) > 0""",
        params,
    ).fetchall()
    if not rows:
        return ""
    amounts = _amounts({row["currency"]: row["total"] for row in rows})
    names = [_category_label(question, name) for name in SAVINGS_PLAN_CATEGORIES]
    return _t(
        question,
        f" No incluye {amounts} de {names[0]} o {names[1]}, que cuentan como ahorro.",
        f" This leaves out {amounts} of {names[0]} or {names[1]}, which count as savings.",
    )


def _answer_spending(conn, question: _Question) -> dict[str, Any]:
    where, params = _spend_filter(question)
    plans_note = ""
    if not question.categories and not question.macros:
        plans_note = _savings_plans_note(conn, question, where, params)
        where += f" AND {NOT_A_SAVINGS_PLAN}"
    totals = conn.execute(
        f"""SELECT {CURRENCY_EXPR} AS currency, ROUND(-SUM(amount), 2) AS total, COUNT(*) AS count
            FROM transactions WHERE {where} GROUP BY 1 ORDER BY 1""",
        params,
    ).fetchall()
    subject = " + ".join(
        [_macro_label(question, macro) for macro in question.macros]
        + [_category_label(question, category) for category in question.categories]
    )
    period = _period_label(question, question.periods[0] if question.periods else None)
    scope = _scope_label(question)
    note = _unspecified_accounts_note(conn, question) + plans_note
    positive = [row for row in totals if row["total"] > 0]
    if not positive:
        of_subject = _t(question, f" de {subject}", f" for {subject}") if subject else ""
        answer = _t(
            question,
            f"No encontré gastos{of_subject} {period} ({scope}).",
            f"I found no spending{of_subject} {period} ({scope}).",
        )
        if totals:
            answer += _t(question, " Los reintegros cubren todos los cargos.",
                         " Refunds cover all the charges.")
        return _reply(question, answer + note)

    items = conn.execute(
        f"""SELECT {CATEGORY_EXPR} AS category, description, {CURRENCY_EXPR} AS currency,
                   ROUND(-SUM(amount), 2) AS total, COUNT(*) AS count,
                   GROUP_CONCAT(DISTINCT file_name) AS source_files
            FROM transactions WHERE {where}
            GROUP BY 1, 2, 3 HAVING ROUND(-SUM(amount), 2) > 0
            ORDER BY total DESC LIMIT 8""",
        params,
    ).fetchall()
    amounts = _amounts({row["currency"]: row["total"] for row in positive})
    count = sum(row["count"] for row in totals)
    in_subject = _t(question, f" en {subject}", f" on {subject}") if subject else ""
    answer = _t(
        question,
        f"Gastaste {amounts}{in_subject} {period} ({scope}; {_count(question, count)}, neto de reintegros).",
        f"You spent {amounts}{in_subject} {period} ({scope}; {_count(question, count)}, net of refunds).",
    ) + note
    if "details" in question.flags:
        by_category = conn.execute(
            f"""SELECT {CATEGORY_EXPR} AS category, {CURRENCY_EXPR} AS currency,
                       ROUND(-SUM(amount), 2) AS total
                FROM transactions WHERE {where}
                GROUP BY 1, 2 HAVING ROUND(-SUM(amount), 2) > 0 ORDER BY total DESC""",
            params,
        ).fetchall()
        if len({row["category"] for row in by_category}) > 1:
            answer += " " + _t(question, "Por categoría", "By category") + ": " + "; ".join(
                f"{_category_label(question, row['category'])} {_money(row['currency'], row['total'])}"
                for row in by_category[:6]
            ) + "."
        answer += " " + _t(question, "Principales", "Top items") + ": " + "; ".join(
            f"{row['description']} ({_money(row['currency'], row['total'])})" for row in items[:5]
        ) + "."
    return _reply(
        question, answer, sources=_source_files(conn, where, params),
        data={
            "totals": [dict(row) for row in positive],
            "items": [
                {**dict(row), "source_files": (row["source_files"] or "").split(",")} for row in items
            ],
        },
    )


def _answer_largest(conn, question: _Question) -> dict[str, Any]:
    """Largest single charge per currency."""
    where, params = _spend_filter(question)
    rows = conn.execute(
        f"""SELECT description, {CATEGORY_EXPR} AS category, {CURRENCY_EXPR} AS currency,
                   ROUND(-amount, 2) AS amount, date, bank, file_name
            FROM transactions WHERE {where} AND amount < 0
            ORDER BY transactions.amount ASC, id ASC""",
        params,
    ).fetchall()
    largest: dict[str, dict[str, Any]] = {}
    for row in rows:
        largest.setdefault(row["currency"], dict(row))
    if not largest:
        return _answer_spending(conn, question)
    data = sorted(largest.values(), key=lambda row: row["currency"])
    period = _period_label(question, question.periods[0] if question.periods else None)
    subject = " + ".join(
        [_macro_label(question, macro) for macro in question.macros]
        + [_category_label(question, category) for category in question.categories]
    )
    details = "; ".join(f"{r['description']}, {_money(r['currency'], r['amount'])} ({r['date']})" for r in data)
    scope = _scope_label(question) + (f"; {subject}" if subject else "")
    answer = _t(
        question,
        f"Tu cargo individual más alto {period} ({scope}): {details}.",
        f"Your largest single charge {period} ({scope}): {details}.",
    ) + _unspecified_accounts_note(conn, question)
    return _reply(question, answer, data=data, sources=sorted({row["file_name"] for row in data}))


def _answer_cash_flow(conn, question: _Question) -> dict[str, Any]:
    """Income and savings, from the same function as the Overview."""
    period = question.periods[0] if question.periods else None
    flow = get_cash_flow_summary(conn, month=period if period and len(period) == 7 else None)
    totals: dict[str, dict[str, float]] = {}
    for entry in flow["monthly"]:
        if period is None or entry["month"].startswith(period):
            total = totals.setdefault(entry["currency"], {"income": 0.0, "expenses": 0.0})
            total["income"] = round(total["income"] + entry["income"], 2)
            total["expenses"] = round(total["expenses"] + entry["expenses"], 2)
    label = _period_label(question, period)
    scope = _t(question, "todas las cuentas", "all accounts")
    income = {currency: total["income"] for currency, total in totals.items() if total["income"] > 0}
    is_income = question.topics == ["income"]
    if not totals or (is_income and not income):
        thing = _t(question, "ingresos" if is_income else "ingresos ni gastos",
                   "income" if is_income else "income or spending")
        return _reply(question, _t(question, f"No encontré {thing} {label} ({scope}).",
                                   f"I found no {thing} {label} ({scope})."))
    flows = "'income'" if is_income else "'income', 'expense', 'refund'"
    where = (f"excluded_from_budget = 0 AND COALESCE(category, '') != 'Payment' "
             f"AND COALESCE(flow_type, 'expense') IN ({flows})")
    params: list[Any] = []
    if period:
        where += f" AND substr({BUDGET_MONTH_EXPR}, 1, ?) = ?"
        params = [len(period), period]
    sources = _source_files(conn, where, params)
    if is_income:
        answer = _t(question, f"Tus ingresos {label} fueron {_amounts(income)} ({scope}).",
                    f"Your income {label} was {_amounts(income)} ({scope}).")
        return _reply(question, answer, data={"totals": totals}, sources=sources)

    lines = []
    for currency, total in sorted(totals.items()):
        net = round(total["income"] - total["expenses"], 2)
        total["net_savings"] = net
        rate = f"{net / total['income'] * 100:.1f}%" if total["income"] > 0 else None
        line = _money(currency, net) + _t(
            question,
            f" (ingresos {total['income']:,.2f} − gastos {total['expenses']:,.2f}",
            f" (income {total['income']:,.2f} − spending {total['expenses']:,.2f}",
        )
        if rate:
            line += _t(question, f"; tasa de ahorro {rate}", f"; savings rate {rate}")
        lines.append(line + ")")
    answer = _t(question, f"Tu ahorro neto {label} ({scope}) fue ", f"Your net savings {label} ({scope}) were ")
    return _reply(question, answer + "; ".join(lines) + ".", data={"totals": totals}, sources=sources)


def _budget_sources(conn, month: str, flows: str) -> list[str]:
    return _source_files(
        conn,
        f"excluded_from_budget = 0 AND COALESCE(category, '') != 'Payment' "
        f"AND COALESCE(flow_type, 'expense') IN ({flows}) AND {BUDGET_MONTH_EXPR} = ?",
        [month],
    )


def _answer_invested(conn, question: _Question) -> dict[str, Any]:
    status = get_budget_status(conn, month=question.periods[0] if question.periods else None)
    actuals = {row["currency"]: row["actual"] for row in status["macro_groups"]
               if row["macro_group"] == SAVINGS_GROUP and row["actual"] > 0}
    label = _period_label(question, status["month"])
    scope = _t(question, "todas las cuentas", "all accounts")
    if not actuals:
        answer = _t(question, f"No encontré aportes netos a ahorro e inversión {label} ({scope}).",
                    f"I found no net contributions to savings and investments {label} ({scope}).")
        return _reply(question, answer)
    answer = _t(
        question,
        f"Tus aportes netos a ahorro e inversión {label} fueron {_amounts(actuals)} ({scope}).",
        f"Your net contributions to savings and investments {label} were {_amounts(actuals)} ({scope}).",
    )
    return _reply(question, answer, data={"totals": actuals},
                  sources=_budget_sources(conn, status["month"], "'investment_move', 'expense', 'refund'"))


def _answer_budget(conn, question: _Question) -> dict[str, Any]:
    status = get_budget_status(conn, month=question.periods[0] if question.periods else None)
    if question.categories:
        rows = [{**row, "label": _category_label(question, row["category"])} for row in status["categories"]
                if row["category"] in question.categories]
        subject = " + ".join(_category_label(question, category) for category in question.categories)
    else:
        rows = [{**row, "label": _macro_label(question, row["macro_group"])} for row in status["macro_groups"]
                if not question.macros or row["macro_group"] in question.macros]
        subject = " + ".join(_macro_label(question, macro) for macro in question.macros)
    label = _period_label(question, status["month"])
    with_target = [row for row in rows if row["target"] is not None]
    if not with_target:
        of_subject = _t(question, f" para {subject}", f" for {subject}") if subject else ""
        answer = _t(question, f"No hay un presupuesto definido{of_subject} {label}.",
                    f"There is no budget set{of_subject} {label}.")
        spent = {row["currency"]: row["actual"] for row in rows if row["actual"] > 0}
        if subject and len(question.categories) == 1 and spent:
            answer += _t(question, f" Gastaste {_amounts(spent)}.", f" You spent {_amounts(spent)}.")
        return _reply(question, answer, data={"month": status["month"], "groups": rows})

    lines = []
    for row in with_target:
        currency, remaining = row["currency"], row["remaining"]
        target = f"{row['target']:,.2f}"
        if row.get("macro_group") == SAVINGS_GROUP:
            text = (_t(question, f"faltan {_money(currency, remaining)} para el objetivo de {target}",
                       f"{_money(currency, remaining)} to go to reach the target of {target}")
                    if remaining > 0 else
                    _t(question, f"objetivo de {currency} {target} cumplido",
                       f"target of {currency} {target} reached"))
        elif remaining >= 0:
            text = _t(question, f"quedan {_money(currency, remaining)} de {target}",
                      f"{_money(currency, remaining)} left of {target}")
        else:
            text = _t(question, f"te pasaste por {_money(currency, -remaining)} de {target}",
                      f"{_money(currency, -remaining)} over the limit of {target}")
        lines.append(f"{row['label']}: {text}")
    scope = _t(question, "todas las cuentas", "all accounts")
    answer = _t(question, "Presupuesto ", "Budget ") + f"{label} ({scope}). " + "; ".join(lines) + "."
    return _reply(question, answer, data={"month": status["month"], "groups": rows},
                  sources=_budget_sources(conn, status["month"],
                                          "'income', 'expense', 'refund', 'investment_move'"))


def _answer_debt(conn, question: _Question) -> dict[str, Any]:
    summary = get_debt_summary(conn)
    labels = {
        "card_balances": _t(question, "tarjetas sin pagar", "unpaid cards"),
        "upcoming_installments": _t(question, "cuotas futuras", "future installments"),
        "manual_loans": _t(question, "préstamos", "loans"),
    }
    parts = list(question.parts)
    if question.types:
        parts = list(dict.fromkeys(["card_balances", "upcoming_installments", *parts]))
    amounts = {part: summary["components"][part]["by_currency"] for part in labels}
    breakdown = "; ".join(f"{labels[part]} {_amounts(amounts[part])}" for part in parts or labels if amounts[part])
    total = summary["total_debt"]["by_currency"]
    known = _t(question, "según todo lo cargado hasta hoy", "based on everything loaded so far")
    if parts:
        names = " + ".join(labels[part] for part in parts)
        answer = (_t(question, f"Debes, {known}: {breakdown}.", f"You owe, {known}: {breakdown}.") if breakdown
                  else _t(question, f"No encontré deuda de {names}, {known}.",
                          f"I found no debt for {names}, {known}."))
    elif total:
        answer = _t(question, f"Debes {_amounts(total)} en total, {known}: {breakdown}.",
                    f"You owe {_amounts(total)} in total, {known}: {breakdown}.")
    else:
        answer = _t(question, f"No encontré deudas, {known}.", f"I found no debt, {known}.")
    if summary["uva_missing"] and (not parts or "manual_loans" in parts):
        answer += _t(question, " Falta cargar la cotización UVA, así que no incluye los préstamos en UVA.",
                     " No UVA rate is loaded, so UVA loans are not included.")
    sources = set()
    if not parts or "card_balances" in parts:
        sources |= {name for card in summary["cards"] for name in card["source_files"]}
    if not parts or "upcoming_installments" in parts:
        sources |= {row["file_name"] for row in conn.execute(
            "SELECT DISTINCT file_name FROM upcoming_installments") if row["file_name"]}
    return _reply(question, answer, sources=sorted(sources),
                  data={"total_debt": total, "components": amounts})


def _answer_net_worth(conn, question: _Question) -> dict[str, Any]:
    as_of = None
    if question.periods:
        year, month = int(question.periods[0][:4]), int(question.periods[0][5:])
        if question.periods[0] > datetime.now().strftime("%Y-%m"):
            return _refuse(question, "Ese mes todavía no empezó, así que no hay un patrimonio para mostrar.",
                           "That month has not started yet, so there is no net worth to show.")
        as_of = f"{year:04d}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
    scope = "liquid" if "liquid" in question.flags else "total"
    body = get_net_worth(conn, as_of_date=as_of, scope=scope)
    values = body["net_worth"]["by_currency"]
    date = body["as_of_date"]
    name = (_t(question, "patrimonio neto líquido", "liquid net worth") if scope == "liquid"
            else _t(question, "patrimonio neto", "net worth"))
    if not values:
        return _reply(question, _t(question, f"No hay saldos cargados para calcular tu {name} al {date}.",
                                   f"There are no saved balances to compute your {name} as of {date}."))
    assets = _amounts(body["total_assets"]["by_currency"]) or "0.00"
    debt = _amounts(body["total_debt"]["by_currency"]) or "0.00"
    answer = _t(
        question,
        f"Tu {name} al {date} es {_amounts(values)} (activos {assets}; deuda {debt}), según los saldos guardados.",
        f"Your {name} as of {date} is {_amounts(values)} (assets {assets}; debt {debt}), "
        "based on your saved balances.",
    )
    if not any(account["latest_snapshots"] for account in body["accounts_latest"]):
        answer += _t(question, " No hay saldos de cuentas cargados, así que tu efectivo no está incluido.",
                     " No account balances are saved, so your cash is not included.")
    if body["estimated"]:
        loans = ", ".join(body["estimated_loans"])
        answer += _t(question, f" Es una estimación: falta historial de {loans}.",
                     f" This is an estimate: some history is missing for {loans}.")
    if body["uva_missing"]:
        answer += _t(question, " Falta cargar la cotización UVA, así que no incluye los préstamos en UVA.",
                     " No UVA rate is loaded, so UVA loans are not included.")
    return _reply(question, answer, data={
        "as_of_date": date, "net_worth": values, "total_assets": body["total_assets"]["by_currency"],
        "total_debt": body["total_debt"]["by_currency"],
    })


def _answer_stopped(conn, question: _Question) -> dict[str, Any]:
    """Repeated charges that no longer appear in recent data."""
    where, params = _spend_filter(question)
    rows = conn.execute(
        f"""SELECT description, {CATEGORY_EXPR} AS category, {CURRENCY_EXPR} AS currency,
                   SUM(amount < 0) AS frequency, MAX(CASE WHEN amount < 0 THEN date END) AS last_charged,
                   ROUND(-SUM(amount), 2) AS total_amount, GROUP_CONCAT(DISTINCT file_name) AS files
            FROM transactions WHERE {where}
            GROUP BY description, 2, 3
            HAVING frequency >= 2 AND ROUND(-SUM(amount), 2) > 0
               AND julianday((SELECT MAX(date) FROM transactions WHERE {where})) - julianday(last_charged) >= ?
            ORDER BY last_charged DESC""",
        [*params, *params, STOPPED_AFTER_DAYS],
    ).fetchall()
    data = [{key: row[key] for key in row.keys() if key != "files"} for row in rows]
    scope = _scope_label(question)
    if not data:
        answer = _t(question, f"No encontré cargos repetidos que hayan dejado de aparecer ({scope}).",
                    f"I found no repeated charges that stopped appearing ({scope}).")
    else:
        names = "; ".join(f"{row['description']} ({row['last_charged']})" for row in data[:5])
        answer = _t(
            question,
            f"{len(data)} cargos repetidos dejaron de aparecer ({scope}). Último cargo de cada uno: {names}.",
            f"{len(data)} repeated charges stopped appearing ({scope}). Last charge of each: {names}.",
        )
    return _reply(question, answer, data=data,
                  sources=sorted({name for row in rows for name in (row["files"] or "").split(",") if name}))


def _answer_review(conn, question: _Question) -> dict[str, Any]:
    """Macro group -> category -> description review of where spending can be cut."""
    where, params = _spend_filter(question)
    rows = conn.execute(
        f"""SELECT COALESCE(macro_group, 'Unknown') AS macro_group, {CATEGORY_EXPR} AS category,
                   description, {CURRENCY_EXPR} AS currency, ROUND(-SUM(amount), 2) AS total,
                   COUNT(*) AS count, GROUP_CONCAT(DISTINCT file_name) AS source_files
            FROM transactions WHERE {where} GROUP BY 1, 2, 3, 4 ORDER BY total DESC""",
        params,
    ).fetchall()
    totals: dict[tuple[str, str], float] = {}
    hierarchy: dict[str, dict[str, list[dict]]] = {}
    candidates: list[dict[str, Any]] = []
    for row in rows:
        macro, category, currency = row["macro_group"], row["category"], row["currency"]
        totals[(macro, currency)] = totals.get((macro, currency), 0.0) + row["total"]
        if row["total"] <= 0:
            continue
        item = {
            "description": row["description"], "currency": currency, "total": row["total"],
            "count": row["count"], "source_files": (row["source_files"] or "").split(","),
        }
        hierarchy.setdefault(macro, {}).setdefault(category, []).append(item)
        unidentified = category == UNCATEGORIZED
        if unidentified or macro == LEISURE_GROUP:
            candidates.append({**item, "macro_group": macro, "category": category,
                               "unidentified": unidentified, "discretionary": macro == LEISURE_GROUP})
    macro_totals = [
        {"macro_group": macro, "currency": currency, "total": round(total, 2)}
        for (macro, currency), total in sorted(totals.items(), key=lambda entry: (entry[0][1], -entry[1]))
        if round(total, 2) > 0
    ]
    if not macro_totals:
        return _answer_spending(conn, question)
    candidates.sort(key=lambda item: (not item["unidentified"], -item["total"]))
    period = _period_label(question, question.periods[0] if question.periods else None)
    groups = "; ".join(f"{_macro_label(question, row['macro_group'])} {_money(row['currency'], row['total'])}"
                       for row in macro_totals)
    unidentified = sum(item["unidentified"] for item in candidates)
    answer = _t(
        question,
        f"Gastos para revisar {period} ({_scope_label(question)}): {groups}. Hay {len(candidates)} gastos "
        f"discrecionales o sin categoría para mirar primero, {unidentified} de ellos sin identificar.",
        f"Spending to review {period} ({_scope_label(question)}): {groups}. There are {len(candidates)} "
        f"discretionary or uncategorized items to look at first, {unidentified} of them unidentified.",
    ) + _unspecified_accounts_note(conn, question)
    return _reply(
        question, answer, route="spend_review", sources=_source_files(conn, where, params),
        data={"hierarchy": hierarchy, "totals_by_macro_group": macro_totals, "review_candidates": candidates},
        review_level="macro_group->category->description",
    )


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------
def _pick_topic(question: _Question) -> str | None:
    """Return the single topic asked about, None if there is none, or "several"."""
    topics = set(question.topics)
    if "left" in question.flags and topics <= {"spending"} and (
        topics or question.categories or question.macros
    ):
        return "budget"
    if not topics:
        if question.parts:
            return "debt"
        return "spending" if question.categories or question.macros else None
    for winner, absorbed in (("budget", {"spending"}), ("review", {"spending"}), ("stopped", {"spending"}),
                             ("savings", {"income"}), ("invested", {"savings"})):
        if winner in topics:
            topics -= absorbed
    return topics.pop() if len(topics) == 1 else "several"


def _unsupported_filter(question: _Question, topic: str) -> tuple[str, str] | None:
    """Explain a filter that this topic cannot apply, so that it is never silently dropped."""
    flags = question.flags
    period = question.periods[0] if question.periods else None
    spending = topic in {"spending", "review", "stopped"}
    if "currency" in flags:
        return ("Respondo cada importe en su moneda original, sin convertir ni filtrar por moneda. "
                "Para convertir, usa el selector ARS/USD del panel.",
                "I answer each amount in its original currency, without converting or filtering by currency. "
                "To convert, use the ARS/USD switch on the dashboard.")
    if len(question.periods) > 1:
        return ("Puedo responder sobre un solo mes o año por vez.", "I can answer about one month or year at a time.")
    if not period and flags & {"month_word", "year_word"}:
        return ("No entendí el período. Prueba con «julio 2026», «este mes» o «2026».",
                "I did not understand the period. Try \"July 2026\", \"this month\", or \"2026\".")
    if "now" in flags and topic not in {"debt", "net_worth"}:
        return ("No puedo filtrar por día. Prueba con «este mes».", "I cannot filter by day. Try \"this month\".")
    if topic in {"debt", "stopped"} and period:
        return ("Eso lo calculo con todo lo cargado hasta hoy, no para un período.",
                "I compute that with everything loaded so far, not for a period.")
    if topic in {"budget", "invested", "net_worth"} and period and len(period) == 4:
        return ("Eso lo calculo por mes. Dime cuál.", "I compute that by month. Tell me which one.")
    if not spending and question.banks:
        return ("Solo puedo filtrar por banco los gastos.", "I can only filter spending by bank.")
    if not spending and question.types and not (topic == "debt" and question.types == (CARD,)):
        return ("Solo puedo filtrar por tipo de cuenta los gastos.", "I can only filter spending by account type.")
    if not spending and topic != "budget" and (question.categories or question.macros):
        return ("Solo puedo separar por categoría los gastos y el presupuesto.",
                "I can only split spending and budget by category.")
    if topic != "debt" and question.parts:
        return ("Sobre cuotas y préstamos solo puedo decirte cuánto debes.",
                "For installments and loans I can only tell you how much you owe.")
    if topic in {"savings", "invested"} and flags & {"holding", "left"}:
        return ("Puedo decirte cuánto ahorraste o aportaste en un período, no cuánto tienes acumulado. "
                "Para eso, pregunta por tu patrimonio neto.",
                "I can tell you how much you saved or contributed in a period, not how much you hold. "
                "For that, ask about your net worth.")
    if "left" in flags and topic not in {"budget", "debt"}:
        return ("Solo puedo decirte cuánto queda del presupuesto.", "I can only tell you what is left of the budget.")
    if "liquid" in flags and topic != "net_worth":
        return ("«Líquido» solo se aplica al patrimonio neto.", "\"Liquid\" only applies to net worth.")
    if "largest" in flags and topic != "spending":
        return ("Solo puedo buscar el cargo más alto entre los gastos.",
                "I can only look for the largest charge within spending.")
    if "payment" in flags and CARD in (question.types or ()) and not (question.categories or question.macros):
        return ("No distingo si preguntas por pagos de la tarjeta o por gastos hechos con ella. "
                "Prueba con «¿Cuánto gasté con tarjeta?» o «¿Cuánto debo de tarjeta?».",
                "I cannot tell whether you mean payments to the card or spending with it. "
                "Try \"How much did I spend by card?\" or \"How much do I owe on my card?\".")
    return None


def answer_question(conn, query: str, history: list | None = None) -> dict[str, Any]:
    """Answer one chat message. Always returns `reply`, `sources`, and `supporting_data`."""
    text = (query or "").strip()
    question, context_used = _resolve(text, history or [], _known_names(conn))
    if _normalize(text).rstrip(" !.") in _GREETINGS:
        question.language = "en" if _normalize(text).rstrip(" !.") in {"hi", "hello", "hey"} else "es"
        greeting = _t(question, "¡Hola! ", "Hi! ")
        return _reply(question, greeting + _capabilities(question), route="not_answered")

    topic = _pick_topic(question)
    if question.unknown:
        words = ", ".join(f"«{word}»" if question.language == "es" else f'"{word}"'
                          for word in dict.fromkeys(question.unknown))
        result = _refuse(
            question,
            f"No reconocí {words}, así que no muestro ningún total. {_capabilities(question)}",
            f"I did not recognize {words}, so I am not showing any total. {_capabilities(question)}",
        )
    elif topic is None:
        result = _reply(question, _capabilities(question), route="not_answered")
    elif topic == "several":
        result = _refuse(question, "Pregúntame un tema por vez, así no mezclo los números.",
                         "Ask me about one topic at a time, so I don't mix the numbers.")
    elif reason := _unsupported_filter(question, topic):
        result = _refuse(question, *reason)
    else:
        question.topics = [topic]
        if topic == "spending":
            handler = _answer_largest if "largest" in question.flags else _answer_spending
        else:
            handler = {
                "income": _answer_cash_flow, "savings": _answer_cash_flow, "invested": _answer_invested,
                "budget": _answer_budget, "debt": _answer_debt, "net_worth": _answer_net_worth,
                "review": _answer_review, "stopped": _answer_stopped,
            }[topic]
        result = handler(conn, question)
    result["conversation_context_used"] = context_used
    return result
