"""Scan tracked text before installation. Never emit matched text."""
import hashlib
from pathlib import Path
import re
import subprocess
import sys


# Existing synthetic passwords and the deployment script’s sed expression.
FIXTURES = {
    ('deploy/ec2.sh', '6d5532d818b8f28660a4a602c2e03fa95adfa5738c88cc07cab5fb902fa773e2'),
    ('tests/test_pilot.py', '439087482d21d57584b6d1a26cc9e3844ed75c36f33c0f7952042ab0412b2405'),
    ('tests/test_release.py', '021de11057be4962b01a6a5bad0fca909c9743f17ceec1bd580ce96430561523'),
    ('tests/test_release.py', '0429a76f0deed466e6a9ec880de39567ec8fd3d97671ff4aa16ef748341f5f85'),
    ('tests/test_release.py', '78be378beeae2baff02089dac8d5f88ab84d17210eeda3fe057497446a3acbd5'),
    ('tests/test_release.py', 'b8b9f8f23992ebc2617febc03d92ecb1763fba7b77a5d053b69c416bad18a369'),
    ('tests/test_rooms_mobile.py', '06522b8967d62d3902c41435b5d13c91b5139e0f8d8e6e78c63c5d6695b85ab8'),
    ('tests/test_setup.py', '9970efaf7a62f4c0e898a04c161deb73041d68ce4121db658797780f5116e5c5'),
}

PATTERNS = {
    "private key": re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"),
    "provider token": re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[\w]{70,}|AKIA[A-Z0-9]{16}|sk_live_\w{16,})"),
    "database password": re.compile(
        r"(?i)\b(?:postgres(?:ql)?(?:\+\w+)?|mysql|redis|mongodb)://[^:@/\s]+:([^@\s/]+)@"
    ),
    "literal credential": re.compile(
        r"""(?ix)(?:^|[\s{,(])["']?(?:db_password|password|secret_key|api_key|auth_token|
        smtp_password|twilio_auth_token|access_token|client_secret)["']?\s*[:=]\s*
        (?:["']([^"'\s]{6,})["']|([a-z0-9_+./!@=-]{8,})(?=\s|$))"""
    ),
}


def findings(path, text):
    for number, line in enumerate(text.splitlines(), 1):
        for kind, pattern in PATTERNS.items():
            for match in pattern.finditer(line):
                value = next((v for v in match.groups() if v), None)
                if value:
                    if (path, hashlib.sha256(value.encode()).hexdigest()) in FIXTURES:
                        continue
                    if value.startswith(("$", "{", "<")):
                        continue
                    if path == ".env.example" and value == "CHANGE_ME":
                        continue
                    if path == ".github/workflows/tests.yml" and value == "isolated-ci":
                        continue
                yield number, kind


def main():
    blocked = False
    paths = subprocess.check_output(["git", "ls-files", "-z"]).split(b"\0")
    for raw in filter(None, paths):
        path = raw.decode("utf8")
        file = Path(path)
        if file.is_symlink() or not file.is_file():
            continue
        data = file.read_bytes()
        if b"\0" in data:
            continue
        for number, kind in findings(path, data.decode("utf8", "replace")):
            print(f"{path!r} line {number} — possible {kind}", file=sys.stderr)
            blocked = True
    return int(blocked)


if __name__ == "__main__":
    sys.exit(main())
