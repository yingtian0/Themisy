# Verification record, 2026-12-12: manifest provisioning order (ADR-0028)

Local tests and emulated AWS/Datadog only. Not evidence about IAM, real ECS, KMS
or CloudTrail; #6, #7, #11 and #13 stay open.

## Tests

All 12 make targets in [tests/results.tsv](tests/results.tsv) exited 0, and an
uncached `go test -count=1 ./...` reported 1254 passing test results, none
failed or skipped. They ran on the working tree that was then committed as
`de81e9d`, so [environment](tests/environment.txt) names its parent with local
changes. `test-localstack-sts` was not run.

## Emulated courses

The Runner and `planmanifest -watch` were started before each release. No
operator freeze or manual signing was used.

| Course | Result | UpdateService |
|---|---|---|
| [good](emulated/good/) | Release `SUCCEEDED` after signed observation | 1 (deploy role) |
| [metric-fail](emulated/metric-fail/) | Verification `FAIL`, rollback, observed `PASS`; step `ROLLED_BACK`, run `FAILED` | 2 (deploy, rollback) |
| [unhealthy](emulated/unhealthy/) | Deploy `UNKNOWN`, 14 read-only reconciliations, no rollback; step still `EXECUTING` when the course stopped, as in the 2026-12-11 record | 1 |

A first attempt at `good` and `unhealthy` was interrupted by the host sleeping
and was rerun; it is not included.
