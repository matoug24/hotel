# Phase 4 release decision

**Hold production rollout.** The local candidate passed the release suite. Live hosting, scheduled recovery and device delivery remain unverified. No production changes or real notifications were authorized or performed. Phase 5 has not started.

| Release evidence | Value |
| --- | --- |
| Tested application commit | `4c1ccffaa3856494a37b5ff2f54fe8226f9ce0ff` |
| Local rollback baseline | `23697ae` |
| Tested ZIP SHA-256 | `c11d78c5458d50689561f6ca2f0a15a3d6940485cd3fd349f1927c168e831c23` |
| Database revision | `f2a670dc9813` |
| Environment | Windows, Python 3.13, temporary PostgreSQL, Chromium, synthetic data |
| Automated suite | 63 passed on the clean export. Dependency check and schema drift check passed. |

## What passed locally

| Item | Evidence |
| --- | --- |
| 4A Package | Verified 177 files, ten theme stylesheets and twelve migration files. The ZIP excludes local configuration, upload files, old review packages, dumps and development environments. Four previously tracked room images remain on the local disk and in older Git history. Back up media separately before updating any older checkout where those paths are tracked. Distribute the clean export and keep history private pending a separate review. |
| 4B Installation | Installed requirements in a new virtual environment without system packages. Ran the suite in an empty directory populated from the release commit. |
| 4C Upgrades | Fresh install passed. Migrated older fixtures through the notification revision to head. Verified a reservation, opening payment, amount precision and hold deadline. |
| 4D Instructions | Updated the pilot migration list, clean installation steps, backup monitoring, escalation and rollback instructions in PILOT.md and DEPLOY.md. |
| 4E Calculations | Shared the daily calculation between booking totals and pricing history. The receipt, invoice and mobile response use a common outstanding balance. Regression checks include stale quotes, moved dates, original extras, discounts, debt and closed reservations. |
| 4F Administration | Separated dashboard, booking, inventory, payment and settings handlers behind the existing router. Exercised staff and mobile routes. |
| 4G Guest pages | Checked identical contents and references before retiring duplicate hall home and results wrappers. Tested 160 theme, language, property and screen combinations across the resort and hall previews. Browsed separate hotel fixtures. |
| 4H Staging | Disposable database and uploads with hotel, resort and hall examples, sample images, staff accounts and bookings. The loopback preview disables outbound delivery. Images were generated fixtures. |
| 4J Permissions | Tested property scoping, payment proof access and session revocation. A property administrator uploaded a sample image and exported only their own bookings. Staff received 403 for both actions. Cross-property requests redirected without disclosing an export. |
| 4K Concurrency | Last-room competition, a day visit overlapping a resort stay and two hall sessions separated by less than the preparation buffer each produced one successful hold and one conflict. |
| 4L Reconciliation | Compared eight reservation records across group payments and cancellations, discount plus extras, move fees, partial refunds, settled checkout and an open 75 LYD debt. Matched ledger totals to net receipts, checked amounts in guest receipts and invoices, and replayed the receipt rows through the committed PDF renderer in Chromium. All values were drawn within page height. |
| 4O Missed alerts | Exercised missed messages, reminder revisions, manual follow-up and expiring holds. The platform owner is the sole escalation contact. No live recipient was contacted. |
| 4R Rollback | Rehearsed a write freeze, upgrade, simulated release stop, restore to a separate database and restart of the previous version. Health, booking, payment and media checks passed. A rollback after new writes requires separate reconciliation. |
| 4S Retention | Owner-only preview uses three calendar months. It counts proof images, outbound messages, audit entries, unlinked image files and complete local backup folders. File modification dates are estimates. Missing storage is reported as unknown. No deletion is scheduled or performed. |

## Partial checks and release gates

| Item | Local evidence | Still required before relying on it |
| --- | --- | --- |
| 4I Hosting | Local certificate validation, health, sample property routing and restart passed. Simulated custom domain verification, activation, routing and disconnection passed. | Verify public DNS, Caddy, trusted certificate issuance and restart on an approved host. |
| 4M Accessibility | Chromium desktop, iPhone 13 and Pixel 5 emulation. Verified keyboard dialog access, accessibility tree, sample image loading, zoom handling and narrow receipt layouts in Arabic and English. | Physical devices, native iOS build, VoiceOver, TalkBack and desktop screen reader sign-off remain untested. |
| 4N Alerts | Mocked provider, notification policy, reminder, manual follow-up, push and booking proof workflows. | No provider or device receipt was established. Keep external delivery disabled until separately authorized. |
| 4P Schedule | Verified the supplied timer specifies 03:15 server time and the service points to /var/backups/libyanbooking. Tested owner-only unknown, overdue and failure states. A simulated storage failure retained the last success and a retry restored healthy status. | Check the installed timer, filesystem permissions, actual archive freshness and owner monitoring. Dashboard warnings require the owner to open the page. |
| 4Q Recovery | Independent local restore took 0.71 seconds for the small test fixture. Booking amounts, refunds, ledger entries, proof images, media and guest lookup matched. | Restore an actual scheduled archive on an independent host. Measure recovery time with representative volume and verify off-server storage. The local time is not a production recovery estimate. |

## Financial spot checks

Three additional end-to-end PDF checks compared the values passed to the PDF renderer against the receipt and checked the file signature. All amounts below are in LYD.

| Example | Reservation total | Received | Remaining |
| --- | ---: | ---: | ---: |
| Hotel, English, desktop | 640.000 | 128.000 | 512.000 |
| Hall, Arabic, iPhone emulation | 850.000 | 170.000 | 680.000 |
| Resort, English, Android emulation | 500.000 | 100.000 | 400.000 |

## 4T Decision

No conflicting allocation, unexplained payment difference or cross-property disclosure was observed in the completed checks. Any such finding blocks release. Keep the remaining gates visible and require explicit approval before external testing or starting the pilot.
