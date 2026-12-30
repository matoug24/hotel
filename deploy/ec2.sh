#!/usr/bin/env bash
# Run from a clean checkout as ubuntu on a dedicated Ubuntu 24.04 host.
set -Eeuo pipefail
trap 'echo "Setup stopped at line $LINENO. Read the error above. No existing database will be reset." >&2' ERR
cd "$(dirname "$0")/.."
app=/srv/libyanbooking
config=/etc/libyanbooking
service=libyanbooking
die() { echo "$*" >&2; exit 1; }
[[ $EUID != 0 ]] || die "Run bash deploy/ec2.sh as ubuntu without sudo."
source /etc/os-release
[[ $ID == ubuntu && $VERSION_ID == 24.04 ]] || die "Use Ubuntu Server 24.04 LTS."
[[ -t 0 ]] || die "Use an interactive SSH session."
git diff --quiet HEAD -- || die "Commit or set aside local edits first."
revision=$(git rev-parse HEAD)
# Ubuntu cloud images can allow commands without a password but still prompt for sudo -v.
sudo -n true || die "This installer needs an EC2 account with passwordless sudo. Check the Ubuntu image and SSH user."
if sudo test -e "$config/revision"; then
    [[ $(sudo cat "$config/revision") == "$revision" ]] || die "Already installed. Use the upgrade instructions in DEPLOY.md."
else
    for path in "$app" "$config" /etc/caddy/Caddyfile /etc/systemd/system/libyanbooking.service; do
        [[ ! -e $path ]] || die "Found $path. This installer requires a fresh host."
    done
    ! id "$service" &>/dev/null || die "Service account already exists."
    sudo apt-get update
    sudo apt-get install -y python3-venv postgresql curl caddy
    sudo systemctl disable --now caddy
    sudo systemctl enable --now postgresql
    sudo -u postgres psql -XAtqc "SELECT count(*) FROM pg_database WHERE datname='booking_live'" | grep -qx 0
    sudo -u postgres psql -XAtqc "SELECT count(*) FROM pg_roles WHERE rolname='booking_app'" | grep -qx 0
    sudo install -d -m 700 "$config"
    echo "$revision" | sudo tee "$config/revision" >/dev/null
fi

if ! id "$service" &>/dev/null; then
    sudo useradd --system --user-group --home-dir "$app" --shell /usr/sbin/nologin "$service"
fi
sudo install -d -m 755 "$app"
if ! sudo test -e "$config/code-ready"; then
    git archive HEAD -- '*.py' alembic.ini alembic requirements.txt static templates deploy \
        | sudo tar --exclude='static/uploads' --no-same-owner -x -C "$app"
    sudo python3 -m venv "$app/.venv"
    sudo "$app/.venv/bin/python" -m pip install -r "$app/requirements.txt"
    sudo "$app/.venv/bin/python" -m pip check
    sudo touch "$config/code-ready"
fi
sudo install -d -o "$service" -g "$service" -m 700 "$app/static/uploads" /var/backups/libyanbooking
if ! sudo test -e "$config/app.env"; then
    sudo "$app/.venv/bin/python" - <<'PY'
import getpass, ipaddress, os, secrets
from argon2 import PasswordHasher
print("Permanent Elastic IPv4 address: ", end="", flush=True)
with open("/dev/tty") as tty:
    ip = ipaddress.IPv4Address(tty.readline().strip())
if not ip.is_global:
    raise SystemExit("Use a public Elastic IP.")
owner = getpass.getpass("Choose an owner password (14+ characters): ")
if len(owner) < 14 or owner != getpass.getpass("Repeat owner password: "):
    raise SystemExit("Short or mismatched password. Run setup again.")
os.umask(0o077)
with open("/etc/libyanbooking/app.env", "x") as f:
    print("APP_ENV=production", "TRACK_VISITORS=0", "PLATFORM_HOST=libyanbooking.com",
          "ALLOWED_HOSTS=libyanbooking.com,www.libyanbooking.com,127.0.0.1,localhost",
          f"PUBLIC_IPV4={ip}", "SECRET_KEY=" + secrets.token_hex(32),
          "OWNER_HASH=" + PasswordHasher().hash(owner),
          f"DATABASE_URL=postgresql://booking_app:{secrets.token_hex(32)}@127.0.0.1:5432/booking_live",
          sep="\n", file=f)
PY
fi
if ! sudo test -e "$config/db-ready"; then
    if ! sudo -u postgres psql -XAtqc "SELECT 1 FROM pg_roles WHERE rolname='booking_app'" | grep -qx 1; then
        sudo sed -nE "s|^DATABASE_URL=postgresql://booking_app:([0-9a-f]{64})@.*|CREATE ROLE booking_app LOGIN PASSWORD '\\1';|p" "$config/app.env" \
            | sudo -u postgres psql -X -v ON_ERROR_STOP=1
    fi
    if ! sudo -u postgres psql -XAtqc "SELECT 1 FROM pg_database WHERE datname='booking_live'" | grep -qx 1; then
        sudo -u postgres createdb --owner=booking_app --template=template0 booking_live
    fi
    sudo systemd-run --wait --pipe --collect -p User="$service" -p WorkingDirectory="$app" \
        -p EnvironmentFile="$config/app.env" "$app/.venv/bin/python" fresh_install.py booking_live
    sudo touch "$config/db-ready"
fi
sudo install -m 644 "$app"/deploy/libyanbooking*.service "$app"/deploy/*.timer /etc/systemd/system/
sudo caddy validate --config "$app/deploy/Caddyfile"
sudo install -m 644 "$app/deploy/Caddyfile" /etc/caddy/Caddyfile
sudo systemctl daemon-reload
sudo systemctl enable --now libyanbooking
curl --retry 15 --retry-connrefused --retry-delay 2 -fsS http://127.0.0.1:8000/health | grep -q '"ok"'
sudo systemctl start libyanbooking-backup.service
sudo systemctl enable --now libyanbooking-backup.timer
echo "Local health and backup passed. Move the Elastic IP, reconnect and run sudo systemctl enable --now caddy"
