# LibyanBooking pilot walkthrough

Use the [local accounts](README.md#try-a-local-demo) with fictional information. The preview creates a database on this computer, disables external deliveries and discards its data on shutdown. The public directory and the separate domains use the same application and reservation database.

## 1. Prepare a listing

In the property dashboard, set the public language, theme, contact details, copy, inventory and photos. Publish only after checking both languages. Staff can switch languages independently. Supply Arabic and English text for property content.

Under **Operations → Website**, select colors and fonts, reorder uploaded hero photos, add a promotion, directions through the property map, WhatsApp number, cancellation terms, FAQs and service information. Use Preview before publishing. An administrator can offer up to six priced extras with names in both languages. Each selected service adds a flat fee to each reserved unit once per booking. Scan the downloaded QR on staging and verify the destination before printing. The WhatsApp link opens a conversation for the guest.

## 2. Test payment and guest follow-up

1. Set a hold duration in property settings. Choose the deposit under **Operations → Booking rules**. Options include an agreed positive amount, a fixed amount capped at the total, a percentage or full payment. Enter payment instructions in both languages. A booking keeps its deposit rule and deadline when settings change.
2. Reserve a future night on the guest page. Check the amount and Tripoli deadline. A 20% deposit on LYD 180 is LYD 36. A hold blocks inventory immediately. Save the group reference and each room number. The group reference with the original phone shows all rooms. A room number shows that room only.
3. Reopen **My booking** with the booking number and original phone. With the sample hotel, use `DEMO-YASMINE-1` and `0000000000` before enabling SMS verification. Try a change request or upload a fictional transfer receipt. Files must be JPEG, PNG or WebP up to 5 MiB and 15 megapixels. The app re-encodes proofs as JPEG and stores them privately in PostgreSQL.
4. Open **Operations → Guest requests**. Check funds independently, then open the booking, enter the cumulative amount received and confirm before the deadline. Verify **Finance** and the guest receipt. A screenshot alone never confirms a payment. Link a proof to an unmatched payment recorded after upload. For a shared proof, verify the total and enter the portions for all selected rooms in the group review. Approving it creates the individual payment records together. Do not enter the transfer again in the booking editor.
5. For a requested change or cancellation, make the agreed change in the booking editor first. Resolve the request afterward. A request alone leaves inventory and expiry unchanged. Leave the recorded payment unchanged for cancellations and moves with excess funds. Enter the refundable amount and explain any retained fee to the guest. After each actual repayment, record that installment on the reservation. Check outstanding refunds and checkout debts under Finance. Review missed messages in Operations and log any manual contact. Escalate late transfers and check availability again. Do not reopen expired holds.

## 3. Operate each property

- For hotels, try room availability, maintenance blocks, minimum nights, seasonal pricing and Friday/Saturday multipliers. Checkout flags the unit for cleaning. Housekeeping status is a work list. Use maintenance blocks to take a unit off sale.
- For resorts, enable day rentals and enter the same arrival and departure date for 10:00–18:00. Check the day rate multiplier.
- For wedding halls, add timed sessions and a preparation buffer. Overlapping sessions share one physical venue. Use separate listings for independent venues. Confirm that a booking blocks overlapping times, including setup time.
- In **Finance**, filter dates, download Excel or print to PDF. Receipts and negative corrections use payment dates. Sales and balances use arrivals. The two totals can differ. Compare daily receipts against actual transfers.
- Monitor pending holds and guest requests. The worker checks for reminders in the final 30 minutes of a hold, arrivals within 24 hours and unpaid balances 24–48 hours before arrival. Verify the in-app feed and keep a manual follow-up process for delivery failures.

## 4. Run the platform

Sign in as `owner` at `/owner_login`. Use the enquiry inbox and open `/owner/business` to review published listings, bookings, photo storage, approaching renewals, login activity, queued push jobs and failed messages. Reply to support requests submitted under Operations.

Set a trial, starter, professional or premium plan, monthly or annual period, fee in LYD, renewal date, user limit, branding and custom-domain permissions. Saving a trial without a date sets a 14-day expiry. The dashboard flags renewals within seven days. Subscription receipts require a unique reference per property. Collection, renewal and suspension are manual. Pausing sales keeps existing guest lookup and requests available. Suspension makes guest follow-up read-only and keeps the staff console available.

For a domain upgrade, enable domain access and follow [the domain checklist](DEPLOY.md). Keep the original property ID and staff login. Verify both the new domain and the rollback before advertising it.

## 5. Protect accounts and verify delivery

- Enable an authenticator under **Account security**. Keep the one-time recovery code offline. Enabling or disabling two-step login invalidates existing sessions. Test recovery with a disposable user and revoke a second browser or phone. Configure a separate owner seed through `OWNER_TOTP_SECRET` and store a secure recovery copy outside the deployment. Preserve `SECRET_KEY` separately because it also protects enrolled authenticator seeds.
- For iPhone, use the [native app build and device checklist](ios/README.md). Open a guest request, verify the booking and use Safari for the private proof and staff decision. Test notification taps, offline sign-out, conflicts, Arabic layout and background delivery on a signed device.
- For Android, sign into the HTTPS staff dashboard in Chrome. Install the web app from the browser menu or the install button when offered. Enable Android notifications with the property administrator account. It uses Web Push with supported Google FCM endpoints. It requires connectivity. Registrations expire after 30 days. Re-enable alerts as needed and revoke shared devices under Account security.

### Owner notification controls

Apply `alembic upgrade head` before starting the updated app and workers. Open **Owner console → Notifications**. Select the whole platform or a listing and press **Open** before changing permissions. All channels are allowed initially to preserve existing preferences. A global block overrides listing permissions. Event mutes apply across listings. These settings govern booking messages only. Sign-in and verification codes are independent.

Twilio uses one server-side WhatsApp sender for every listing. In each listing's booking rules, select WhatsApp for optional guest updates and opt in separately with the admin recipient number for new requests. Confirm that the recipient controls the number. The public property contact link does not configure the sender. A confirmed deposit generates one combined confirmation and receipt. Further positive payments generate separate receipts.

Monthly platform and daily listing WhatsApp caps count accepted outbound messages from the upgrade onward. Zero means unlimited. A capped message is skipped without later replay. These are message limits, not invoice limits. Counts exclude inbound messages and cannot establish delivery to a handset. The owner can review the last 25 email, SMS and WhatsApp jobs, and the most recent settings changes. Changes affect newly recorded events and jobs checked by a worker while the restriction is active. Already submitted messages cannot be recalled.

### Optional service setup

Use the server environment file described in [DEPLOY.md](DEPLOY.md). Leave unavailable providers disabled. Restart the application after changing credentials and use test recipients you control on staging.

| Service | Settings and test |
| --- | --- |
| Phone verification | Configure `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `TWILIO_VERIFY_SID`. Test [code delivery](https://www.twilio.com/docs/verify/api/verification) and [checking](https://www.twilio.com/docs/verify/api/verification-check) to a Libyan phone before making verification mandatory for booking and lookup. |
| Booking messages | Use the same account credentials with `TWILIO_SMS_FROM` or `TWILIO_WHATSAPP_FROM` in `whatsapp:+…` form and `WHATSAPP_CONTENT_SID`. Use an approved [message template](https://www.twilio.com/docs/messaging/api/message-resource) with variables 1 for property name and reservation code, 2 for event and any payment amount and 3 for date or deadline. |
| Email | Use `SMTP_HOST`, `SMTP_PORT` (default 587), `SMTP_FROM` and optional `SMTP_USER` and `SMTP_PASSWORD`. The client uses STARTTLS. Verify the property contact address before enabling administrator alerts. |
| Browser push | Set `WEB_PUSH_PUBLIC_KEY` to the VAPID public key in base64url, `WEB_PUSH_KEY_FILE` to the absolute private PEM path and `WEB_PUSH_CONTACT` to a mailto address. Test with Chrome in the background. |
| Apple push | Follow the [Apple setup](ios/README.md) and test sandbox and production separately. |

Select the guest channel in Booking rules. Guests must opt in when reserving and can stop messages on the receipt. Changing contact information disables the consent. Provider acceptance does not prove delivery. Test retries and failed-message counts. Keep `LOCAL_DEMO_OTP=no` outside a throwaway preview. Set `DISABLE_OUTBOUND=1` to suppress external booking notifications and verification while rehearsing a restore.

### Release decision

Use a clean extraction for GitHub. Check the [pilot checklist](PILOT.md), run both workflows and deploy to isolated staging with synthetic records first. Confirm Caddy routing, certificate issuance, private database access, uploads, service restarts, scheduled backups and an independent restore. Complete the physical phone and provider checks before promising those features. Decide how long to retain payment images, messages, audit logs and backups before collecting real data.
