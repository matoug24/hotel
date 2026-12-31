# First property pilot

## Release decision

Use the local demo for sales conversations. Keep the public launch on hold until a clean database installation, file uploads, staff logins and a complete guest booking have passed on staging. The local tests cover synthetic data. Deployment uses a new empty database with no legacy import.

Start with one accommodation business and one wedding hall. Give each a named administrator and backup contact. Track enquiries, holds, paid confirmations, expirations, missed requests, payment discrepancies and double bookings for two weeks. Review each missed request daily. A conflicting allocation, unexpected payment loss or another property's data appearing on screen is a reason to suspend bookings and investigate immediately.

## Before GitHub

- [ ] Run the checks in [README.md](README.md). Inspect `git status --short --untracked-files=all` and `git diff --check`. Keep the repository private while reviewing its history.
- [ ] Include the application, templates, static design assets, tests, CI workflow, documentation and all migrations. The upgrade path after `0287a90a6f2a` is `4dd9fae9bb66` → `01015c050c18` → `72c91ad260ef` → `d814c51746ac` → `be912c019fa3` → `c821f0ea9210` → `f2a670dc9813`. A tracked-only commit will miss essential files.
- [ ] Exclude local configuration, private keys, backups, environment folders and the local review folder. Four old JPEG files under `static/uploads` were already tracked. Verify ownership before sharing them. Ignoring the directory only protects new files.
- [ ] Treat a credential once written in project notes as exposed if it was real. Revoke or rotate it before sharing the repository. The working copy is redacted and older commits may retain it. Follow [GitHub's sensitive data guidance](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository).
- [ ] Wait for the GitHub booking checks on the intended commit before staging.

## Clean deployment

Follow [DEPLOY.md](DEPLOY.md) for a blank database and isolated upload directory. No import or restoration of the stopped installation is required. Keep the old service disconnected. Review existing security groups before reusing any infrastructure. Track and retire unused resources separately after cutover.

## Staging and production configuration

- Install Python 3.13 and `requirements.txt` into a clean environment. Run `python -m pip check`. Use a dedicated unprivileged service account and a working directory at the project root. Apply migrations as a separate release step.
- Supply `APP_ENV=production`, exact comma-separated `ALLOWED_HOSTS`, a private PostgreSQL `DATABASE_URL`, a random `SECRET_KEY` from at least 32 random bytes and a fresh Argon2 `OWNER_HASH` through a protected secret store. Generate the hash with `argon2.PasswordHasher().hash()` using a password entered privately. Keep visitor logging disabled unless a reviewed retention and disclosure policy covers it.
- Behind a same-host HTTPS proxy, run the following under a process supervisor. Forward the original host and scheme. Set body size limits appropriate for the number of photos. Each image must be JPEG, PNG or WebP, at most 5 MB and 24 megapixels.

```sh
python -m uvicorn main:app --host 127.0.0.1 --port 8000 --workers 1 --proxy-headers --forwarded-allow-ips=127.0.0.1
```

- Persist `static/uploads` outside release directories. Back up the database and uploads on a schedule and verify independent restores. Monitor HTTPS, certificate expiry, disk space, failed backups, application errors and `/health` with an allowed host. It checks database access and a migrated column.
- Pilot with a single application worker. Rate limits are in memory, expiry cleanup runs in the app and uploads are local. Before adding replicas, move these responsibilities to shared storage and coordinated services. Review third-party script availability and dependency updates on staging.
- Establish a process for account recovery, payment disputes, cancellation, refunds, data retention and guest privacy. Publish reviewed terms, the property's support contact and cancellation rules in both languages. Obtain local advice on invoice and tax requirements.

## Acceptance with each operator

- [ ] Verify public branding, image rights, map, contact number, Arabic and English copy, payment method, capacity, rates, currency and expiry hours. Check a small phone and a desktop in each language. Property text falls back to the primary language if no translation is entered.
- [ ] Test one stay crossing a seasonal rate, a maintenance block, an adjacent departure and arrival, and the last available room from two browsers. Check both hall slots independently, then move a reservation and verify price and availability.
- [ ] Have staff create a hold. Have the administrator record the actual amount received and confirm. For multiple rooms reconcile every reservation number. Verify the receipt, balance, invoice, history and staff permissions. Confirm that both failed and successful payment scenarios are clear to guests.
- [ ] Let an unpaid test request expire. Confirm a fresh guest can book and staff cannot confirm the old request. Document what to do when a transfer arrives late. Check for new inventory before creating another reservation.
- [ ] Send a sample enquiry to the private owner inbox and verify follow-up. Assign someone to watch the dashboard during service hours. Enable Apple push on the manager’s phone. Confirm a new hold, a 30-minute reminder and a cancellation reach the right property with the app closed. Check the in-app feed when push is unavailable.
- [ ] Test unpublishing, password changes, recovery, re-login and re-opening. Verify that one property's staff cannot access another property's administration pages.

## After the pilot

Review [the release walkthrough](RELEASE.md). Compare payment entries with actual transfers, track expired holds and missed notifications, and decide whether operators need combined group payments. Agree on support hours and pricing before a wider rollout.
