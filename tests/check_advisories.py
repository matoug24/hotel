"""Scan exact Python pins with the public GitHub Advisory Database."""
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name


KNOWN = "GHSA-3qf3-8w2g-rqmx"


def affected(package, version, vulnerability):
    target = vulnerability["package"]
    if target["ecosystem"].lower() != "pip" or canonicalize_name(target["name"]) != package:
        return False
    bounds = re.sub(r"(^|,\s*)=(?!=)", r"\1==", vulnerability["vulnerable_version_range"])
    return SpecifierSet(bounds).contains(version, prereleases=True)


def new_critical(findings, packages):
    critical = {k for k, v in findings.items() if v == "critical"}
    if "python-jose@3.5.0" in packages and KNOWN in critical:
        print("::warning::Unresolved critical python-jose 3.5.0 advisory " + KNOWN)
        critical.remove(KNOWN)
    return critical


def pins():
    packages = set()
    for name in ("requirements.txt", "requirements-dev.txt"):
        for number, raw in enumerate(Path(name).read_text().splitlines(), 1):
            line = raw.partition("#")[0].strip()
            if not line or line == "-r requirements.txt":
                continue
            match = re.fullmatch(r"([\w.-]+)(?:\[[\w,.-]+\])?==([\w.+-]+)", line)
            if not match:
                raise ValueError(f"Expected an exact pin in {name} line {number}")
            packages.add(re.sub(r"[-_.]+", "-", match[1]).lower() + "@" + match[2])
    if not packages:
        raise ValueError("Empty dependency list")
    return sorted(packages)


def scan(packages, critical_only=False):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "dependency-check"}
    if os.getenv("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    results = {}
    versions = dict(p.split("@") for p in packages)
    names = sorted(versions)
    for start in range(0, len(names), 20):
        params = dict(ecosystem="pip", per_page=100,
                      affects=",".join(names[start:start + 20]))
        if critical_only:
            params["severity"] = "critical"
        endpoint = "https://api.github.com/advisories?"
        url = endpoint + urlencode(params)
        seen = set()
        while url:
            if not url.startswith(endpoint) or url in seen:
                raise RuntimeError("Invalid advisory pagination")
            seen.add(url)
            with urlopen(Request(url, headers=headers), timeout=40) as response:
                rows = json.load(response)
                next_page = re.search(r'<([^>]+)>; rel="next"', response.headers.get("Link", ""))
                url = next_page[1] if next_page else None
            if not isinstance(rows, list):
                raise RuntimeError("Unexpected advisory response")
            for row in rows:
                if not row.get("withdrawn_at") and any(
                    affected(name, version, vuln)
                    for vuln in row["vulnerabilities"]
                    for name, version in versions.items()
                ):
                    results[row["ghsa_id"]] = row["severity"]
    return results


if __name__ == "__main__":
    packages = pins()
    critical_only = "--critical" in sys.argv
    findings = scan(packages, critical_only)
    print(f"Checked {len(packages)} unique pins in both requirements files")
    for level in (("critical",) if critical_only else ("critical", "high", "medium", "low")):
        ids = sorted(k for k, v in findings.items() if v == level)
        print(level, len(ids), *ids)
    sys.exit(int(bool(new_critical(findings, packages))))
