"""Fail CI on private paths. Report paths only, never file contents."""
from pathlib import PurePosixPath
import subprocess
import sys

PRIVATE_DIRS = {"backups", "secrets", ".review-tools", "review", ".backup-status"}
PRIVATE_NAMES = {"id_rsa", "id_ed25519", "credentials.json"}
PRIVATE_SUFFIXES = (
    ".key", ".pem", ".p8", ".p12", ".pfx", ".mobileprovision", ".jks",
    ".keystore", ".db", ".sqlite", ".sqlite3", ".backup", ".bak", ".dump",
    ".sql", ".sql.gz", ".dump.gz", ".zip", ".tar", ".tar.gz", ".tgz",
    ".7z", ".log",
)


def forbidden(path):
    path = PurePosixPath(path.lower())
    name = path.name
    return (
        path.parts[:2] == ("static", "uploads")
        or bool(PRIVATE_DIRS.intersection(path.parts[:-1]))
        or name in PRIVATE_NAMES
        or (name != ".env.example" and (name.endswith(".env") or ".env." in name))
        or name.endswith(PRIVATE_SUFFIXES)
    )


def main():
    tracked = subprocess.check_output(["git", "ls-files", "-z"]).split(b"\0")
    blocked = [p for p in tracked if p and forbidden(p.decode("utf8", "replace"))]
    for path in blocked:
        print("Private or generated file tracked:", repr(path), file=sys.stderr)
    return int(bool(blocked))


if __name__ == "__main__":
    sys.exit(main())
