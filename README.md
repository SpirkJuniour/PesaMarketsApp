# PesaMarkets Financial Terminal & Trading REST API Platform
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-6.1.3-092E20?style=flat-square&logo=django&logoColor=white)
![HTML5](https://img.shields.io/badge/HTML5-Templates-E34F26?style=flat-square&logo=html5&logoColor=white)
![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-v3-38B2AC?style=flat-square&logo=tailwind-css&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-ES2023+-F7DF1E?style=flat-square&logo=javascript&logoColor=black)
![Alpine.js](https://img.shields.io/badge/Alpine.js-3.x-8BC0D0?style=flat-square&logo=alpine.js&logoColor=black)
![SQLite](https://img.shields.io/badge/SQLite-3.x-003B57?style=flat-square&logo=sqlite&logoColor=white)

PesaMarkets is a Django-based multi-asset financial intelligence terminal, portfolio management platform, and OpenAPI-documented REST API service covering the Nairobi Securities Exchange (NSE), global equity exchanges, commodities, Treasury Bills, and Sovereign Bonds.

---

## Core Capabilities

- **Multi-Market Intelligence & Live Quotes**
  - Track **99 seeded instruments across 13 markets** (equities, indices, commodities, T-Bills, and sovereign debt) with live FX conversions (`USD`, `KES`, `EUR`, `GBP`, `JPY`).
  - Integrated Market Dock featuring live **Quote Lookup**, **Top Gainers / Losers / Most Active**, Watchlist toggles, **Economic Calendar Reminders**, and **Upcoming / Reported Earnings Filings** (with PDF/Excel/CSV regulatory filing exports).
- **Order Execution & Multi-Currency Portfolio Ledger**
  - Place **Market, Limit, and Stop** buy/sell orders (`POST /api/trade/execute/`) and purchase sovereign bonds & T-Bills (`POST /api/bonds/buy/`).
  - Resting `PENDING` limit/stop orders reserve required funds/holdings and support cancellation with automatic balance refunds (`POST /api/orders/<reference>/cancel/`).
  - Multi-channel cash transfers (`M-PESA`, `BANK_TRANSFER`, `CARD`) recorded in the immutable ledger (`POST /api/portfolio/transfer/`).
  - New public trader accounts open with a verified **`$0.00` balance**.
- **Authentication, Security & KYC Compliance**
  - Mandatory **6-digit OTP Two-Factor Verification** for regular trader accounts (`/verify-otp/`), passwordless OTP sign-in (`/login/otp/`), and OTP-verified password reset (`/forgot-password/`, `/reset-password/`).
  - Google & Apple OAuth 2.0 integration hooks (`/auth/google/`, `/auth/apple/`).
  - Investor KYC document submission (`NATIONAL_ID`, `PASSPORT`, `DRIVING_LICENSE`) on `/profile/` with administrator verification in `/admin-dashboard/`.
- **Real-Time Notifications, News & Support Desk**
  - Live notification bell backed by `Notification` records (`/api/notifications/`, `/api/notifications/read/`).
  - Financial news intelligence with persistent article bookmarking (`/api/news/bookmark/`, `/api/news/bookmarks/`).
  - Support ticket submission and admin triage workflow (`/support/`, `/api/support/tickets/`, `/api/admin/tickets/`).
- **Interactive REST API & OpenAPI 3.0.3 Explorer**
  - Interactive in-browser API explorer at `/api-docs/` powered by `/api/schema/`.

---

## Technology Stack
- **Backend**: Django `6.1.3`, ASGI/WSGI (`asgiref==3.13.0`), SQLite (default local)
- **Frontend**: Django Templates, Tailwind CSS, Alpine.js, Chart.js, FontAwesome
- **Static Serving**: WhiteNoise (`whitenoise==6.12.0`)
- **Reporting & Parsing**: ReportLab (`5.1.2`), OpenPyXL (`3.1.5`), Feedparser (`6.0.14`), Pillow (`13.0.0`)

---

## Project Structure

```text
PesaMarketsApp/
├── config/
│   ├── admin_credentials.py   # Owner-protected admin credential loader (reads .env)
│   ├── settings.py            # Django & security configuration (.env auto-loaded)
│   ├── urls.py                # Root URL routing & error handlers
│   └── wsgi.py / asgi.py
├── markets/
│   ├── management/commands/
│   │   ├── seed_data.py       # Seeds 99 assets across 13 markets + admin account
│   │   └── test_email.py      # SMTP verification command
│   ├── migrations/            # Database schema migrations (0001..0012)
│   ├── services/
│   │   ├── dock_service.py
│   │   ├── earnings_service.py
│   │   ├── events_service.py
│   │   ├── filing_export_service.py
│   │   ├── market_data_service.py
│   │   ├── news_service.py
│   │   └── notification_service.py
│   ├── templates/markets/     # Auth, dashboard, portfolio, legal & API docs views
│   ├── admin.py
│   ├── forms.py
│   ├── models.py
│   ├── tests.py               # 121 automated integration & unit tests
│   ├── urls.py
│   └── views.py
├── templates/base.html        # App shell, navigation, notifications & admin modal
├── .env.example               # Environment configuration template
├── requirements.txt           # Pinned Python dependencies
└── manage.py
```

---

## Local Setup & Installation

### 1. Create Virtual Environment & Install Dependencies
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure Environment Variables (`.env`)
Copy `.env.example` to `.env` and lock down file permissions:
```bash
cp .env.example .env
chmod 600 .env config/admin_credentials.py
```

Fill in required values inside `.env`:
- `SECRET_KEY` — Strong random Django secret key
- `PESA_ADMIN_USERNAME`, `PESA_ADMIN_EMAIL`, `PESA_ADMIN_PASSWORD` — Master administrator credentials loaded exclusively by `config/admin_credentials.py`
- Optional integrations: SMTP (`EMAIL_HOST*`), SMS (`TWILIO_*` / `AFRICASTALKING_*`), OAuth (`GOOGLE_CLIENT_*` / `APPLE_CLIENT_*`), Market Data (`FINNHUB_API_KEY`, `ALPHA_VANTAGE_API_KEY`)

> **Security Note**: `.env` and `db.sqlite3` are git-ignored and must never be committed. Admin credentials are read strictly at runtime from `.env` via `config/admin_credentials.py`.

### 3. Apply Migrations, Seed Market Data & Collect Static Assets
```bash
.venv/bin/python manage.py migrate
.venv/bin/python manage.py seed_data
.venv/bin/python manage.py collectstatic --noinput
```

### 4. Start the Development Server
```bash
.venv/bin/python manage.py runserver
```

Visit `http://127.0.0.1:8000/` (and `http://127.0.0.1:8000/api-docs/` for interactive REST API docs).

---

## Web Routes & REST API Overview

### Key Web Pages
- `/` — Market Dashboard & Intelligence Feed
- `/markets/`, `/asset/<symbol>/`, `/terminal/` — Market Browser, Asset Detail & Terminal Pro
- `/trade/`, `/portfolio/`, `/watchlist/`, `/bonds/` — Execution Desk, Holdings Ledger, Watchlists & Fixed Income
- `/news/`, `/earnings/`, `/events/` — Market News, Regulatory Filings & Economic Calendar
- `/profile/`, `/settings/`, `/support/` — KYC Profile, Preferences & Support Desk
- `/login/`, `/login/otp/`, `/verify-otp/`, `/register/`, `/forgot-password/`, `/reset-password/`
- `/terms/`, `/privacy/`, `/api-docs/`, `/admin-dashboard/`

### REST API Endpoints (`OpenAPI 3.0.3` at `/api/schema/`)

| Category | Method | Endpoint | Auth Required |
| :--- | :--- | :--- | :--- |
| **System & Schema** | `GET` | `/api/health/`, `/api/schema/` | No |
| **Market Data** | `GET` | `/api/markets/`, `/api/fx-rates/`, `/api/bonds/`, `/api/dock/`, `/api/search/`, `/api/quote/<symbol>/`, `/api/terminal/<symbol>/`, `/api/markets/top50/` | No |
| **News, Earnings, Events** | `GET` | `/api/news/`, `/api/earnings/`, `/api/events/`, `/api/events/my-reminders/` | No |
| **Event Reminders & Rebalance** | `POST` | `/api/events/remind/`, `/api/markets/rebalance/` | No |
| **Trading & Orders** | `GET` | `/api/orders/` | Yes |
| **Trading & Orders** | `POST` | `/api/trade/execute/`, `/api/bonds/buy/`, `/api/orders/<reference>/cancel/` | Yes |
| **Portfolio & Cash Ledger** | `GET` | `/api/portfolio/`, `/api/portfolio/transactions/` | Yes |
| **Portfolio & Cash Ledger** | `POST` | `/api/portfolio/transfer/` | Yes |
| **Watchlist & Bookmarks** | `GET` / `POST` | `/api/watchlist/`, `/api/watchlist/toggle/`, `/api/news/bookmarks/`, `/api/news/bookmark/` | Yes |
| **Account, Alerts & Support** | `GET` / `POST` | `/api/profile/`, `/api/preferences/`, `/api/notifications/`, `/api/notifications/read/`, `/api/support/tickets/`, `/api/subscription/upgrade/` | Yes (`POST /api/support/tickets/` allows public submissions) |
| **Admin Triage** | `GET` / `POST` | `/api/admin/users/`, `/api/admin/users/<id>/action/`, `/api/admin/tickets/`, `/api/admin/tickets/<id>/action/` | Staff / Superuser |

---

## Testing & Verification

Run Django checks and the full automated test suite:
```bash
.venv/bin/python manage.py check
.venv/bin/python manage.py makemigrations --check --dry-run
.venv/bin/python manage.py test markets --verbosity=1
```

All **121 tests** verify authentication, 2FA/OTP security, OAuth flows, order matching/cancellation refunds, multi-currency cash transfers, KYC compliance, live REST API contracts, legal/API documentation pages, and admin moderation workflows.