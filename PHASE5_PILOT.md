# Phase 5 · Owner rehearsal and pilot decision

**Hold live bookings.** The rehearsal uses 14 synthetic dates ending on the day it starts, in Tripoli time. No operator or guest has participated. No real payment, invitation or message is required.

## Open the rehearsal

From the repository root with PostgreSQL tools available, run

    myEnv/Scripts/python.exe tests/preview.py --pilot

After PREVIEW READY, open [the local owner login](http://localhost:8199/owner_login). Use the local demo account **owner** with the demo password **DemoOwner-8199**. Choose **Pilot rehearsal**. Switch languages at the top. Keep the preview on loopback. Print your reports before Ctrl+C or the eight-hour timeout.

The preview creates a temporary PostgreSQL cluster, sample images and a separate review log. It ignores the normal database URL and disables outbound delivery. Closing it discards the records. The normal app has no active cohort. Persistent pilot records and controls need a separate rollout decision. For a self-closing verification use

    myEnv/Scripts/python.exe tests/preview.py --pilot --check

| Fictional property | Administrator | Backup | Example coverage in Tripoli |
| --- | --- | --- | --- |
| Oasis Resort | Salma, R01 | Yusuf, R02 | 07:00–23:00 |
| Garden Hall | Amal, H01 | Sami, H02 | 09:00–00:00 |

The platform owner is the sole escalation contact and keeps the daily comparison log. Property administrators supply independent records and can pause sales immediately. The standard preview’s hotel example is outside the two-property comparison.

## Release readiness

The pushed baseline is [374f2b2](https://github.com/matoug24/hotel/commit/374f2b299cf656be4bbd9b0b746df6d0a7fff31d). Phase 5 work is local. Check the actual pilot commit before deployment.

| Check | Evidence or pending work |
| --- | --- |
| Booking workflow | [GitHub booking checks](https://github.com/matoug24/hotel/actions/runs/53005361224) passed on Python 3.12 and 3.13. The separate local suite passed 70 tests and the restore drill. |
| iPhone | [Simulator job](https://github.com/matoug24/hotel/actions/runs/53005361127/job/164121559871) failed in the combined XcodeGen and Xcode build step, exit 65. The log endpoint returned HTTP 403. Obtain an authorized build log before diagnosing the cause. |
| Repository | GitHub reported public visibility. Old commits may retain photos and a previously redacted credential. Review historical exposure and rotate any real affected credential. |
| Staging | Obtain host approval. Verify HTTPS, domain activation and recovery, restart, private database, uploads, operator logins and full guest lookup. |
| Devices and delivery | Test native iOS, Android, VoiceOver, TalkBack and desktop keyboard access. Obtain separate approval before using real recipients. Verify actual receipt, missed delivery and manual recovery. |
| Backup | Check the deployed 03:15 server-time timer, permissions, latest archive under /var/backups/libyanbooking and owner warnings. Independently restore an off-server scheduled copy and measure recovery time. |
| People | Obtain approved administrator and backup contacts, coverage, inventory, commercial terms, bilingual copy and permission to invite participants. |

## Opening checks

Select each property on day 14. Review the date and the seven days ahead against an independent register. Match each booking code, unit, event session, guest count, exact hours, payment state and maintenance. Mark **Assignment differs** even when counts agree. Investigate unassigned rooms and overlapping commitments.

A day visit runs 10:00–18:00. Overnight stays run 14:00–11:00 next day. A unit occupied until 11:00 cannot take a 10:00 visit. Do not sum alternative inventory counts. Check morning and evening hall sessions with the 30-minute preparation gap.

Review each guest site in Arabic and English. Confirm the name, address, descriptions, covers, room photos, capacities, prices, cancellation copy, payment instructions, deadline and receipt. The reference offers apply nine days after starting the preview. One eligible date receives 10% off. Refreshments cost 10 LYD and receive no discount.

| Selection | Rate | Discount | Extras | Total | Minimum 20% |
| --- | ---: | ---: | ---: | ---: | ---: |
| Villa, one night | 450 | 45 | 10 | 415 LYD | 83 LYD |
| Morning hall | 500 | 50 | 10 | 460 LYD | 92 LYD |

| Approval | Inventory register | Both languages | Prices and payment rules | Administrator and date |
| --- | --- | --- | --- | --- |
| Accommodation | Pending | Pending | Pending | Pending |
| Hall | Pending | Pending | Pending | Pending |

## Guest usability sessions

Recruit two first-time guests only after approval. Give them the tasks and synthetic details. Avoid coaching until they request help. Use participant codes only. Never enter real banking, identity or contact information.

**Guest A · Resort.** Find a day visit, change to an overnight stay, switch language, choose the reference villa and add refreshments. Correct an incomplete phone number. Place a practice hold and find it again. Repeat with two units. Explain what happens if only one room is confirmed.

**Guest B · Hall.** Find the booked morning session three days after starting the preview. Choose another session that day, then switch to the reference morning nine days ahead. Add refreshments, reserve and find the receipt. Identify the event hours and explain how to request a change.

Ask each person to explain their status, amount due, deadline and next action without hints. Compare each answer independently with the receipt.

| Participant | Device and language | Time, errors, backtracks | First difficulty and assistance | Status / amount / deadline / next step | Result |
| --- | --- | --- | --- | --- | --- |
| A | — | — | — | — | Pending |
| B | — | — | — | — | Pending |

## Desk rehearsals

Use the [bilingual staff guide](PILOT_STAFF.md). Automation exercised these scenarios on synthetic records. Human walkthroughs are pending.

| Exercise | Required outcome |
| --- | --- |
| Last room and overlapping visits | Two simultaneous submissions produce one hold. The other guest receives a conflict. |
| Group transfer | Verify group code and phone, select rooms and allocate one transfer once. Confirm every room's balance and receipt. |
| Move | Use eligible current offers on replacement dates and retain booked extra prices. Staff-created bookings remain ineligible. |
| Late payment | Reject confirmation after expiry without adding a payment. Recheck inventory and escalate the unmatched transfer. |
| Checkout debt | Receive 25 LYD on a 100 LYD stay. Check out with a reason. Follow the 75 LYD debt through collection. |
| Short-notice hall | Hold tomorrow’s morning session. Limit a 72-hour window to service start. Record 60 LYD on a 200 LYD booking. |
| Hall conflict and change | Detect a preparation overlap. Move to a valid slot before accepting the request. |
| Cancellation | Match refundable amount, retained fee, visible reason and installments to the invoice, ledger and receipt. |

## Daily owner review

Choose the date before entering totals. A blank day is unchecked. Compare cash plus transfers less refunds to net ledger entries. Compare refunds separately. Check references individually because differences can offset. Review open proofs, fees, refunds and debt. Enter corrections as new checks. The latest check determines the totals.

Log questions, calls, booking difficulties, feedback and incidents. Record the outcome and minutes to resolution. Use short non-identifying descriptions. A follow-up entry does not approve payment or alter the operational queue. Keep unresolved cases open. Continue verbal housekeeping reports.

## Incident plan

| Trigger | Immediate action | Evidence for reopening |
| --- | --- | --- |
| Conflicting assignment | Property administrator pauses sales in Settings. Preserve both codes and times. | Verify maintenance, physical assignments and preparation gaps. Repeat the conflicting search. |
| Unexplained payment difference | Pause sales and further settlement on affected records. Preserve ledger and transfer references. | Reconcile fees, cash, transfers, refunds, debt, invoice and receipt. Document corrections. |
| Another property's data appears | Stop using that screen, pause sales and notify only the owner. Restrict affected access separately from the sales pause. | Identify affected records and roles, correct the cause and verify isolation under both accounts. |

Only the owner approves reopening after reviewing and recording evidence. Use the current rehearsal date. A platform suspension remains in force. No automatic recommendation changes inventory or pricing.

## Reports and commercial readiness

Compare both cards and print a report for each property. A group counts once per event type per Tripoli day. Its held units count separately. A group can appear on another date. Open requests and balances show current state. Print dated reports at each checkpoint.

| Checkpoint | Pause | Continue or extend | Expansion |
| --- | --- | --- | --- |
| Day 7 | Any critical incident or unexplained difference | Resolve missed requests, reconcile missing days and repeat difficult tasks | Stay with two properties through day 14 |
| Day 14 | Any unresolved critical incident | Extend for incomplete evidence, unclear guest outcomes, coverage gaps or remaining release checks | Owner considers a separate rollout after sign-offs and release checks pass |

Use **Commercial review** separately for each property. Enter active support hours, onboarding hours, hourly labor cost, other monthly costs and target gross margin. The worksheet projects support hours over 30 days and divides recurring cost by one minus margin. Onboarding cost is separate. Use active staff effort rather than elapsed resolution time. Review support calls by shift before proposing coverage. Values stay in the page and do not update subscriptions.

**Current recommendation for both checkpoints** — keep the rehearsal local. Obtain a successful iPhone build, external readiness evidence, real guest observations, operator approval and measured cost inputs before starting a pilot.
