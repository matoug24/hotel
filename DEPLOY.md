# Fresh LibyanBooking deployment

**For a new EC2 instance, follow [the one-command Ubuntu setup](deploy/EC2.md).** It uses Ubuntu 24.04's Python 3.12. The manual Python 3.13 instructions below are an alternative. Do not run both.

Use one EC2 server, one FastAPI process, a private PostgreSQL database and a single HTTPS proxy. This build assumes a direct, stable public IPv4 address. The platform and all custom domains share the same bookings. The public address can change without migrating the listing or changing staff credentials.

## 1. Prepare a clean environment

- Deploy the source-only package into a new release directory. Leave old uploads and databases out. The fresh installer refuses a database with tables and has no deletion command.
- Use a supported Linux host with Python 3.13, PostgreSQL, Caddy 2 and a static public IPv4 address. Permit public web traffic to 80 and 443. Keep 5432 and 8000 private. Limit SSH to your administration path. See [AWS security group examples](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/security-group-rules-reference.html).
- Point the platform apex and www records at that address. Use distinct staging DNS and credentials for rehearsal. Replace platform names in the proxy configuration, environment and iPhone API origin when testing on a staging domain.
- Create a Linux account named `libyanbooking` with no sudo permissions. Put the source in `/srv/libyanbooking`. Create a new persistent `static/uploads` directory writable by that service account. Keep code and secret files read-only for the service.
- Create a dedicated PostgreSQL role and a new empty database. For local PostgreSQL on Linux, an example is below. Choose an unused name if one exists.

```sh
sudo -u postgres createuser --pwprompt booking_app
sudo -u postgres createdb --owner=booking_app --template=template0 booking_live
cd /srv/libyanbooking
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pip check
```

## 2. Configure the service

Use `setup_local.py` in a **new, private working copy** to generate the local database URL, random secret and Argon2 owner hash. Enter `booking_live`, `booking_app`, the database password and a unique platform password. Move the resulting file outside the repository to `/etc/libyanbooking/app.env` and give only the intended administrator and service account read access. Use a fresh signing key and passwords for each environment. Preserve the generated hash and URL literally.

```sh
.venv/bin/python setup_local.py
```

In that private file set the following values, substituting the actual public address for the documentation example. The loopback address in the host list lets the proxy check which domains may receive certificates.

```dotenv
APP_ENV=production
ALLOWED_HOSTS=libyanbooking.com,www.libyanbooking.com,127.0.0.1,localhost
PLATFORM_HOST=libyanbooking.com
PUBLIC_IPV4=192.0.2.50
TRACK_VISITORS=0
```

Follow [iPhone setup](ios/README.md) to add APNs credentials. Without them the authenticated activity feed still works. Do not put a signing key under the application folder, static assets or in the iPhone app.

Run the following commands with the production environment loaded. The example uses a transient systemd unit so passwords stay out of command arguments and shell history.

```sh
sudo systemd-run --wait --pipe --collect -p User=libyanbooking \
  -p WorkingDirectory=/srv/libyanbooking \
  -p EnvironmentFile=/etc/libyanbooking/app.env \
  /srv/libyanbooking/.venv/bin/python fresh_install.py booking_live
```

Run this once per fresh installation. Subsequent releases use `python -m alembic upgrade head` and `python -m alembic check` against the existing deployment after taking backups. The expected revision in this release is `c821f0ea9210`.

## 3. Start and verify

Install [the service unit](deploy/libyanbooking.service) as `/etc/systemd/system/libyanbooking.service`. Review [the Caddyfile](deploy/Caddyfile) and configure it on the same machine. It must be the proxy handling this server's public HTTP and HTTPS ports. Check for an existing proxy and existing sites before replacing any configuration.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now libyanbooking
curl --fail http://127.0.0.1:8000/health
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl enable --now caddy
sudo systemctl reload caddy
curl --fail https://libyanbooking.com/health
```

Verify HTTPS, login, images, payment recording and admin alerts. Sign in at `/owner_login` as `owner`. Create your first property and check [the acceptance checklist](PILOT.md). Schedule and test database and media backups from the first real booking onward.

## 4. Upgrade a listing to its own domain

In **Owner → Create New Site**, enter `yasmine` under **Platform link** for `libyanbooking.com/yasmine`. Leave **Custom domain** blank to keep that address, or enter `yasmine.com` and continue at step 2 after creation. New sites start offline. The property admin can check the address, add a contact number and enable publishing in **Settings** or **Site Settings**.

For an existing property, start at step 1.

1. In **Owner → Properties → Custom domain**, enter `yasmine.com` without a path. Click **Get DNS records**. Only owners can do this.
2. At the customer's DNS provider, set the apex A record to this server's public address and the `_libyanbooking` TXT record to the generated proof. Some providers expect the short record name. Do not modify mail records. Avoid conflicting AAAA records or proxying the A record through a CDN. Check existing website traffic before moving the customer's apex.
3. Select **Verify DNS** once both records are visible. The platform checks domain ownership and the IPv4 destination. The old public link still works. Only verified or active names qualify for [Caddy on-demand certificates](https://caddyserver.com/docs/automatic-https#on-demand-tls). The local [permission check](https://caddyserver.com/docs/caddyfile/options#on-demand-tls) is blocked from public traffic by the proxy.
4. Open the preview link and test HTTPS, images, availability and booking. Select **Activate redirect** only after the preview works. New visits to the original listing home redirect temporarily to `https://yasmine.com/`. Existing deep links on the platform still work. No DNS edits, certificate files or service restarts are required in the application at this stage.
5. Staff always use `libyanbooking.com/yasmine/login` or listing ID `yasmine` in the iPhone app. The custom domain serves public pages only. It cannot open the platform owner, staff or mobile API routes.
6. **Disconnect** restores the original listing home immediately. Remove the old DNS records at the provider. Receipt access is tied to the originating browser and hostname. Resolve active guest holds before disconnecting an existing custom domain.

This release supports one exact hostname per property. An apex and a www alias are separate names. DNS registration and ongoing domain renewal remain with the customer. Recheck DNS ownership when agreements change or expire.

## Daily backup and independent restore

Install PostgreSQL client tools compatible with the database server. The backup task reads `DATABASE_URL` from the service environment. Put archives on a private volume outside the repository and web root. Set up the timer from the deployment directory.

```sh
sudo install -d -m 0700 -o libyanbooking -g libyanbooking /var/backups/libyanbooking
sudo install -m 0644 deploy/libyanbooking-backup.service deploy/libyanbooking-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl start libyanbooking-backup.service
sudo systemctl enable --now libyanbooking-backup.timer
sudo systemctl status libyanbooking-backup.timer
sudo journalctl -u libyanbooking-backup.service -n 20
```

The service writes a timestamped directory with a PostgreSQL dump, the uploads tree and a checksum manifest. It runs daily at 03:15 server time. Keep a separate encrypted off-host copy, set retention and monitor free space and backup failures. The script does not delete old copies or provision remote storage. Protect archives as guest data, including private payment images. Keep the original server secrets separately for recovery. For a cutover backup, pause writes while copying the database and media.

Test a trusted completed backup with an independent empty database, an unused media directory and a private `RESTORE_DATABASE_URL` pointing at that database. An example follows.

```sh
.venv/bin/python backup.py /var/backups/libyanbooking/ARCHIVE_TIME --restore-to booking_restore --media /srv/restore-test/uploads
```

Use an isolated staging instance with external delivery disabled and access restricted. Compare reservations, payment entries, proof images, uploads, activity and balances. Check the schema, sign-in and new bookings before switching traffic. Never start a restored notification worker against live credentials during a drill.

See the [five-phase walkthrough](RELEASE.md) for provider configuration, mobile validation and operational checks.

## Verify the release before enabling writes

Use an empty export of the approved commit and a fresh Python environment. Keep real uploads and configuration outside Git. Install the database tools on the test host and set PG_BIN if needed. Run these checks with no inherited provider credentials or TEST_DATABASE_URL.

```sh
git archive --format=zip -o candidate.zip HEAD
unzip candidate.zip -d candidate
cd candidate
python -m venv ../release-env
. ../release-env/bin/activate
python -m pip install -r requirements-dev.txt
python -m pip check
python tests/run.py
python tests/preview.py --check
```

On Windows use the interpreter under release-env/Scripts. The test runner creates temporary PostgreSQL databases for fresh installation, migration and independent recovery. The local preview generates synthetic image fixtures and binds only to loopback. It uses demo credentials and must never be exposed publicly. Run tests/rollback.py from the original Git checkout with baseline 23697ae available. It uses temporary databases only.

For an existing installation freeze writes and stop background workers before taking the final database and media snapshot. Save the previous release, configuration and dependency versions. Verify the snapshot independently. Apply Alembic upgrades through f2a670dc9813 with a single migrator. Check the health route, correct property routing, guest lookup, payment totals, upload permissions and operator login before enabling a single worker. Keep outbound delivery disabled during rehearsal.

If verification fails before reopening writes, stop the candidate, restore the frozen snapshot into a new empty database and media directory, then restart the previous release pointing at those copies. Match bookings, payments, proof images and balances before reopening. If writes resumed, preserve both versions and reconcile intervening transactions before any cutover. Never restore over the active database.

## Owner checks

The supplied systemd timer runs at 03:15 server time and catches missed runs on startup. The sample destination is /var/backups/libyanbooking. Both units must use the same BACKUP_STATUS_DIR under /var/lib/libyanbooking. Reload systemd after installing the updated units. Set BACKUP_DIRECTORY in the web service environment if the archive path changes. Verify the timer, latest service result and manifest independently. The owner dashboard reports failures, overdue runs and missing evidence. This is a dashboard warning only.

The owner can preview records older than three calendar months under Subscriptions & support. Counts cover proof images, outbound messages, audit entries, unlinked image files and completed backup folders. Review dependencies and unresolved disputes before any separate disposal decision. No automatic deletion runs.

The platform owner handles missed alerts. Review failed messages, reconcile the hold deadline and recorded payment, confirm current availability, and record manual follow-up. Escalate directly to the owner if unresolved. Rehearsals use simulated recipients only. Keep sales paused if payments, inventory or property isolation cannot be reconciled.
