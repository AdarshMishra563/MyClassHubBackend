# MyClassHub backend

FastAPI + Postgres (Neon). The contract is in [API.md](API.md).

- **Setup:** `.\setup.ps1`, then copy `.env.example` to `.env` and fill it in.
- **Run:** `.\run.ps1` (`-Lan` so a phone on the same Wi-Fi can reach it). Docs at `/docs` (off in production).
- **Owners** sign in with Clerk in the app; the server only checks Clerk's tokens with its public keys (`CLERK_ISSUER`). No Clerk secret is used.
- **Admins** are rows in `admins`. The first one comes from `ADMIN_USERNAME` / `ADMIN_PASSWORD` in `.env` (only while the table is empty). Add more in the app or with `.\add_admin.ps1 someone@example.com`.
- **Automatic:** migrations, first admin and demo data at start; each month's invoices and the clean-up of old sessions every hour.
- **Tests:** `.\test.ps1` (same database, own schema `mch_test`, dropped afterwards).
- **Changing tables:** edit `app/models.py`, then `.venv\Scripts\python -m alembic revision --autogenerate -m "..."`.
