# FoodOps — Food Business Operations Platform

One platform. Every outlet. Smarter operations.

## Run locally

Open two terminals from the project folder.

Backend (Python 3.10+):

```powershell
python -m pip install -r backend/requirements.txt
python -m uvicorn main:app --reload --app-dir backend --host 127.0.0.1 --port 8765
```

API docs: http://127.0.0.1:8765/docs

Frontend:

```powershell
cd frontend
npm run dev
```

The Vite development server proxies `/api` to the backend. SQLite is created automatically at `backend/franchiseops.db` and seeded with the project's original branches, menu items, users, and sample orders on first run.

Seeded demo accounts all use password `demo1234`:

- `admin@franchiseops.ai`
- `owner@franchiseops.ai`
- `manager@franchiseops.ai`
- `staff@franchiseops.ai`

Changing the database path: set `FRANCHISE_DB_PATH` before starting Uvicorn. SQLite tables are created and seeded automatically on first run. The API uses additive table creation so existing Module 1 databases keep their saved branches, menus, users and orders.

## What is connected

Branches, menus, orders, inventory, recipes, suppliers, purchases, expenses, customer feedback, attendance records, account-scoped alert read/dismiss state, user accounts, authentication, dashboard metrics and supported assistant answers are stored in SQLite and served by the FastAPI backend. Completing an order deducts its configured recipe ingredients in the same database transaction. Profile name, email and phone edits also update the account record. Attendance status and check-in/out times are saved by employee and date; shift definitions and designation metadata remain browser previews. Franchise and notification preferences in Settings remain browser-local. The assistant uses saved data for supported questions and does not call a language model.

## Access control

The API checks session state, user role and branch scope for protected reads and writes. Franchise owners can manage branch manager and staff accounts only within their assigned group. Branch managers and staff are limited to their assigned outlet. Order totals are calculated from the current saved menu prices, and order status changes follow the kitchen workflow. The frontend navigation is only a convenience; backend checks are authoritative.

The seeded accounts and shared `demo1234` password are for local demonstrations only. Change or remove them before any shared deployment. The current project uses SQLite and bearer tokens held by the browser, so deployment beyond a trusted local demo still needs production hosting, secret and credential management, HTTPS, backups, and a deployment-specific security review.

## Milestone status

The attached Milestone 1 deck describes the foundation modules and lists inventory, recipe management, suppliers, purchasing, expenses, customer feedback and broader analytics for Module 2. The project now includes those saved operations flows plus rules-based monitoring for low stock, demand, customer feedback and falling sales. Attendance and alert state are stored in the backend with branch and account scoping. Monitoring recommendations are advisory and do not place purchases or change operations automatically. No external LLM is configured.
