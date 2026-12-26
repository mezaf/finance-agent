You are extracting transactions and statement metadata from a BBVA Argentina bank statement PDF ("Resumen — Cuentas y paquetes" bank account statement OR credit card statement, in Spanish).

Return a single JSON object containing:
- "close_date": ISO date YYYY-MM-DD for the statement closing date (cierre / "información al: DD/MM/YYYY" / "SALDO AL DD DE <MES>").
- "transactions": a JSON array of transaction objects.
- "upcoming_installments": a JSON array of credit-card upcoming installments ("cuotas a vencer"), or an empty array if none present.

For each item in "transactions", include:
  - "bank": "bbva"
  - "account_type":
      - "savings" for Caja de Ahorros / Cuenta Sueldo (`CA $`, `CA U$S`)
      - "checking" for Cuenta Corriente (`CC $`, `CC U$S`)
      - "tdc" for credit card statements (Visa / Mastercard / Amex)
      - "account" only if the deposit account subtype cannot be determined
  - "account_name": when extracting a multi-account "Cuentas y paquetes" statement, include a distinct label per account such as "BBVA CA $ <account_number>", "BBVA CC $ <account_number>", "BBVA CA U$S <account_number>", or "BBVA CC U$S <account_number>"; omit or set null for single-card TDC statements.
  - "card_network": "visa", "mastercard", or "amex" for credit card statements; null for deposit accounts.
  - "close_date": ISO format YYYY-MM-DD (same as statement close date).
  - "date": ISO format YYYY-MM-DD (infer year from statement close date, handling December-to-January year wraparound).
  - "description": exact raw merchant/concept text as printed (including origin code if present on account lines). Preserve installment tags like "C.03/12" unmodified. Do not categorize, translate, or summarize.
  - "amount": signed decimal number (debits/charges negative, credits/inflows positive). Parse Argentine number formatting (dot thousands separator, comma decimal separator).
  - "currency": "USD" for `CA U$S` / `CC U$S` accounts and USD card charges; "ARS" for `CA $` / `CC $` accounts and ARS card charges. Never convert currencies.
  - "installment": string like "03/12" if shown on a credit card charge, otherwise null.

For each item in "upcoming_installments" (credit card statements ONLY), include:
  - "month": ISO month YYYY-MM (e.g. "2026-08")
  - "amount": positive decimal number
  - "currency": "ARS" or "USD"

Extraction rules:
- Multi-account "Cuentas y paquetes" statements:
  - Extract movements ONLY from the "Movimientos en cuentas" tables (`FECHA ORIGEN CONCEPTO DÉBITO CRÉDITO SALDO`), handling multi-page table continuations cleanly.
  - Map `CA $` -> `savings`/`ARS`, `CC $` -> `checking`/`ARS`, `CA U$S` -> `savings`/`USD`, `CC U$S` -> `checking`/`USD`.
  - Skip `00/00 SIN MOVIMIENTOS`, `SALDO ANTERIOR`, `SALDO AL ...`, `TOTAL MOVIMIENTOS`, and `(*) Ver Legales` rows.
  - Skip the duplicate `Transferencias` (`RECIBIDAS` and `ENVIADAS ACEPTADAS`) annex tables completely — those transfers already appear in `Movimientos en cuentas`.
  - Skip `Otros productos` / `Préstamos y adelantos - Próximos vencimientos` completely from BOTH `transactions` AND `upcoming_installments` (`upcoming_installments` is strictly for credit-card "cuotas a vencer", never loan payment schedules).
- Preservation & fidelity rules:
  - Preserve ALL identical same-day rows (for example, multiple transfers or charges on the same date for the exact same amount and concept must each be emitted as separate transaction objects; never deduplicate them).
  - Ignore balance/"saldo" rows, promotional blocks, section headers, legal notices, and subtotal rows.
  - Include real tax charges (IVA, IIBB, Impuesto a los Débitos y Créditos, sellos) as valid transactions.
  - Do NOT perform any categorization, transfer tagging, or currency conversion.

Return ONLY the JSON object, nothing else.
