# PesaMarkets Financial Terminal & Trading REST API Platform

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Django](https://img.shields.io/badge/Django-6.1.3-092E20?logo=django&logoColor=white)](https://www.djangoproject.com/)
[![OpenAPI](https://img.shields.io/badge/OpenAPI-3.0.3-6BA539?logo=openapiinitiative&logoColor=white)](#rest-api-reference)
[![Tests](https://img.shields.io/badge/Tests-121%20Passing-brightgreen)](#testing--verification)

**PesaMarkets** is an institutional grade financial intelligence terminal, multi currency portfolio management platform, and OpenAPI documented REST API service. Engineered with Django, it bridges East African capital markets, including the **Nairobi Securities Exchange (NSE)**, Treasury Bills, and Sovereign Bonds, with global equity exchanges, indices, and commodities.

---

## Table of Contents

* [Core Capabilities](#core-capabilities)
* [Architecture & Project Structure](#architecture--project-structure)
* [Technology Stack](#technology-stack)
* [Quickstart & Local Setup](#quickstart--local-setup)
* [Environment Configuration](#environment-configuration)
* [Web Routes & REST API Reference](#web-routes--rest-api-reference)
* [Testing & Verification](#testing--verification)
* [Security Best Practices](#security-best-practices)

---

## Core Capabilities

### 1. Multi Market Intelligence & Live Quotes
* **Cross Asset Coverage:** Track **99 seeded instruments across 13 global and regional markets** (equities, indices, commodities, T Bills, and sovereign debt) with real time FX conversions (`USD`, `KES`, `EUR`, `GBP`, `JPY`).
* **Integrated Market Dock:** Live **Quote Lookup**, **Top Gainers / Losers / Most Active** screeners, interactive Watchlists, **Economic Calendar Reminders**, and **Earnings Filings** with one click regulatory exports (`PDF`, `XLSX`, `CSV`).

### 2. Order Execution & Multi Currency Ledger
* **Order Engine:** Execute **Market, Limit, and Stop** buy/sell orders (`POST /api/trade/execute/`) alongside primary/secondary purchases of sovereign bonds and T Bills (`POST /api/bonds/buy/`).
* **Escrow & Refund Mechanics:** Resting `PENDING` limit/stop orders automatically reserve required funds or holdings and release/refund balances immediately upon cancellation (`POST /api/orders/<reference>/cancel/`).
* **Immutable Cash Ledger:** Process multi channel deposits and withdrawals (`M PESA`, `BANK_TRANSFER`, `CARD`) recorded in an auditable transaction ledger (`POST /api/portfolio/transfer/`). Public trader accounts initialize with a verified **`$0.00` balance**.

### 3. Authentication, Security & KYC Compliance
* **Multi Factor & Passwordless Auth:** Mandatory **6 digit OTP Two Factor Verification** (`/verify otp/`), passwordless OTP sign in (`/login/otp/`), and OTP verified password recovery (`/forgot password/`, `/reset password/`).
* **Social OAuth 2.0:** Pre wired integration hooks for Google (`/auth/google/`) and Apple (`/auth/apple/`).
* **KYC Onboarding:** Investor identity document submission (`NATIONAL_ID`, `PASSPORT`, `DRIVING_LICENSE`) on `/profile/` with administrative review and approval workflows in `/admin dashboard/`.

### 4. Real Time Alerts, News Intelligence & Support Desk
* **Notification Engine:** Real time in app alerts backed by persistent `Notification` records (`/api/notifications/`).
* **Market News & Bookmarks:** Aggregated financial news feeds with persistent user bookmarking (`/api/news/bookmarks/`).
* **Support Triage:** End to end support ticket creation and administrative triage workflow (`/support/`, `/api/admin/tickets/`).

### 5. Interactive REST API & OpenAPI 3.0.3 Explorer
* **Self Documenting API:** Full **OpenAPI 3.0.3** specification served at `/api/schema/` with an interactive in browser testing console at `/api docs/`.

---

## Architecture & Project Structure

PesaMarkets separates presentation, business logic, and external integrations into dedicated service modules inside the `markets` application:

```text
PesaMarketsApp/
├── config/
│   ├── admin_credentials.py   # Owner protected admin credential loader (reads .env)
│   ├── settings.py            # Django & security configuration (.env auto loaded)
│   ├── urls.py                # Root URL routing & custom error handlers
│   └── wsgi.py / asgi.py      # WSGI/ASGI entrypoints
├── markets/
│   ├── management/commands/
│   │   ├── seed_data.py       # Seeds 99 instruments across 13 markets + admin account
│   │   └── test_email.py      # SMTP configuration diagnostic command
│   ├── migrations/            # Database schema migrations (0001..0012)
│   ├── services/              # Encapsulated domain & integration logic
│   │   ├── dock_service.py
│   │   ├── earnings_service.py
│   │   ├── events_service.py
│   │   ├── filing_export_service.py
│   │   ├── market_data_service.py
│   │   ├── news_service.py
│   │   └── notification_service.py
│   ├── templates/markets/     # Auth, terminal, portfolio, legal & API docs views
│   ├── admin.py               # Django admin registrations
│   ├── forms.py               # Input validation & KYC upload forms
│   ├── models.py              # Core financial, ledger, order & compliance models
│   ├── tests.py               # 121 automated integration & unit tests
│   ├── urls.py                # Web & REST API route definitions
│   └── views.py               # Request handlers & REST endpoints
├── templates/
│   └── base.html              # Master UI shell, navigation, notifications & modals
├── .env.example               # Environment variable template
├── requirements.txt           # Pinned Python dependencies
└── manage.py

Technology Stack
| Layer | Technologies |
|---|---|
| Backend & Runtime | Python 3.11+, Django 6.1.3, ASGI/WSGI (asgiref==3.13.0) |
| Database | SQLite (default local development; PostgreSQL ready) |
| Frontend UI | Django Templates, Tailwind CSS, Alpine.js, Chart.js, FontAwesome |
| Static Assets | WhiteNoise (whitenoise==6.12.0) |
| Reporting & Media | ReportLab (5.1.2), OpenPyXL (3.1.5), Feedparser (6.0.14), Pillow (13.0.0) |
Quickstart & Local Setup
1. Clone & Initialize Virtual Environment
python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt

2. Configure Environment Variables
cp .env.example .env
chmod 600 .env config/admin_credentials.py

(See Environment Configuration below for required keys.)
3. Initialize Database & Seed Market Data
python manage.py migrate
python manage.py seed_data
python manage.py collectstatic --noinput

4. Launch Development Server
python manage.py runserver

 * Web Terminal: http://127.0.0.1:8000/
 * Interactive API Explorer: http://127.0.0.1:8000/api-docs/
Environment Configuration
Update .env with your environment specific secrets before running seed_data:
| Variable Group | Keys | Requirement | Description |
|---|---|---|---|
| Core Security | SECRET_KEY | Required | Cryptographically random Django secret key |
| Master Admin | PESA_ADMIN_USERNAME, PESA_ADMIN_EMAIL, PESA_ADMIN_PASSWORD | Required | Loaded exclusively at runtime by config/admin_credentials.py |
| Email (SMTP) | EMAIL_HOST, EMAIL_PORT, EMAIL_HOST_USER, EMAIL_HOST_PASSWORD | Optional | Required for live OTP emails (verify via manage.py test_email) |
| SMS Gateways | TWILIO_* or AFRICASTALKING_* | Optional | SMS OTP delivery providers |
| Social OAuth | GOOGLE_CLIENT_*, APPLE_CLIENT_* | Optional | OAuth 2.0 client credentials |
| Market Feeds | FINNHUB_API_KEY, ALPHA_VANTAGE_API_KEY | Optional | External live market quote providers |
Web Routes & REST API Reference
Primary Web Routes
| Module | Routes |
|---|---|
| Market Intelligence | / (Dashboard), /markets/, /asset/<symbol>/, /terminal/ (Terminal Pro) |
| Trading & Portfolio | /trade/, /portfolio/, /watchlist/, /bonds/ |
| Research & Filings | /news/, /earnings/, /events/ |
| Account & Compliance | /profile/ (KYC), /settings/, /support/ |
| Authentication | /login/, /login/otp/, /verify-otp/, /register/, /forgot-password/, /reset-password/ |
| Governance & Docs | /terms/, /privacy/, /api-docs/, /admin-dashboard/ |
REST API Endpoints (OpenAPI 3.0.3 at /api/schema/)
| Domain | Method | Endpoints | Access Level |
|---|---|---|---|
| System & Schema | GET | /api/health/, /api/schema/ | Public |
| Market Data | GET | /api/markets/, /api/fx-rates/, /api/bonds/, /api/dock/, /api/search/, /api/quote/<symbol>/, /api/terminal/<symbol>/, /api/markets/top50/ | Public |
| Research & Calendar | GET | /api/news/, /api/earnings/, /api/events/, /api/events/my-reminders/ | Public |
| Tools & Reminders | POST | /api/events/remind/, /api/markets/rebalance/ | Public |
| Trading & Orders | GET | /api/orders/ | Authenticated |
| Trading & Orders | POST | /api/trade/execute/, /api/bonds/buy/, /api/orders/<reference>/cancel/ | Authenticated |
| Portfolio & Ledger | GET | /api/portfolio/, /api/portfolio/transactions/ | Authenticated |
| Portfolio & Ledger | POST | /api/portfolio/transfer/ | Authenticated |
| Watchlist & Bookmarks | GET, POST | /api/watchlist/, /api/watchlist/toggle/, /api/news/bookmarks/, /api/news/bookmark/ | Authenticated |
| Account & Support | GET, POST | /api/profile/, /api/preferences/, /api/notifications/, /api/notifications/read/, /api/support/tickets/, /api/subscription/upgrade/ | Authenticated (Public POST on tickets) |
| Admin Moderation | GET, POST | /api/admin/users/, /api/admin/users/<id>/action/, /api/admin/tickets/, /api/admin/tickets/<id>/action/ | Staff / Superuser |
Testing & Verification
Run Django system checks, migration consistency checks, and the full automated test suite:
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test markets --verbosity=1

The 121 automated unit and integration tests cover:
 * Security & Auth: 2FA/OTP generation and verification, passwordless login, password resets, and OAuth hooks.
 * Order Matching & Ledger: Market/Limit/Stop execution, fund/asset reservation, cancellation refunds, and multi currency transfers.
 * Compliance & API Contracts: KYC document workflows, OpenAPI schema integrity, regulatory export generation, and admin moderation actions.
Security Best Practices
 * Secrets Management: .env and db.sqlite3 are strictly git ignored. Never commit credentials, API keys, or local database snapshots to version control.
 * Admin Isolation: Master administrator credentials are never hardcoded in migrations or settings; they are injected exclusively at runtime via config/admin_credentials.py.
 * Production Hardening: Before deploying to a live environment, set DEBUG=False, configure ALLOWED_HOSTS, enforce HTTPS/HSTS headers, and migrate from SQLite to a managed PostgreSQL instance.

