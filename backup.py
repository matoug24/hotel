"""Snapshot application data to a private directory. Restore only trusted backups."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
from sqlalchemy.engine import make_url


def parse_target(url):
    try:
        return make_url(url)
    except Exception:
        raise ValueError("Invalid database connection settings") from None


def run_pg(url, program, *args):
    target = parse_target(url)
    if target.get_backend_name() != "postgresql" or not target.database:
        raise ValueError("Expected a named PostgreSQL database")
    pg_bin = os.getenv("PG_BIN")
    if not pg_bin and os.name == "nt" and not shutil.which(program):
        pg_bin = "C:/Program Files/PostgreSQL/18/bin"
    binary = str(Path(pg_bin) / program) if pg_bin else program
    env = {
        **os.environ,
        "PGDATABASE": target.database,
        "PGUSER": target.username or "",
        "PGPASSWORD": target.password or "",
        "PGHOST": target.host or "localhost",
        "PGPORT": str(target.port or 5432),
    }
    if target.query.get("sslmode"):
        env["PGSSLMODE"] = target.query["sslmode"]
    try:
        subprocess.run([binary, *map(str, args)], env=env, check=True, stderr=subprocess.PIPE)
    except subprocess.CalledProcessError:
        raise RuntimeError(f"{program} failed. Check database settings and permissions.") from None


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def contents(root):
    return {
        p.relative_to(root).as_posix(): digest(p)
        for p in root.rglob("*")
        if p.is_file() and p != root / "manifest.json"
    }


def status_path(url):
    db = parse_target(url)
    key = hashlib.sha256(str((db.host, db.port, db.database)).encode()).hexdigest()[:20]
    return (
        Path(
            os.environ.get(
                "BACKUP_STATUS_DIR", Path(__file__).parent / ".backup-status"
            )
        )
        / key
    )


def last_backup(url):
    try:
        return datetime.fromisoformat(status_path(url).read_text()).astimezone(
            timezone.utc
        )
    except (ValueError, OSError):
        return None


def backup_health(url, now=None):
    """Report the last completed run independently of failure and schedule status."""
    from datetime import timedelta

    last = last_backup(url)
    try:
        failure = datetime.fromisoformat(
            status_path(url).with_suffix(".failed").read_text()
        )
        if not last or failure > last:
            return "failed"
    except (OSError, ValueError):
        pass
    if not last:
        return "unknown"
    now = now or datetime.now().astimezone()
    scheduled = now.replace(hour=3, minute=15, second=0, microsecond=0)
    if scheduled > now:
        scheduled -= timedelta(days=1)
    return "overdue" if last < scheduled else "ok"


def snapshot(url, uploads, destination):
    try:
        return _snapshot(url, uploads, destination)
    except Exception:
        try:
            marker = status_path(url).with_suffix(".failed")
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(datetime.now(timezone.utc).isoformat())
        except OSError:
            pass
        raise


def _snapshot(url, uploads, destination):
    root = Path(destination).resolve()
    if root.is_relative_to(Path("static").resolve()) or root.is_relative_to(
        uploads.resolve()
    ):
        raise ValueError("Backups must be outside the web root")
    target = root / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    target.mkdir(mode=0o700, parents=True)
    run_pg(
        url,
        "pg_dump",
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        "--file",
        target / "data.dump",
    )
    if not uploads.is_dir() or any(p.is_symlink() for p in uploads.rglob("*")):
        raise ValueError(
            "Provide the real uploads directory without nested symbolic links"
        )
    shutil.copytree(uploads, target / "uploads")
    (target / "manifest.json").write_text(
        json.dumps(contents(target), sort_keys=True), encoding="utf-8"
    )
    marker = status_path(url)
    marker.parent.mkdir(parents=True, exist_ok=True)
    temp = marker.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(datetime.now(timezone.utc).isoformat())
    temp.replace(marker)
    return target


def restore(url, name, source, uploads):
    source = source.resolve()
    if (
        not name
        or name in ("postgres", "template0", "template1")
        or parse_target(url).database != name
    ):
        raise ValueError("Provide the exact name of a separate empty database")
    if uploads.exists() or uploads.resolve().is_relative_to(source):
        raise ValueError("Choose a new, unused uploads path")
    if any(p.is_symlink() for p in source.rglob("*")) or contents(source) != json.loads(
        (source / "manifest.json").read_text(encoding="utf-8")
    ):
        raise ValueError("Backup check failed")
    try:
        conn = psycopg2.connect(url)
    except psycopg2.Error:
        raise RuntimeError("Restore database connection failed") from None
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT current_database(), EXISTS (SELECT FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema'))"
            )
            if cur.fetchone() != (name, False):
                raise ValueError("Restore target is not empty")
    finally:
        conn.close()
    run_pg(
        url,
        "pg_restore",
        "--single-transaction",
        "--exit-on-error",
        "--no-owner",
        "--no-privileges",
        "--dbname",
        name,
        source / "data.dump",
    )
    shutil.copytree(source / "uploads", uploads)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--restore-to")
    parser.add_argument("--media", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    if args.restore_to:
        if not args.media:
            parser.error("Specify --media for the new uploads directory")
        restore(
            os.environ["RESTORE_DATABASE_URL"],
            args.restore_to,
            args.directory,
            args.media,
        )
        print("Restored to the separate database and uploads directory.")
    else:
        print(
            snapshot(
                os.environ["DATABASE_URL"],
                args.media or Path("static/uploads"),
                args.directory,
            )
        )
