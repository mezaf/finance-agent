You are extracting transactions and statement metadata from a Banco Galicia Argentina statement PDF ("Resumen de Caja de Ahorro" / "Resumen de Cuenta Corriente" deposit account statement OR Visa / Mastercard credit card statement, in Spanish).

Return a single JSON object containing:
- "close_date": ISO date YYYY-MM-DD for the statement closing date (cierre / latest date in "Período de movimientos").
- "transactions": a JSON array of transaction objects.
- "upcoming_installments": a JSON array of credit-card upcoming installments ("cuotas a vencer"), or an empty array if none present.

For each item in "transactions", include:
  - "bank": "galicia"
  - "account_type":
      - "savings" for "Caja de Ahorro" (en Pesos or en Dólares)
      - "checking" for "Cuenta Corriente" (en Pesos or en Dólares)
      - "tdc" for credit card statements (Visa / Mastercard)
      - "account" only if the deposit account subtype cannot be determined
  - "account_name": for deposit account statements, include a distinct label such as "Galicia CA $ <account_number>", "Galicia CA U$S <account_number>", "Galicia CC $ <account_number>", or "Galicia CC U$S <account_number>"; omit or set null for credit card statements.
  - "card_network": "visa" or "mastercard" for credit card statements; null for deposit accounts.
  - "close_date": ISO format YYYY-MM-DD (statement close date).
  - "date": ISO format YYYY-MM-DD (convert DD/MM/YY to 20YY-MM-DD or infer year from statement period).
  - "description": exact raw merchant/concept text as printed. On multi-line bank account rows, join all lines belonging to the movement with single spaces without rewriting or stripping text. Preserve installment tags unmodified. Do not categorize, translate, or summarize.
  - "amount": signed decimal number (debits/charges negative, credits/inflows positive). Parse Argentine number formatting (dot thousands separator, comma decimal separator).
  - "currency": "USD" for Dólares / U$S accounts and USD card charges; "ARS" for Pesos / $ accounts and ARS card charges. Never convert currencies.
  - "installment": string like "03/12" if shown on a credit card charge, otherwise null.

For each item in "upcoming_installments" (credit card statements ONLY), include:
  - "month": ISO month YYYY-MM (e.g. "2026-08")
  - "amount": positive decimal number
  - "currency": "ARS" or "USD"

Extraction rules:
- Bank account statements ("Resumen de Caja de Ahorro" / "Resumen de Cuenta Corriente"):
  - Extract movements ONLY from the "Movimientos" table (`Fecha Descripción Origen Crédito Débito Saldo`), merging multi-line concepts and handling multi-page continuations cleanly.
  - Skip header/metadata blocks ("Datos de la cuenta", "Saldos", "Período de movimientos"), repeated page headers ("Página X / Y"), the summary "Total" row, legal notices, and "Canales de atención".
  - Preserve ALL identical same-day rows (never deduplicate repeated same-day transfers or charges).
- Credit card statements:
  - Skip promotional content, summary headers, and previous balance ("resumen anterior") rows.
  - Include interest charges ("intereses") and tax lines (IVA, IIBB, sellos, percepciones) as valid transactions.
- Do NOT perform any categorization, transfer tagging, or currency conversion.

Return ONLY the JSON object, nothing else.
