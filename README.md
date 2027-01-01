# Libyan Booking

[Dependency alerts, release checks and remaining risks](DEPENDENCIES.md)

[Launch on a fresh Ubuntu EC2 server](deploy/EC2.md) with `bash deploy/ec2.sh`.

FastAPI, Jinja and PostgreSQL serve a separate public page and staff dashboard for each hotel, resort or wedding hall. Arabic is the default. The language switcher saves a preference and supports English. Property administrators supply their own translated descriptions, rules and payment instructions.

**Release status** — Local pilot build. Start with an empty database. See [the deployment guide](DEPLOY.md), [the iPhone app](ios/README.md) and [the pilot checklist](PILOT.md) before using real guest data. No legacy database or uploaded media is required.

## Try a local demo

Use Python 3.13 and PostgreSQL tools including `initdb` and `pg_ctl`. Run from the repository root. On Windows the runner looks for PostgreSQL 18 under Program Files or uses the directory in `PG_BIN`. On other systems put the binaries on PATH and use a non-root user.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe tests/preview.py
```

Open [Yasmine Hotel](http://127.0.0.1:8199/yasmine?lang=en), [Oasis Resort](http://127.0.0.1:8199/oasis?lang=en) or [Garden Hall](http://127.0.0.1:8199/garden?lang=ar). This loopback preview uses disposable PostgreSQL data and sample accounts. It stops after eight hours or when you press Ctrl+C. Never use real personal details, payment proofs or passwords here.

| Login | Username | Demo password |
| --- | --- | --- |
| [Platform owner](http://localhost:8199/owner_login?lang=en) | owner | DemoOwner-8199 |
| [Hotel](http://127.0.0.1:8199/yasmine/login?lang=en) | yasmine_ad | DemoAdmin-8199 |
| [Resort](http://127.0.0.1:8199/oasis/login?lang=en) | oasis_ad | DemoAdmin-8199 |
| [Hall](http://127.0.0.1:8199/garden/login?lang=en) | garden_ad | DemoAdmin-8199 |
| [Hotel staff](http://127.0.0.1:8199/yasmine/login?lang=en) | yasmine_user | DemoStaff-8199 |

Using localhost for the owner keeps that session separate from the administrator at 127.0.0.1. Use separate browser profiles for simultaneous staff accounts. Each property starts with a pending request and a paid deposit. The [five-phase walkthrough](RELEASE.md) includes a short acceptance test.

1. Reserve a future night or hall session. Save the reservation number and open the status link.
2. In a second tab, sign in to the matching property and open New Requests. Record a simulated deposit, change the reservation to Confirmed and save.
3. Refresh the guest status link, then open the staff invoice. Try booking the same unit again.

## Run verification

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe tests/run.py
.\.venv\Scripts\python.exe tests/preview.py --check
```

Install Node.js for browser script syntax checks. With the default local settings, the suite tests a fresh installation and restores a backup into an independent database. The suite starts a disposable PostgreSQL cluster, upgrades legacy sample data, compares the schema to SQLAlchemy, compiles templates and exercises guest and staff HTTP routes. CI supplies an empty PostgreSQL service through `TEST_DATABASE_URL`. Only set that variable for an isolated, disposable, empty database. The tests write data there. Leave it unset for local runs.

## Start a new persistent installation

Create a separate PostgreSQL database with a dedicated database owner. For a new local installation the setup utility prompts for the database credentials and a platform password. It refuses to replace an existing `.env`. Use a new folder and new database credentials for a fresh deployment. Replace `hotel` below with the exact database name you chose.

```powershell
.\.venv\Scripts\python.exe setup_local.py
.\.venv\Scripts\python.exe fresh_install.py hotel
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

- Sign in at [/owner_login](http://127.0.0.1:8000/owner_login) with username `owner`. The owner inbox at `/owner` receives property enquiries from the landing page. Mark each one handled after following up.
- Create a property. Its extension becomes its public URL, for example `/oasis`. New properties start offline. The initial administrator is `oasis_ad` and the staff account is `oasis_user`. Supply separate passwords. Both use `/oasis/login`.
- Set rates, physical units or hall capacity, blackout dates where applicable, phone, photos, Arabic and English copy, payment instructions and hold time. Test as a guest before promoting the link.
- Keep `.env`, credentials, customer uploads and database dumps private. The application accepts `DATABASE_URL` or the previous `db_username`, `db_password`, `db`, `DB_HOST` and `DB_PORT` values. See [.env.example](.env.example) for the current settings.

## Listing upgrades

- Administrators choose Arabic only, English only, Arabic first or English first under property settings. Staff keep a separate language choice.
- The platform owner can connect one domain per listing, verify DNS, test HTTPS, then enable a temporary redirect from the original public link. Administration stays at the existing LibyanBooking address.
- See [iPhone setup](ios/README.md) for the SwiftUI manager, push credentials, and test plan. The mobile API and web dashboard use the same booking and payment rules.

## Booking rules

- Operating times use Africa/Tripoli. Overnight stays run from 14:00 to 11:00. Resorts can offer day rentals. Halls start with morning and evening sessions and support custom times and preparation buffers. LYD is the default currency. USD is available at creation.
- A request immediately holds inventory for the property's chosen 1–720 hours, default 24. Each unit has its own reservation, deposit terms and deadline. An unpaid expired hold releases inventory.
- The administrator verifies receipt outside the app and records a payment meeting the selected minimum before confirming. Staff can create holds. Payments, refunds and subscription collections are recorded manually.
- Guests can return through **My booking** using their reservation number and phone. Properties may also require phone verification. Optional updates require provider setup and guest consent.
- Review [operations and release checks](RELEASE.md) before inviting properties. Keep the web console staffed even when push notifications are enabled.
