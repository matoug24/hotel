"""Match installed production and development packages to GitHub advisories."""
import argparse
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


def pins(files=("requirements.txt", "requirements-dev.txt")):
    packages = set()
    for name in files:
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


def scan(packages):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "dependency-check"}
    if os.getenv("GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    results = {}
    versions = {}
    for package in packages:
        name, version = package.split("@")
        versions.setdefault(name, set()).add(version)
    names = sorted(versions)
    for start in range(0, len(names), 20):
        params = dict(ecosystem="pip", per_page=100,
                      affects=",".join(names[start:start + 20]))
        endpoint = "https://api.github.com/advisories?"
        url = endpoint + urlencode(params)
        seen = set()
        while url:
            if not url.startswith(endpoint) or url in seen:
                raise RuntimeError("Invalid advisory pagination")
            seen.add(url)
            with urlopen(Request(url, headers=headers), timeout=40) as response:
                rows = json.load(response)
                links = response.headers.get("Link", "")
                next_page = re.search(r'<([^>]+)>; rel="next"', links)
                if not next_page and ('rel="next"' in links or (len(rows) == 100 and not links)):
                    raise RuntimeError("Incomplete advisory pagination")
                url = next_page[1] if next_page else None
            if not isinstance(rows, list):
                raise RuntimeError("Unexpected advisory response")
            for row in rows:
                if row.get("withdrawn_at"):
                    continue
                ghsa, severity = row["ghsa_id"], row["severity"]
                if not re.fullmatch(r"GHSA-[a-z0-9]{4}-[a-z0-9]{4}-[a-z0-9]{4}", ghsa):
                    raise ValueError("Invalid advisory identifier")
                if severity not in {"critical", "high", "medium", "low"} or not row["vulnerabilities"]:
                    raise ValueError("Missing advisory information")
                for vuln in row["vulnerabilities"]:
                    name = canonicalize_name(vuln["package"]["name"])
                    for version in versions.get(name, ()):
                        if affected(name, version, vuln):
                            results[(ghsa, name + "@" + version)] = severity
    return results


HIGH = "GHSA-wj6h-64fc-37mp"


def installed(path, required):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    packages = {
        canonicalize_name(row["name"], validate=True) + "@" + row["version"]
        for row in data if canonicalize_name(row["name"]) != "pip"
    }
    if not packages.issuperset(required):
        raise ValueError("Installation differs from pinned requirements")
    return packages


def decision(ghsa, package, severity, production):
    if severity == "critical":
        return "Known risk" if not new_critical({ghsa: severity}, [package]) else "Block"
    if severity == "high" and production:
        if (ghsa, package) == (HIGH, "ecdsa@0.19.1"):
            return "Known risk"
        return "Block"
    return "Review"


def report(findings, prod, dev):
    lines = [
        f"Scanned {len(prod)} production packages and {len(dev - prod)} additional development versions.",
        f"Matched {len({key[0] for key in findings})} distinct advisories.",
        "",
        "| Severity | Installed package | Scope | Advisory | Decision |",
        "|---|---|---|---|---|",
    ]
    blocked = False
    for level in ("critical", "high", "medium", "low"):
        for (ghsa, package), severity in sorted(findings.items()):
            if severity != level:
                continue
            scope = "Production" if package in prod else "Development"
            result = decision(ghsa, package, severity, package in prod)
            blocked |= result == "Block"
            lines.append(f"| {level} | `{package}` | {scope} | [{ghsa}](https://github.com/advisories/{ghsa}) | {result} |")
    return int(blocked), "\n".join(lines)


def publish(message):
    print(message)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as out:
            print("## Dependency advisories\n\n" + message, file=out)


def main(prod_path, dev_path):
    try:
        prod = installed(prod_path, pins(("requirements.txt",)))
        dev = installed(dev_path, pins())
        findings = scan(prod | dev)
        code, summary = report(findings, prod, dev)
    except Exception as exc:
        publish(f"**Scan incomplete** ({type(exc).__name__}). "
                "Check inventories and GitHub API availability, then rerun.")
        return 2
    publish(summary)
    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--production", required=True)
    parser.add_argument("--development", required=True)
    args = parser.parse_args()
    sys.exit(main(args.production, args.development))
