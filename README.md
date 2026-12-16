# Backoffice

Backoffice operations system for small companies. Invoice, payroll, expense, payment tracking with month-end accountant handoff.

Built for Singapore compliance (SDL, CPF, GST) with modular jurisdiction support.

**Not a developer?** Work with an AI agent that runs `acct` for you: [Using Backoffice with an AI
agent](docs/agents.md).

## Features

- **Invoices** — draft, issue, PDF generation with stamp, PayNow QR, GST breakdown
- **Payroll** — prorated salary, SDL/CPF calculation, payslip PDF
- **Expenses** — categorize, attach receipts, track reimbursements
- **Payments** — bank transfer and crypto, FX tracking, link to invoices/payroll
- **Bank reconciliation** — import CSV statements (Airwallex, DBS, OCBC), auto-match
- **Accounts** — track balances across bank, crypto, and cash accounts
- **Exports** — monthly ZIP pack (CSVs + PDFs + manifest) for accountant handoff
- **Compliance calendar** — Singapore SDL, CPF, GST, IR8A deadlines as tasks
- **Audit log** — full history with field-level change tracking

## Quick Start

```bash
# 1. Clone and enter
git clone https://github.com/BufferLine/backoffice.git && cd backoffice

# 2. Full reset — starts Docker, creates DB, runs migrations, starts server
scripts/reset.sh

# 3. Install CLI
brew install pipx
pipx install "git+https://github.com/BufferLine/backoffice.git#subdirectory=cli"

# 4. Initialize your company
acct init --company-name "Your Company Pte Ltd" --jurisdiction SG

# 5. Open the printed URL in browser to create your admin account, then log in (in the browser)
acct login --api-url http://localhost:8000
```

## Documentation

| Doc | Description |
|-----|-------------|
| [Choosing a setup](docs/self-hosting.md) | Self-hosting options and settings reference |
| [Server Setup](docs/server-setup.md) | Production deployment guide (Cloudflare Tunnel) |
| [Tailscale](docs/tailscale.md) | Private deployment reachable only from your tailnet |
| [Database](docs/database.md) | Postgres options and `DATABASE_URL` for each |
| [Storage](docs/storage.md) | R2, AWS S3 or MinIO |
| [Onboarding](docs/onboarding.md) | First-time setup walkthrough |
| [AI agents](docs/agents.md) | Setting up `acct` with an AI agent (for non-developers) |
| [CLI Guide](docs/cli-guide.md) | Full command reference |
| [Development](docs/development.md) | Local dev environment |
| [Architecture](docs/architecture.md) | System design and data model |

## Tech Stack

- **Backend**: Python 3.12, FastAPI, SQLAlchemy 2.0 (async), PostgreSQL 16
- **CLI**: Typer + httpx + Rich
- **PDF**: Jinja2 + WeasyPrint
- **Storage**: MinIO (S3-compatible) / Cloudflare R2 in production
- **Frontend**: Next.js 16, TypeScript, Tailwind CSS
- **Infra**: Docker Compose (dev) / Cloudflare Tunnel (production)

## License

MIT
