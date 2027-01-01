# Dependency review

## Phase 11 baseline

GitHub listed 18 open Dependabot alerts for the Phase 10 commit `b81e246`. Each of the nine advisories appeared under both manifests because `requirements-dev.txt` includes `requirements.txt`. All nine match production packages. The development manifest adds no packages of its own.

The installed inventory includes indirect dependencies, so the list can change even if the pins stay the same. Check the latest **Booking checks** job summary for each Python version. The scanner excludes the pip installer.

| Severity | Installed version | GitHub advisory | Reason open and next action |
|---|---|---|---|
| Critical | python-jose 3.5.0 | [GHSA-3qf3-8w2g-rqmx](https://github.com/advisories/GHSA-3qf3-8w2g-rqmx) | No patch listed. Keep this library as requested. Recheck for a fix and verify session, guest receipt and Apple token compatibility before upgrading. |
| High | ecdsa 0.19.1 | [GHSA-wj6h-64fc-37mp](https://github.com/advisories/GHSA-wj6h-64fc-37mp) | No patch listed. Review upstream releases. Version 0.19.2 addresses a separate moderate alert. Seek approval before replacing the dependency chain. |
| Moderate | Pillow 13.0.0 | [GHSA-rr9w-vmjp-9cg9](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9) | No patch listed. Monitor releases and retest image uploads when a fix appears. |
| Moderate | hpack 4.1.0 | [GHSA-8v8h-hg4w-mvq2](https://github.com/advisories/GHSA-8v8h-hg4w-mvq2) | Deferred. Test 4.2.0 or later together with h2. |
| Moderate | h2 4.3.0 | [GHSA-6hr6-w5qg-qmwg](https://github.com/advisories/GHSA-6hr6-w5qg-qmwg) | Deferred. Test 4.4.1 or later with HTTP/2 notifications. |
| Moderate | idna 3.11 | [GHSA-65pc-fj4g-8rjx](https://github.com/advisories/GHSA-65pc-fj4g-8rjx) | Deferred. Test 3.15 or later with custom domains. |
| Moderate | python-dotenv 1.2.1 | [GHSA-mf9w-mj56-hr94](https://github.com/advisories/GHSA-mf9w-mj56-hr94) | Deferred. Test 1.2.2 or later with environment loading. |
| Moderate | ecdsa 0.19.1 | [GHSA-9f5j-8jwj-x28g](https://github.com/advisories/GHSA-9f5j-8jwj-x28g) | Deferred. Review 0.19.2 or later alongside the high alert. |
| Moderate | requests 2.32.5 | [GHSA-gc5v-m9x4-r6x2](https://github.com/advisories/GHSA-gc5v-m9x4-r6x2) | Deferred. Test 2.33.0 or later with outbound integrations. |

The approved upgrade scope includes critical and high issues only. No package change resolves either of those advisories at this review. No alerts were dismissed.

## Automated checks

GitHub Actions checks pushes and pull requests and schedules an inventory and advisory scan for Monday at 03:00 in Africa/Tripoli. Scheduled jobs can start late. There is no application notification or deployment step.

- **Block** fails the job for critical findings in either inventory and high findings in production. The two known exceptions above apply only to the exact advisory, package, version and severity combination.
- **Known risk** keeps the two exceptions visible. Review them when patches become available. Remove the exception and update the regression tests when the package is fixed.
- **Review** includes development-only high findings and lower severities.
- **Scan incomplete** fails the job. Inspect installation and API availability and rerun before relying on the results.

The workflow creates separate production and development virtual environments. To reproduce the scan, run `python -m pip check` and `python -m pip list --format=json` in each clean environment. Save the inventories outside the repository. Run the following in the development environment from the project root.

```sh
python tests/check_advisories.py --production /path/to/production.json --development /path/to/development.json
```

Exit code 0 means the scan completed without blocking findings. Code 1 indicates a blocking finding and code 2 indicates an incomplete scan.
