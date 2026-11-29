# PharmaDesk API

FastAPI backend for the PharmaDesk pharmacy prototype. SQLite by default, PostgreSQL (for example Neon) through `DATABASE_URL`.

## Run
    pip install -r requirements.txt
    export SECRET_KEY="a-long-random-string"      # required in production
    # export DATABASE_URL="postgresql://user:pass@host/db"
    uvicorn main:app --reload
Open http://localhost:8000/docs to try every endpoint.

## First steps
1. `POST /auth/setup` creates the owner (works only once).
2. `POST /auth/login` returns a token. Send it as `Authorization: Bearer <token>`.
3. The owner creates staff with `POST /users` (roles: pharmacist, cashier, storekeeper).

## What it does
- Roles: pharmacists prepare sales, cashiers take payment, store keepers receive stock, owner sees everything.
- Batches and expiry: the batch that expires first sells first, and expired batches cannot be sold.
- Queue: a pharmacist creates a sale (Q-001, ...), the cashier pays it in order, and removing a sale returns the stock.
- Till: `POST /shifts/close` takes the counted cash first and only then returns expected cash and the gap.
- Controlled medicines: a prescription number is required, and the register fills automatically.
- Credit customers, supplier balances, expiry lists (`/expiry?days=90`), write-offs, summary and CSV reports.

## Test
    pip install pytest httpx && pytest

## Before real use
- Money is stored as floating point. Switch to integer cents or Decimal.
- Add migrations (Alembic) instead of `create_all`.
- Add login rate limiting, HTTPS, backups, and per-branch separation.
- Have a pharmacist check the register against your local regulations.
