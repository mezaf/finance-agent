# INT-003: Unified Cash Flow & 20/70/10 Budgeting

- **Status**: `in_progress` (`c2` and `c6` to `c10` are open; `c6` replaces `c3`, except its clauses 8 and 9, and all of `c4` and `c5`; cycle 1 remains `verified`)
- **Phase**: Phase 2 — Budget & Cash Flow Control
- **Depends On**: `INT-001`, `INT-002`
- **Invariants**: `INV-01`, `INV-02`, `INV-03`, `INV-04`, `INV-09`, `INV-10`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`
- **Verifier**: `qa-verifier`

---

## User Outcome
Establish a concrete monthly 20/70/10 budget anchored to real monthly Net Income (combining bank statements and manual entries), track actual vs. budget across every macro group and category, and see remaining monthly allowance in real time.

---

## Behavioral Contract

### 1. Storage (`db-architect`)
- Create `budget_targets(id, month, scope_type, scope_name, target_amount, currency)` where `month` is `'YYYY-MM'` or `'default'`.
- Support manual cash-flow entries in `transactions` (`source_file_id = 'manual'`) for salary/freelance income or cash/fixed expenses not present in PDFs.

### 2. Analytics (`analytics-specialist`)
- Remove the legacy `account_type = 'tdc'` lock from budget & cash-flow aggregations so both bank accounts (`account`/`checking`/`savings`/`wallet`) and credit cards (`tdc`) contribute to cash flow, while `flow_type = 'transfer'` remains strictly excluded (`INV-03`).
- Compute monthly **Cash Flow Summary**: `net_income`, `total_expenses`, `net_savings`, and `savings_rate` (native ARS & USD + optional FX-toggled unified view).
- Compute **Budget vs. Actual**: compare actual spend against `budget_targets` (and 70%/20%/10% of monthly Net Income when no explicit category override is set), returning `target`, `actual`, `remaining`, `pct_used`, and `burn_status` (`on_track | watch | over_budget`).

### 3. API & UI (`backend-api-engineer`, `ui-ux-expert`)
- Expose `GET /api/budget?month=YYYY-MM&convert_to=...`, `POST/PUT/DELETE /api/budget_targets`, and `POST/DELETE /api/manual_transactions`.
- Render **Actual vs. Budget progress bars** for the 3 macro groups and key categories, plus a quick-add form for manual income/fixed expenses and budget targets.

---

## Non-Goals
- No automated bank open-banking/OAuth connections.

---

## Verification Criteria (`tests/intent_evals/`)
1. Salary (`+2,000,000 ARS`, checking), rent (`-600,000 ARS`, checking), Visa supermarket (`-200,000 ARS`, tdc), and same-bank Visa payment (`-200,000 ARS` checking + `+200,000 ARS` Visa) yield: Net Income `2,000,000`, Total Expenses `800,000`, Savings Rate `60%` (`INV-03`, `INV-04`).
2. Budget progress bars accurately reflect `actual / target` in both native and FX-converted views.

---

## Cycle 2 — Investment Moves Are Not Spending or Income

- **Cycle status**: `in_progress` (implemented; pending independent verification)
- **Depends On**: `INT-001 c4`
- **Invariants**: `INV-01`, `INV-03`, `INV-04`, `INV-08`
- **Owner Roles**: `db-architect`, `intake-engineer`, `analytics-specialist`, `ui-ux-expert`

### Problem
Broker and fund subscriptions are stored as `expense`, and redemptions as `income`. This lowers the savings rate, and Triage does not show these rows because they already have a category.

### Contract
1. **Classification (`intake-engineer`)**: in deposit and wallet accounts, principal sent to or returned from a broker, FCI, or plazo fijo is `investment_move` in both directions.
2. **Exceptions**: interest, dividends, and coupons remain `income`. Commissions and taxes remain `expense`.
3. **Mixed credits**: a credit combining principal and interest is `investment_move` until the user splits or reclassifies it.
4. **Savings credit (`analytics-specialist`)**: `20% Savings & Invest` shows contributions minus redemptions for the month, never below `0`. Linked investment events never count twice. Linking a redemption records a withdrawal on the holding.
5. **Triage (`ui-ux-expert`)**: unlinked `investment_move` rows appear in Triage so the user can confirm them or link a holding, even though they already have a category.
6. **Existing data (`db-architect`, `intake-engineer`)**: default rules are updated only if the user has not edited them. The user can re-evaluate historical rows; manual overrides are preserved.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c2-1` | Salary `+2,000,000`, rent `-1,000,000`, `TRANSFERENCIA BALANZ CAPITAL -600,000`, `SUSCRIPCION FCI FIMA -300,000`, `RESCATE FCI FIMA +300,000` | Income `2,000,000`, expenses `1,000,000`, savings rate `50%` |
| `003-c2-2` | The same month | `20% Savings & Invest` actual is `600,000` |
| `003-c2-3` | Redemptions exceed contributions | Savings actual is `0`; income does not increase |
| `003-c2-4` | `COMISION BALANZ -5,000` and `DIVIDENDOS BALANZ +20,000` | Expense `5,000` and income `20,000` |
| `003-c2-5` | An auto-tagged, unlinked `investment_move` | It appears in Triage and leaves after being confirmed or linked |
| `003-c2-6` | That row is linked to a holding | The savings credit is unchanged |
| `003-c2-7` | An existing database has one edited rule and one overridden transaction | Both survive migration and re-evaluation unchanged |
| `003-c2-8` | The same scenario in ARS and USD | Native totals stay separate; converted totals show the rate and date used |

---

## Cycle 3 — One Month at a Glance

- **Cycle status**: replaced by `c6`, except clauses 8 (Budget tab) and 9 (rules), which still apply
- **Depends On**: `INT-001 c4`
- **Invariants**: `INV-01`, `INV-03`, `INV-04`, `INV-05`, `INV-08`
- **Owner Roles**: `db-architect`, `intake-engineer`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`

### Problem
The landing page does not answer how much came in and how much was spent. It can open on a month without a salary, keeps dollar income apart from peso spending, and counts savings charged to a card as spending.

### Contract
1. **One equation, in pesos**: received − spent − set aside = left over, for one month at a time.
2. **Received**: all income of the month. Dollars use the last MEP rate entered for that month; if there is none, the closest earlier rate, else the first later one. The rate and its date are shown.
3. **Spent**: `House Loan` payments plus credit card bills, without the savings charged to those cards.
4. **Set aside**: card charges in the `20% Savings & Invest` group.
5. **Card bills count in the month they are paid**: the user is paid on the first business day, and that salary pays the bills. The bank payment gives the amount; the statement closed up to 35 days earlier gives the detail. While the payment is not loaded, the statement total counts in the month of its usual due date (closing date plus 10 days) and is labelled.
6. **Nothing hidden (`INV-05`)**: other bank expenses, such as debit card and fees, do not count by the user's decision; the page shows their total. Differences between payment and statement, missing statements, and movements without a category are shown.
7. **Opening month**: the latest one with both income and card bills. Replaced by cycle 4.
8. **Budget tab**: 20/70/10, targets, and charts move there unchanged. Its card spending still uses the statement closing month.
9. **Rules (`INV-08`)**: default rules for the house loan, retirement and life insurance, and car plan are added to existing databases. Stored rows change only when the user re-evaluates them.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c3-1` | ARS salary `3,500,000`; USD salary `4,600` at `1,450`; loan `900,000`; card bill `3,300,000` including savings charges of `950,000` | Received `10,170,000`; spent `3,250,000`; set aside `950,000`; left over `5,970,000` |
| `003-c3-2` | A statement closed in October and paid in November | It counts only in November, once |
| `003-c3-3` | Only the bank payment, or only the card statement, is loaded | The bill still counts once, labelled |
| `003-c3-4` | Two cards at one bank, paid separately | Each payment uses its own statement |
| `003-c3-5` | A debit card purchase | It is not in spent; it is in the "Not included" total |
| `003-c3-6` | A new MEP rate is added for a later month | Earlier months do not change |
| `003-c3-7` | The newest data is a card bill for a month without a salary | Replaced by `003-c4-3` |
| `003-c3-8` | USD income and no MEP rate | The page says dollar amounts are missing |

---

## Cycle 4 — Pay Cycle

- **Cycle status**: replaced by `c6`
- **Depends On**: `INT-001 c8`
- **Invariants**: `INV-01`, `INV-03`, `INV-04`, `INV-05`
- **Owner Roles**: `analytics-specialist`, `ui-ux-expert`

### Problem
The user has the card bills at the start of a month, but the account statements only at its end. The page did not say that a month was incomplete, that its bills pay for the previous month's purchases, or how salary dollars became pesos.

### Contract
1. **Cycle**: the salary is always paid on the first business day and pays that month's loan and card bills. A pay cycle is therefore a calendar month. Salary received after day 7 is shown as a bonus.
2. **Salary in dollars** is worth the pesos really received at Balanz, matched oldest first with exchanges from 3 days before to 35 days after. Dollars not exchanged use the month's rate and are shown.
3. **Month's rate**: the average of its exchanges; without them, the rate rules of cycle 3.
4. **Pesos back from Balanz are not income.** Exchanged dollars that match no loaded income, and interest paid into Balanz, are shown but not counted.
5. **Provisional**: a month is provisional while a statement it needs is missing, and the page names it. Salary and house loan are estimated from the last of the previous 3 months that has them, and are labelled. Bonuses are never estimated.
6. **No false estimates**: if the account statement for that date is loaded and shows no salary or loan, nothing is estimated.
7. **Opening month**: the latest with card bills and a real or estimated salary.
8. **History**: complete months, plus the selected one.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c4-1` | USD salary `4,600`; exchanges of `4,000` for `6,000,000` and `1,000` for `1,600,000` | The salary is worth `6,960,000`; the other USD `400` are shown, not counted |
| `003-c4-2` | A second dollar payment on day 17, exchanged on day 18 | It is a bonus, at the rate of its own exchange |
| `003-c4-3` | Only the new card statement is loaded | The page opens on that month, provisional, with last month's salary and loan as estimates and the missing statements named. Loading them replaces the estimates |
| `003-c4-4` | The account statement is loaded and has no salary | Nothing is estimated |
| `003-c4-5` | Dollar salary without a Balanz statement | It uses the MEP rate and the Balanz statement is listed as missing |
| `003-c4-6` | An older provisional month | It is not in the history |
| `003-c4-7` | A card that had a bill last month and none this month | Its statement is listed as missing |

## Cycle 5 — Money by Account and Card

- **Cycle status**: replaced by `c6`
- **Depends On**: `INT-001 c8`, `INT-003 c4`
- **Invariants**: `INV-01`, `INV-03`, `INV-04`, `INV-05`
- **Owner Roles**: `analytics-specialist`, `ui-ux-expert`

### Problem
The page listed income by type and spending by category. The user thinks in accounts and cards: what came into each account this month, and what each card asks for from it. The bills paid in November are for October's purchases.

### Contract
1. **Two lists**: money into each account (`BBVA Account ARS`, `BBVA Account USD`) and what to pay on each card (`BBVA Visa`) plus the house loan. Categories stay behind a collapsed detail.
2. **Pesos count when they reach a peso account.** This replaces points 2 and 4 of cycle 4 for the month's total: dollars are shown in their own account and are not added; the pesos that come back from Balanz are.
3. **No double counting**: transfers between the user's own banks are shown in the receiving account and subtracted once. A Balanz payment is matched to the bank movement of the same amount and dates, whatever its description.
4. **Pesos still to come**: without the month's Balanz statement, salary dollars are estimated at the month's rate, less the pesos other than salary already received.
5. **Pesos sent by Balanz to an account that is not loaded** are counted under `Account not loaded`, and the month stays provisional.
6. **Each card** shows its total, the last day of its purchases, and the payment date, or a usual due date (10 days after closing) when no payment is loaded.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c5-1` | Salary `3,500,000`, USD `4,600` sent to Balanz, `5,000,000` and `2,000,000` back in two banks | The total is `10,500,000`; dollars are not added |
| `003-c5-2` | `900,000` moved between two own banks | Shown in the receiving account; the total does not change |
| `003-c5-3` | Three cards, one of them paid | Each has its own line and date, ordered by date |
| `003-c5-4` | Salary dollars without a Balanz statement, and part of the pesos already received | Only the rest is still to come |

## Cycle 6 — Close the Month by Hand

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Replaces**: the Overview of cycles 3, 4, and 5
- **Invariants**: `INV-01`, `INV-03`, `INV-04`, `INV-05`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`

### Problem
The user did not find the automatic Overview useful. They want to add up the card statements paid in a month, enter the income they used for it, and close the month themselves.

### Contract
1. **To pay**: each card statement counts with its full amount (purchases, fees, and refunds, without payments) in the month of its **payment date**. October purchases paid in November are in November.
2. **Payment date**: 10 days after the statement closes, labelled as estimated, until the user enters it. It is within 90 days after closing.
3. **Paid**: the user marks each statement, and the house loan, as paid or not. Bank movements never do it.
4. **House loan**: the debit in the bank statement; until it is loaded, the amount of the last of the previous 3 months, labelled as an estimate.
5. **Income** is entered by hand, in pesos, for a month: salary, bonus, bond coupon, or dividend. No bank or Balanz movement is counted as income here.
6. **Left over** = income − card statements − house loan.
7. **Checklist**: statements loaded, amounts match, everything paid, income complete. The user checks each one. Notes name cards without a statement this month and bills not marked as paid.
8. **Closing** needs every check. A closed month cannot be edited until it is reopened. If its totals change after closing, the page says so and shows the totals it was closed with.
9. Dollar purchases use the month's rate: the average of its Balanz exchanges, else the last MEP rate entered.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c6-1` | A statement closed Oct 29 with purchases, a refund, and a payment of the previous one | November shows purchases less the refund; the bank payment changes nothing |
| `003-c6-2` | The payment date changes to another month | The bill moves to that month |
| `003-c6-3` | A bill is marked as paid and unmarked | Only the unpaid amount changes; the total does not |
| `003-c6-4` | One income of each type | They add up; an unknown type or an amount of zero or less is rejected |
| `003-c6-5` | A check is missing | The month cannot be closed |
| `003-c6-6` | The month is closed | Income, paid marks, payment dates, and checks are rejected until it is reopened |
| `003-c6-7` | Another statement for a closed month is loaded | The month stays closed and the page shows the totals it was closed with |
| `003-c6-8` | The loan was paid in October only | November shows it as an estimate |

## Cycle 7 — House Loan Entered by Hand

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Depends On**: `INT-003 c6` (replaces its contract point 4)
- **Invariants**: `INV-01`, `INV-04`, `INV-05`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `backend-api-engineer`, `ui-ux-expert`

### Problem
The user has no statement for the house loan, so its line was missing from the month.

### Contract
1. The house loan line is always shown, with an amount in pesos the user can enter for the month.
2. The entered amount replaces a bank statement debit. Removing it brings the debit back.
3. A month without an amount repeats the last of the previous 3 months and says so.
4. Zero means no payment that month. A closed month cannot be changed.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c7-1` | An amount is entered for November | It is added to the total to pay and can be marked as paid |
| `003-c7-2` | December has no amount | It repeats November's; entering one for December does not change November |
| `003-c7-3` | A bank debit and an entered amount | Only the entered amount counts, until it is removed |
| `003-c7-4` | Zero is entered, or the month is closed | Nothing is left to pay for it; a closed month rejects the change |

## Cycle 8 — Reimbursements

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Depends On**: `INT-003 c6`
- **Invariants**: `INV-04`, `INV-05`, `INV-06`
- **Owner Roles**: `db-architect`, `analytics-specialist`, `ui-ux-expert`

### Contract
1. **Reimbursement** is a type of monthly income: the user paid for someone, who then transferred the money back.
2. It adds to the month's income, because the full card statement is in the total to pay. The page shows how much of the income is reimbursed.
3. Income entered before this change is kept.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c8-1` | Salary `1,000` and a reimbursement of `250` | Income is `1,250`, of which `250` is reimbursed |
| `003-c8-2` | A database with income from before | Nothing is lost and reimbursements can be added |

## Cycle 9 — Base Expenses

- **Cycle status**: `in_progress` (requested by the user; implemented; pending independent verification)
- **Depends On**: `INT-003 c6`, `INT-003 c7`
- **Invariants**: `INV-01`, `INV-03`, `INV-04`
- **Owner Roles**: `analytics-specialist`, `ui-ux-expert`

### Problem
The user wants to see what the month costs at its base: mortgage, utilities, supermarket, retirement plans, and the Toyota Plan.

### Contract
1. The Overview shows these five lines and their total for the month, and the total of each past month.
2. **Mortgage** is the house loan line of the month.
3. **Utilities** and **Supermarket** are those categories in the card bills due in the month, plus the bank payments dated in it.
4. **Retirement plans** are the `Retirement & Life Insurance` category, counted the same way. Without a charge in the month, contributions entered by hand to a retirement holding count.
5. **Toyota Plan** is the `Car Plan` category, counted the same way. The user treats it as an investment that belongs in the base.
6. Dollars use the month's rate. Internal transfers and excluded movements never count.
7. Income, **To pay**, **Left over**, and closing do not change.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c9-1` | Card utilities and supermarket, a utility bank debit, and the loan | Each line adds its sources; **To pay** does not change |
| `003-c9-2` | A retirement charge on the card and the same contribution typed in Investments | It counts once |
| `003-c9-3` | Only a contribution typed in Investments | It counts, converted at the month's rate |
| `003-c9-4` | A transfer or an excluded movement in one of the categories | It does not count |
| `003-c9-5` | A Toyota Plan charge on a card | It has its own line and is in the base total |

---

## Cycle 10 — One Meaning for Savings and for the Month

- **Cycle status**: `in_progress` (decided by the user; implemented; pending independent verification)
- **Depends On**: `INT-003 c6`, `INT-003 c9`
- **Invariants**: `INV-01`, `INV-03`, `INV-04`, `INV-05`
- **Owner Roles**: `intake-engineer`, `analytics-specialist`, `ui-ux-expert`

### Problem
Retirement and car plans charged to a card counted as savings in 20/70/10 and also as expenses in the savings rate. Overview and Budget count months differently, and nothing said which one to use.

### Contract
1. `Retirement & Life Insurance` and `Car Plan` are savings. They are not in Net Monthly Expenses, so they do not lower the savings rate.
2. They stay in **To pay**, because the bank bills them, and in Base Expenses.
3. The Monthly Expenses chart and a general spending question to the assistant give the same total as Net Monthly Expenses. The assistant says how much it leaves out. Asking for one of these categories gives its amount.
4. **Overview** decides what has to be paid in a month and what is left. **Budget** shows how money is spent. Each screen says so.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c10-1` | Income `5,000`; supermarket `1,000`, retirement `200`, and car plan `300` on a card | Expenses `1,000`, savings rate `80%`, and `500` in 20% Savings & Invest |
| `003-c10-2` | The same card bill | **To pay** is `1,500`, and both plans are in Base Expenses |
| `003-c10-3` | The same month in the chart and the assistant | `1,000` in both |

---

## Cycle 11 — Dollars Are Not Income

- **Cycle status**: `in_progress` (decided by the user; implemented; pending independent verification)
- **Depends On**: `INT-003 c10`
- **Invariants**: `INV-01`, `INV-02`
- **Owner Roles**: `analytics-specialist`

### Problem
Dollar credits in bank accounts counted as income, and the dollars are converted again when they land in ARS.

### Contract
1. Budget and savings-rate income counts ARS only. Dollar credits are not income.
2. The ARS that lands in an ARS account from a dollar sale in Balanz is income, because the user handles the exchange there.
3. Dollar expenses still count, in their own currency.

### Acceptance Criteria
| ID | Given | Then |
|---|---|---|
| `003-c11-1` | ARS salary `5,000`, ARS `300` landing from Balanz, and USD `200` credit | Income is `5,300 ARS` and `0 USD` |
