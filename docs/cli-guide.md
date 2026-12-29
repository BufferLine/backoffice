# CLI Guide

Full reference for the `acct` command-line interface.

## Installation

```bash
pipx install "git+https://github.com/BufferLine/backoffice.git@stable#subdirectory=cli"
```

`stable` is the latest [release](https://github.com/BufferLine/backoffice/releases); for the one your
server runs, use its tag instead (`@v0.2.0`), or `acct update --to v0.2.0` later. `pip install`
works too. Verify:

```bash
acct version
```

---

## Versions and updates

### `acct version`

This CLI's release and commit, and the server's: version, commit, and whether its database has
migrations that haven't run (`GET /api/version`, no sign-in needed). It warns when the CLI and the
server are different minor releases (e.g. 0.2.x and 0.3.x); every other command warns about that
too, once.

### `acct update`

```bash
acct update --check          # Is there a newer release? Shows its notes
acct update                  # Install the latest release of the CLI (asks first; --yes doesn't)
acct update --to v0.2.0      # Install a given release, e.g. the one your server runs
```

It installs the CLI the way it was installed (pipx, `uv tool` or pip) from the release's tag on
GitHub, and contacts nothing but GitHub. It never changes the server: when the server runs an older
release it says so, and its operator updates it on the server with `scripts/update.sh`
([Upgrading](upgrading.md)). A CLI installed from a checkout (`pip install -e cli`) is updated with
git instead. Forks: `ACCT_RELEASE_REPO=owner/name`.

---

## General

### `acct guide`

Print agent guide for AI agents.

```bash
acct guide
```

### `acct feedback send`

Send feedback about the backoffice to its maintainers (BufferLine): a confusing command, an
unhelpful error, a missing workflow, a bug. It goes to the backend of the selected profile,
which forwards it to BufferLine's feedback inbox. Only what you pass is sent (plus an
installation id and versions); the CLI removes invisible characters, prints exactly what
will be sent and where, and asks before sending.

```bash
acct feedback send "invoice issue fails with 409 but does not say which ledger setting is missing" \
  --category bug --command "acct invoice issue <id>" --error-file err.txt --dry-run   # preview only
acct feedback send "..." --category bug --command "..." --error-file err.txt --yes   # send
acct -p co3 feedback send "..." --category idea                                      # another profile
```

| Option | |
|--------|--|
| `--category`, `-c` | `bug`, `idea`, `question`, `other` (default) |
| `--command` | the command the feedback is about |
| `--error` / `--error-file` | its error output (`-` reads stdin); the last 4000 characters are kept |
| `--dry-run` | show exactly what would be sent, send nothing |
| `--yes`, `-y` | skip the confirmation prompt |

Text is limited to 4000 characters. A `429` means the inbox's rate limit was reached; the CLI
says when to retry. If the server's `FEEDBACK_UPSTREAM_URL` is empty, feedback is off and
nothing is sent. See [feedback.md](feedback.md).

### `acct feedback status`

Show where this profile's server delivers feedback (inbox URL and installation id), or that
feedback is turned off.

---

## Authentication

### `acct init`

Initialize the backoffice system and get the admin setup URL.

```bash
acct init [--api-url URL] [--company-name NAME] [--company-code CODE] [--admin-email EMAIL] [--admin-password PASSWORD] [--admin-name NAME]
```

`--company-code` sets the short code of the first company (used with `--company` once there
are several; default: derived from the name, changeable later with `acct company update`).

Prompts for company name, jurisdiction, and UEN. Prints a one-time browser URL to create the admin account.

```bash
acct init --api-url https://backoffice.example.com
```

Pass `--admin-email`, `--admin-password`, and `--admin-name` to create the admin account immediately without opening a browser:

```bash
acct init \
  --api-url https://backoffice.example.com \
  --admin-email admin@example.com \
  --admin-password "YourSecurePassword" \
  --admin-name "Admin User"
```

### `acct login`

Log in and store the login locally (`~/.acct/credentials.json`, the `default` profile).

```bash
acct login --api-url https://backoffice.example.com             # in the browser (like gh auth login)
acct login --api-url https://backoffice.example.com --no-browser   # print the link, don't open it
acct login --email admin@example.com --api-url https://backoffice.example.com   # password prompt
acct login --email admin@example.com --otp 123456 --api-url ...   # two-factor code (else it asks)
acct login --token <API token> --api-url https://backoffice.example.com
```

Without `--api-url` it goes to the server this profile last logged in to, so when a login expires,
`acct login` is enough. A profile with no login yet (or after `acct logout`) goes to
`http://localhost:8000`.

In the browser: it prints a link and a code. Open the link (on any device), sign in there, check
that the page shows the same code, and approve; the command then finishes by itself. It waits up
to 10 minutes. The terminal never sees your password, so an AI agent can run it for you
([AI agents](agents.md)). Approve only a code you (or your agent) just asked for: the approved
program can do everything you can. Servers older than 0.3.0 have no browser login: use `--email`.

**Two-factor authentication.** Turn it on in the web's Settings (scan a QR code with an
authenticator app, keep the recovery codes). Then `--email` asks for the app's code after the
password (a recovery code works too, once); in the browser, the web login asks for it. API tokens
and programs you approved in the browser are not asked. After 10 wrong codes in a row, codes are
refused for 15 minutes.

### Profiles (`--profile`, `ACCT_PROFILE`)

Keep one login per server so a dev login never replaces your production login:

```bash
acct login --email admin@example.com --api-url https://backoffice.example.com   # default profile
acct --profile local login --email admin@example.com --api-url http://localhost:8000
acct --profile local invoice list      # or: export ACCT_PROFILE=local
acct profiles                          # list profiles and their servers (* = active)
```

Named profiles are stored in `~/.acct/profiles/<name>.json`. Logging a profile in to a
different server than the one it already uses is refused; use another profile, or pass
`--replace` to repoint it. `acct whoami` prints the active profile and server on stderr.

### Companies (`--company`, `ACCT_COMPANY`)

When you belong to one company, there is nothing to choose. With several, name the
company on each command or set a default per profile:

```bash
acct company list                   # your companies and roles (* = chosen)
acct --company co3 invoice list     # or: export ACCT_COMPANY=co3
acct company use co3                # default for this profile; --clear to forget
acct company current
```

`--company` goes right after `acct`, before the command. Changes print `[company: CODE]` on
stderr when a company was chosen. Group administrators also run
`acct company create|update|add-member` (`add-member --existing` adds an account that exists,
`--reset-password` gives it a new password first, and without `--role` only resets a member's
password; `add-member --name "..." [--password ...]` creates a
new user). Company admins manage their own company's people with
`acct user list|roles|invite|grant|revoke|reset-2fa` (`reset-2fa` turns off two-factor
authentication for someone who lost their phone and recovery codes). `acct auth change-password` changes your own
password and signs out your other sessions and API tokens. See [multi-company.md](multi-company.md).

### API tokens (`acct auth create-token|list-tokens|revoke-token`)

Tokens for agents and scripts. Each carries a company filter: the companies it may act for.

```bash
acct auth create-token --name co1-agent --company co1   # repeat --company for several
acct login --token <token> --api-url https://backoffice.example.com
```

With one company, `--company` can be left out. See [multi-company.md](multi-company.md#api-tokens).

### `acct whoami`

Show the current logged-in user.

```bash
acct whoami
```

### `acct logout`

Remove stored credentials.

```bash
acct logout
```

---

## Clients

### `acct client create`

```bash
acct client create --name NAME [--email EMAIL] [--address ADDR] [--currency CODE] [--payment-terms DAYS]
```

```bash
acct client create --name "Acme Corp" --email accounts@acme.com --currency SGD --payment-terms 30
```

### `acct client list`

```bash
acct client list
```

### `acct client show`

```bash
acct client show <client-id>
```

---

## Invoices

### `acct invoice create`

Create a new draft invoice.

```bash
acct invoice create --client CLIENT_ID [--currency CODE] [--description TEXT] [--payment-method ID ...]
```

```bash
acct invoice create --client abc123 --currency SGD --payment-method pm-id-1 --payment-method pm-id-2
```

### `acct invoice add-item`

Add a line item to a draft invoice.

```bash
acct invoice add-item INVOICE_ID --desc TEXT --qty NUM --price NUM [--tax-code CODE] [--tax-rate RATE]
```

| Option | Description |
|--------|-------------|
| `--tax-code` | `SR` (Standard Rate 9%), `ZR` (Zero-Rated), `ES` (Exempt), `NT` (Not Taxable). Default: `SR` |
| `--tax-rate` | Override rate, e.g. `0.09` for 9% |

```bash
acct invoice add-item inv123 --desc "Consulting" --qty 1 --price 5000 --tax-code SR
```

### `acct invoice edit`

Edit a draft invoice.

```bash
acct invoice edit INVOICE_ID [--description TEXT] [--due-date YYYY-MM-DD]
```

### `acct invoice issue`

Issue a draft invoice. Assigns invoice number and generates PDF.
When [ledger accounts](#ledger--stablecoin-receipts) are set, it also posts the receivable
journal entry (Dr Receivable / Cr Revenue, + GST output).

```bash
acct invoice issue INVOICE_ID [--fx-rate SGD_PER_UNIT] [--issue-date YYYY-MM-DD]
```

`--fx-rate` is only for non-SGD invoices; without it, today's Airwallex rate is used.

**Retroactive invoices** (needs the `invoice:backdate` permission — admin/superadmin):
- `acct invoice create ... --number BL-2026-001` fixes the invoice number (for invoices already
  referenced in contracts/resolutions); it must be unused. Default numbering is `INV-YYYY-NNNN`.
- `acct invoice issue INVOICE_ID --issue-date 2026-04-01 --fx-rate 1.3412` issues with a past date
  (never a future one). The due date follows the client's terms from that date, the receivable is
  posted on that date at the given rate (a back-dated non-SGD invoice always needs `--fx-rate`),
  and the audit log records `issue_backdated`.

### `acct invoice post-journal`

Post the receivable journal entry for an invoice that was issued before ledger accounts were set.

```bash
acct invoice post-journal INVOICE_ID [--fx-rate SGD_PER_UNIT_ON_ISSUE_DATE]
```

### `acct invoice mark-paid`

Mark an issued invoice as paid.

```bash
acct invoice mark-paid INVOICE_ID --payment-id PAYMENT_ID
```

### `acct invoice cancel`

Cancel a draft or issued invoice.

```bash
acct invoice cancel INVOICE_ID
```

### `acct invoice list`

```bash
acct invoice list [--status draft|issued|paid|cancelled]
```

### `acct invoice show`

```bash
acct invoice show INVOICE_ID
```

### `acct invoice download`

Download the invoice PDF.

```bash
acct invoice download INVOICE_ID [-o OUTPUT_PATH]
```

### `acct invoice regenerate-pdf`

Regenerate PDF with current company branding (logo, stamp, colors).

```bash
acct invoice regenerate-pdf INVOICE_ID
```

### `acct invoice attach`

Attach a file to an invoice.

```bash
acct invoice attach INVOICE_ID /path/to/file.pdf
```

---

## Payroll

### `acct employee add`

Register a new employee.

```bash
acct employee add --name NAME --salary AMOUNT --start-date YYYY-MM-DD --pass-type TYPE [--currency CODE]
```

Pass types: `EP`, `SP`, `WP`, `PR`, `Citizen`.

```bash
acct employee add --name "John Doe" --salary 9500 --start-date 2026-03-01 --pass-type EP
```

### `acct employee list`

```bash
acct employee list
```

### `acct employee show`

```bash
acct employee show EMPLOYEE_ID
```

### `acct payroll run`

Create a payroll run for an employee. Use `--start-date` for prorated first months.

```bash
acct payroll run --employee EMPLOYEE_ID --month YYYY-MM [--start-date YYYY-MM-DD]
```

```bash
# Full month
acct payroll run --employee emp123 --month 2026-03

# Prorated (joined mid-month)
acct payroll run --employee emp123 --month 2026-03 --start-date 2026-03-15
```

### `acct payroll review`

Move a draft payroll run to reviewed state.

```bash
acct payroll review PAYROLL_ID
```

### `acct payroll finalize`

Finalize a reviewed payroll run. Generates payslip PDF.

```bash
acct payroll finalize PAYROLL_ID
```

### `acct payroll mark-paid`

Mark a finalized payroll run as paid.

```bash
acct payroll mark-paid PAYROLL_ID --payment-id PAYMENT_ID
```

### `acct payroll edit`

Edit a draft payroll run (recalculates proration).

```bash
acct payroll edit PAYROLL_ID [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]
```

### `acct payroll delete`

Delete a payroll run. Finalized runs require a reason.

```bash
acct payroll delete PAYROLL_ID [--reason TEXT]
```

### `acct payroll download`

Download the payslip PDF.

```bash
acct payroll download PAYROLL_ID [-o OUTPUT_PATH]
```

### `acct payroll regenerate-pdf`

Regenerate payslip PDF with current branding.

```bash
acct payroll regenerate-pdf PAYROLL_ID
```

### `acct payroll list`

```bash
acct payroll list [--month YYYY-MM]
```

### `acct payroll show`

```bash
acct payroll show PAYROLL_ID
```

---

## Expenses

### `acct expense add`

Record a new expense.

```bash
acct expense add --date YYYY-MM-DD --vendor NAME --category CAT --amount NUM [--currency CODE] [--description TEXT]
```

```bash
acct expense add --date 2026-03-15 --vendor AWS --category cloud --amount 145 --currency USD
```

### `acct expense confirm`

Confirm a pending expense.

```bash
acct expense confirm EXPENSE_ID
```

### `acct expense reimburse`

Mark an expense as reimbursed.

```bash
acct expense reimburse EXPENSE_ID --payment-id PAYMENT_ID
```

### `acct expense list`

```bash
acct expense list [--month YYYY-MM] [--category CAT]
```

### `acct expense attach`

Attach a receipt to an expense.

```bash
acct expense attach EXPENSE_ID /path/to/receipt.pdf
```

---

## Payments

### `acct payment record`

Record a payment against an invoice, payroll run, or expense.

```bash
acct payment record --type TYPE --entity ENTITY_REF --amount NUM --currency CODE [--date YYYY-MM-DD] [--reference REF] [--tx-hash HASH] [--chain CHAIN]
```

| Option | Description |
|--------|-------------|
| `--type` | `bank_transfer`, `crypto`, or `cash` |
| `--entity` | Entity reference, e.g. `invoice:uuid`, `payroll_run:uuid`, `expense:uuid` |
| `--tx-hash` | Crypto transaction hash |
| `--chain` | Blockchain network (e.g. `ethereum`, `polygon`) |
| `--reference` | Bank reference number |

```bash
# Bank transfer for invoice
acct payment record \
  --type bank_transfer \
  --entity invoice:abc123 \
  --amount 5000 \
  --currency SGD \
  --date 2026-03-20 \
  --reference TXN20260320

# Crypto payment (record only — no journal entry; prefer `acct payment receive-crypto`)
acct payment record \
  --type crypto \
  --entity invoice:abc123 \
  --amount 3750 \
  --currency USDC \
  --tx-hash 0xabc... \
  --chain ethereum
```

Amounts are exact decimals (sent as strings, never floats), e.g. `--amount 1234.567891`.

### `acct payment receive-crypto`

Record a stablecoin receipt for an issued invoice in one step: an **on-chain check**,
the payment, the receipt journal entry (with FX gain/loss), and the invoice marked paid.
See [Ledger & Stablecoin Receipts](#ledger--stablecoin-receipts).

```bash
acct payment receive-crypto --invoice INVOICE_ID --account WALLET_ACCOUNT_ID \
  --amount 3750 --tx-hash 0x... --chain base|ethereum [--currency USDC|USDT] \
  [--date YYYY-MM-DD] [--fx-rate SGD_PER_COIN] [--notes TEXT] \
  [--skip-verify --skip-reason TEXT]
```

The transaction must, on the given chain:
- have succeeded, in a block that is canonical and at or below the chain's `safe` head
  (L1-included on Base), with enough confirmations (Ethereum 12, Base 30);
- transfer the **canonical** token contract (below — a token merely named USDC does not count)
  to the wallet account's `wallet_address`, totalling **exactly** `--amount`, with nothing
  moved back out of that wallet in the same transaction;
- not predate the invoice's issue date, and not come from one of our own wallet accounts;
- match the wallet account's chain, if the account has one.

Otherwise nothing is recorded (the failure is logged). `--date` defaults to the block's
Singapore date. The result is stored on the payment (`onchain_verification`). A crypto
payment recorded any other way cannot mark an invoice paid.

| Chain | Token | Contract |
|-------|-------|----------|
| ethereum | USDC | `0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48` |
| ethereum | USDT | `0xdac17f958d2ee523a2206206994597c13d831ec7` |
| base | USDC | `0x833589fcd6edb6e08f4c7c32d4f71b54bda02913` |

`--skip-verify --skip-reason "..."` records without the check (e.g. a payment split across
transfers). It needs the `payment:skip_verification` permission (admin/superadmin), a reason
of at least 15 characters, and is stored on the payment and in the audit log.

Set the wallet account's deposit address once (needs `payment:manage_wallets`, admin/superadmin;
the change is audited, and the address is locked once a verified receipt references it):
`acct account update WALLET_ACCOUNT_ID --wallet-address 0x... --chain base`

### `acct payment verify-tx`

Check a transfer on-chain without recording anything (exit code 1 when not verified).

```bash
acct payment verify-tx --chain base --tx-hash 0x... [--currency USDC] \
  (--account WALLET_ACCOUNT_ID | --to 0xADDRESS) [--amount 3750]
```

### `acct payment allocate`

Allocate a payment towards a loan repayment.

```bash
acct payment allocate --payment-id PAYMENT_ID --loan-id LOAN_ID --amount NUM
```

### `acct payment list`

```bash
acct payment list [--entity-type invoice|payroll_run|expense]
```

### `acct payment show`

```bash
acct payment show PAYMENT_ID
```

---

## Payment Methods

### `acct payment-method add`

Register a payment method (shown on invoices).

```bash
acct payment-method add --name NAME --type TYPE --currency CODE [options]
```

| Option | Description |
|--------|-------------|
| `--type` | `bank_transfer`, `crypto`, `paynow` |
| `--bank-name` | Bank name |
| `--bank-account` | Account number |
| `--bank-swift` | SWIFT/BIC code |
| `--wallet` | Wallet address (crypto) |
| `--chain` | Chain ID (crypto) |
| `--uen` | UEN number (PayNow) |
| `--default` | Set as default for this currency |

```bash
acct payment-method add --name "DBS SGD" --type bank_transfer --currency SGD \
  --bank-name "DBS Bank" --bank-account 123-456789-0 --bank-swift DBSSSGSG --default
```

### `acct payment-method import`

Register a bank account from a connected provider (currently Airwallex) without typing its details.

```bash
acct payment-method import airwallex --currency SGD [--account ID] [--name NAME] [--nickname TEXT] [--default] [--yes]
```

If several accounts receive the currency, the command lists them and asks for `--account`. An account
that is already registered for that currency is never changed: if its details differ, the command
prints the `update` to run. Without a SWIFT code it asks for `--yes`, because invoices show only the
bank name, account number and SWIFT code. Needs `integration:read`,
`invoice:read` and `payment:write`.

### `acct payment-method update`

```bash
acct payment-method update METHOD_ID [--name NAME] [--nickname TEXT] [--default BOOL] ...
```

### `acct payment-method list`

```bash
acct payment-method list
```

### `acct payment-method show`

```bash
acct payment-method show METHOD_ID
```

### `acct payment-method deactivate`

```bash
acct payment-method deactivate METHOD_ID
```

---

## Accounts & Transactions

### `acct account create`

```bash
acct account create --name NAME --type TYPE --opening-balance-date YYYY-MM-DD \
  [--account-class CLASS] [--currency CODE] [--institution NAME] \
  [--account-number NUM] [--wallet-address ADDR] [--opening-balance AMOUNT]
```

Account types: `bank`, `crypto_wallet`, `cash`, `virtual`.
Account classes: `asset`, `liability`, `equity`, `revenue`, `expense`.

```bash
# Bank account (asset)
acct account create \
  --name "DBS SGD" \
  --type bank \
  --account-class asset \
  --currency SGD \
  --institution "DBS Bank" \
  --opening-balance 50000 \
  --opening-balance-date 2026-01-01

# Expense account (virtual)
acct account create \
  --name "Salary Expense" \
  --type virtual \
  --account-class expense \
  --currency SGD \
  --opening-balance-date 2026-01-01
```

### `acct account update`

Update an existing account's name, class, institution, or other fields.

```bash
acct account update ACCOUNT_ID [--name NAME] [--account-class CLASS] \
  [--institution NAME] [--account-number NUM] [--statement-source SRC] \
  [--active BOOL]
```

```bash
acct account update abc123 --account-class liability
```

### `acct account list`

```bash
acct account list [--page N] [--per-page N]
```

Shows ID, Name, Type, Class, Currency, Institution, and Active columns.

### `acct account balance`

Show balance breakdown for an account.

```bash
acct account balance ACCOUNT_ID
```

### `acct transaction create`

```bash
acct transaction create --account ACCOUNT_ID --direction in|out --amount NUM \
  --date YYYY-MM-DD --category CAT [--currency CODE] [--counterparty NAME] \
  [--description TEXT] [--reference REF] [--status pending|confirmed]
```

### `acct transaction confirm`

```bash
acct transaction confirm TX_ID
```

### `acct transaction cancel`

```bash
acct transaction cancel TX_ID
```

### `acct transaction list`

```bash
acct transaction list [--account ACCOUNT_ID] [--category CAT] [--status STATUS] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

---

## Journal

### `acct journal create`

Create a new journal entry with debit and credit sides.

```bash
acct journal create --date YYYY-MM-DD --debit ACCT_ID:AMOUNT --credit ACCT_ID:AMOUNT [--currency CODE] [--description TEXT] [--confirm/--no-confirm]
```

```bash
acct journal create \
  --date 2026-03-20 \
  --debit acc-expense:1500 \
  --credit acc-bank:1500 \
  --currency SGD \
  --description "Office supplies" \
  --confirm
```

### `acct journal list`

```bash
acct journal list [--page N] [--confirmed/--unconfirmed] [--from YYYY-MM-DD] [--to YYYY-MM-DD]
```

### `acct journal show`

```bash
acct journal show ENTRY_ID
```

### `acct journal confirm`

Confirm a pending journal entry.

```bash
acct journal confirm ENTRY_ID
```

### `acct journal delete`

Delete a journal entry.

```bash
acct journal delete ENTRY_ID
```

---

## Reports

### `acct report trial-balance`

Generate a trial balance report as of a specific date.

```bash
acct report trial-balance [--date YYYY-MM-DD] [--include-unconfirmed]
```

```bash
acct report trial-balance --date 2026-03-31
acct report trial-balance --date 2026-03-31 --include-unconfirmed
```

---

## Ledger & Stablecoin Receipts

The ledger is **accrual-based** with SGD as functional currency. Every journal line keeps
its native amount and `fx_rate_to_sgd`, so a USDC wallet carries both its coin quantity and
its SGD cost. Posting is opt-in: nothing changes until ledger accounts are set.

### `acct ledger set` / `acct ledger show`

```bash
acct ledger set \
  --receivable SGD=<receivable-sgd-id> --receivable USD=<receivable-usd-id> \
  --revenue <revenue-sgd-id> \
  --gst-output <gst-output-sgd-id> \
  --fx-gain-loss <fx-gain-loss-sgd-id>
acct ledger show
```

| Mapping | Account requirements |
|---------|----------------------|
| `--receivable CCY=` | currency `CCY`, class `asset` (one per invoice currency) |
| `--revenue` | SGD, class `revenue` |
| `--gst-output` | SGD, class `liability` (needed once an invoice has GST) |
| `--fx-gain-loss` | SGD, class `revenue` or `expense` |

### Prepayments and grouped bank rows

**Settle an invoice from customer advances** — money received before the invoice was issued
(prepaid retainers) is first credited to a customer-advances liability (USD) at the receipt-date
rate, e.g. with `acct journal post`. When the invoice is issued:

```bash
acct invoice apply-advance INV_ID --advance-account <advances-USD-id> \
  [--sgd-value <SGD of the advances consumed>] [--date YYYY-MM-DD] [--notes TEXT]
```

Dr advances (advance-date rate) / Cr receivable (invoice-date rate); the SGD difference adjusts
**revenue** (SFRS(I) INT 1-22 / IFRIC 22: revenue settled from an advance is measured at the
advance date), not FX. Records an `advance` payment and marks the invoice paid. Without
`--sgd-value` the advance account's average carrying rate is used.

**Reconcile several bank rows into one entry** — e.g. a Coinbase order filled in 31 parts:

```bash
acct journal post conversion.json          # the conversion, posted once
acct bank tx-link --journal <entry-id> --coinbase-order <order-id> [--tx <bank-tx-id> ...]
```

Per account, the linked rows must add up to exactly what the entry moves on that account,
and each row must be unreconciled and assigned to an account.

**`acct journal post FILE.json`** posts one or more multi-line, multi-currency entries:
`{"entry_date": "...", "description": "...", "lines": [{"account_id": "...", "debit": "18660",
"currency": "USDT", "fx_rate_to_sgd": "1.283089"}, ...]}` (amounts as strings).

### Stablecoin invoice → Coinbase → Aspire

1. **Issue the invoice in USD** (clients pay USDC/USDT 1:1):
   `acct invoice issue INV_ID --fx-rate 1.2934`
   → Dr Receivable-USD 3,750 @ 1.2934 / Cr Revenue SGD 4,850.25
2. **Record the receipt** — it is verified on-chain first (amount, recipient = the Coinbase
   USDC account's `wallet_address`, canonical contract, confirmations):
   `acct payment receive-crypto --invoice INV_ID --account <Coinbase USDC> --amount 3750 --tx-hash 0x... --chain base --fx-rate 1.30`
   → Dr Coinbase USDC 3,750 @ 1.30 / Cr Receivable-USD @ 1.2934 / Cr FX gain SGD 24.75; invoice paid.
   Keep holding USDC as long as you like.
3. **Off-ramp later, in one go.** After the SGD lands in Aspire (synced as a bank transaction):
   `acct fx record --sell-currency USDC --sell-amount 3750 --buy-currency SGD --buy-amount 4800 --sell-account <Coinbase USDC> --buy-account <Aspire SGD> --date 2026-11-20 --provider coinbase --bank-tx <aspire-deposit-tx-id>`
   → Dr Aspire SGD 4,800 / Cr Coinbase USDC 3,750 at its carrying rate (1.30 = SGD 4,875) / Dr FX loss SGD 75.
   The Aspire deposit is marked reconciled by the conversion, so do **not** `tx-reconcile` it again.

Rates (`--fx-rate`, SGD per 1 unit): an explicit rate wins; otherwise today's Airwallex USD/SGD
rate is fetched (USDC/USDT are valued as USD). Back-dated postings need an explicit rate.
Coinbase fees are embedded in the SGD received and end up in FX gain/loss.

Limits: receipts must equal the invoice total (no partial or over-payments); cancelling an
issued invoice posts a reversing entry; bank fees on deposits are booked manually.

---

## Tasks & Todo

### `acct todo summary`

Show pending/in-progress/completed/overdue counts for the current (or specified) period.

```bash
acct todo summary [--period YYYY-MM|YYYY-QN|YYYY]
```

```bash
acct todo summary
acct todo summary --period 2026-03
```

### `acct todo list`

```bash
acct todo list [--period YYYY-MM] [--status STATUS] [--category CAT]
```

### `acct todo complete`

```bash
acct todo complete TASK_ID [--notes TEXT]
```

### `acct todo skip`

```bash
acct todo skip TASK_ID [--notes TEXT]
```

### `acct todo add`

Create an ad-hoc task.

```bash
acct todo add "Task title" [--description TEXT] [--category CAT] [--priority high|medium|low] [--due-date YYYY-MM-DD] [--period YYYY-MM]
```

### `acct todo upcoming`

```bash
acct todo upcoming [--days N]    # default: 30
```

### `acct todo overdue`

```bash
acct todo overdue
```

### `acct todo note`

```bash
acct todo note TASK_ID "Note text"
```

### `acct todo template-add`

Create a recurring task template.

```bash
acct todo template-add "Template title" --frequency FREQ [--category CAT] [--due-day N] [--priority LEVEL]
```

Frequency: `monthly`, `quarterly`, `yearly`, `once`.

```bash
acct todo template-add "CPF payment" --frequency monthly --category payroll --due-day 14 --priority high
```

### `acct todo template-list`

```bash
acct todo template-list [--category CAT]
```

### `acct todo generate`

Generate task instances from templates for the current or specified period.

```bash
acct todo generate [--since YYYY-MM-DD]
```

### `acct todo archive`

Archive completed or skipped tasks older than a given date.

```bash
acct todo archive [--before YYYY-MM-DD]
```

---

## Exports

### `acct export validate`

Check data completeness before generating the month-end pack.

```bash
acct export validate --month YYYY-MM
```

Returns a summary of any missing evidence, unconfirmed expenses, or unissued invoices.

### `acct export month-end`

Generate the month-end export pack (ZIP with CSVs, PDFs, and manifest).

```bash
acct export month-end --month YYYY-MM [--force]
```

Use `--force` to proceed despite validation warnings.

### `acct export list`

```bash
acct export list
```

### `acct export download`

```bash
acct export download EXPORT_ID [-o OUTPUT_DIR]    # default: ./exports
```

---

## Settings

### `acct settings show`

```bash
acct settings show
```

### `acct settings update`

```bash
acct settings update [--company-name NAME] [--uen UEN] [--address ADDR] [--billing-email EMAIL]
  [--bank-name NAME] [--bank-account NUM] [--bank-swift CODE]
  [--default-currency CODE] [--payment-terms DAYS]
  [--gst-registered BOOL] [--gst-rate RATE]
  [--jurisdiction CODE] [--primary-color HEX] [--accent-color HEX] [--font-family FONT]
```

### `acct settings upload-logo`

```bash
acct settings upload-logo /path/to/logo.png
```

### `acct settings upload-stamp`

```bash
acct settings upload-stamp /path/to/stamp.png
```

### `acct currency add`

```bash
acct currency add --code CODE --name NAME --symbol SYM [--precision N]
```

```bash
acct currency add --code EUR --name Euro --symbol € --precision 2
```

### `acct currency list`

```bash
acct currency list
```

---

## Changelog

### `acct changelog history`

Show field-level change history for any entity.

```bash
acct changelog history ENTITY_TYPE ENTITY_ID [--field FIELD_NAME]
```

```bash
acct changelog history invoice abc123
acct changelog history employee emp456 --field base_salary
```

### `acct changelog period`

Show all changes in a date range.

```bash
acct changelog period START_DATE END_DATE [--entity-type TYPE]
```

```bash
acct changelog period 2026-03-01 2026-03-31 --entity-type invoice
```

---

## Bank Statements

### `acct bank statement-upload`

Upload a bank statement CSV for reconciliation.

```bash
acct bank statement-upload /path/to/statement.csv --source SOURCE
```

Sources: `airwallex`, `generic`.

### `acct bank tx-list`

```bash
acct bank tx-list [--status unmatched|matched|ignored]
```

### `acct bank tx-reconcile`

Reconcile a bank transaction by creating a journal entry automatically (debit/credit based on deposit/withdrawal).

```bash
acct bank tx-reconcile TX_ID --bank-account ACCOUNT_ID [--contra-account ACCOUNT_ID] [--description TEXT] [--no-confirm] [--fx-rate RATE]
```

`--contra-account` is required, except for a deposit matched to a payment for an invoice whose
receivable was posted at issue: that deposit settles the receivable (contra = receivable account;
passing revenue is rejected because revenue was already booked at issue). The deposit must equal
the invoice total; differences such as bank fees are booked manually with `acct journal create`.

```bash
acct bank tx-reconcile tx-abc123 \
  --bank-account acc-bank-dbs \
  --contra-account acc-expense \
  --description "Office supplies reimbursement"
```

---

## Loans

### `acct loan create`

Create a new director/shareholder loan.

```bash
acct loan create --borrower NAME --principal AMOUNT --currency CODE --rate RATE --start-date YYYY-MM-DD [--interest-type simple|compound]
```

### `acct loan list`

```bash
acct loan list [--status active|repaid|written-off]
```

### `acct loan show`

```bash
acct loan show LOAN_ID
```

### `acct loan edit`

Edit a draft loan record.

```bash
acct loan edit LOAN_ID [--rate RATE] [--notes TEXT]
```

### `acct loan balance`

Show outstanding balance and accrued interest.

```bash
acct loan balance LOAN_ID
```

### `acct loan mark-repaid`

Mark a loan as fully repaid.

```bash
acct loan mark-repaid LOAN_ID
```

### `acct loan write-off`

Write off an unrecoverable loan.

```bash
acct loan write-off LOAN_ID [--reason TEXT]
```

### `acct loan generate-pdf`

Generate the loan agreement PDF.

```bash
acct loan generate-pdf LOAN_ID [-o OUTPUT_PATH]
```

### `acct loan generate-statement`

Generate a loan statement PDF (repayment history + outstanding balance).

```bash
acct loan generate-statement LOAN_ID [-o OUTPUT_PATH]
```

### `acct loan generate-discharge`

Generate a discharge letter PDF (issued when loan is fully repaid).

```bash
acct loan generate-discharge LOAN_ID [-o OUTPUT_PATH]
```

### `acct loan download`

Download the most recent loan document PDF.

```bash
acct loan download LOAN_ID [--type agreement|statement|discharge] [-o OUTPUT_PATH]
```

---

## Integrations

### `acct integration list`

Show configured integration providers and their sync status.

```bash
acct integration list
```

### `acct integration events`

View the integration event log for a provider.

```bash
acct integration events PROVIDER [--limit N]
```

```bash
acct integration events airwallex --limit 20
```
