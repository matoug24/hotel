# LibyanBooking Manager for iPhone

This is a native SwiftUI project for iOS 17 and later. Use a property administrator account with its original listing ID. For example, use `yasmine` for both `libyanbooking.com/yasmine` and `yasmine.com`. Staff-only and platform-owner accounts cannot sign in to the mobile API.

The native screens include pending holds, arrivals, departures, today's events, upcoming stays, search and recent alerts. Open a reservation to call the guest, change contact details, move dates or a hall session, record money received, confirm, cancel or update check-in status. The full web console opens in Safari for settings, invoices, inventory and new manual bookings. Safari uses a separate sign-in.

If the administrator enrolled an authenticator, enter a fresh code at login. The editor shows the minimum payment and open guest requests. Use the Safari link for private proof images and decisions. Sign in on the web first if needed. The separate [Android manager](../RELEASE.md) is an installable web app.

## Build

1. Install Xcode on a Mac and [XcodeGen](https://github.com/yonaskolb/XcodeGen). The project definition and Swift sources are checked in. Generate the Xcode project after changing the definition.
2. Confirm `Desk.origin` in `Manager/Service.swift` points to the HTTPS API deployment. During testing use a staging domain on a separate database.
3. Set a unique bundle identifier you control in `project.yml`. Use the same value for `APNS_TOPIC`. Then run the following from the repository root.

```sh
brew install xcodegen
cd ios
xcodegen generate
open LibyanBooking.xcodeproj
```

4. Select your development team in Signing & Capabilities. Enable Push Notifications for the matching App ID and signing profile. The included entitlements file sets the APNs environment. Use a development profile for a debug device build and a distribution profile for TestFlight.
5. Build and run on a registered iPhone. GitHub Actions also builds an unsigned simulator target on macOS. A successful simulator build does not verify push delivery or distribution signing.

## Configure Apple Push Notification service

Create an APNs token signing key in your Apple Developer account. Keep the private .p8 file on the server outside the repository, readable only by the service account and administrators. Use [Apple's provider authentication guide](https://developer.apple.com/documentation/usernotifications/establishing-a-token-based-connection-to-apns) and [device registration instructions](https://developer.apple.com/documentation/usernotifications/registering-your-app-with-apns).

Set these server environment variables. Restart the service after changing credentials. Match the Apple team, signing key, topic and environment to the app. Use `sandbox` for development builds and `production` for TestFlight and the App Store. Keep development and production deployments separate. One service instance targets one APNs environment.

```dotenv
APNS_ENV=sandbox
APNS_TEAM_ID=YOUR_TEAM_ID
APNS_KEY_ID=YOUR_KEY_ID
APNS_TOPIC=com.libyanbooking.manager
APNS_KEY_FILE=/etc/libyanbooking/apple.p8
```

Allow outbound HTTP/2 over TLS to Apple on port 443. The FastAPI process runs the delivery worker. Watch service logs for APNs status failures. A device marked enabled indicates registration and server configuration. Successful delivery still depends on signing, permissions, network conditions and Apple.

## Acceptance checks

- Sign in, select **Enable booking notifications** and grant permission. Verify language selection and account settings. Sessions last 30 days and are saved in the device Keychain. A password reset invalidates existing sessions.
- Send a new reservation from a different browser with the app in the background. Confirm the notification arrives. It contains the event type and internal IDs, without guest name, phone number, notes or amounts. Tap it to open the authenticated booking.
- Verify a hold approaching expiry generates a reminder within the final 30 minutes. Check confirmation, date changes, cancellation, expiration, check-in and checkout. Use a second administrator or browser to verify conflicting updates trigger a refresh warning.
- Verify the balance and invoice after payment or rescheduling. Review the new rate and balance with the guest before accepting a move. On a paid cancellation or a move with excess funds, leave the paid amount unchanged, enter the refund amount and explain any retained fee. Reopen the record to log each actual repayment.
- Sign out while connected and verify the phone stops receiving alerts for that account. Sign in to a second property and confirm isolation. If revocation fails while offline, disable notifications on the device and reset the property password to revoke the server session.

## Delivery behavior

New events are stored with the reservation transaction. Each registered administrator device receives a separate delivery job. The service retries transient failures with backoff and drops outdated request alerts. The app shows the latest 50 events and refreshes while active. Administrators can also see changes they made themselves. Push messages are best effort. Use the Requests view as the authoritative work list.

Before distributing through TestFlight or the App Store, complete Apple's signing, privacy, export and distribution information for your actual business. No Apple credentials or signed binaries are included in this source package.
