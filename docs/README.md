# Backoffice

An open-source backoffice for small companies: invoices, payroll, expenses, payments, bank
reconciliation and double-entry books, with month-end exports for your accountant. Built
for Singapore (GST, CPF, SDL), with jurisdiction rules kept in one module.

You run it yourself: a FastAPI server, a Next.js web app, PostgreSQL and an S3-compatible
bucket. Everything can be done from the `acct` command line, which is also how AI agents
operate it (`acct guide`).

## Start here

| I want to | Read |
|-----------|------|
| Run it for my company | [Choosing a setup](self-hosting.md), then [Onboarding](onboarding.md) |
| Keep it private to my own devices | [Private network with Tailscale](tailscale.md) |
| Put it on my own domain | [Server setup](server-setup.md) |
| Pick a database or storage | [Database](database.md), [File storage](storage.md) |
| Use the CLI | [CLI guide](cli-guide.md) |
| Hack on the code | [Development setup](development.md), [Architecture](architecture.md) |

Source code: [github.com/BufferLine/backoffice](https://github.com/BufferLine/backoffice)
(MIT licence).
