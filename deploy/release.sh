#!/usr/bin/env bash
# Shared by update.sh and rollback.sh. Run as the Ubuntu checkout owner.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
app=/srv/libyanbooking
history=/srv/libyanbooking-history
envs=/srv/libyanbooking-envs
config=/etc/libyanbooking
units=/etc/systemd/system
backups=/var/backups/libyanbooking
service=libyanbooking
timer=libyanbooking-backup.timer
backup=libyanbooking-backup.service
files=(libyanbooking.service "$backup" "$timer")
mode=$1
shift
die() { echo "$*" >&2; exit 1; }
[[ $mode == update || $mode == rollback ]] || die "Unknown operation"
if [[ ${1:-} == --help ]]; then
    echo "bash deploy/update.sh [expected-full-commit]  # deploy origin/main"
    echo "bash deploy/rollback.sh                      # previous compatible release"
    exit 0
fi
[[ $# == 0 || ( $mode == update && $# == 1 && $1 =~ ^[0-9a-f]{40}$ ) ]] || die "See --help"
[[ $EUID != 0 ]] || die "Run as ubuntu without sudo."
sudo -n true || die "Passwordless sudo is required."
# Lock the same directory inode across checkouts, including the first deployment.
exec 9</srv
flock -n 9 || die "Another deployment is running."
sudo test -f "$config/app.env" || die "Missing production configuration."
sudo test -d "$app/static/uploads" && ! sudo test -L "$app/static/uploads" ||
    die "Expected the installer's real uploads directory."
current=$(sudo cat "$config/revision")
[[ $current =~ ^[0-9a-f]{40}$ ]] || die "Invalid installed revision."
sudo install -d -m 700 "$history"
sudo test ! -e "$history/pending" || die "Unfinished switch. Inspect $history/pending before continuing."
id=$(date -u +%Y%m%dT%H%M%S%NZ)
saved=$history/$id
stage=/srv/libyanbooking-stage-$id
sudo test ! -e "$stage" || die "Staging directory already exists."

run_python() {
    local dir=$1
    shift
    sudo systemd-run --quiet --wait --pipe --collect -p User="$service" \
        -p WorkingDirectory="$dir" -p EnvironmentFile="$config/app.env" \
        -p Environment=PYTHONDONTWRITEBYTECODE=1 \
        "$dir/.venv/bin/python" "$@"
}

schema() {
    run_python "$app" -c '
from database import engine
with engine.connect() as db:
    print(db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one())'
}

health() {
    curl --max-time 5 --retry 10 --retry-delay 1 --retry-connrefused \
        -fsS http://127.0.0.1:8000/health | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"'
}

write_state() {
    printf '%s\n' "$2" | sudo tee "$1.tmp" >/dev/null
    sudo mv -T "$1.tmp" "$1"
}

install_units() {
    local file
    for file in "${files[@]}"; do
        sudo install -m 644 "$1/$file" "$units/$file"
    done
    sudo systemctl daemon-reload
}

if [[ $mode == update ]]; then
    git fetch --no-tags origin refs/heads/main
    target=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
    [[ $# == 0 || $target == "$1" ]] || die "origin/main differs from the requested commit."
    if [[ $current == "$target" ]]; then
        health
        echo "Already running $target"
        exit 0
    fi
    echo "Preparing $current -> $target"
    sudo install -d -m 755 "$stage" "$envs"
    git archive "$target" -- '*.py' alembic.ini alembic requirements.txt static templates deploy |
        sudo tar --exclude='static/uploads' --no-same-owner -x -C "$stage"
    # Keep the environment at a stable path so generated entry points remain valid.
    sudo python3 -m venv "$envs/$id"
    sudo ln -s "$envs/$id" "$stage/.venv"
    sudo "$stage/.venv/bin/python" -m pip install -r "$stage/requirements.txt"
    sudo "$stage/.venv/bin/python" -m pip check
    source_dir=$stage
    unit_dir=$stage/deploy
    sudo systemctl is-active --quiet "$service" || die "Current application is down. Diagnose first."
    health
else
    previous=$(sudo cat "$history/previous") || die "No previous deployment recorded."
    [[ $previous =~ ^[0-9]{8}T[0-9]{15}Z$ ]] || die "Invalid rollback pointer."
    prior=$history/$previous
    target=$(sudo cat "$prior/revision")
    [[ $target =~ ^[0-9a-f]{40}$ && $(sudo cat "$prior/replaced-by") == "$current" ]] ||
        die "Rollback record does not match this installation."
    source_dir=$prior/app
    unit_dir=$prior/units
    echo "Preparing rollback $current -> $target"
fi
sudo test -x "$source_dir/.venv/bin/python"
sudo test ! -e "$source_dir/static/uploads"
for file in "${files[@]}"; do
    sudo test -f "$unit_dir/$file"
done
before=$(schema)
[[ $before =~ ^[a-zA-Z0-9_]+$ ]] || die "Invalid database revision."
if [[ $mode == rollback && $(sudo cat "$prior/schema") != "$before" ]]; then
    die "Schema changed. Follow DEPLOY.md recovery instructions. No database downgrade attempted."
fi

sudo mkdir -m 700 "$saved"
sudo mkdir "$saved/units"
for file in "${files[@]}"; do
    sudo cp -a "$units/$file" "$saved/units/"
done
sudo cp -a "$config/app.env" "$saved/app.env"
write_state "$saved/revision" "$current"
write_state "$saved/replaced-by" "$target"
write_state "$saved/schema" "$before"

# During a failed migration even the version table may be misleading. Never
# restart old code automatically once a migration with a new head has begun.
phase=preparing
was_active=no
timer_active=no
if sudo systemctl is-active --quiet "$service"; then was_active=yes; fi
if sudo systemctl is-active --quiet "$timer"; then timer_active=yes; fi

recover() {
    local status=$?
    trap - EXIT
    if [[ $status != 0 ]]; then
        echo "Deployment interrupted ($phase). Recovery files: $saved" >&2
        if [[ $phase == switching ]]; then
            sudo systemctl stop "$service"
            if sudo test -d "$saved/app"; then
                if sudo test -d "$app"; then
                    sudo mv -T "$app" "$source_dir"
                fi
                sudo mv -T "$saved/app" "$app"
            fi
            if sudo test -d "$source_dir/static/uploads"; then
                sudo mv -T "$source_dir/static/uploads" "$app/static/uploads"
            fi
            install_units "$saved/units"
            phase=paused
        fi
        if [[ $phase == paused ]]; then
            if [[ $was_active == yes ]]; then
                sudo systemctl start "$service"
                health
            fi
            sudo unlink "$history/pending"
        elif [[ $phase == migrating || $phase == migrated ]]; then
            sudo systemctl stop "$service"
            echo "Database may have changed. Keep writes paused and follow DEPLOY.md." >&2
            exit "$status"
        elif [[ $phase == recording ]]; then
            echo "Check live revision and rollback pointer before clearing pending." >&2
        fi
        if [[ $timer_active == yes ]]; then sudo systemctl start "$timer"; fi
    fi
    exit "$status"
}

latest_backup() {
    sudo find "$backups" -mindepth 1 -maxdepth 1 -type d -name '2*T*Z' -printf '%f\n' |
        LC_ALL=C sort | tail -1
}

echo "Pausing writes. Recovery directory: $saved"
write_state "$history/pending" "$id"
phase=paused
trap recover EXIT
trap 'exit 130' INT TERM HUP
sudo systemctl stop "$timer"
[[ $(sudo systemctl show -p ActiveState --value "$backup") == inactive ]] ||
    die "Backup unit is busy or failed. Check its journal."
sudo systemctl stop "$service"
[[ $(schema) == "$before" ]] || die "Database revision changed during preparation."
last=$(latest_backup)
sudo systemctl start "$backup"
archive=$(latest_backup)
[[ -n $archive && $archive != "$last" ]] || die "No new backup found."
write_state "$saved/backup" "$backups/$archive"
run_python "$app" -c '
import json, subprocess, sys
from pathlib import Path
from backup import contents
root = Path(sys.argv[1])
if not (root / "uploads").is_dir() or contents(root) != json.loads((root / "manifest.json").read_text()):
    raise SystemExit("Backup manifest mismatch")
subprocess.run(["pg_restore", "--list", root / "data.dump"], stdout=subprocess.DEVNULL, check=True)
' "$backups/$archive"
echo "Verified backup: $backups/$archive"

if [[ $mode == update ]]; then
    head=$(run_python "$stage" -c '
from alembic.config import Config
from alembic.script import ScriptDirectory
print(ScriptDirectory.from_config(Config("alembic.ini")).get_current_head())')
    [[ $head =~ ^[a-zA-Z0-9_]+$ && $head != None ]] || die "Invalid migration head."
    if [[ $head != "$before" ]]; then
        phase=migrating
        run_python "$stage" -m alembic upgrade head
        phase=migrated
        [[ $(schema) == "$head" ]] || die "Unexpected database revision."
    fi
    run_python "$stage" -m alembic check
fi

if [[ $phase == paused ]]; then phase=switching; fi
install_units "$unit_dir"
sudo mv -T "$app" "$saved/app"
sudo mv -T "$source_dir" "$app"
sudo mv -T "$saved/app/static/uploads" "$app/static/uploads"
sudo systemctl start "$service"
health
phase=recording
write_state "$config/revision" "$target"
write_state "$history/previous" "$id"
sudo systemctl enable --now "$timer"
sudo unlink "$history/pending"
trap - EXIT INT TERM HUP
echo "Running $target. Previous release: $saved"
for host in libyanbooking.com www.libyanbooking.com; do
    curl -fsS --max-time 10 "https://$host/health" | grep -Eq '"status"[[:space:]]*:[[:space:]]*"ok"' ||
        die "Local health passed, but public check failed for $host. Release remains active. Check DNS and Caddy."
done
echo "Local and public health checks passed."
