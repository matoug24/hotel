#!/usr/bin/env bash
# Exercise the real release state machine against disposable directories.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$(mktemp -d)
export root
trap 'rm -rf -- "$root"' EXIT
mkdir -p "$root"/{deploy,srv,etc/systemd/system,etc/libyanbooking,var/backups/libyanbooking}
cp deploy/{update,rollback}.sh "$root/deploy/"
sed -e 's|/srv|$root/srv|g;s|/etc/|$root/etc/|g;s|/var/backups|$root/var/backups|g' \
    -e 's/sudo /mock_admin /g;s/\$EUID != 0/1 != 0/' deploy/release.sh > "$root/deploy/release.sh"
cd "$root"
app=$root/srv/libyanbooking
mkdir -p "$app"/{static/uploads,.venv/bin}
touch "$app/.venv/bin/python" "$app/static/uploads/guest" etc/libyanbooking/app.env
chmod +x "$app/.venv/bin/python"
for unit in libyanbooking.service libyanbooking-backup.{service,timer}; do
    echo old > "etc/systemd/system/$unit"
done
echo old > "$app/version"
printf '%040d\n' 1 > etc/libyanbooking/revision
echo base > db
touch running

flock() { :; }
git() {
    case $1 in
        fetch) : ;;
        rev-parse) printf '%040d\n' "${COMMIT:-2}" ;;
        archive)
            mkdir -p source/{deploy,static}
            echo new > source/version
            for f in etc/systemd/system/*; do echo new > "source/deploy/$(basename "$f")"; done
            tar -cf - -C source . ;;
        *) return 1 ;;
    esac
}
mock_admin() {
    case $1 in
        -n|*/bin/python) return 0 ;;
        python3) mkdir -p "$4/bin"; touch "$4/bin/python"; chmod +x "$4/bin/python" ;;
        ln) cp -r "$3" "$4" ;;
        systemctl)
            case "$2 ${3:-}" in
                'show '*) echo inactive ;;
                'stop libyanbooking') rm -f running ;;
                'start libyanbooking') touch running ;;
                'start libyanbooking-backup.service')
                    [[ ! -f running ]] || return 1
                    mkdir "var/backups/libyanbooking/2T$(date +%s%N)Z" ;;
            esac ;;
        systemd-run)
            case "$*" in
                *SELECT*) cat db ;;
                *get_current_head*) echo "${HEAD_REV:-base}" ;;
                *'upgrade head'*) echo "$HEAD_REV" > db; [[ ! -f fail_migration ]] ;;
                *pg_restore*) [[ ! -f fail_backup ]] ;;
                *'alembic check'*) : ;;
                *) return 1 ;;
            esac ;;
        install)
            if [[ $2 == -d ]]; then mkdir -p "$5"; else cp "$4" "$5"; fi ;;
        test)
            if [[ $2 == -x ]]; then test -f "$3"; else "$@"; fi ;;
        mkdir) mkdir -p "${!#}" ;;
        tar|cat|tee|cp|mv|find|unlink) "$@" ;;
        *) echo "Unexpected command $*" >&2; return 1 ;;
    esac
}
curl() {
    [[ -f running ]] || return 1
    if [[ -f fail_health && $(cat srv/libyanbooking/version) == new ]]; then return 1; fi
    echo '{"status":"ok"}'
}
export -f flock git mock_admin curl
expect_failure() { if "$@"; then echo "Expected failure" >&2; exit 1; fi; }
check() {
    [[ $(cat "$app/version") == "$1" && -f "$app/static/uploads/guest" && -f running ]]
    [[ $(cat etc/systemd/system/libyanbooking.service) == "$1" ]]
    [[ ! -f srv/libyanbooking-history/pending ]]
}
expect_failure bash deploy/update.sh "$(printf '%040d' 3)"
touch fail_backup
expect_failure bash deploy/update.sh
check old
rm fail_backup
touch fail_health
expect_failure bash deploy/update.sh
check old
rm fail_health
bash deploy/update.sh
check new
bash deploy/update.sh
touch "$app/static/uploads/after"
bash deploy/rollback.sh
check old
[[ -f "$app/static/uploads/after" ]]
HEAD_REV=next bash deploy/update.sh
expect_failure bash deploy/rollback.sh
check new
touch fail_migration
COMMIT=3 HEAD_REV=later expect_failure bash deploy/update.sh
[[ ! -f running && -f srv/libyanbooking-history/pending ]]
expect_failure bash deploy/update.sh

echo "Release simulation passed"
